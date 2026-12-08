import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../steps.dart';
import '../theme/activity.dart';
import '../theme/stow_theme.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';
import 'cart_run.dart';
import 'pick_order.dart';

/// One slot of the run: a compartment of the cart = parcel of one order (one slot when picking order by order).
class RunSlot {
  const RunSlot(this.slotNo, this.orderId, this.docNo, this.sscc);

  final int? slotNo;
  final int orderId;
  final String docNo;
  final String? sscc; // open parcel of the order, if any

  static RunSlot fromJson(Map<String, dynamic> j) {
    final parcels = (j['parcels'] as List?) ?? const [];
    return RunSlot(j['slot_no'] as int?, j['order_id'] as int, '${j['erp_doc_no'] ?? j['order_id']}',
        parcels.isEmpty ? null : '${(parcels.first as Map<String, dynamic>)['sscc']}');
  }
}

/// One stop of the run in the order of the route.
class RunStop {
  const RunStop(this.taskId, this.orderId, this.slotNo, this.placeCode, this.sku, this.itemName, this.qty, this.uom,
      this.later);

  final int taskId;
  final int orderId;
  final int? slotNo;
  final String placeCode;
  final String sku;
  final String itemName;
  final String qty;
  final String uom;
  final bool later;

  static RunStop fromJson(Map<String, dynamic> j) => RunStop(
        j['task_id'] as int,
        j['order_id'] as int,
        j['slot_no'] as int?,
        '${j['place_code'] ?? j['location_code'] ?? ''}',
        '${j['sku']}',
        '${j['item_name'] ?? ''}',
        formatQty('${j['qty_to_pick']}'),
        '${j['uom'] ?? ''}',
        j['later_at'] != null,
      );
}

/// "My run": the run the server gave me (or "Take the next run"), its slots and stops in the order of the route.
/// Picking itself is the usual pick screen limited to this run, slot by slot.
class MyRunScreen extends StatefulWidget {
  const MyRunScreen({super.key});

  @override
  State<MyRunScreen> createState() => _MyRunScreenState();
}

