import 'package:flutter/material.dart';

import '../api.dart';
import '../app_scope.dart';
import '../scan.dart';
import '../steps.dart';
import '../widgets/scan_bar.dart';
import '../theme/stow_theme.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';
import '../theme/activity.dart';

/// Open customer returns (announced by the ERP or started here) and "New return".
class ReturnsListScreen extends StatefulWidget {
  const ReturnsListScreen({super.key});

  @override
  State<ReturnsListScreen> createState() => _ReturnsListScreenState();
}

class _ReturnsListScreenState extends State<ReturnsListScreen> with WorkSteps {
  List<Map<String, dynamic>>? _rows;
  final _orig = TextEditingController();

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_rows == null && !busy) _load();
  }

  @override
  void dispose() {
    _orig.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    busy = true; // no setState: also called from didChangeDependencies
    try {
      final r = await withSession(context, (s) => s.api!.get('/v1/inbound-orders', token: s.token, query: {
            'kind': 'customer_return',
            'status': ['expected', 'receiving'],
            'limit': 200,
          }));
      if (!mounted) return;
      setState(() => _rows = (r['rows'] as List).cast<Map<String, dynamic>>());
    } catch (e) {
      fail(e);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Future<void> retry() async {
    final step = pending;
    if (step != null) await _create(step);
  }

  Future<void> _new() async {
    _orig.clear();
    final yes = await showModalBottomSheet<bool>(
      context: context,
      isScrollControlled: true,
      builder: (ctx) => Padding(
        padding: EdgeInsets.fromLTRB(20, 0, 20, 20 + MediaQuery.viewInsetsOf(ctx).bottom),
        child: SafeArea(
          top: false,
          child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            Row(children: [
              const Icon(Icons.add_box, size: 32),
              const SizedBox(width: 10),
              Text(t('ret.new_title'), style: Theme.of(ctx).textTheme.headlineSmall),
            ]),
            const SizedBox(height: 16),
            TextField(
              key: const Key('ret.orig'),
              controller: _orig,
              autofocus: true,
              style: const TextStyle(fontFamily: kStowMono, fontSize: 22, fontWeight: FontWeight.w700),
              decoration: InputDecoration(labelText: t('ret.orig_label'), helperText: t('ret.orig_hint')),
              onSubmitted: (_) => Navigator.pop(ctx, true),
            ),
            const SizedBox(height: StowSizes.gapPrimary),
            Row(children: [
              Expanded(child: OutlinedButton(onPressed: () => Navigator.pop(ctx, false), child: Text(t('put.cancel')))),
              const SizedBox(width: StowSizes.gapSecondary),
              Expanded(
                flex: 2,
                child: FilledButton.icon(
                  key: const Key('ret.create'),
                  onPressed: () => Navigator.pop(ctx, true),
                  icon: const Icon(Icons.add),
                  label: Text(t('ret.create').toUpperCase()),
                ),
              ),
            ]),
          ]),
        ),
      ),
    );
    if (yes != true || !mounted) return;
    final orig = _orig.text.trim();
    await _create(WorkStep('create_return', {if (orig.isNotEmpty) 'orig_doc_no': orig}));
  }

  Future<void> _create(WorkStep step) async {
    Map<String, dynamic>? r;
    await guard(() async => r = await run(step));
    if (r == null || !mounted) return;
    await _open(r!['order_id'] as int, '${r!['erp_doc_no']}');
  }

  Future<void> _open(int id, String docNo) async {
    setState(() => error = null);
    final message = await Navigator.push<String>(
        context, stowRoute(context, (_) => ReturnOrderScreen(orderId: id, docNo: docNo)));
    if (!mounted) return;
    if (message != null) ok(message);
    await guard(_load);
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final rows = _rows;
    final can = App.of(context).session.can;
    final muted = theme.colorScheme.onSurfaceVariant;
    return WorkScaffold(
      title: t('ret.title'),
      busy: busy,
      error: error,
      actions: [
        IconButton(tooltip: t('common.refresh'), icon: const Icon(Icons.refresh), onPressed: busy ? null : () => guard(_load)),
      ],
      messages: messages(theme),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          if (rows != null && rows.isEmpty) EmptyState(icon: Icons.assignment_return_outlined, title: t('ret.empty')),
          if (rows != null && rows.isNotEmpty) ListHeader(t.n('ret.n', rows.length)),
          for (final o in rows ?? const <Map<String, dynamic>>[])
            ListCard(
              key: Key('ret.order.${o['order_id']}'),
              onTap: busy ? null : () => _open(o['order_id'] as int, '${o['erp_doc_no']}'),
              leading: const Icon(Icons.assignment_return_outlined, size: 30),
              trailing: CountOf(
                value: formatQty('${o['qty_received']}'),
                of: (num.tryParse('${o['qty_expected'] ?? 0}') ?? 0) > 0 ? formatQty('${o['qty_expected']}') : null,
                label: t('recv.qty_received'),
              ),
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text('${o['erp_doc_no']}', style: monoStyle(context, 22, Theme.of(context).colorScheme.primary)),
                if (o['origin'] == 'wms')
                  _tagLine(Icons.warehouse, t('ret.from_wms'), muted)
                else
                  Text(t('recv.lines', {'n': o['line_count']}), style: TextStyle(fontSize: 15, color: muted)),
                if (o['orig_doc_no'] != null) _tagLine(Icons.receipt_long, t('ret.orig_short', {'no': o['orig_doc_no']}), muted),
              ]),
            ),
        ],
      ),
      primary: can('create_return')
          ? FilledButton.icon(
              key: const Key('ret.new'),
              onPressed: blocked ? null : _new,
              icon: const Icon(Icons.add),
              label: Text(t('ret.new'), overflow: TextOverflow.ellipsis),
            )
          : null,
    );
  }

  Widget _tagLine(IconData icon, String text, Color color) => Row(children: [
        Icon(icon, size: 18, color: color),
        const SizedBox(width: 4),
        Flexible(child: Text(text, style: TextStyle(fontSize: 15, color: color))),
      ]);
}

