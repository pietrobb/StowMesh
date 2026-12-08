import 'widgets/work_steps.dart';

/// A row of stock at the checked place: an item lying loose, or an item in a tag.
class PlaceStock {
  const PlaceStock(this.itemId, this.sku, [this.tagCode]);

  final int itemId;
  final String sku;
  final String? tagCode;
}

/// An item a scanned code belongs to.
class ItemRef {
  const ItemRef(this.itemId, this.sku);

  final int itemId;
  final String sku;
}

/// One line of the result: a tag (code = tag) or an item (code = what was scanned, or the SKU when missing).
class ShelfLine {
  const ShelfLine(this.code, this.sku, {this.isTag = false});

  final String code;
  final String? sku;
  final bool isTag;

  @override
  String toString() => isTag ? '$code${sku == null ? '' : ' ($sku)'}' : (sku ?? code);
}

/// What the codes on the shelf say against the system.
class ShelfCheck {
  const ShelfCheck(this.ok, this.missing, this.extra, this.unknown);

  final List<ShelfLine> ok; // seen and recorded here
  final List<ShelfLine> missing; // recorded here, not seen
  final List<ShelfLine> extra; // seen, recorded elsewhere (or nowhere)
  final List<String> unknown; // codes that are neither a tag nor an item

  bool get clean => missing.isEmpty && extra.isEmpty && unknown.isEmpty;
}

/// Compares the codes read from the shelf with the stock of the place. Only labels are compared, not quantities:
/// a tag is checked by its own code, a loose item by any of its codes (an item in a tag needs only the tag).
/// [items] maps each scanned non-tag code to the items it belongs to (empty = unknown code).
ShelfCheck compareShelf(List<PlaceStock> stock, Set<String> codes, Map<String, List<ItemRef>> items) {
  final tags = <String, PlaceStock>{for (final s in stock) if (s.tagCode != null) s.tagCode!: s};
  final loose = <int, String>{for (final s in stock) if (s.tagCode == null) s.itemId: s.sku};
  final here = <int>{for (final s in stock) s.itemId};
  final ok = <ShelfLine>[], extra = <ShelfLine>[], unknown = <String>[];
  final seenItems = <int>{};

  for (final code in codes.toList()..sort()) {
    if (tagRe.hasMatch(code)) {
      final s = tags[code];
      if (s != null) {
        ok.add(ShelfLine(code, s.sku, isTag: true));
      } else {
        extra.add(ShelfLine(code, null, isTag: true));
      }
      continue;
    }
    final refs = items[code] ?? const <ItemRef>[];
    if (refs.isEmpty) {
      unknown.add(code);
      continue;
    }
    final mine = refs.where((r) => here.contains(r.itemId)).toList();
    if (mine.isEmpty) {
      extra.add(ShelfLine(code, refs.first.sku));
    } else if (seenItems.add(mine.first.itemId)) {
      ok.add(ShelfLine(code, mine.first.sku)); // two codes of one item (EAN + SKU) count once
    }
  }
  final missing = <ShelfLine>[
    for (final e in loose.entries)
      if (!seenItems.contains(e.key)) ShelfLine(e.value, e.value),
    for (final e in tags.entries)
      if (!codes.contains(e.key)) ShelfLine(e.key, e.value.sku, isTag: true),
  ];
  return ShelfCheck(ok, missing, extra, unknown);
}
