import 'package:flutter/material.dart';

import '../api.dart';
import '../app_scope.dart';
import '../scan.dart';
import '../steps.dart';
import '../strings.dart';
import '../widgets/scan_bar.dart';
import '../theme/stow_theme.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';
import '../theme/activity.dart';

/// One place to count (row of GET /v1/work/count).
class CountRow {
  CountRow.fromJson(Map<String, dynamic> j)
      : id = j['count_location_id'] as int,
        countId = j['count_id'] as int,
        locationId = j['location_id'] as int,
        locationCode = '${j['location_code']}',
        sku = j['scope'] == 'item' ? j['sku'] as String? : null,
        started = j['status'] == 'counting';

  final int id;
  final int countId;
  final int locationId;
  final String locationCode;
  final String? sku; // only this item is counted
  final bool started;
}

/// What to count: open counting rounds by place, in the walk order. Scanning a place opens it.
class CountListScreen extends StatefulWidget {
  const CountListScreen({super.key});

  @override
  State<CountListScreen> createState() => _CountListScreenState();
}

class _CountListScreenState extends State<CountListScreen> with ScanListener, WorkSteps {
  List<CountRow>? _rows;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_rows == null && !busy) _load();
  }

  Future<void> _load() async {
    busy = true; // no setState: also called from didChangeDependencies
    try {
      final r = await withSession(context, (s) => s.api!.get('/v1/work/count', token: s.token));
      if (!mounted) return;
      setState(() => _rows = [for (final x in r['rows'] as List) CountRow.fromJson(x as Map<String, dynamic>)]);
    } catch (e) {
      fail(e);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Future<void> retry() async {}

  @override
  void onScan(Scan scan) {
    if (busy || _rows == null) return;
    final code = scan.code.trim().toUpperCase();
    final row = _rows!.where((r) => r.locationCode == code).firstOrNull;
    if (row == null) return fail(t('count.not_in_list', {'code': code}));
    _open(row, scanned: true);
  }

  Future<void> _open(CountRow row, {required bool scanned}) async {
    setState(() => error = null);
    final message = await Navigator.push<String>(
        context, stowRoute(context, (_) => CountPlaceScreen(row: row, placeScanned: scanned)));
    if (!mounted) return;
    if (message != null) ok(message);
    await guard(_load);
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final rows = _rows;
    final muted = theme.colorScheme.onSurfaceVariant;
    final c = context.stowColors;
    return WorkScaffold(
      title: t('count.title'),
      busy: busy,
      error: error,
      actions: [
        IconButton(tooltip: t('common.refresh'), icon: const Icon(Icons.refresh), onPressed: busy ? null : () => guard(_load)),
      ],
      messages: messages(theme),
      scanBar: ScanBar(prompt: t('count.scan_place'), kind: ScanKind.location, title: t('count.l.place_title')),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          if (rows != null && rows.isEmpty) EmptyState(icon: Icons.checklist, title: t('count.empty')),
          if (rows != null && rows.isNotEmpty) ListHeader(t.n('count.n', rows.length)),
          for (final r in rows ?? const <CountRow>[])
            ListCard(
              key: Key('count.row.${r.id}'),
              onTap: busy ? null : () => _open(r, scanned: false),
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(r.locationCode, style: monoStyle(context, 28, context.stowColors.locationText)),
                Wrap(spacing: 10, crossAxisAlignment: WrapCrossAlignment.center, children: [
                  Text(t('count.no', {'no': r.countId}), style: TextStyle(fontSize: 15, color: muted)),
                  if (r.sku != null)
                    Row(mainAxisSize: MainAxisSize.min, children: [
                      Icon(Icons.filter_alt, size: 18, color: c.articleText),
                      Text(t('count.only', {'sku': r.sku}),
                          style: TextStyle(fontSize: 15, fontWeight: FontWeight.w700, color: c.articleText)),
                    ]),
                  if (r.started)
                    Row(mainAxisSize: MainAxisSize.min, children: [
                      Icon(Icons.pending, size: 18, color: c.warn),
                      Text(' ${t('count.started')}',
                          style: TextStyle(fontSize: 15, fontWeight: FontWeight.w700, color: c.warn)),
                    ]),
                ]),
              ]),
            ),
        ],
      ),
    );
  }
}

/// An item (or a tag) of the counting round: what the system had there at the first scan, and what was entered.
class CountEntry {
  CountEntry.fromJson(Map<String, dynamic> j)
      : itemId = j['item_id'] as int,
        sku = '${j['sku']}',
        itemName = '${j['item_name'] ?? ''}',
        uom = '${j['uom'] ?? ''}',
        tagCode = j['tag_code'] as String?,
        entered = j['entered'] == true,
        counted = j['qty_counted'] == null ? null : formatQty('${j['qty_counted']}'),
        needsRecount = j['needs_recount'] == true;

