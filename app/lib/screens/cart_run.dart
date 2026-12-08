import 'package:flutter/material.dart';

import '../api.dart';
import '../app_scope.dart';
import '../scan.dart';
import '../steps.dart';
import '../theme/stow_theme.dart';
import '../widgets/scan_bar.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';

final _ssccRe = RegExp(r'^[0-9]{18}$');

/// A run that collects onto a cart (batch, or a part that is merged later): scan the cart, collect every stop
/// (place × item, the sum for all orders of the run), then take the cart to the merge place, or sort it into the
/// parcels of the orders at the sort place. The reservation goes with the goods; the order is picked in the parcel.
class CartRunScreen extends StatefulWidget {
  const CartRunScreen({super.key, required this.runId});

  final int runId;

  /// The run collects onto a cart instead of straight into parcels.
  static bool isCartRun(Map<String, dynamic> run) => run['method'] == 'batch' || run['merge_location_id'] != null;

  @override
  State<CartRunScreen> createState() => _CartRunScreenState();
}

enum CartStage { cart, collect, drop, sort, done }

class _CartRunScreenState extends State<CartRunScreen> with ScanListener, WorkSteps {
  Map<String, dynamic>? _run;
  int? _placeId; // collect: the stop place scanned
  String? _placeCode;
  Map<String, dynamic>? _group; // collect: the stop (place × item) to take
  int? _sortItem; // sort: the item scanned from the cart
  List<Map<String, dynamic>> _targets = const [];

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_run == null && !busy) _load();
  }

  Future<Map<String, dynamic>> _get(String path, [Map<String, Object?> query = const {}]) =>
      withSession(context, (s) => s.api!.get(path, token: s.token, query: query));

  Future<void> _load() async {
    busy = true; // no setState: also called from didChangeDependencies
    try {
      final r = await _get('/v1/runs/${widget.runId}');
      if (mounted) setState(() => _run = r);
    } catch (e) {
      fail(e);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  List<Map<String, dynamic>> get _collect =>
      [for (final g in (_run?['collect'] as List?) ?? const []) g as Map<String, dynamic>];

  List<Map<String, dynamic>> get _onCart =>
      [for (final g in (_run?['cart'] as List?) ?? const []) g as Map<String, dynamic>];

  CartStage get _stage {
    final run = _run;
    if (run == null) return CartStage.cart;
    if (run['status'] == 'done' || run['status'] == 'cancelled' || run['cart_dropped_at'] != null) {
      return CartStage.done;
    }
    if (run['cart_code'] == null) return CartStage.cart;
    if (_collect.isNotEmpty) return CartStage.collect;
    return run['merge_location_id'] != null ? CartStage.drop : CartStage.sort;
  }

  @override
  void onScan(Scan scan) {
    if (blocked) return;
    final code = scan.code.trim();
    final upper = code.toUpperCase();
    switch (_stage) {
      case CartStage.cart:
        _send(WorkStep('start_run', {'run_id': widget.runId, 'cart_code': upper}));
      case CartStage.collect:
        guard(() => _group == null && _placeId == null ? _scanStop(upper) : _scanStopItem(code));
      case CartStage.drop:
        guard(() => _scanDrop(upper));
      case CartStage.sort:
        guard(() => _sortItem == null ? _scanSortItem(code) : _scanParcel(code));
      case CartStage.done:
        break;
    }
  }

  Future<Map<String, dynamic>?> _location(String code) async {
    final rows = (await _get('/v1/locations', {'code': code}))['rows'] as List;
    return rows.isEmpty ? null : rows.first as Map<String, dynamic>;
  }

  Future<Set<int>> _itemIds(String code) async {
    final r = await _get('/v1/items', {'code': code});
    return {for (final x in r['rows'] as List) (x as Map<String, dynamic>)['item_id'] as int};
  }

  Future<void> _scanStop(String code) async {
    final loc = await _location(code);
    if (loc == null) return fail(t('pick.unknown_place', {'code': code}));
    final id = loc['location_id'] as int;
    if (!_collect.any((g) => g['location_id'] == id)) return fail(t('cart.not_stop', {'code': code}));
    setState(() {
      _placeId = id;
      _placeCode = code;
    });
    ok();
  }

  Future<void> _scanStopItem(String code) async {
    final ids = await _itemIds(code);
    final g = _collect.where((g) => g['location_id'] == _placeId && ids.contains(g['item_id'])).firstOrNull;
    if (g == null) return fail(t('cart.item_not_here', {'code': code, 'place': _placeCode}));
    setState(() => _group = g);
    ok();
  }

  Future<void> _collectNow() async {
    final g = _group!;
    await _send(WorkStep('collect_stop', {
      'run_id': widget.runId, 'item_id': g['item_id'], 'qty': formatQty('${g['qty']}'),
      'location_id': g['location_id'],
    }));
  }

  Future<void> _scanDrop(String code) async {
    final loc = await _location(code);
    if (loc == null) return fail(t('pick.unknown_place', {'code': code}));
    await _send(WorkStep('drop_cart', {'run_id': widget.runId, 'location_id': loc['location_id']}));
  }

  Future<void> _scanSortItem(String code) async {
    for (final id in await _itemIds(code)) {
      final r = await _get('/v1/runs/${widget.runId}/sort', {'item_id': id});
      final targets = [for (final x in r['targets'] as List) x as Map<String, dynamic>];
      if (targets.isNotEmpty) {
        setState(() {
          _sortItem = id;
          _targets = targets;
        });
        return ok();
      }
    }
    fail(t('cart.not_on_cart', {'code': code}));
  }

  /// The parcel of one of the orders: an open parcel of the order (or of its shipment), or a new SSCC for an order
  /// that has no parcel yet (only when one order is left without one).
  Future<void> _scanParcel(String code) async {
    if (!_ssccRe.hasMatch(code)) return fail(t('pick.not_sscc', {'code': code}));
    int parcelId;
    try {
      parcelId = (await _get('/v1/parcels/$code'))['parcel_id'] as int;
    } on ApiException catch (e) {
      if (e.status != 404) rethrow;
      final bare = _targets.where((x) => ((x['parcels'] as List?) ?? const []).isEmpty).toList();
      if (bare.length != 1) return fail(t('cart.which_order'));
      final r = await run(WorkStep('open_parcel', {'order_id': bare.single['order_id'], 'sscc': code}));
      if (r == null) return;
      parcelId = r['parcel_id'] as int;
    }
    final target = _targets.where((x) => ((x['parcels'] as List?) ?? const []).contains(parcelId)).firstOrNull;
    await _send(WorkStep('sort_item', {
      'run_id': widget.runId, 'item_id': _sortItem, 'parcel_id': parcelId,
      'qty': formatQty('${(target ?? _targets.first)['qty']}'),
    }));
  }

  Future<void> _send(WorkStep step) async {
    Map<String, dynamic>? r;
    await guard(() async => r = await run(step));
    if (r != null && mounted) await _after(step, r!);
  }

  @override
  Future<void> retry() async {
    final step = pending;
    if (step != null) await _send(step);
  }

  @override
  Future<void> onRejected(ApiException e) async {
    if (e.code == 'wrong_parcel') {
      final targets = ((e.data as Map?)?['targets'] as List?) ?? const [];
      setState(() => _targets = [for (final x in targets) x as Map<String, dynamic>]);
    } else if (e.code == 'expired') {
      _placeId = null; // the stop got another lot (maybe another place): collect from the new list
      _placeCode = null;
      _group = null;
      await _load();
    }
  }

  Future<void> _after(WorkStep step, Map<String, dynamic> r) async {
    final text = switch (step.command) {
      'start_run' => t('run.cart', {'cart': step.args['cart_code']}),
      'collect_stop' => t('cart.collected', {'qty': formatQty('${r['qty']}'), 'uom': _group?['uom'] ?? ''}),
      'drop_cart' => t('cart.dropped'),
      'sort_item' => t('cart.sorted', {'slot': r['slot_no'] ?? '–'}),
      _ => null,
    };
    _placeId = null;
    _placeCode = null;
    _group = null;
    _sortItem = null;
    _targets = const [];
    await _load();
    if (!mounted || error != null) return;
    ok(text);
    if (_stage == CartStage.done) Navigator.pop(context, step.command == 'drop_cart' ? t('cart.dropped') : t('cart.done'));
  }

  ScanBar? _scanBar() {
    final run = _run;
    if (run == null) return null;
    return switch (_stage) {
      CartStage.cart => ScanBar(prompt: t('cart.scan_cart'), kind: ScanKind.package, title: t('cart.scan_cart')),
      CartStage.collect when _placeId == null => ScanBar(
          prompt: t('cart.scan_stop'), kind: ScanKind.location, target: '${_collect.first['place_code']}'),
      CartStage.collect when _group == null => ScanBar(
          prompt: t('cart.scan_item'), kind: ScanKind.article, title: t('cart.item_at', {'place': _placeCode})),
      CartStage.collect => ScanBar(prompt: t('cart.take'), kind: ScanKind.count, label: t('scan.l.check'),
          title: t('cart.take')),
      CartStage.drop => ScanBar(prompt: t('cart.scan_drop'), kind: ScanKind.location, target: '${run['merge_code']}',
          hint: t('cart.drop_hint')),
      CartStage.sort when _sortItem == null => ScanBar(
          prompt: t('cart.scan_sort_item'), kind: ScanKind.article, title: t('cart.scan_sort_item')),
      CartStage.sort => ScanBar(prompt: t('cart.scan_parcel'), kind: ScanKind.package, title: t('cart.scan_parcel')),
      CartStage.done => null,
    };
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final run = _run;
    final g = _group;
    return WorkScaffold(
      title: t('run.title'),
      docNo: t('run.no', {'no': widget.runId}),
      busy: busy,
      error: error,
      messages: messages(theme),
      scanBar: _scanBar(),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          if (run != null && _stage == CartStage.collect) ...[
            ListHeader(t.n('run.stops', _collect.length)),
            for (final s in _collect) _line('cart.stop.${s['location_id']}.${s['item_id']}', '${s['place_code']}',
                '${s['sku']}', '${s['item_name'] ?? ''}', '${s['qty']}', '${s['uom'] ?? ''}',
                selected: s == g || (s['location_id'] == _placeId && g == null)),
          ],
          if (run != null && _stage == CartStage.sort)
            for (final x in _targets)
              _line('cart.target.${x['order_id']}', t('run.to_slot', {'n': x['slot_no'] ?? '–'}), '', '',
                  '${x['qty']}', ''),
          if (run != null && (_stage == CartStage.drop || _stage == CartStage.sort) && _targets.isEmpty) ...[
            ListHeader(t('cart.on_cart')),
            for (final s in _onCart)
              _line('cart.item.${s['task_id']}', t('run.to_slot', {'n': s['slot_no'] ?? '–'}), '${s['sku']}',
                  '${s['item_name'] ?? ''}', '${s['qty']}', '${s['uom'] ?? ''}'),
          ],
        ],
      ),
      primary: g != null && _stage == CartStage.collect
          ? FilledButton.icon(
              key: const Key('cart.collect'),
              onPressed: blocked ? null : _collectNow,
              icon: const Icon(Icons.check),
              label: Text(t('cart.take_qty', {'qty': formatQty('${g['qty']}'), 'uom': g['uom'] ?? ''}).toUpperCase()),
            )
          : null,
    );
  }

  Widget _line(String key, String place, String sku, String name, String qty, String uom, {bool selected = false}) {
    final c = context.stowColors;
    return ListCard(
      key: Key(key),
      trailing: QtyHero(formatQty(qty), uom, size: 28),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(place, style: monoStyle(context, 24, selected ? c.package : c.locationText)),
        if (sku.isNotEmpty)
          Text.rich(
            TextSpan(children: [
              TextSpan(text: sku, style: monoStyle(context, 16, c.articleText)),
              TextSpan(text: '  $name'),
            ]),
            maxLines: 2,
            overflow: TextOverflow.ellipsis,
            style: const TextStyle(fontSize: 15),
          ),
      ]),
    );
  }
}
