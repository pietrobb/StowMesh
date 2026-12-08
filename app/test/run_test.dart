import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';

import 'fake_server.dart';
import 'pick_test.dart' show scan;

const _runCommands = ['take_next_run', 'leave_run', 'pick', 'pick_later', 'pick_short', 'open_parcel', 'close_parcel'];

/// Logged-in app on the "My run" screen.
Future<(FakeServer, ScanHub)> openRun(WidgetTester tester, FakeServer server) async {
  server.userCommands = _runCommands;
  final session = newSession(server);
  final scanner = ScanHub();
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: scanner));
  await tester.pumpAndSettle();
  expect(find.byKey(const Key('menu.run.badge')), findsOneWidget);         // one run waits
  await tester.tap(find.byKey(const Key('menu.run')));
  await tester.pumpAndSettle();
  return (server, scanner);
}

void main() {
  testWidgets('my run: take the next run, stops in order with the slot, pick the slot, run done', (tester) async {
    final fake = FakeServer()..askAfterPick = null;
    fake.pickRows.add({
      'task_id': 8, 'order_id': 3, 'erp_doc_no': 'VY-001', 'item_id': 41, 'sku': 'FIL-200',
      'item_name': 'Olejový filter', 'uom': 'ks', 'location_id': 102, 'place_code': 'B-05-01',
      'location_code': 'B-05-01', 'qty_to_pick': '1.000', 'later_at': null,
    });
    final (server, hub) = await openRun(tester, fake);
    expect(find.text('Nemáš žiadnu jazdu'), findsOneWidget);

    await tester.tap(find.byKey(const Key('run.take')));
    await tester.pumpAndSettle();
    expect(server.sent('take_next_run').single.keys, isNot(contains('warehouse_id')));
    expect(find.text('Jazda 12'), findsOneWidget);
    expect(find.text('vozík s priehradkami · 43 m'), findsOneWidget);
    expect(find.text('1 priehradka'), findsOneWidget);
    expect(find.text('2 zastávky'), findsOneWidget);
    final a = tester.getTopLeft(find.byKey(const Key('run.stop.7'))).dy;
    final b = tester.getTopLeft(find.byKey(const Key('run.stop.8'))).dy;
    expect(a, lessThan(b));                                                   // A-01-02 before B-05-01
    expect(find.text('do priehradky 1'), findsNWidgets(2));

    await tester.tap(find.byKey(const Key('run.pick')));
    await tester.pumpAndSettle();
    expect(server.lastPickQuery, {'order_id': '3', 'run_id': '12'});         // only the stops of this run
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pumpAndSettle();
    expect(find.text('B-05-01'), findsWidgets);

    await tester.tap(find.byType(BackButton));   // pageBack() looks for the English tooltip                                                  // back to the run in the middle
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('run.stop.7')), findsNothing);
    expect(find.text('1 zastávka'), findsOneWidget);
    expect(find.text('000000000000000123'), findsOneWidget);                  // the slot has its parcel

    server.pickRows.clear();                                                  // the rest picked elsewhere
    await tester.tap(find.byKey(const Key('run.pick')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('pick.to_list')));
    await tester.pumpAndSettle();
    expect(find.text('Nemáš žiadnu jazdu'), findsOneWidget);                  // run done
    await tester.tap(find.byKey(const Key('run.take')));
    await tester.pumpAndSettle();
    expect(find.text('Teraz nečaká žiadna jazda'), findsOneWidget);
  });

  testWidgets('batch run: cart, collect the sum of two orders, sort into the parcel of each order', (tester) async {
    final fake = FakeServer()..batchRun = true;
    fake.pickRows = [
      {'task_id': 7, 'order_id': 3, 'erp_doc_no': 'VY-001', 'item_id': 40, 'sku': 'BRZ-100',
       'item_name': 'Brzdové platničky', 'uom': 'ks', 'location_id': 101, 'place_code': 'A-01-02',
       'qty_to_pick': '2.000', 'slot_no': 1},
      {'task_id': 9, 'order_id': 4, 'erp_doc_no': 'VY-002', 'item_id': 40, 'sku': 'BRZ-100',
       'item_name': 'Brzdové platničky', 'uom': 'ks', 'location_id': 101, 'place_code': 'A-01-02',
       'qty_to_pick': '1.000', 'slot_no': 2},
    ];
    fake.parcels['000000000000000123'] = {'parcel_id': 50, 'sscc': '000000000000000123', 'outbound_order_id': 3,
                                          'status': 'open'};
    final (server, hub) = await openRun(tester, fake);
    server.userCommands = [..._runCommands, 'start_run', 'collect_stop', 'sort_item'];
    await tester.tap(find.byKey(const Key('run.take')));
    await tester.pumpAndSettle();
    expect(find.text('spoločný zber a triedenie · 20 m'), findsOneWidget);
    await tester.tap(find.byKey(const Key('run.cart_open')));
    await tester.pumpAndSettle();

    await scan(tester, hub, 'voz-01');
    expect(server.sent('start_run').single['cart_code'], 'VOZ-01');
    expect(find.text('1 zastávka'), findsOneWidget);                          // place × item, 2 + 1 together
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await tester.tap(find.byKey(const Key('cart.collect')));
    await tester.pumpAndSettle();
    final c = server.sent('collect_stop').single;
    expect([c['item_id'], c['location_id'], c['qty']], [40, 101, '3']);
    expect(find.text('Na vozíku'), findsOneWidget);

    await scan(tester, hub, '8580000000001');                                // order 3 has a parcel, order 4 not yet
    await scan(tester, hub, '000000000000000123');
    expect(server.sent('sort_item').single['parcel_id'], 50);
    expect(find.text('Roztriedené do priehradky 1'), findsOneWidget);

    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, '000000000000000130');                           // new label: the only order without one
    expect(server.sent('open_parcel').single['order_id'], 4);
    expect(server.sent('sort_item').last['qty'], '1');
    expect(find.text('Vozík roztriedený'), findsOneWidget);                   // back on My run
    expect(find.text('Nemáš žiadnu jazdu'), findsOneWidget);
  });

  testWidgets('merge part: collect onto the cart, leave it at the merge place, merge the order into a parcel',
      (tester) async {
    final fake = FakeServer()
      ..batchRun = true
      ..mergeRun = true
      ..mergeOrders = [
        {'order_id': 3, 'erp_doc_no': 'VY-001', 'customer_ref': 'K1', 'shipment_id': null, 'merge_level': null,
         'merge_location_id': 107, 'merge_code': 'EXPED', 'parcels': [],
         'parts': [
           {'run_id': 12, 'part_no': 1, 'status': 'in_progress', 'cart_code': 'VOZ-01', 'ready': false},
           {'run_id': 13, 'part_no': 2, 'status': 'in_progress', 'cart_code': 'VOZ-02', 'ready': false},
         ]},
      ];
    final (server, hub) = await openRun(tester, fake);
    server.userCommands = [..._runCommands, 'start_run', 'collect_stop', 'drop_cart', 'merge_order'];
    await tester.tap(find.byKey(const Key('run.take')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('run.cart_open')));
    await tester.pumpAndSettle();
    await scan(tester, hub, 'voz-01');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await tester.tap(find.byKey(const Key('cart.collect')));
    await tester.pumpAndSettle();
    expect(find.text('Na vozíku'), findsOneWidget);                           // next: the merge place
    expect(find.text('EXPED'), findsWidgets);

    await scan(tester, hub, 'B-05-01');                                       // not the merge place
    expect(find.text('Vozík patrí na iné miesto'), findsOneWidget);
    await scan(tester, hub, 'EXPED');
    expect(server.sent('drop_cart').last['location_id'], 107);
    expect(find.text('Vozík odložený na mieste spojenia'), findsOneWidget);   // back on My run
    expect(find.text('Nemáš žiadnu jazdu'), findsOneWidget);

    await tester.tap(find.byType(BackButton));   // pageBack() looks for the English tooltip                                                  // home: the merge place waits
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('menu.merge.badge')), findsOneWidget);
    await tester.tap(find.byKey(const Key('menu.merge')));
    await tester.pumpAndSettle();
    await scan(tester, hub, 'exped');
    expect(find.text('VY-001'), findsOneWidget);
    expect(find.text('Časti 1 z 2 sú tu'), findsOneWidget);

    await scan(tester, hub, 'voz-01');                                        // the cart picks the order
    expect(find.text('Počkaj, kým budú tu všetky časti'), findsOneWidget);
    expect(find.text('Časť 2 · VOZ-02 · ešte sa zbiera'), findsOneWidget);
    await scan(tester, hub, '000000000000000140');                            // new label: a parcel of the order
    expect(server.sent('open_parcel').single['order_id'], 3);
    expect(find.text('Niektorá časť výdajky ešte nie je na mieste spojenia'), findsOneWidget);
    expect(server.mergeOrders, hasLength(1));

    (server.mergeOrders.single['parts'] as List)[1]['ready'] = true;          // the second cart arrives
    await scan(tester, hub, '000000000000000140');
    expect(server.sent('merge_order').last, containsPair('parcel_id', 50));
    expect(server.sent('open_parcel'), hasLength(1));
    expect(find.text('VY-001 spojená do balíka'), findsOneWidget);
    expect(server.mergeOrders, isEmpty);                                      // the order is picked
    expect(find.byKey(const Key('merge.order.3')), findsNothing);
  });

  testWidgets('my run: leave the run after a question', (tester) async {
    final (server, _) = await openRun(tester, FakeServer());
    await tester.tap(find.byKey(const Key('run.take')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('run.leave')));
    await tester.pumpAndSettle();
    expect(find.textContaining('Pustiť túto jazdu?'), findsOneWidget);
    await tester.tap(find.byKey(const Key('ask.yes')));
    await tester.pumpAndSettle();
    expect(server.sent('leave_run').single['run_id'], 12);
    expect(find.text('Nemáš žiadnu jazdu'), findsOneWidget);
    expect(find.text('Jazdu si pustil'), findsOneWidget);
  });
}