  final int itemId;
  final String sku;
  final String itemName;
  final String uom;
  final String? tagCode;
  final bool entered;
  final String? counted;
  final bool needsRecount; // moved between two entries: count the whole item again

  bool get todo => !entered || needsRecount;

  String label(T t) => tagCode == null ? sku : '$sku · ${t('count.in_tag', {'tag': tagCode})}';
}

/// What is being counted now: an item, or the content of a tag.
class _Target {
  _Target(this.itemId, this.sku, this.name, this.uom, this.tagCode);

  final int? itemId;
  final String sku;
  final String name;
  final String uom;
  final String? tagCode;
}

enum CountStage { place, item, qty }

/// Counting one place blind (the expected quantity is never shown): place, then item or tag, then the quantity.
/// Before finishing, the items the system has there and nobody entered are listed — enter them, even as 0.
class CountPlaceScreen extends StatefulWidget {
  const CountPlaceScreen({super.key, required this.row, this.placeScanned = false});

  final CountRow row;
  final bool placeScanned;

  @override
  State<CountPlaceScreen> createState() => _CountPlaceScreenState();
}

class _CountPlaceScreenState extends State<CountPlaceScreen> with ScanListener, WorkSteps {
  List<CountEntry>? _entries;
  late CountStage _stage = widget.placeScanned ? CountStage.item : CountStage.place;
  _Target? _target;
  final _qty = TextEditingController();

