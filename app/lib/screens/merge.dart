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

/// The merge place: the parts of an order were collected at the same time onto carts and left here. Scan the
/// place, then a cart (or the order number), then the parcel: every part goes into it at once (merge_order).
/// When the order ships together with others in a shared parcel, a new label opens the parcel of the shipment.
class MergeScreen extends StatefulWidget {
  const MergeScreen({super.key});

  @override
  State<MergeScreen> createState() => _MergeScreenState();
}

enum MergeStage { place, order, parcel }

class _MergeScreenState extends State<MergeScreen> with ScanListener, WorkSteps {
  int? _placeId;
  String? _placeCode;
  List<Map<String, dynamic>> _rows = const [];
  Map<String, dynamic>? _order;

  MergeStage get _stage => _placeId == null
      ? MergeStage.place
      : (_order == null ? MergeStage.order : MergeStage.parcel);

  Future<Map<String, dynamic>> _get(String path, [Map<String, Object?> query = const {}]) =>
      withSession(context, (s) => s.api!.get(path, token: s.token, query: query));

  List<Map<String, dynamic>> _parts(Map<String, dynamic> o) =>
      [for (final p in (o['parts'] as List?) ?? const []) p as Map<String, dynamic>];

  /// Orders waiting at the place; the chosen one is refreshed (or dropped when it is no longer waiting).
  Future<void> _load() async {
    final r = await _get('/v1/work/merge', {'location_id': _placeId});
    final rows = [for (final x in r['rows'] as List) x as Map<String, dynamic>];
    setState(() {
      _rows = rows;
      final id = _order?['order_id'];
      _order = id == null ? null : rows.where((x) => x['order_id'] == id).firstOrNull;
    });
  }

  @override
  void onScan(Scan scan) {
    if (blocked) return;
    final code = scan.code.trim();
    switch (_stage) {
      case MergeStage.place:
        guard(() => _scanPlace(code.toUpperCase()));
      case MergeStage.order:
        guard(() async => _scanOrder(code.toUpperCase()));
      case MergeStage.parcel:
        guard(() => _scanParcel(code));
    }
  }

  Future<void> _scanPlace(String code) async {
    final rows = (await _get('/v1/locations', {'code': code}))['rows'] as List;
    if (rows.isEmpty) return fail(t('pick.unknown_place', {'code': code}));
    _placeId = (rows.first as Map<String, dynamic>)['location_id'] as int;
    _placeCode = code;
    await _load();
    if (_rows.isEmpty) return warn(t('merge.nothing', {'place': code}));
    ok();
  }

  void _scanOrder(String code) {
    final o = _rows.where((x) =>
        '${x['erp_doc_no']}'.toUpperCase() == code ||
        _parts(x).any((p) => '${p['cart_code'] ?? ''}'.toUpperCase() == code)).firstOrNull;
    if (o == null) return fail(t('merge.not_here', {'code': code, 'place': _placeCode}));
    _choose(o);
  }

  void _choose(Map<String, dynamic> o) {
    setState(() => _order = o);
    if (o['ready'] == true) {
      ok();
    } else {
      warn(t('merge.wait_parts'));
    }
  }

  /// An open parcel of the order (or the shared parcel of its shipment), or a new label: a new parcel of the
  /// shipment when it merges into shared parcels, otherwise of the order.
  Future<void> _scanParcel(String code) async {
    if (!_ssccRe.hasMatch(code)) return fail(t('pick.not_sscc', {'code': code}));
    final o = _order!;
    int parcelId;
    try {
      parcelId = (await _get('/v1/parcels/$code'))['parcel_id'] as int;
    } on ApiException catch (e) {
      if (e.status != 404) rethrow;
      final shared = o['merge_level'] == 'parcel' && o['shipment_id'] != null;
      final r = await run(WorkStep('open_parcel', {
        if (shared) 'shipment_id': o['shipment_id'] else 'order_id': o['order_id'],
        'sscc': code,
      }));
      if (r == null) return;
      parcelId = r['parcel_id'] as int;
    }
    await _send(WorkStep('merge_order', {'order_id': o['order_id'], 'parcel_id': parcelId}));
  }

  Future<void> _send(WorkStep step) async {
    final r = await run(step);
    if (r == null || !mounted) return;
    final doc = '${_order?['erp_doc_no'] ?? ''}';
    _order = null;
    await _load();
    if (mounted) ok(t('merge.done', {'doc': doc}));
  }

  @override
  Future<void> retry() async {
    final step = pending;
    if (step != null) await guard(() => _send(step));
  }

  /// "A part is not here yet" or the order changed: show the parts as they are now.
  @override
  Future<void> onRejected(ApiException e) async {
    if (e.code == 'parts_missing' || e.code == 'nothing_to_merge' || e.code == 'bad_parcel') {
      try {
        await _load();
      } catch (_) {}
    }
  }

  ScanBar _scanBar() => switch (_stage) {
        MergeStage.place =>
          ScanBar(prompt: t('merge.scan_place'), kind: ScanKind.location, title: t('merge.scan_place')),
        MergeStage.order =>
          ScanBar(prompt: t('merge.scan_order'), kind: ScanKind.package, title: t('merge.scan_order')),
        MergeStage.parcel =>
          ScanBar(prompt: t('merge.scan_parcel'), kind: ScanKind.package, title: t('merge.scan_parcel')),
      };

  @override
  Widget build(BuildContext context) {
    final o = _order;
    return WorkScaffold(
      title: t('merge.title'),
      docNo: _placeCode,
      busy: busy,
      error: error,
      messages: messages(Theme.of(context)),
      scanBar: _scanBar(),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          if (o != null) ...[
            _orderCard(o, selected: true),
            for (final p in _parts(o)) checkLine(p['ready'] == true, _partText(p)),
            Align(
              alignment: Alignment.centerLeft,
              child: TextButton.icon(
                key: const Key('merge.other'),
                onPressed: blocked ? null : () => setState(() => _order = null),
                icon: const Icon(Icons.arrow_back),
                label: Text(t('merge.other_order')),
              ),
            ),
          ] else if (_placeId != null)
            for (final x in _rows) _orderCard(x),
        ],
      ),
    );
  }

  String _partText(Map<String, dynamic> p) => [
        t('merge.part', {'n': p['part_no'] ?? '–'}),
        if (p['cart_code'] != null) '${p['cart_code']}',
        t(p['ready'] == true ? 'merge.part_ready' : 'merge.part_wait'),
      ].join(' · ');

  Widget _orderCard(Map<String, dynamic> o, {bool selected = false}) {
    final c = context.stowColors;
    final parts = _parts(o);
    final ready = parts.where((p) => p['ready'] == true).length;
    return ListCard(
      key: Key('merge.order.${o['order_id']}'),
      onTap: selected || blocked ? null : () => _choose(o),
      trailing: Icon(o['ready'] == true ? Icons.check_circle : Icons.hourglass_top,
          size: 36, color: o['ready'] == true ? c.done : Theme.of(context).colorScheme.onSurfaceVariant),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('${o['erp_doc_no']}', style: monoStyle(context, 24, selected ? c.package : c.locationText)),
        Text(t('merge.parts', {'ready': ready, 'n': parts.length}), style: const TextStyle(fontSize: 16)),
        if (o['customer_ref'] != null) Text('${o['customer_ref']}', style: const TextStyle(fontSize: 15)),
      ]),
    );
  }
}
