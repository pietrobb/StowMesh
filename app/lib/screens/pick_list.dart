import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../strings.dart';
import '../theme/stow_theme.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';
import '../theme/activity.dart';
import 'pick_order.dart';

/// One place of a picking task (row of GET /v1/work/pick), in the order of the walk through the warehouse.
class PickRow {
  const PickRow({
    required this.taskId,
    required this.orderId,
    required this.docNo,
    required this.sku,
    required this.itemName,
    required this.uom,
    required this.placeCode,
    required this.locationCode,
    required this.qty,
    required this.later,
    this.itemId = 0,
    this.locationId = 0,
  });

  final int taskId;
  final int orderId;
  final int itemId;
  final int locationId;
  final String docNo;
  final String sku;
  final String itemName;
  final String uom;
  final String placeCode;
  final String locationCode;
  final String qty;
  final bool later;

  static PickRow fromJson(Map<String, dynamic> j) => PickRow(
        taskId: j['task_id'] as int,
        orderId: j['order_id'] as int,
        docNo: '${j['erp_doc_no'] ?? j['order_id']}',
        sku: '${j['sku']}',
        itemName: '${j['item_name'] ?? ''}',
        uom: '${j['uom'] ?? ''}',
        placeCode: '${j['place_code'] ?? j['location_code'] ?? ''}',
        locationCode: '${j['location_code'] ?? ''}',
        qty: formatQty('${j['qty_to_pick']}'),
        later: j['later_at'] != null,
        itemId: j['item_id'] as int? ?? 0,
        locationId: j['location_id'] as int? ?? 0,
      );
}

/// What to pick: open tasks of released orders, my started work first.
class PickListScreen extends StatefulWidget {
  const PickListScreen({super.key});

  @override
  State<PickListScreen> createState() => _PickListScreenState();
}

class _PickListScreenState extends State<PickListScreen> {
  List<PickRow>? _rows;
  String? _error;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_rows == null && _error == null) _load();
  }

  Future<void> _load() async {
    final t = App.of(context).t;
    try {
      final r = await withSession(context, (s) => s.api!.get('/v1/work/pick', token: s.token));
      if (!mounted) return;
      setState(() {
        _rows = [for (final x in r['rows'] as List) PickRow.fromJson(x as Map<String, dynamic>)];
        _error = null;
      });
    } catch (e) {
      if (mounted) setState(() => _error = errorText(t, e));
    }
  }

  @override
  Widget build(BuildContext context) {
    final t = App.of(context).t;
    final rows = _rows;
    Widget body;
    FilledButton? primary;
    if (_error != null && rows == null) {
      body = ListView(padding: const EdgeInsets.all(16), children: [
        EmptyState(icon: Icons.wifi_off, title: _error!),
      ]);
      primary = FilledButton.icon(onPressed: _load, icon: const Icon(Icons.refresh), label: Text(t('common.retry')));
    } else if (rows == null) {
      body = const SizedBox.shrink();
    } else if (rows.isEmpty) {
      body = RefreshIndicator(
        onRefresh: _load,
        child: ListView(physics: const AlwaysScrollableScrollPhysics(), padding: const EdgeInsets.all(16), children: [
          EmptyState(icon: Icons.shopping_basket_outlined, title: t('pick.empty'), text: t('pick.empty_hint')),
        ]),
      );
      primary = FilledButton.icon(
          onPressed: _load, icon: const Icon(Icons.refresh), label: Text(t('common.refresh').toUpperCase()));
    } else {
      final docs = {for (final r in rows) r.orderId}.length;
      body = RefreshIndicator(
        onRefresh: _load,
        child: ListView(
          physics: const AlwaysScrollableScrollPhysics(),
          padding: const EdgeInsets.all(16),
          children: [
            ListHeader('${t.n('home.pick', rows.length)} · ${t.n('pick.docs', docs)}'),
            for (final r in rows) _tile(context, t, r),
          ],
        ),
      );
    }
    return Scaffold(
      appBar: AppBar(
        title: Text(t('pick.title')),
        actions: [IconButton(tooltip: t('common.refresh'), icon: const Icon(Icons.refresh), onPressed: _load)],
        bottom: PreferredSize(
          preferredSize: const Size.fromHeight(StowSizes.progressBar),
          child: rows == null && _error == null ? const LinearProgressIndicator() : const SizedBox(height: StowSizes.progressBar),
        ),
      ),
      body: body,
      bottomNavigationBar: primary == null
          ? null
          : SafeArea(child: Padding(padding: const EdgeInsets.all(16), child: primary)),
    );
  }

  Widget _tile(BuildContext context, T t, PickRow r) {
    final muted = Theme.of(context).colorScheme.onSurfaceVariant;
    final c = context.stowColors;
    return ListCard(
      key: Key('pick.${r.taskId}.${r.locationCode}'),
      onTap: () async {
        await Navigator.push(
            context, stowRoute(context, (_) => PickOrderScreen(orderId: r.orderId, docNo: r.docNo)));
        if (mounted) _load();
      },
      trailing: QtyHero(r.qty, r.uom, size: 34),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          Flexible(child: Text(r.placeCode, style: monoStyle(context, 26, context.stowColors.locationText))),
          if (r.later) ...[
            const SizedBox(width: 8),
            Icon(Icons.schedule, size: 18, color: c.warn),
            Text(' ${t('pick.later')}', style: TextStyle(fontSize: 14, fontWeight: FontWeight.w700, color: c.warn)),
          ],
        ]),
        Text.rich(
          TextSpan(children: [
            TextSpan(text: r.sku, style: monoStyle(context, 17, context.stowColors.articleText)),
            TextSpan(text: '  ${r.itemName}'),
          ]),
          maxLines: 2,
          overflow: TextOverflow.ellipsis,
          style: const TextStyle(fontSize: 16),
        ),
        Text(r.docNo, style: TextStyle(fontSize: 14, color: muted)),
      ]),
    );
  }
}
