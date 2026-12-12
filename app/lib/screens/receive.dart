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

/// Open receipts (expected or being received).
class ReceiveListScreen extends StatefulWidget {
  const ReceiveListScreen({super.key});

  @override
  State<ReceiveListScreen> createState() => _ReceiveListScreenState();
}

class _ReceiveListScreenState extends State<ReceiveListScreen> with WorkSteps {
  List<Map<String, dynamic>>? _rows;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_rows == null && !busy) _load();
  }

  Future<void> _load() async {
    busy = true; // no setState: also called from didChangeDependencies
    try {
      final r = await withSession(context, (s) => s.api!.get('/v1/inbound-orders', token: s.token, query: {
            'status': ['expected', 'receiving'],
            'kind': ['purchase', 'transfer_in'], // returns have their own screen (reason and condition)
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
  Future<void> retry() async {}

  Future<void> _open(Map<String, dynamic> o) async {
    setState(() => error = null);
    final message = await Navigator.push<String>(context,
        stowRoute(context, (_) => ReceiveOrderScreen(orderId: o['order_id'] as int, docNo: '${o['erp_doc_no']}')));
    if (!mounted) return;
    if (message != null) ok(message);
    await guard(_load);
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final rows = _rows;
    final muted = theme.colorScheme.onSurfaceVariant;
    return WorkScaffold(
      title: t('recv.title'),
      busy: busy,
      error: error,
      actions: [
        IconButton(tooltip: t('common.refresh'), icon: const Icon(Icons.refresh), onPressed: busy ? null : () => guard(_load)),
      ],
      messages: messages(theme),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          if (rows != null && rows.isEmpty) EmptyState(icon: Icons.local_shipping_outlined, title: t('recv.empty')),
          if (rows != null && rows.isNotEmpty) ListHeader(t.n('recv.n', rows.length)),
          for (final o in rows ?? const <Map<String, dynamic>>[])
            ListCard(
              key: Key('recv.order.${o['order_id']}'),
              onTap: busy ? null : () => _open(o),
              leading: Icon(o['status'] == 'receiving' ? Icons.pending_actions : Icons.local_shipping_outlined, size: 30),
              trailing: CountOf(
                value: formatQty('${o['qty_received']}'),
                of: formatQty('${o['qty_expected']}'),
                label: t('recv.qty_received'),
              ),
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text('${o['erp_doc_no']}', style: monoStyle(context, 22, Theme.of(context).colorScheme.primary)),
                Text([if (o['supplier_ref'] != null) '${o['supplier_ref']}', t('recv.lines', {'n': o['line_count']})]
                    .join(' · '), style: TextStyle(fontSize: 15, color: muted)),
              ]),
            ),
        ],
      ),
    );
  }
}

/// One line of the receipt.
class RecvLine {
  RecvLine.fromJson(Map<String, dynamic> j)
      : id = j['line_id'] as int,
        no = j['line_no'] as int,
        itemId = j['item_id'] as int?,
        sku = '${j['sku'] ?? j['erp_item_code']}',
        itemName = '${j['item_name'] ?? ''}',
        uom = '${j['uom'] ?? ''}',
        expected = num.tryParse('${j['qty_expected']}') ?? 0,
        received = num.tryParse('${j['qty_received']}') ?? 0,
        status = '${j['status']}',
        errorText = j['error_text'] as String?;

  final int id;
  final int no;
  final int? itemId;
  final String sku;
  final String itemName;
  final String uom;
  final num expected;
  final num received;
  final String status;
  final String? errorText;

  bool get usable => const ['open', 'partial', 'complete'].contains(status);
}

enum RecvStage { place, item, qty, quarantine }

/// The receiving place (ramp) and the quarantine for damaged goods stay chosen for the next receipt.
int? _rampId;
String? _rampCode;
int? _quarId;
String? _quarCode;

@visibleForTesting
void forgetReceivingPlace() => _rampId = _rampCode = _quarId = _quarCode = null;

