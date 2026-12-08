import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../scan.dart';
import '../shelf_check.dart';
import '../widgets/scan_bar.dart';
import '../theme/stow_theme.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';
import '../theme/activity.dart';
import 'shelf_photo.dart';

/// Shelf check: after the place, the camera reads all codes on the shelf at once (or the scanner one by one) and
/// the app shows what is recorded there and not seen, what is seen and recorded elsewhere, and unknown codes.
/// Only a check — nothing is written.
class ShelfCheckScreen extends StatefulWidget {
  const ShelfCheckScreen({super.key});

  @override
  State<ShelfCheckScreen> createState() => _ShelfCheckScreenState();
}

class _ShelfCheckScreenState extends State<ShelfCheckScreen> with ScanListener, WorkSteps {
  String? _place;
  List<PlaceStock> _stock = const [];
  final _codes = <String>{};
  final _otherPlaces = <String>{};
  final _items = <String, List<ItemRef>>{};
  ShelfCheck? _result;

  Future<Map<String, dynamic>> _get(String path, Map<String, Object?> query) =>
      withSession(context, (s) => s.api!.get(path, token: s.token, query: query));

  @override
  Future<void> retry() async {}

  @override
  void onScan(Scan scan) {
    if (busy) return;
    final code = scan.code.trim();
    if (_place == null) {
      guard(() => _scanPlace(code.toUpperCase()));
    } else {
      guard(() => _add({code}));
    }
  }

  Future<void> _scanPlace(String code) async {
    final r = await _get('/v1/locations', {'code': code});
    final loc = (r['rows'] as List).cast<Map<String, dynamic>>().where((l) => l['kind'] != 'tag').firstOrNull;
    if (loc == null) return fail(t('pick.unknown_place', {'code': code}));
    final s = await _get('/v1/stock', {'location_code': code, 'limit': 500});
    _stock = [
      for (final x in (s['rows'] as List).cast<Map<String, dynamic>>())
        PlaceStock(x['item_id'] as int, '${x['sku']}', x['location_kind'] == 'tag' ? x['location_code'] as String : null),
    ];
    _place = code;
    _clear();
    ok();
  }

  void _clear() {
    _codes.clear();
    _otherPlaces.clear();
    _result = null;
  }

  Future<void> _photo() async {
    final codes = await Navigator.push<Set<String>>(
        context, stowRoute(context, (_) => const ShelfPhotoScreen()));
    if (codes != null && codes.isNotEmpty && mounted) await guard(() => _add(codes));
  }

  Future<void> _add(Set<String> raw) async {
    // the photo also catches the place's own label (and maybe a neighbour's) — those are not goods
    final fresh = {
      for (final c in raw)
        if (c.toUpperCase() != _place) tagRe.hasMatch(c.toUpperCase()) ? c.toUpperCase() : c
    }.difference(_codes).difference(_otherPlaces);
    final lookup = fresh.where((c) => !tagRe.hasMatch(c) && !_items.containsKey(c)).toList();
    final found = await Future.wait(lookup.map((c) => _get('/v1/items', {'code': c})));
    for (var i = 0; i < lookup.length; i++) {
      _items[lookup[i]] = [
        for (final x in (found[i]['rows'] as List).cast<Map<String, dynamic>>())
          ItemRef(x['item_id'] as int, '${x['sku']}'),
      ];
    }
    final noItem = fresh.where((c) => !tagRe.hasMatch(c) && _items[c]!.isEmpty).toList();
    final places = await Future.wait(noItem.map((c) => _get('/v1/locations', {'code': c.toUpperCase()})));
    for (var i = 0; i < noItem.length; i++) {
      if ((places[i]['rows'] as List).cast<Map<String, dynamic>>().any((l) => l['kind'] != 'tag')) {
        fresh.remove(noItem[i]);
        _otherPlaces.add(noItem[i]);
      }
    }
    _codes.addAll(fresh);
    _result = compareShelf(_stock, _codes, _items);
    ok();
  }

