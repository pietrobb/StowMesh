import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../scan.dart';
import '../steps.dart';
import '../widgets/scan_bar.dart';
import '../theme/stow_theme.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';

/// One row of stock that can be moved (GET /v1/work/putaway on the ramp, GET /v1/stock on a place).
class PutRow {
  PutRow.fromJson(Map<String, dynamic> j)
      : stockId = j['stock_id'] as int,
        itemId = j['item_id'] as int,
        sku = '${j['sku']}',
        itemName = '${j['item_name'] ?? ''}',
        uom = '${j['uom'] ?? ''}',
        locationId = j['location_id'] as int,
        locationCode = '${j['location_code'] ?? ''}',
        isTag = j['location_kind'] == 'tag',
        placeCode = '${j['place_code'] ?? j['location_code'] ?? ''}',
        qty = formatQty('${_free(j)}'),
        holdCode = j['hold_code'] as String?,
        erpPending = j['erp_pending'] == true,
        suggested = [
          for (final s in (j['suggested'] as List? ?? const []))
            '${(s as Map<String, dynamic>)['location_code']} (${formatQty('${s['qty']}')} ${j['uom'] ?? ''})'
        ];

  final int stockId;
  final int itemId;
  final String sku;
  final String itemName;
  final String uom;
  final int locationId;
  final String locationCode;
  final bool isTag; // the stock lies in a tag (sticker of a pallet/box)
  final String placeCode;
  final String qty; // what can be moved: on hand minus reserved
  final String? holdCode;
  final bool erpPending;
  final List<String> suggested; // places where the item already lies

  static num _free(Map<String, dynamic> j) {
    final q = num.tryParse('${j['qty']}') ?? 0;
    final a = num.tryParse('${j['allocated_qty'] ?? 0}') ?? 0;
    return q - a;
  }
}

enum PutStage { source, item, target, qty }

/// Put away from the ramp, or move from any place: item (or the tag it lies in), where it goes, how much.
/// The target can be a place, an existing tag of the same item, or a new tag scanned after the place.
class PutawayScreen extends StatefulWidget {
  const PutawayScreen({super.key});

  @override
  State<PutawayScreen> createState() => _PutawayScreenState();
}