class _MyRunScreenState extends State<MyRunScreen> with WorkSteps {
  Map<String, dynamic>? _run;
  bool _loaded = false;
  List<RunSlot> _slots = const [];
  List<RunStop> _stops = const [];

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (!_loaded && !busy) _load();
  }

  Future<void> _load() async {
    busy = true; // no setState: also called from didChangeDependencies
    try {
      final r = await withSession(context, (s) => s.api!.get('/v1/work/run', token: s.token));
      if (!mounted) return;
      final run = r['run'] as Map<String, dynamic>?;
      setState(() {
        _run = run;
        _loaded = true;
        _slots = [for (final x in (run?['slots'] as List?) ?? const []) RunSlot.fromJson(x as Map<String, dynamic>)];
        _stops = [for (final x in (run?['stops'] as List?) ?? const []) RunStop.fromJson(x as Map<String, dynamic>)];
      });
    } catch (e) {
      fail(e);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Future<void> retry() async {
    final step = pending;
    if (step == null) return;
    await guard(() async {
      final r = await run(step);
      if (r != null) await _after(step, r);
    });
  }

  Future<void> _take() => guard(() async {
        final step = WorkStep('take_next_run', {});
        final r = await run(step);
        if (r != null) await _after(step, r);
      });

  Future<void> _leave() async {
    final id = _run?['run_id'];
    if (id == null) return;
    final yes = await askYesNo(t('run.leave_q'));
    if (yes != true || !mounted) return;
    await guard(() async {
      final step = WorkStep('leave_run', {'run_id': id});
      final r = await run(step);
      if (r != null) await _after(step, r);
    });
  }

  Future<void> _after(WorkStep step, Map<String, dynamic> r) async {
    if (step.command == 'take_next_run' && r['run_id'] == null) {
      warn(t(r['reason'] == 'push' ? 'run.push' : 'run.none'));
      return;
    }
    ok(step.command == 'leave_run' ? t('run.left') : null);
    await _load();
  }

  /// Picks one slot (order) of the run on the usual pick screen, only the stops of this run.
  Future<void> _pick(RunSlot slot) async {
    await Navigator.push(context, stowRoute(context,
        (_) => PickOrderScreen(orderId: slot.orderId, docNo: slot.docNo, runId: _run!['run_id'] as int)));
    if (mounted) {
      setState(() => info = null);
      await _load();
    }
  }

  /// A batch run or a part merged later: collect onto the cart, then sort or take it to the merge place.
  Future<void> _openCart() async {
    final done = await Navigator.push<String>(
        context, stowRoute(context, (_) => CartRunScreen(runId: _run!['run_id'] as int)));
    if (!mounted) return;
    setState(() => info = done);
    await _load();
  }

  RunSlot? get _next {
    if (_stops.isEmpty) return null;
    final first = _stops.first;
    return _slots.where((s) => s.orderId == first.orderId).firstOrNull ??
        RunSlot(first.slotNo, first.orderId, '${first.orderId}', null);
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final run = _run;
    final total = (run?['tasks_total'] as int?) ?? 0;
    final done = (run?['tasks_done'] as int?) ?? 0;
    final next = _next;
    return WorkScaffold(
      title: t('run.title'),
      docNo: run == null ? null : t('run.no', {'no': run['run_id']}),
      busy: busy,
      error: error,
      progress: run == null ? null : HeaderProgress(done: done, total: total, label: t('run.tasks_done')),
      strip: run == null ? null : SegmentBar(done: done, total: total),
      messages: messages(theme),
      body: RefreshIndicator(
        onRefresh: _load,
        child: ListView(
          physics: const AlwaysScrollableScrollPhysics(),
          padding: const EdgeInsets.all(StowSizes.screenPadding),
          children: [
            if (_loaded && run == null)
              EmptyState(icon: Icons.route_outlined, title: t('run.empty'), text: t('run.empty_hint')),
            if (run != null) ...[
              _summary(run),
              if (_slots.isNotEmpty) ListHeader(t.n('run.slots', _slots.length)),
              for (final s in _slots) _slot(s),
              if (_stops.isNotEmpty) ListHeader(t.n('run.stops', _stops.length)),
              for (final (i, s) in _stops.indexed) _stop(i + 1, s),
            ],
          ],
        ),
      ),
      secondary: [
        if (run != null)
          OutlinedButton.icon(
            key: const Key('run.leave'),
            onPressed: blocked ? null : _leave,
            icon: const Icon(Icons.logout),
            label: Text(t('run.leave')),
          ),
      ],
      primary: !_loaded
          ? null
          : run == null
              ? FilledButton.icon(
                  key: const Key('run.take'),
                  onPressed: blocked ? null : _take,
                  icon: const Icon(Icons.play_arrow),
                  label: Text(t('run.take').toUpperCase()),
                )
              : CartRunScreen.isCartRun(run)
                  ? FilledButton.icon(
                      key: const Key('run.cart_open'),
                      onPressed: blocked ? null : _openCart,
                      icon: const Icon(Icons.shopping_cart_outlined),
                      label: Text(t('cart.open').toUpperCase()),
                    )
              : next == null
                  ? FilledButton.icon(
                      key: const Key('run.refresh'),
                      onPressed: blocked ? null : _load,
                      icon: const Icon(Icons.refresh),
                      label: Text(t('common.refresh').toUpperCase()),
                    )
                  : FilledButton.icon(
                      key: const Key('run.pick'),
                      onPressed: blocked ? null : () => _pick(next),
                      icon: const Icon(Icons.shopping_basket_outlined),
                      label: Text(t('run.pick', {'no': next.docNo}), overflow: TextOverflow.ellipsis),
                    ),
    );
  }

  Widget _summary(Map<String, dynamic> run) {
    final muted = Theme.of(context).colorScheme.onSurfaceVariant;
    final method = '${run['method']}';
    final parts = [
      t.has('run.m.$method') ? t('run.m.$method') : method,
      if (run['zone_code'] != null) t('run.zone', {'zone': run['zone_code']}),
      if (run['space_code'] != null) t('run.zone', {'zone': run['space_code']}),
      if (run['cart_code'] != null) t('run.cart', {'cart': run['cart_code']}),
      if (run['planned_m'] != null) t('run.meters', {'m': num.parse('${run['planned_m']}').round()}),
    ];
    return Padding(
      padding: const EdgeInsets.only(bottom: 12),
      child: Text(parts.join(' · '),
          key: const Key('run.summary'), style: TextStyle(fontSize: 17, fontWeight: FontWeight.w600, color: muted)),
    );
  }

  Widget _slotBadge(int? slotNo) {
    final c = context.stowColors;
    return Container(
      width: 48,
      height: 48,
      alignment: Alignment.center,
      decoration: BoxDecoration(color: c.package.withValues(alpha: 0.15), borderRadius: BorderRadius.circular(12)),
      child: Text(slotNo == null ? '–' : '$slotNo', style: monoStyle(context, 24, c.package)),
    );
  }

  Widget _slot(RunSlot s) {
    final muted = Theme.of(context).colorScheme.onSurfaceVariant;
    return ListCard(
      key: Key('run.slot.${s.orderId}'),
      onTap: blocked ? null : () => _pick(s),
      leading: _slotBadge(s.slotNo),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(s.docNo, style: monoStyle(context, 22)),
        Text(s.sscc ?? t('pick.no_parcel'), style: TextStyle(fontSize: 15, color: muted)),
      ]),
    );
  }

  Widget _stop(int seq, RunStop s) {
    final c = context.stowColors;
    return ListCard(
      key: Key('run.stop.${s.taskId}'),
      leading: Text('$seq.', style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w800)),
      trailing: Column(crossAxisAlignment: CrossAxisAlignment.end, children: [
        QtyHero(s.qty, s.uom, size: 28),
        if (s.slotNo != null)
          Text(t('run.to_slot', {'n': s.slotNo}),
              style: TextStyle(fontSize: 14, fontWeight: FontWeight.w700, color: c.package)),
      ]),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          Flexible(child: Text(s.placeCode, style: monoStyle(context, 24, c.locationText))),
          if (s.later) ...[
            const SizedBox(width: 8),
            Icon(Icons.schedule, size: 18, color: c.warn),
          ],
        ]),
        Text.rich(
          TextSpan(children: [
            TextSpan(text: s.sku, style: monoStyle(context, 16, c.articleText)),
            TextSpan(text: '  ${s.itemName}'),
          ]),
          maxLines: 2,
          overflow: TextOverflow.ellipsis,
          style: const TextStyle(fontSize: 15),
        ),
      ]),
    );
  }
}