  CountRow get row => widget.row;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_entries == null && !busy) _load();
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
      final r = await _get('/v1/work/count/${row.id}');
      if (!mounted) return;
      setState(() => _entries = [for (final x in r['entries'] as List) CountEntry.fromJson(x as Map<String, dynamic>)]);
    } catch (e) {
      fail(e);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  CountEntry? _entryOf(_Target x) =>
      _entries?.where((e) => e.tagCode == x.tagCode && (x.tagCode != null || e.itemId == x.itemId)).firstOrNull;

  @override
  void onScan(Scan scan) {
    if (blocked) return;
    final code = scan.code.trim();
    switch (_stage) {
      case CountStage.place:
        if (code.toUpperCase() != row.locationCode) return fail(t('count.wrong_place', {'place': row.locationCode}));
        setState(() => _stage = CountStage.item);
        ok();
      case CountStage.item:
      case CountStage.qty:
        guard(() => _scanItem(code));
    }
  }

  /// Keypad: the counted quantity and Enter = the main button (review v16 A2).
  @override
  void onKey(PadKey key) {
    final x = _target;
    if (blocked || _stage != CountStage.qty || x == null) return;
    final before = _entryOf(x);
    final again = before != null && before.entered;
    final mode = before != null && before.needsRecount ? 'recount' : (again ? 'add' : 'set');
    qtyKey(key, _qty, () => _enter(mode));
  }

  Future<void> _scanItem(String code) async {
    final upper = code.toUpperCase();
    if (tagRe.hasMatch(upper)) {
      final known = _entries?.where((e) => e.tagCode == upper).firstOrNull;
      if (known != null) return _select(_Target(known.itemId, known.sku, known.itemName, known.uom, upper));
      final r = await _get('/v1/locations', {'code': upper});
      final loc = (r['rows'] as List).cast<Map<String, dynamic>>().where((l) => l['kind'] == 'tag').firstOrNull;
      if (loc == null) return fail(t('count.unknown_tag', {'code': upper}));
      return _select(_Target(loc['tag_item_id'] as int?, upper, '', '', upper)); // found here, the server moves it
    }
    final r = await _get('/v1/items', {'code': code});
    final items = (r['rows'] as List).cast<Map<String, dynamic>>();
    if (items.isEmpty) return fail(t('count.unknown_item', {'code': code}));
    final it = items.firstWhere((i) => _entries?.any((e) => e.itemId == i['item_id']) ?? false,
        orElse: () => items.first); // one code, more owners: the one recorded here
    _select(_Target(it['item_id'] as int, '${it['sku']}', '${it['name'] ?? ''}', '${it['uom'] ?? ''}', null));
  }

  void _select(_Target x) {
    if (row.sku != null && x.tagCode == null && x.sku != row.sku) return fail(t('count.out_of_scope', {'sku': row.sku}));
    _target = x;
    _qty.clear(); // blind: never prefilled
    _stage = CountStage.qty;
    ok();
  }

  void _selectEntry(CountEntry e) => _select(_Target(e.itemId, e.sku, e.itemName, e.uom, e.tagCode));

  Future<void> _enter(String mode) async {
    final x = _target!;
    final q = num.tryParse(_qty.text.replaceAll(',', '.'));
    if (q == null || q < 0) return fail(t('count.bad_qty'));
    final before = _entryOf(x);
    final qty = formatQty(q.toString());
    await _send(WorkStep('count_scan', {
      'count_id': row.countId,
      'location_id': row.locationId,
      'qty': qty,
      if (x.tagCode != null) 'tag_code': x.tagCode else 'item_id': x.itemId,
      'mode': mode,
      if (before != null && before.entered && mode != 'recount') 'from_qty': before.counted,
    }));
  }

  Future<void> _send(WorkStep step) async {
    Map<String, dynamic>? r;
    await guard(() async => r = await run(step));
    if (r == null || !mounted) return;
    final res = r!;
    if (step.command == 'finish_location') {
      final done = res['status'] == 'done';
      Navigator.pop(context, t(done ? 'count.finished' : 'count.finished_incomplete', {'place': row.locationCode}));
      return;
    }
    final x = _target!;
    await guard(_load);
    if (!mounted) return;
    setState(() {
      _target = null;
      _stage = CountStage.item;
    });
    if (res['needs_recount'] == true) {
      fail(t('count.recount', {'sku': x.sku}));
    } else {
      ok(t('count.entered', {'sku': x.sku, 'qty': formatQty('${res['qty_counted']}'), 'uom': x.uom}));
    }
  }

  @override
  Future<void> onRejected(ApiException e) async {
    if (e.code == 'count_conflict') await _load(); // somebody else entered meanwhile: show the new total
  }

  @override
  Future<void> retry() async {
    final step = pending;
    if (step != null) await _send(step);
  }

  Future<void> _finish() async {
    final todo = (_entries ?? const <CountEntry>[]).where((e) => e.todo).toList();
    if (todo.isNotEmpty) {
      final yes = await askYesNo(t('count.finish_incomplete_q', {'n': todo.length}));
      if (yes != true || !mounted) return;
    }
    await _send(WorkStep('finish_location', {'count_id': row.countId, 'location_id': row.locationId}));
  }

  String _prompt() => switch (_stage) {
        CountStage.place => t('count.scan_this_place', {'place': row.locationCode}),
        CountStage.item => t('count.scan_item'),
        CountStage.qty => t('count.enter_qty'),
      };

  ScanBar _scanBar() => switch (_stage) {
        CountStage.place => ScanBar(prompt: _prompt(), kind: ScanKind.location, target: row.locationCode),
        CountStage.item => ScanBar(prompt: _prompt(), kind: ScanKind.article, title: t('count.l.item')),
        CountStage.qty => ScanBar(prompt: _prompt(), kind: ScanKind.count, hint: t('count.hint_item'),
            title: _target?.sku ?? ''),
      };

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final c = context.stowColors;
    final muted = theme.colorScheme.onSurfaceVariant;
    final entries = _entries ?? const <CountEntry>[];
    final todo = entries.where((e) => e.todo).toList();
    final done = entries.where((e) => !e.todo).toList();
    final x = _target;
    final before = x == null ? null : _entryOf(x);
    final again = before != null && before.entered;
    final recount = before != null && before.needsRecount;
    return WorkScaffold(
      title: t('count.sub', {'no': row.countId}),
      docNo: row.locationCode,
      busy: busy,
      error: error,
      messages: messages(theme),
      scanBar: _scanBar(),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          if (row.sku != null)
            Padding(
              padding: const EdgeInsets.only(bottom: 8),
              child: Row(children: [
                Icon(Icons.filter_alt, color: c.articleText),
                Text(' ${t('count.only', {'sku': row.sku})}',
                    style: TextStyle(fontSize: 17, fontWeight: FontWeight.w700, color: c.articleText)),
              ]),
            ),
          if (_stage == CountStage.qty && x != null) _entry(x, before, recount),
          if (_stage != CountStage.place) ...[
            if (todo.isNotEmpty) ...[
              const SizedBox(height: 16),
              FieldLabel(t('count.todo')),
              for (final e in todo)
                ListCard(
                  key: Key('count.todo.${e.tagCode ?? e.itemId}'),
                  onTap: blocked ? null : () => _selectEntry(e),
                  leading: Icon(e.needsRecount ? Icons.sync_problem : Icons.radio_button_unchecked,
                      color: e.needsRecount ? c.warn : muted),
                  child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                    Text(e.label(t), style: monoStyle(context, 18)),
                    Text(e.needsRecount ? t('count.recount_short') : e.itemName,
                        style: TextStyle(fontSize: 15, color: e.needsRecount ? c.warn : muted)),
                  ]),
                ),
            ],
            if (done.isNotEmpty) ...[
              const SizedBox(height: 16),
              FieldLabel(t('count.done_list')),
              for (final e in done)
                ListCard(
                  key: Key('count.done.${e.tagCode ?? e.itemId}'),
                  onTap: blocked ? null : () => _selectEntry(e),
                  leading: Icon(Icons.check_circle, color: c.done),
                  trailing: Text('${e.counted} ${e.uom}', style: const TextStyle(fontSize: 22, fontWeight: FontWeight.w900)),
                  child: Text(e.label(t), style: monoStyle(context, 18)),
                ),
            ],
          ],
        ],
      ),
      secondary: [
        if (_stage == CountStage.qty && x != null)
          OutlinedButton.icon(
            key: const Key('count.cancel'),
            onPressed: blocked ? null : () => setState(() {
              _target = null;
              _stage = CountStage.item;
            }),
            icon: const Icon(Icons.close),
            label: Text(t('put.cancel')),
          ),
        if (_stage == CountStage.qty && again && !recount)
          OutlinedButton.icon(
            key: const Key('count.set'),
            onPressed: blocked ? null : () => _enter('set'),
            icon: const Icon(Icons.edit),
            label: ListenableBuilder(
              listenable: _qty,
              builder: (_, _) => Text('${t('count.set')} ${_qty.text} ${x!.uom}'.trim(), overflow: TextOverflow.ellipsis),
            ),
          ),
        if (_stage == CountStage.item)
          OutlinedButton.icon(
            key: const Key('count.finish'),
            onPressed: blocked ? null : _finish,
            icon: const Icon(Icons.task_alt),
            label: Text(t('count.finish')),
          ),
      ],
      primary: _stage == CountStage.qty && x != null
          ? (recount
              ? FilledButton.icon(
                  key: const Key('count.recount_btn'),
                  onPressed: blocked ? null : () => _enter('recount'),
                  icon: const Icon(Icons.done_all),
                  label: Text(t('count.recount_btn'), overflow: TextOverflow.ellipsis),
                )
              : FilledButton.icon(
                  key: Key(again ? 'count.add' : 'count.confirm'),
                  onPressed: blocked ? null : () => _enter(again ? 'add' : 'set'),
                  icon: Icon(again ? Icons.add : Icons.check),
                  label: ListenableBuilder(
                    listenable: _qty,
                    builder: (_, _) => Text(
                        '${(again ? t('count.add') : t('put.confirm')).toUpperCase()} ${_qty.text} ${_qty.text.isEmpty ? '' : x.uom}'
                            .trim(),
                        overflow: TextOverflow.ellipsis),
                  ),
                ))
          : null,
    );
  }

  Widget _entry(_Target x, CountEntry? before, bool recount) {
    final c = context.stowColors;
    final again = before != null && before.entered;
    return TaskCard(children: [
      if (recount)
        Container(
          margin: const EdgeInsets.only(bottom: 12),
          padding: const EdgeInsets.all(12),
          decoration: BoxDecoration(
              color: c.warnContainer, borderRadius: BorderRadius.circular(StowSizes.radiusButton),
              border: Border.all(color: c.warn, width: 2)),
          child: Row(children: [
            Icon(Icons.warning, color: c.warn),
            const SizedBox(width: 8),
            Expanded(child: Text(t('count.recount', {'sku': x.sku}),
                style: TextStyle(fontSize: 17, fontWeight: FontWeight.w700, color: c.onWarnContainer))),
          ]),
        ),
      Row(children: [
        Icon(Icons.view_week, size: 30, color: c.articleText),
        const SizedBox(width: 10),
        Expanded(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(x.sku, key: const Key('count.sku'), style: monoStyle(context, 26, context.stowColors.articleText)),
            if (x.name.isNotEmpty) Text(x.name, style: const TextStyle(fontSize: 18)),
            if (x.tagCode != null) Text(t('count.in_tag', {'tag': x.tagCode}), style: const TextStyle(fontSize: 16)),
          ]),
        ),
      ]),
      if (again && !before.needsRecount)
        Padding(
          padding: const EdgeInsets.only(top: 8),
          child: Text(t('count.so_far', {'qty': before.counted, 'uom': before.uom}),
              key: const Key('count.so_far'), style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w700)),
        ),
      const SizedBox(height: 12),
      QtyField(controller: _qty, uom: x.uom, fieldKey: const Key('count.qty')),
    ]);
  }
}