class _PutawayScreenState extends State<PutawayScreen> with ScanListener, WorkSteps {
  List<PutRow>? _ramp;
  String? _place; // moving from this place (not the ramp)
  List<PutRow> _placeRows = const [];
  PutStage _stage = PutStage.source;
  PutRow? _row;
  String? _sourceTag; // the item was picked up by scanning its tag
  int? _targetId;
  String? _targetCode;
  String? _newTag;
  bool _manual = false;
  final _qty = TextEditingController();

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_ramp == null && !busy) _loadRamp();
  }

  @override
  void dispose() {
    _qty.dispose();
    super.dispose();
  }

  Future<Map<String, dynamic>> _get(String path, Map<String, Object?> query) =>
      withSession(context, (s) => s.api!.get(path, token: s.token, query: query));

  Future<void> _loadRamp() async {
    busy = true; // no setState: also called from didChangeDependencies
    try {
      final r = await _get('/v1/work/putaway', {});
      if (!mounted) return;
      setState(() => _ramp = [for (final x in r['rows'] as List) PutRow.fromJson(x as Map<String, dynamic>)]);
    } catch (e) {
      fail(e);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<List<PutRow>> _stock(Map<String, Object?> query) async {
    final r = await _get('/v1/stock', {...query, 'limit': 200});
    return [for (final x in r['rows'] as List) PutRow.fromJson(x as Map<String, dynamic>)]
        .where((p) => (num.tryParse(p.qty) ?? 0) > 0)
        .toList();
  }

  void _toSource() {
    _place = null;
    _placeRows = const [];
    _clearRow();
    _stage = PutStage.source;
  }

  void _clearRow() {
    _row = null;
    _sourceTag = null;
    _targetId = null;
    _targetCode = null;
    _newTag = null;
    _manual = false;
  }

  void _select(PutRow row, {String? tag, bool manual = false}) {
    _clearRow();
    _row = row;
    _sourceTag = tag;
    _manual = manual;
    suggestQty(_qty, row.qty);
    _stage = PutStage.target;
  }

  @override
  void onScan(Scan scan) {
    if (blocked) return;
    final code = scan.code.trim();
    final upper = code.toUpperCase();
    switch (_stage) {
      case PutStage.source:
        guard(() => _scanSource(code, upper, scan.manual));
      case PutStage.item:
        guard(() => _scanItem(code, upper, scan.manual));
      case PutStage.target:
      case PutStage.qty:
        guard(() => _scanTarget(upper, scan.manual));
    }
  }

  /// Ramp item, a tag (its content), or a place to move from.
  Future<void> _scanSource(String code, String upper, bool manual) async {
    if (tagRe.hasMatch(upper)) return _scanTag(upper, manual);
    final ids = await _itemIds(code);
    if (ids.isNotEmpty) {
      final row = _ramp?.where((r) => ids.contains(r.itemId)).firstOrNull;
      if (row == null) return fail(t('put.not_on_ramp', {'code': code}));
      _select(row, manual: manual);
      return ok();
    }
    final loc = await _location(upper);
    if (loc == null || loc['kind'] == 'tag') return fail(t('put.unknown_code', {'code': code}));
    final rows = await _stock({'location_code': upper});
    if (rows.isEmpty) return fail(t('put.place_empty', {'place': upper}));
    _clearRow();
    _place = upper;
    _placeRows = rows;
    _stage = PutStage.item;
    ok();
  }

  /// Item (or its tag) at the place chosen before.
  Future<void> _scanItem(String code, String upper, bool manual) async {
    if (tagRe.hasMatch(upper)) return _scanTag(upper, manual);
    final ids = await _itemIds(code);
    final row = _placeRows.where((r) => ids.contains(r.itemId)).firstOrNull;
    if (row == null) return fail(t('put.not_here', {'code': code, 'place': _place}));
    _select(row, manual: manual);
    ok();
  }

  Future<void> _scanTag(String tag, bool manual) async {
    final rows = await _stock({'tag_code': tag});
    if (rows.isEmpty) return fail(t('put.unknown_tag', {'code': tag}));
    if (_place != null && rows.first.placeCode != _place) {
      return fail(t('put.not_here', {'code': tag, 'place': _place}));
    }
    _select(rows.first, tag: tag, manual: manual);
    ok();
  }

  /// Where it goes: a place, an existing tag of the same item, or (after a place) a new tag.
  Future<void> _scanTarget(String code, bool manual) async {
    final row = _row!;
    final loc = await _location(code);
    if (loc == null) {
      if (!tagRe.hasMatch(code)) return fail(t('pick.unknown_place', {'code': code}));
      if (_targetId == null) return fail(t('put.tag_place_first', {'code': code}));
      _newTag = code;
      _manual = _manual || manual;
      _stage = PutStage.qty;
      return ok();
    }
    if (loc['kind'] == 'tag' && loc['tag_item_id'] != row.itemId) {
      return fail(t('put.tag_other_item', {'code': code}));
    }
    if (loc['location_id'] == row.locationId) return fail(t('put.same_place'));
    _targetId = loc['location_id'] as int;
    _targetCode = code;
    _newTag = null;
    _manual = _manual || manual;
    _stage = PutStage.qty;
    ok();
  }

  /// Keypad: a smaller quantity and Enter = confirm (review v16 A2).
  @override
  void onKey(PadKey key) {
    if (!blocked && _stage == PutStage.qty && _row != null) qtyKey(key, _qty, _confirm);
  }

  Future<Set<int>> _itemIds(String code) async {
    final r = await _get('/v1/items', {'code': code});
    return {for (final x in r['rows'] as List) (x as Map<String, dynamic>)['item_id'] as int};
  }

  Future<Map<String, dynamic>?> _location(String code) async {
    final r = await _get('/v1/locations', {'code': code});
    final rows = r['rows'] as List;
    return rows.isEmpty ? null : rows.first as Map<String, dynamic>;
  }

  Future<void> _confirm() async {
    final row = _row!;
    final q = parseQty(_qty.text);
    if (q == null) return fail(t('pick.bad_qty'));
    await _send(WorkStep('putaway', {
      'stock_id': row.stockId,
      'qty': formatQty(q.toString()),
      'to_location_id': _targetId,
      'tag_code': ?_newTag,
      'entry_method': _manual ? 'manual' : 'scan',
    }));
  }

  Future<void> _moveTag() =>
      _send(WorkStep('tag_move', {'tag_code': _sourceTag, 'to_location_id': _targetId}));

  Future<void> _send(WorkStep step) async {
    Map<String, dynamic>? r;
    await guard(() async => r = await run(step));
    if (r != null && mounted) await _after(step);
  }

  @override
  Future<void> retry() async {
    final step = pending;
    if (step != null) await _send(step);
  }

  Future<void> _after(WorkStep step) async {
    final row = _row!;
    final place = _newTag ?? _targetCode ?? '';
    final text = step.command == 'tag_move'
        ? t('put.tag_done', {'tag': _sourceTag, 'place': place})
        : t('put.done', {'qty': step.args['qty'], 'uom': row.uom, 'place': place});
    final from = _place;
    await guard(() async {
      if (from != null) {
        final rows = await _stock({'location_code': from});
        _clearRow();
        if (rows.isEmpty) {
          _toSource();
        } else {
          _placeRows = rows;
          _stage = PutStage.item;
        }
      } else {
        _toSource();
      }
      final r = await _get('/v1/work/putaway', {});
      _ramp = [for (final x in r['rows'] as List) PutRow.fromJson(x as Map<String, dynamic>)];
    });
    if (mounted && error == null) ok(text);
  }

  void _cancel() => setState(() {
        error = null;
        if (_place != null) {
          _clearRow();
          _stage = PutStage.item;
        } else {
          _toSource();
        }
      });

  String _prompt() => switch (_stage) {
        PutStage.source => t('put.scan_source'),
        PutStage.item => t('put.scan_item', {'place': _place}),
        PutStage.target => t('put.scan_target'),
        PutStage.qty => t('put.check_qty'),
      };

  ScanBar _scanBar() => switch (_stage) {
        PutStage.source => ScanBar(
            prompt: _prompt(), kind: ScanKind.article, label: t('scan.l.any'),
            title: t('put.l.from_ramp'), hint: t('put.hint_source')),
        PutStage.item => ScanBar(
            prompt: _prompt(), kind: ScanKind.article, title: t('put.l.item_at', {'place': _place})),
        PutStage.target => ScanBar(
            prompt: _prompt(), kind: ScanKind.location, label: t('scan.l.any'),
            title: t('put.l.target'), hint: t('put.hint_target')),
        PutStage.qty => ScanBar(
            prompt: _prompt(), kind: ScanKind.count, label: t('scan.l.check'),
            title: t('pick.and_confirm'), hint: t('recv.hint_qty')),
      };

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final row = _row;
    return WorkScaffold(
      title: t('put.title'),
      busy: busy,
      error: error,
      actions: [
        if (_stage == PutStage.source)
          IconButton(
              tooltip: t('common.refresh'),
              icon: const Icon(Icons.refresh),
              onPressed: busy ? null : () => guard(_loadRamp)),
        if (_stage == PutStage.item)
          IconButton(key: const Key('put.back'), icon: const Icon(Icons.close), onPressed: () => setState(_toSource)),
      ],
      messages: messages(theme),
      scanBar: _scanBar(),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [if (row != null) _move(row) else ..._list()],
      ),
      secondary: [
        if (row != null)
          OutlinedButton.icon(
            key: const Key('put.cancel'),
            onPressed: blocked ? null : _cancel,
            icon: const Icon(Icons.close),
            label: Text(t('put.cancel')),
          ),
        if (row != null && _stage == PutStage.qty && _sourceTag != null && _newTag == null &&
            App.of(context).session.can('tag_move'))
          OutlinedButton(
            key: const Key('put.whole_tag'),
            onPressed: blocked ? null : _moveTag,
            child: Text(t('put.whole_tag', {'tag': _sourceTag}), textAlign: TextAlign.center),
          ),
      ],
      primary: row != null && _stage == PutStage.qty
          ? FilledButton.icon(
              key: const Key('put.confirm'),
              onPressed: blocked ? null : _confirm,
              icon: const Icon(Icons.check),
              label: ListenableBuilder(
                listenable: _qty,
                builder: (_, _) => Text(t('pick.confirm_qty', {'qty': _qty.text, 'uom': row.uom}),
                    overflow: TextOverflow.ellipsis),
              ),
            )
          : null,
    );
  }

  List<Widget> _list() {
    final rows = _place != null ? _placeRows : (_ramp ?? const <PutRow>[]);
    final c = context.stowColors;
    final muted = Theme.of(context).colorScheme.onSurfaceVariant;
    return [
      if (_place != null) ListHeader(t('put.from_place', {'place': _place})),
      if (_place == null && rows.isNotEmpty) ListHeader('${t('put.on_ramp')} · ${rows.first.placeCode}'),
      if (_place == null && _ramp != null && rows.isEmpty)
        EmptyState(icon: Icons.forklift, title: t('put.ramp_empty')),
      for (final r in rows)
        ListCard(
          key: Key('put.row.${r.stockId}'),
          onTap: blocked ? null : () => setState(() => _select(r, manual: true)),   // not scanned = typed by hand
          trailing: QtyHero(r.qty, r.uom, size: 34),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(r.sku, style: monoStyle(context, 20, context.stowColors.articleText)),
            Text(r.itemName, maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(fontSize: 16)),
            if (r.isTag) Text(r.locationCode, style: TextStyle(fontSize: 14, color: muted)),
            if (r.holdCode != null)
              Row(children: [
                Icon(Icons.block, size: 18, color: c.error),
                const SizedBox(width: 4),
                Flexible(child: Text(t('put.on_hold', {'hold': r.holdCode}),
                    style: TextStyle(fontSize: 14, fontWeight: FontWeight.w700, color: c.error))),
              ]),
            if (r.erpPending)
              Row(children: [
                Icon(Icons.hourglass_top, size: 18, color: c.warn),
                const SizedBox(width: 4),
                Flexible(child: Text(t('put.erp_pending'),
                    style: TextStyle(fontSize: 14, fontWeight: FontWeight.w700, color: c.warn))),
              ]),
          ]),
        ),
    ];
  }

  Widget _move(PutRow row) {
    final c = context.stowColors;
    return TaskCard(children: [
      Row(children: [
        Icon(Icons.check_circle, size: 30, color: c.done),
        const SizedBox(width: 10),
        Expanded(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(row.sku, key: const Key('put.sku'), style: monoStyle(context, 26, context.stowColors.articleText)),
            Text(row.itemName, style: const TextStyle(fontSize: 18)),
          ]),
        ),
      ]),
      if (row.holdCode != null)
        Text(t('put.on_hold', {'hold': row.holdCode}), style: TextStyle(color: c.error, fontWeight: FontWeight.w700)),
      const SizedBox(height: 8),
      Row(children: [
        Icon(Icons.logout, size: 24, color: Theme.of(context).colorScheme.onSurfaceVariant),
        const SizedBox(width: 10),
        Expanded(child: Text(t('put.from', {'place': _sourceTag ?? row.locationCode}),
            style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w600))),
      ]),
      if (row.suggested.isNotEmpty) ...[
        const SizedBox(height: 12),
        FieldLabel(t('put.suggest_title')),
        const SizedBox(height: 6),
        Wrap(spacing: 8, runSpacing: 8, children: [
          for (final s in row.suggested)
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
              decoration: BoxDecoration(
                border: Border.all(color: c.location, width: 2),
                borderRadius: BorderRadius.circular(StowSizes.radiusButton),
              ),
              child: Text(s, style: monoStyle(context, 18, c.locationText)),
            ),
        ]),
      ],
      const SizedBox(height: 12),
      ScanFocus(
        active: _stage == PutStage.target,
        color: c.location,
        child: checkLine(_targetId != null,
            _targetCode == null ? t('put.scan_target') : t('put.to', {'place': _targetCode})),
      ),
      if (_newTag != null) checkLine(true, t('put.new_tag', {'tag': _newTag})),
      if (_stage == PutStage.qty) ...[
        const Divider(height: 28),
        FieldLabel(t('pick.l.qty'), align: TextAlign.center),
        const SizedBox(height: 8),
        QtyField(controller: _qty, uom: row.uom, fieldKey: const Key('put.qty')),
      ],
      const SizedBox(height: 16),
      StepBar(current: _stage == PutStage.target ? c.locationText : null, steps: [
        (t('pick.l.item'), StepMark.done),
        (t('put.step.target'), _targetId != null ? StepMark.done : StepMark.current),
        (t('put.step.confirm'), _stage == PutStage.qty ? StepMark.current : StepMark.todo),
      ]),
    ]);
  }
}