/// Receiving one receipt: the receiving place, then item and quantity (optionally into a tag, with a FIFO date).
/// More or less than expected is fine — the differences are confirmed when the receipt is closed.
class ReceiveOrderScreen extends StatefulWidget {
  const ReceiveOrderScreen({super.key, required this.orderId, required this.docNo});

  final int orderId;
  final String docNo;

  @override
  State<ReceiveOrderScreen> createState() => _ReceiveOrderScreenState();
}

class _ReceiveOrderScreenState extends State<ReceiveOrderScreen> with ScanListener, WorkSteps {
  List<RecvLine>? _lines;
  RecvStage _stage = _rampId == null ? RecvStage.place : RecvStage.item;
  RecvLine? _line;
  String? _tag;
  DateTime? _fifo;
  DateTime? _bestBefore; // expiry date from the package, per item (the line)
  bool _damaged = false; // this scan arrived damaged: into quarantine, on hold (Z67)
  bool _confirmAfterPlace = false; // the quarantine is scanned as part of confirming
  ({int stockId, String qty, String sku, String uom})? _last; // last scan, can be taken back
  List<dynamic>? _differences; // close refused: lines with a difference to confirm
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
      final r = await _get('/v1/inbound-orders/${widget.orderId}');
      if (!mounted) return;
      setState(() => _lines = [for (final x in r['lines'] as List) RecvLine.fromJson(x as Map<String, dynamic>)]);
    } catch (e) {
      fail(e);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  void onScan(Scan scan) {
    if (blocked) return;
    final code = scan.code.trim();
    switch (_stage) {
      case RecvStage.place:
        guard(() => _scanPlace(code.toUpperCase()));
      case RecvStage.item:
        guard(() => _scanItem(code));
      case RecvStage.qty:
        if (tagRe.hasMatch(code.toUpperCase())) {
          setState(() => _tag = code.toUpperCase());
          ok();
        } else {
          guard(() => _scanItem(code));
        }
      case RecvStage.quarantine:
        guard(() => _scanQuarantine(code.toUpperCase()));
    }
  }

  /// Keypad: the received quantity and Enter = confirm (review v16 A2).
  @override
  void onKey(PadKey key) {
    if (!blocked && _stage == RecvStage.qty && _line != null) qtyKey(key, _qty, _confirm);
  }

  Future<void> _scanPlace(String code) async {
    final r = await _get('/v1/locations', {'code': code});
    final loc = (r['rows'] as List).cast<Map<String, dynamic>>().where((l) => l['kind'] != 'tag').firstOrNull;
    if (loc == null) return fail(t('pick.unknown_place', {'code': code}));
    _rampId = loc['location_id'] as int;
    _rampCode = code;
    _stage = RecvStage.item;
    ok();
  }

  Future<void> _scanQuarantine(String code) async {
    final r = await _get('/v1/locations', {'code': code});
    final loc = (r['rows'] as List).cast<Map<String, dynamic>>().where((l) => l['kind'] != 'tag').firstOrNull;
    if (loc == null) return fail(t('pick.unknown_place', {'code': code}));
    if (loc['kind'] != 'quarantine') return fail(t('ret.need_quarantine', {'code': code}));
    _quarId = loc['location_id'] as int;
    _quarCode = code;
    setState(() => _stage = RecvStage.qty);
    if (!_confirmAfterPlace) return ok(); // only the place changed
    _confirmAfterPlace = false;
    await _confirm();
  }

  Future<void> _scanItem(String code) async {
    final r = await _get('/v1/items', {'code': code});
    final ids = {for (final x in r['rows'] as List) (x as Map<String, dynamic>)['item_id']};
    final lines = (_lines ?? const <RecvLine>[]).where((l) => l.usable && ids.contains(l.itemId)).toList()
      ..sort((a, b) => (a.received >= a.expected ? 1 : 0).compareTo(b.received >= b.expected ? 1 : 0));
    if (lines.isEmpty) return fail(t('recv.not_on_order', {'code': code}));
    _select(lines.first);
  }

  void _select(RecvLine l) {
    _line = l;
    _tag = null;
    _bestBefore = null;
    _damaged = false;
    _qty.clear(); // count what came, do not confirm the paper
    _stage = RecvStage.qty;
    ok();
  }

  Future<void> _pickFifo() async {
    final now = DateTime.now();
    final d = await showDatePicker(
        context: context, initialDate: _fifo ?? now, firstDate: DateTime(now.year - 10), lastDate: DateTime(now.year + 10));
    if (d != null && mounted) setState(() => _fifo = d);
  }

  Future<void> _pickBestBefore() async {
    final d = await pickBestBefore(context, _bestBefore);
    if (d != null && mounted) setState(() => _bestBefore = d);
  }

  Future<void> _confirm() async {
    final l = _line!;
    final q = parseQty(_qty.text);
    if (q == null) return fail(t('pick.bad_qty'));
    if (_damaged && _quarId == null) {
      _confirmAfterPlace = true;
      setState(() => _stage = RecvStage.quarantine);
      return ok();
    }
    await _send(WorkStep('receive', {
      'inbound_line_id': l.id,
      'qty': formatQty(q.toString()),
      'location_id': _damaged ? _quarId : _rampId,
      if (_damaged) 'condition': 'damaged',
      'tag_code': ?_tag,
      if (_fifo != null) 'fifo_date': isoDate(_fifo!),
      if (_bestBefore != null) 'best_before': isoDate(_bestBefore!),
    }));
  }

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
    final byNo = {for (final l in _lines ?? const <RecvLine>[]) l.no: l};
    final text = [
      t('recv.diff_q'),
      for (final d in diff.cast<Map<String, dynamic>>())
        t('recv.diff_line', {
          'sku': byNo[d['line_no']]?.sku ?? '${d['line_no']}',
          'received': formatQty('${d['received']}'),
          'expected': formatQty('${d['expected']}'),
        }),
    ].join('\n');
    final yes = await askYesNo(text);
    if (yes == true && mounted) await _close(confirmed: true);
  }

  @override
  Future<void> onRejected(ApiException e) async {
    if (e.code == 'discrepancies' && e.data is Map) {
      _differences = (e.data as Map)['lines'] as List?;
      error = null; // the question explains it
    }
    if (e.code == 'quarantine_required') _quarId = _quarCode = null; // the place is no longer a quarantine
  }

  Future<void> _send(WorkStep step) async {
    Map<String, dynamic>? r;
    await guard(() async => r = await run(step));
    if (r == null || !mounted) return;
    final res = r!;
    switch (step.command) {
      case 'close_receipt':
        Navigator.pop(context, t('recv.closed', {'no': widget.docNo}));
        return;
      case 'receive':
        final l = _line!;
        final total = num.parse('${res['qty_received']}');
        final qty = '${step.args['qty']}';
        _last = (stockId: res['stock_id'] as int, qty: qty, sku: l.sku, uom: l.uom);
        var text = t('recv.received', {
          'qty': qty, 'uom': l.uom, 'sku': l.sku,
          'total': formatQty(total.toString()), 'expected': formatQty(l.expected.toString()),
        });
        if (total > l.expected) text = '$text ${t('recv.over', {'n': formatQty((total - l.expected).toString())})}';
        if (step.args['condition'] == 'damaged') text = '$text ${t('recv.damaged_to', {'place': _quarCode})}';
        await _reloadThen(text);
      case 'correct_receipt':
        _last = null;
        await _reloadThen(t('recv.undone'));
    }
  }

  Future<void> _reloadThen(String text) async {
    setState(() {
      _line = null;
      _tag = null;
      _damaged = false;
      _stage = RecvStage.item;
    });
    await guard(_load);
    if (mounted && error == null) ok(text);
  }

  @override
  Future<void> retry() async {
    final step = pending;
    if (step != null) await _send(step);
  }

  String _prompt() => switch (_stage) {
        RecvStage.place => t('recv.scan_place'),
        RecvStage.item => t('recv.scan_item'),
        RecvStage.qty => t('recv.enter_qty'),
        RecvStage.quarantine => t('ret.scan_quarantine'),
      };

  ScanBar _scanBar() => switch (_stage) {
        RecvStage.place => ScanBar(prompt: _prompt(), kind: ScanKind.location, title: t('recv.l.place')),
        RecvStage.item => ScanBar(prompt: _prompt(), kind: ScanKind.article, title: t('recv.lines_title')),
        RecvStage.qty => ScanBar(prompt: _prompt(), kind: ScanKind.count, title: _line?.sku ?? '',
            hint: t('recv.hint_qty')),
        RecvStage.quarantine =>
          ScanBar(prompt: _prompt(), kind: ScanKind.location, title: t('ret.l.quarantine')),
      };

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final line = _line;
    final can = App.of(context).session.can;
    return WorkScaffold(
      title: t('recv.title'),
      docNo: widget.docNo,
      busy: busy,
      error: error,
      strip: _rampCode != null && _stage != RecvStage.place
          ? InfoStrip(
              icon: Icons.shelves,
              iconColor: context.stowColors.locationText,
              actions: [
                OutlinedButton(
                  style: stripButton,
                  onPressed: blocked ? null : () => setState(() => _stage = RecvStage.place),
                  child: Text(t('recv.change_place')),
                ),
              ],
              child: Text(t('recv.place', {'place': _rampCode}),
                  key: const Key('recv.place'), style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w700)),
            )
          : null,
      messages: messages(theme),
      scanBar: _scanBar(),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          if ((_stage == RecvStage.qty || _stage == RecvStage.quarantine) && line != null) _entry(line),
          if (_lines != null) ...[
            const SizedBox(height: 16),
            FieldLabel(t('recv.lines_title')),
            const SizedBox(height: 8),
            for (final l in _lines!) _lineTile(l),
          ],
        ],
      ),
      secondary: [
        if (_stage == RecvStage.qty || _stage == RecvStage.quarantine)
          OutlinedButton.icon(
            key: const Key('recv.cancel'),
            onPressed: blocked ? null : () => setState(() {
              if (_stage == RecvStage.quarantine) { // back to the quantity, still damaged
                _stage = RecvStage.qty;
                _confirmAfterPlace = false;
                return;
              }
              _line = null;
              _tag = null;
              _damaged = false;
              _stage = RecvStage.item;
            }),
            icon: const Icon(Icons.close),
            label: Text(t('put.cancel')),
          ),
        if (_last != null && _stage == RecvStage.item && can('correct_receipt'))
          OutlinedButton.icon(
            key: const Key('recv.undo'),
            onPressed: blocked ? null : _undo,
            icon: const Icon(Icons.undo),
            label: Text(t('recv.undo_short')),
          ),
        if (_lines != null && can('close_receipt') && _stage != RecvStage.qty)
          OutlinedButton.icon(
            key: const Key('recv.close'),
            onPressed: blocked ? null : _close,
            icon: const Icon(Icons.inventory),
            label: Text(t('recv.close_short')),
          ),
      ],
      primary: _stage == RecvStage.qty && line != null
          ? FilledButton.icon(
              key: const Key('recv.confirm'),
              onPressed: blocked ? null : _confirm,
              icon: const Icon(Icons.check),
              label: ListenableBuilder(
                listenable: _qty,
                builder: (_, _) => Text(
                    '${t('put.confirm').toUpperCase()} ${_qty.text} ${_qty.text.isEmpty ? '' : line.uom}'.trim(),
                    overflow: TextOverflow.ellipsis),
              ),
            )
          : null,
    );
  }

  Widget _lineTile(RecvLine l) {
    final c = context.stowColors;
    final muted = Theme.of(context).colorScheme.onSurfaceVariant;
    final done = l.received >= l.expected && l.expected > 0;
    final over = l.received - l.expected;
    final current = _line?.id == l.id;
    return Opacity(
      key: Key('recv.line.${l.id}'),
      opacity: l.usable ? 1 : 0.6,
      child: ListCard(
        leading: Icon(
            !l.usable ? Icons.block : (current ? Icons.arrow_circle_right : (done ? Icons.check_circle : Icons.radio_button_unchecked)),
            size: 28,
            color: !l.usable ? c.error : (done ? c.done : muted)),
        trailing: CountOf(value: formatQty(l.received.toString()), of: '${formatQty(l.expected.toString())} ${l.uom}'),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(l.sku, style: monoStyle(context, 18, context.stowColors.articleText)),
          Text(l.itemName, maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(fontSize: 15)),
          if (!l.usable) Text(l.errorText ?? l.status, style: TextStyle(fontSize: 14, color: c.error)),
          if (l.usable && over > 0)
            Text(t('recv.over_short', {'n': formatQty(over.toString())}),
                style: TextStyle(fontSize: 14, fontWeight: FontWeight.w700, color: c.warn)),
        ]),
      ),
    );
  }

  Widget _entry(RecvLine l) {
    final c = context.stowColors;
    return TaskCard(children: [
      Row(children: [
        Icon(Icons.check_circle, size: 30, color: c.done),
        const SizedBox(width: 10),
        Expanded(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(l.sku, key: const Key('recv.sku'), style: monoStyle(context, 26, context.stowColors.articleText)),
            Text(l.itemName, style: const TextStyle(fontSize: 18)),
          ]),
        ),
      ]),
      const SizedBox(height: 6),
      Text(t('recv.so_far', {
        'received': formatQty(l.received.toString()), 'expected': formatQty(l.expected.toString()), 'uom': l.uom,
      }), style: const TextStyle(fontSize: 16)),
      if (_tag != null) checkLine(true, t('put.new_tag', {'tag': _tag})),
      const SizedBox(height: 12),
      QtyField(controller: _qty, uom: l.uom, fieldKey: const Key('recv.qty')),
      const SizedBox(height: 10),
      SizedBox(
        height: 56,
        width: double.infinity,
        child: _damaged
            ? InkWell(
                key: const Key('recv.damaged'),
                onTap: blocked ? null : () => setState(() => _damaged = false),
                child: const DamagedPill(expand: true),
              )
            : OutlinedButton.icon(
                key: const Key('recv.damaged'),
                onPressed: blocked ? null : () => setState(() => _damaged = true),
                icon: const Icon(Icons.heart_broken_outlined),
                label: Text(t('ret.cond.damaged')),
              ),
      ),
      if (_damaged && _quarCode != null)
        Align(
          alignment: Alignment.centerLeft,
          child: TextButton.icon(
            key: const Key('recv.quarantine'),
            icon: const Icon(Icons.shelves),
            onPressed: blocked ? null : () => setState(() => _stage = RecvStage.quarantine),
            label: Text(t('recv.damaged_to', {'place': _quarCode})),
          ),
        ),
      const SizedBox(height: 8),
      Align(
        alignment: Alignment.centerLeft,
        child: TextButton.icon(
          key: const Key('recv.fifo'),
          icon: const Icon(Icons.event),
          onPressed: blocked ? null : _pickFifo,
          label: Text(_fifo == null ? t('recv.fifo') : t('recv.fifo_set', {'date': isoDate(_fifo!)})),
        ),
      ),
      Align(
        alignment: Alignment.centerLeft,
        child: TextButton.icon(
          key: const Key('recv.best_before'),
          icon: const Icon(Icons.hourglass_bottom),
          onPressed: blocked ? null : _pickBestBefore,
          label: Text(_bestBefore == null
              ? t('lot.best_before')
              : t('lot.best_before_set', {'date': isoDate(_bestBefore!)})),
        ),
      ),
    ]);
  }
}
