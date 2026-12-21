import 'package:flutter_test/flutter_test.dart';

import '../test/fake_server.dart';
import '../test/putaway_test.dart' show message, scan;
import '../test/tag_store_test.dart' show openTagStore;

/// Review v19 — Bulk move (Hromadný presun, app/lib/screens/tag_store.dart:100-128). Scanning an item code at the place
/// moves the whole free quantity of one stock row with no count asked: the oldest ramp row of the item, or — when
/// nothing of it is on the ramp — the row on the only shelf where it lies. Fine for one tagged bucket in the workshop,
/// wrong in a warehouse with maker's EAN and quantities (warehouse A): one scan moves a whole receipt row or a whole
/// shelf. Each test fails while the finding exists.
void main() {
  testWidgets('V19 one scan of an EAN at the place moves one piece or asks the count, not the whole ramp row',
      (tester) async {
    final (server, hub) = await openTagStore(tester);
    await scan(tester, hub, 'A-01-03');                       // the place once
    await scan(tester, hub, '8580000000001');                 // BRZ-100: 10 lie on the ramp (stock 201)
    final moved = server.sent('putaway').map((s) => s['qty']).toList();
    expect(moved, isEmpty, reason: 'one scan moved $moved ks without a count; the screen says "${message(tester)}"');
  });

  testWidgets('V19 an EAN scanned at the place does not move the item off another shelf', (tester) async {
    final (server, hub) = await openTagStore(tester);
    server.stock
      ..removeWhere((s) => s['item_id'] == 41)                 // nothing of FIL-200 on the ramp
      ..add(FakeServer.stockRow(206, 41, 'A-01-02', 'A-01-02', '4.000'));   // 4 lie on the shelf A-01-02
    await scan(tester, hub, 'A-01-03');
    await scan(tester, hub, '8580000000099');                 // the worker only checks what the item is
    final moved = [for (final s in server.sent('putaway')) (s['stock_id'], s['qty'])];
    expect(moved, isEmpty, reason: 'the whole shelf A-01-02 was moved to A-01-03 by one scan: $moved');
  });
}