  void _otherPlace() => setState(() {
        _place = null;
        _stock = const [];
        _clear();
      });

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final c = context.stowColors;
    final r = _result;
    final place = _place;
    return WorkScaffold(
      title: t('shelf.title'),
      busy: busy,
      error: error,
      messages: messages(theme),
      scanBar: place == null
          ? ScanBar(prompt: t('shelf.scan_place'), kind: ScanKind.location, title: t('shelf.l.place'))
          : ScanBar(
              prompt: t('shelf.scan_codes'),
              kind: ScanKind.article,
              icon: Icons.photo_camera,
              label: t('scan.l.photo'),
              title: '',
              hint: t('shelf.hint_codes')),
      strip: r == null ? null : _summary(r),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          if (place != null && r == null)
            TaskCard(children: [
              FieldLabel(t('shelf.l.place')),
              Text(place, key: const Key('shelf.place'),
                  style: context.stowText.locationHero.copyWith(color: c.locationText)),
              const SizedBox(height: 12),
              Row(crossAxisAlignment: CrossAxisAlignment.baseline, textBaseline: TextBaseline.alphabetic, children: [
                Text('${_stock.length}', key: const Key('shelf.rows'),
                    style: const TextStyle(fontSize: 40, fontWeight: FontWeight.w900)),
                const SizedBox(width: 8),
                Expanded(child: Text(t('shelf.rows'), style: const TextStyle(fontSize: 18))),
              ]),
            ]),
          if (place != null && r != null) ...[
            Row(children: [
              Text(place, key: const Key('shelf.place'), style: monoStyle(context, 28, c.locationText)),
              const SizedBox(width: 12),
              Expanded(
                child: Text(t('shelf.codes', {'n': _codes.length}),
                    key: const Key('shelf.codes'), textAlign: TextAlign.end, style: const TextStyle(fontSize: 16)),
              ),
            ]),
            const SizedBox(height: 10),
            if (r.clean)
              Card(
                key: const Key('shelf.clean'),
                color: c.doneBlock,
                child: Padding(
                  padding: const EdgeInsets.all(20),
                  child: Row(children: [
                    const Icon(Icons.check_circle, size: 56, color: Colors.white),
                    const SizedBox(width: 14),
                    Expanded(
                      child: Text(t('shelf.clean'),
                          style: const TextStyle(fontSize: 28, fontWeight: FontWeight.w900, color: Colors.white)),
                    ),
                  ]),
                ),
              ),
            _section('missing', t('shelf.missing'), Icons.cancel, c.error, c.errorBlock, Colors.white,
                [for (final l in r.missing) '$l']),
            _section('extra', t('shelf.extra'), Icons.add_circle, c.warn, c.warnContainer, c.onWarnContainer,
                [for (final l in r.extra) '$l']),
            _section('unknown', t('shelf.unknown'), Icons.help, theme.colorScheme.outline,
                theme.colorScheme.surfaceContainerHigh, theme.colorScheme.onSurface, r.unknown),
            _section('ok', t('shelf.ok'), Icons.check_circle, c.done, c.doneContainer, c.onDoneContainer,
                [for (final l in r.ok) '$l']),
            if (_otherPlaces.isNotEmpty)
              Padding(
                padding: const EdgeInsets.only(top: 12),
                child: Text(t('shelf.other_places', {'codes': (_otherPlaces.toList()..sort()).join(', ')}),
                    key: const Key('shelf.other_places'), style: theme.textTheme.bodyMedium),
              ),
          ],
          const SizedBox(height: 14),
          Container(
            padding: const EdgeInsets.all(14),
            decoration: BoxDecoration(
              color: theme.colorScheme.surfaceContainer,
              borderRadius: BorderRadius.circular(14),
              border: Border.all(color: c.disabled, width: 2),
            ),
            child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
              const Icon(Icons.info_outline),
              const SizedBox(width: 12),
              Expanded(child: Text(t('shelf.note'), style: const TextStyle(fontSize: 16, height: 1.45))),
            ]),
          ),
        ],
      ),
      secondary: [
        if (r != null)
          OutlinedButton.icon(
            key: const Key('shelf.clear'),
            onPressed: busy ? null : () => setState(_clear),
            icon: const Icon(Icons.restart_alt),
            label: Text(t('shelf.clear')),
          ),
        if (place != null)
          OutlinedButton.icon(
            key: const Key('shelf.other_place'),
            onPressed: busy ? null : _otherPlace,
            icon: const Icon(Icons.shelves),
            label: Text(t('shelf.other_place')),
          ),
      ],
      primary: place != null
          ? FilledButton.icon(
              key: const Key('shelf.photo'),
              onPressed: busy ? null : _photo,
              icon: const Icon(Icons.photo_camera),
              label: Text(t('shelf.photo').toUpperCase()),
            )
          : null,
    );
  }

  /// Four numbers under the header: missing, extra, unknown, fine.
  Widget _summary(ShelfCheck r) {
    final c = context.stowColors;
    final cs = Theme.of(context).colorScheme;
    Widget cell(int n, String label, Color color, Color text) => Expanded(
          child: Container(
            padding: const EdgeInsets.symmetric(vertical: 8),
            decoration: BoxDecoration(border: Border(bottom: BorderSide(color: color, width: 6))),
            child: Column(children: [
              Text('$n', style: TextStyle(fontSize: 30, fontWeight: FontWeight.w900, color: text)),
              Text(label, style: const TextStyle(fontSize: 13, fontWeight: FontWeight.w700)),
            ]),
          ),
        );
    String word(String key) => t(key).split(' ').first;
    return Material(
      color: cs.surfaceContainerLowest,
      child: Row(children: [
        cell(r.missing.length, word('shelf.missing'), c.error, c.error),
        cell(r.extra.length, word('shelf.extra'), c.warn, c.warn),
        cell(r.unknown.length, word('shelf.unknown'), cs.outline, cs.onSurfaceVariant),
        cell(r.ok.length, t('shelf.ok'), c.done, c.done),
      ]),
    );
  }

  Widget _section(String id, String title, IconData icon, Color border, Color head, Color onHead, List<String> lines) {
    if (lines.isEmpty) return const SizedBox.shrink();
    return Padding(
      padding: const EdgeInsets.only(top: 10),
      child: Container(
        decoration: BoxDecoration(
          color: Theme.of(context).colorScheme.surfaceContainerLowest,
          border: Border.all(color: border, width: 3),
          borderRadius: BorderRadius.circular(14),
        ),
        clipBehavior: Clip.antiAlias,
        child: Column(
          key: Key('shelf.$id'),
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Container(
              color: head,
              padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
              child: Row(children: [
                Icon(icon, size: 26, color: onHead == Colors.white ? Colors.white : border),
                const SizedBox(width: 8),
                Expanded(
                  child: Text('$title (${lines.length})',
                      style: TextStyle(fontSize: 17, fontWeight: FontWeight.w800, color: onHead)),
                ),
              ]),
            ),
            for (final l in lines)
              Padding(
                padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                child: Text(l, style: monoStyle(context, 18)),
              ),
          ],
        ),
      ),
    );
  }
}