enum RetStage { item, details, place }

/// Places stay chosen for the next return: where sellable goods go, and the quarantine for damaged ones.
final Map<String, ({int id, String code})> _places = {};

@visibleForTesting
void forgetReturnPlaces() => _places.clear();

/// Receiving one return: scan the item, count it, choose the reason and the condition; sellable goods go to the
/// chosen place, damaged ones only to a quarantine place (blocked there).
class ReturnOrderScreen extends StatefulWidget {
  const ReturnOrderScreen({super.key, required this.orderId, required this.docNo});

  final int orderId;
  final String docNo;

  @override
  State<ReturnOrderScreen> createState() => _ReturnOrderScreenState();
}

class _ReturnOrderScreenState extends State<ReturnOrderScreen> with ScanListener, WorkSteps {
  List<Map<String, dynamic>>? _lines;
  Map<String, dynamic> _head = const {};
  List<Map<String, dynamic>> _reasons = const [];
  RetStage _stage = RetStage.item;
  Map<String, dynamic>? _item;
  String? _reason;
  String? _condition; // chosen anew for every scanned item, like the reason
  DateTime? _bestBefore; // expiry date from the package of the returned goods
  ({int stockId, String qty, String sku, String uom})? _last;
  List<dynamic>? _differences;
  final _qty = TextEditingController();

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_lines == null && !busy) _load();
  }

  @override
  void dispose() {
    _qty.dispose();
    super.dispose();
  }

  Future<Map<String, dynamic>> _get(String path, [Map<String, Object?> query = const {}]) =>
      withSession(context, (s) => s.api!.get(path, token: s.token, query: query));

  Future<void> _load() async {
    busy = true; // no setState: also called from didChangeDependencies
    try {
      final o = await _get('/v1/inbound-orders/${widget.orderId}');
      final reasons = _reasons.isEmpty ? await _get('/v1/return-reasons') : null;
      if (!mounted) return;
      setState(() {
        _lines = (o['lines'] as List).cast<Map<String, dynamic>>();
        _head = o;
        if (reasons != null) _reasons = (reasons['rows'] as List).cast<Map<String, dynamic>>();
      });
    } catch (e) {
      fail(e);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  String _reasonName(String? code) =>
      '${_reasons.where((r) => r['code'] == code).firstOrNull?['name'] ?? code ?? ''}';

  @override
  void onScan(Scan scan) {
    if (blocked) return;
    final code = scan.code.trim();
    switch (_stage) {
      case RetStage.item:
      case RetStage.details:
        guard(() => _scanItem(code));
      case RetStage.place:
        guard(() => _scanPlace(code.toUpperCase()));
    }
  }

  Future<void> _scanItem(String code) async {
    final r = await _get('/v1/items', {'code': code});
    final item = (r['rows'] as List).cast<Map<String, dynamic>>().firstOrNull;
    if (item == null) return fail(t('ret.unknown_item', {'code': code}));
    _item = item;
    _reason = null;
    _condition = null;
    _bestBefore = null;
    _qty.clear();
    _stage = RetStage.details;
    ok();
  }

  /// Keypad: the returned quantity and Enter = confirm (review v16 A2).
  @override
  void onKey(PadKey key) {
    if (!blocked && _stage == RetStage.details && _item != null) qtyKey(key, _qty, _confirm);
  }

  Future<void> _scanPlace(String code) async {
    final r = await _get('/v1/locations', {'code': code});
    final loc = (r['rows'] as List).cast<Map<String, dynamic>>().where((l) => l['kind'] != 'tag').firstOrNull;
    if (loc == null) return fail(t('pick.unknown_place', {'code': code}));
    if (_condition == 'damaged' && loc['kind'] != 'quarantine') return fail(t('ret.need_quarantine', {'code': code}));
    _places[_condition!] = (id: loc['location_id'] as int, code: code);
    await _receive();
  }

  Future<void> _confirm() async {
    if (parseQty(_qty.text) == null) return fail(t('pick.bad_qty'));
    if (_condition == null) return fail(t('ret.pick_condition'));
    if (_reason == null) return fail(t('ret.pick_reason'));
    if (_places[_condition] == null) {
      setState(() => _stage = RetStage.place);
      return ok();
    }
    await _receive();
  }

  Future<void> _receive() => _send(WorkStep('receive_return', {
        'order_id': widget.orderId,
        'item_id': _item!['item_id'],
        'qty': formatQty(parseQty(_qty.text)!.toString()),
        'location_id': _places[_condition]!.id,
        'reason': _reason,
        'condition': _condition,
        if (_bestBefore != null) 'best_before': isoDate(_bestBefore!),
      }));

  Future<void> _undo() async {
    final last = _last!;
    final yes = await askYesNo(t('recv.undo_q', {'qty': last.qty, 'uom': last.uom, 'sku': last.sku}));
    if (yes != true || !mounted) return;
    await _send(WorkStep('correct_receipt', {'stock_id': last.stockId, 'qty': last.qty, 'reason': 'scan_error'}));
  }

  Future<void> _close({bool confirmed = false}) async {
    await _send(WorkStep('close_receipt', {'order_id': widget.orderId, if (confirmed) 'confirm_discrepancies': true}));
    final diff = _differences;
    if (diff == null || !mounted) return;
    _differences = null;
    final byNo = {for (final l in _lines ?? const <Map<String, dynamic>>[]) l['line_no']: l};
    final text = [
      t('recv.diff_q'),
      for (final d in diff.cast<Map<String, dynamic>>())
        t('recv.diff_line', {
          'sku': byNo[d['line_no']]?['sku'] ?? '${d['line_no']}',
          'received': formatQty('${d['received']}'),
          'expected': formatQty('${d['expected']}'),
        }),
    ].join('\n');
    final yes = await askYesNo(text);
    if (yes == true && mounted) await _close(confirmed: true);
  }

  /// A return started on the reader with nothing received yet cannot be closed — only cancelled.
  bool get _unused => _head['origin'] == 'wms' && _head['status'] == 'expected';

  Future<void> _cancel() async {
    final yes = await askYesNo(t('ret.cancel_q', {'no': widget.docNo}));
    if (yes == true && mounted) await _send(WorkStep('cancel_return', {'order_id': widget.orderId}));
  }

  @override
  Future<void> onRejected(ApiException e) async {
    if (e.code == 'discrepancies' && e.data is Map) {
      _differences = (e.data as Map)['lines'] as List?;
      error = null; // the question explains it
    }
  }

  Future<void> _send(WorkStep step) async {
    Map<String, dynamic>? r;
    await guard(() async => r = await run(step));
    if (r == null || !mounted) return;
    final res = r!;
    switch (step.command) {
      case 'close_receipt':
        Navigator.pop(context, t('ret.closed', {'no': widget.docNo}));
        return;
      case 'cancel_return':
        Navigator.pop(context, t('ret.cancelled', {'no': widget.docNo}));
        return;
      case 'receive_return':
        final item = _item!;
        final qty = '${step.args['qty']}';
        _last = (stockId: res['stock_id'] as int, qty: qty, sku: '${item['sku']}', uom: '${item['uom']}');
        final text = t('ret.received', {
          'qty': qty, 'uom': item['uom'], 'sku': item['sku'],
          'cond': t('ret.cond.$_condition'), 'reason': _reasonName(_reason),
          'place': _places[_condition]!.code,
        });
        setState(() {
          _item = null;
          _stage = RetStage.item;
        });
        await guard(_load);
        if (mounted && error == null) ok(text);
      case 'correct_receipt':
        _last = null;
        await guard(_load);
        if (mounted && error == null) ok(t('recv.undone'));
    }
  }

  @override
  Future<void> retry() async {
    final step = pending;
    if (step != null) await _send(step);
  }

  String _prompt() => switch (_stage) {
        RetStage.item => t('ret.scan_item'),
        RetStage.details => t('ret.details'),
        RetStage.place => _condition == 'damaged' ? t('ret.scan_quarantine') : t('ret.scan_place'),
      };

  ScanBar _scanBar() => switch (_stage) {
        RetStage.item => ScanBar(prompt: _prompt(), kind: ScanKind.article, title: t('ret.scan_item_title')),
        RetStage.details => ScanBar(prompt: _prompt(), kind: ScanKind.count, label: t('scan.l.count'),
            title: t('ret.details_title')),
        RetStage.place => ScanBar(
            prompt: _prompt(),
            kind: ScanKind.location,
            title: _condition == 'damaged' ? t('ret.l.quarantine') : t('ret.l.sellable_place'),
            target: _places[_condition]?.code),
      };

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final can = App.of(context).session.can;
    final item = _item;
    return WorkScaffold(
      title: t('ret.title_one'),
      docNo: widget.docNo,
      busy: busy,
      error: error,
      strip: _places.isNotEmpty && _stage != RetStage.place
          ? InfoStrip(
              icon: Icons.shelves,
              iconColor: context.stowColors.locationText,
              actions: [
                OutlinedButton(
                  key: const Key('ret.change_places'),
                  style: stripButton,
                  onPressed: blocked ? null : () => setState(_places.clear),
                  child: Text(t('recv.change_place')),
                ),
              ],
              child: Text(
                [for (final e in _places.entries) '${t('ret.cond.${e.key}')}: ${e.value.code}'].join('\n'),
                key: const Key('ret.places'),
                style: const TextStyle(fontSize: 15, height: 1.35, fontWeight: FontWeight.w600),
              ),
            )
          : null,
      messages: messages(theme),
      scanBar: _scanBar(),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          if (_reasons.isEmpty && _lines != null)
            Text(t('ret.no_reasons'), key: const Key('ret.no_reasons'),
                style: TextStyle(fontSize: 17, fontWeight: FontWeight.w700, color: context.stowColors.error)),
          if (item != null && _stage != RetStage.item) _entry(item),
          const SizedBox(height: 12),
          for (final l in _lines ?? const <Map<String, dynamic>>[]) _lineTile(l),
        ],
      ),
      secondary: [
        if (item != null && _stage != RetStage.item)
          OutlinedButton.icon(
            key: const Key('ret.cancel'),
            onPressed: blocked ? null : () => setState(() {
              _item = null;
              _stage = RetStage.item;
            }),
            icon: const Icon(Icons.close),
            label: Text(t('put.cancel')),
          ),
        if (_last != null && _stage == RetStage.item && can('correct_receipt'))
          OutlinedButton.icon(
            key: const Key('ret.undo'),
            onPressed: blocked ? null : _undo,
            icon: const Icon(Icons.undo),
            label: Text(t('recv.undo_short')),
          ),
        if (_lines != null && _unused && can('cancel_return') && _stage == RetStage.item)
          OutlinedButton.icon(
            key: const Key('ret.cancel'),
            style: StowTheme.destructive(context.stowColors),
            onPressed: blocked ? null : _cancel,
            icon: const Icon(Icons.delete_outline),
            label: Text(t('ret.cancel'), textAlign: TextAlign.center),
          ),
        if (_lines != null && !_unused && can('close_receipt') && _stage == RetStage.item)
          OutlinedButton.icon(
            key: const Key('ret.close'),
            onPressed: blocked ? null : _close,
            icon: const Icon(Icons.inventory),
            label: Text(t('ret.close')),
          ),
      ],
      primary: _stage == RetStage.details
          ? FilledButton.icon(
              key: const Key('ret.confirm'),
              onPressed: blocked ? null : _confirm,
              icon: const Icon(Icons.check),
              label: ListenableBuilder(
                listenable: _qty,
                builder: (_, _) => Text(
                    '${t('put.confirm').toUpperCase()} ${_qty.text} ${_qty.text.isEmpty ? '' : '${item?['uom'] ?? ''}'}'.trim(),
                    overflow: TextOverflow.ellipsis),
              ),
            )
          : null,
    );
  }

  Widget _lineTile(Map<String, dynamic> l) {
    final c = context.stowColors;
    final muted = Theme.of(context).colorScheme.onSurfaceVariant;
    final cond = l['return_condition'] as String?;
    final expected = num.tryParse('${l['qty_expected']}') ?? 0;
    return ListCard(
      key: Key('ret.line.${l['line_id']}'),
      leading: cond == 'damaged'
          ? SizedBox.square(
              dimension: 32,
              child: DecoratedBox(
                decoration: BoxDecoration(color: c.quarantine, borderRadius: BorderRadius.circular(8)),
                child: Icon(Icons.heart_broken, size: 22, color: c.onQuarantine),
              ),
            )
          : Icon(Icons.inventory_2_outlined, size: 28, color: muted),
      trailing: CountOf(
        value: formatQty('${l['qty_received']}'),
        of: expected > 0 ? '${formatQty('${l['qty_expected']}')} ${l['uom'] ?? ''}' : null,
      ),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('${l['sku'] ?? l['erp_item_code']}', style: monoStyle(context, 18, context.stowColors.articleText)),
        Text('${l['item_name'] ?? ''}', maxLines: 1, overflow: TextOverflow.ellipsis, style: TextStyle(fontSize: 14, color: muted)),
        if (cond != null)
          Text('${t('ret.cond.$cond')} · ${_reasonName(l['return_reason'] as String?)}',
              style: TextStyle(fontSize: 14, color: muted)),
      ]),
    );
  }

  Widget _entry(Map<String, dynamic> item) {
    final c = context.stowColors;
    final cs = Theme.of(context).colorScheme;
    final uom = '${item['uom'] ?? ''}';
    final head = Row(children: [
      Icon(Icons.check_circle, size: 28, color: c.done),
      const SizedBox(width: 8),
      Expanded(
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('${item['sku']}', key: const Key('ret.sku'), style: monoStyle(context, 22, context.stowColors.articleText)),
          Text('${item['name'] ?? ''}', style: const TextStyle(fontSize: 16)),
        ]),
      ),
    ]);
    if (_stage != RetStage.details) {
      return TaskCard(children: [
        head,
        const SizedBox(height: 10),
        Row(children: [
          QtyHero(formatQty(_qty.text.replaceAll(',', '.')), uom, size: 40),
          const SizedBox(width: 12),
          if (_condition == 'damaged') Flexible(child: SizedBox(height: 52, child: _damagedPill(expand: true))),
          if (_condition != 'damaged') Text(t('ret.cond.sellable'), style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w800)),
        ]),
        const SizedBox(height: 6),
        Text(_reasonName(_reason), style: const TextStyle(fontSize: 17)),
      ]);
    }
    return TaskCard(padding: const EdgeInsets.all(14), children: [
      head,
      const SizedBox(height: 10),
      QtyField(controller: _qty, uom: uom, fieldKey: const Key('ret.qty'), small: true),
      const SizedBox(height: 14),
      FieldLabel(t('ret.condition')),
      const SizedBox(height: 6),
      Row(children: [
        Expanded(
          child: SizedBox(
            height: 60,
            child: _condition == 'sellable'
                ? FilledButton.icon(
                    key: const Key('ret.cond.sellable'),
                    onPressed: blocked ? null : () => setState(() => _condition = 'sellable'),
                    icon: const Icon(Icons.inventory_2),
                    label: Text(t('ret.cond.sellable').toUpperCase()),
                  )
                : OutlinedButton.icon(
                    key: const Key('ret.cond.sellable'),
                    onPressed: blocked ? null : () => setState(() => _condition = 'sellable'),
                    icon: const Icon(Icons.inventory_2_outlined),
                    label: Text(t('ret.cond.sellable')),
                  ),
          ),
        ),
        const SizedBox(width: 10),
        Expanded(
          child: SizedBox(
            height: 60,
            child: _condition == 'damaged'
                ? InkWell(
                    key: const Key('ret.cond.damaged'),
                    onTap: blocked ? null : () => setState(() => _condition = 'damaged'),
                    child: _damagedPill(expand: true),
                  )
                : OutlinedButton.icon(
                    key: const Key('ret.cond.damaged'),
                    onPressed: blocked ? null : () => setState(() => _condition = 'damaged'),
                    icon: const Icon(Icons.heart_broken_outlined),
                    label: Text(t('ret.cond.damaged')),
                  ),
          ),
        ),
      ]),
      const SizedBox(height: 14),
      FieldLabel(t('ret.reason')),
      const SizedBox(height: 6),
      LayoutBuilder(builder: (context, box) {
        final w = (box.maxWidth - 8) / 2;
        return Wrap(spacing: 8, runSpacing: 8, children: [
          for (final r in _reasons)
            SizedBox(
              width: w,
              child: _reason == r['code']
                  ? FilledButton.icon(
                      key: Key('ret.reason.${r['code']}'),
                      style: FilledButton.styleFrom(
                          minimumSize: const Size.fromHeight(56),
                          textStyle: const TextStyle(fontSize: 15, fontWeight: FontWeight.w800)),
                      onPressed: blocked ? null : () => setState(() => _reason = r['code'] as String),
                      icon: const Icon(Icons.check, size: 20),
                      label: Text('${r['name']}', textAlign: TextAlign.center),
                    )
                  : OutlinedButton(
                      key: Key('ret.reason.${r['code']}'),
                      style: OutlinedButton.styleFrom(
                          minimumSize: const Size.fromHeight(56), side: BorderSide(color: cs.outline, width: 2)),
                      onPressed: blocked ? null : () => setState(() => _reason = r['code'] as String),
                      child: Text('${r['name']}', textAlign: TextAlign.center),
                    ),
            ),
        ]);
      }),
      const SizedBox(height: 8),
      Align(
        alignment: Alignment.centerLeft,
        child: TextButton.icon(
          key: const Key('ret.best_before'),
          icon: const Icon(Icons.hourglass_bottom),
          onPressed: blocked
              ? null
              : () async {
                  final d = await pickBestBefore(context, _bestBefore);
                  if (d != null && mounted) setState(() => _bestBefore = d);
                },
          label: Text(_bestBefore == null
              ? t('lot.best_before')
              : t('lot.best_before_set', {'date': isoDate(_bestBefore!)})),
        ),
      ),
    ]);
  }

  /// Yellow-black stripes: damaged goods, quarantine.
  Widget _damagedPill({bool expand = false}) {
    final c = context.stowColors;
    final pill = CustomPaint(
      painter: const QuarantineStripesPainter(),
      child: Padding(
        padding: const EdgeInsets.all(4),
        child: Container(
          alignment: Alignment.center,
          padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
          decoration: BoxDecoration(color: c.onQuarantine, borderRadius: BorderRadius.circular(8)),
          child: Row(mainAxisSize: MainAxisSize.min, children: [
            Icon(Icons.heart_broken, size: 22, color: c.quarantine),
            const SizedBox(width: 6),
            Flexible(
              child: FittedBox(
                fit: BoxFit.scaleDown,
                child: Text(t('ret.cond.damaged').toUpperCase(),
                    style: TextStyle(fontSize: 16, fontWeight: FontWeight.w900, letterSpacing: 0.6, color: c.quarantine)),
              ),
            ),
          ]),
        ),
      ),
    );
    return ClipRRect(
      borderRadius: BorderRadius.circular(StowSizes.radiusButton),
      child: expand ? SizedBox.expand(child: pill) : pill,
    );
  }
}
