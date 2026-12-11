import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/widgets/scan_bar.dart';
import 'package:stowmesh_scanner/steps.dart';

import 'fake_server.dart';

/// Logged-in app on the pick screen of order VY-001.
Future<(FakeServer, ScanHub)> openOrder(WidgetTester tester, [FakeServer? fake]) async {
  final server = fake ?? FakeServer();
  final session = newSession(server);
  final scanner = ScanHub();
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: scanner));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.pick')));
  await tester.pumpAndSettle();
  await tester.tap(find.text('A-01-02'));
  await tester.pumpAndSettle();
  return (server, scanner);
}

Future<void> scan(WidgetTester tester, ScanHub hub, String code, [ScanSource source = ScanSource.device]) async {
  hub.add(Scan(code, source));
  await tester.pumpAndSettle();
}

String prompt(WidgetTester tester) => tester.widget<ScanBar>(find.byType(ScanBar)).prompt;

void main() {
  test('step ids are random UUIDs', () {
    final a = newStepId();
    expect(RegExp(r'^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$').hasMatch(a), isTrue);
    expect(newStepId(), isNot(a));
  });

  test('scanner prefix and control characters are not part of the code', () {
    expect(cleanScan(']E08580000000001'), '8580000000001');
    expect(cleanScan(' ]C0A-01-02\r\n'), 'A-01-02');
    expect(cleanScan(']C1010858000123456\x1d10LOT'), '01085800012345610LOT');
    expect(cleanScan('A-01-02]C0'), 'A-01-02]C0');
  });

  testWidgets('pick: place and item scanned with a symbology prefix are accepted', (tester) async {
    final (server, hub) = await openOrder(tester);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, ']C0A-01-02\n');
    expect(prompt(tester), 'Naskenuj artikel');
    expect(find.text('Iné miesto ako v úlohe — systém to preverí'), findsNothing);
    await scan(tester, hub, ']E08580000000001');
    expect(prompt(tester), 'Skontroluj počet a potvrď');
  });

  testWidgets('keyboard scanner: keys + Enter make one scan, a focused text field keeps its keys', (tester) async {
    final hub = ScanHub()..startKeyboard();
    final got = <Scan>[];
    hub.scans.listen(got.add);
    final field = FocusNode();
    await tester.pumpWidget(MaterialApp(home: Scaffold(body: TextField(focusNode: field))));

    for (final k in [LogicalKeyboardKey.digit8, LogicalKeyboardKey.digit5, LogicalKeyboardKey.keyA]) {
      await tester.sendKeyEvent(k);
    }
    await tester.sendKeyEvent(LogicalKeyboardKey.enter);
    await tester.pump();
    expect(got.map((s) => (s.code.toUpperCase(), s.source)), [('85A', ScanSource.keyboard)]);

    field.requestFocus();
    await tester.pump();
    await tester.sendKeyEvent(LogicalKeyboardKey.digit1);
    await tester.sendKeyEvent(LogicalKeyboardKey.enter);
    await tester.pump();
    expect(got, hasLength(1));
    hub.dispose();
  });

  testWidgets('pick: parcel, place, wrong item, item, replan, question, close parcel', (tester) async {
    final fake = FakeServer()..replanFirstPick = true;
    final (server, hub) = await openOrder(tester, fake);
    expect(prompt(tester), 'Naskenuj štítok balíka');

    await scan(tester, hub, '12345');
    expect(find.text('12345 nie je štítok balíka (18 číslic)'), findsOneWidget);
    await scan(tester, hub, '000000000000000123');
    expect(server.sent('open_parcel').single['order_id'], 3);
    expect(find.text('000000000000000123'), findsOneWidget);
    expect(prompt(tester), 'Naskenuj miesto A-01-02');

    await scan(tester, hub, 'a-01-02', ScanSource.camera);
    expect(prompt(tester), 'Naskenuj artikel');
    await scan(tester, hub, '8580000000099');
    expect(find.text('Iný artikel: 8580000000099'), findsOneWidget);
    await scan(tester, hub, '8580000000001');
    expect(prompt(tester), 'Skontroluj počet a potvrď');
    expect(tester.widget<TextField>(find.byKey(const Key('pick.qty'))).controller!.text, '2');

    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pumpAndSettle();
    expect(find.text('Bol to posledný kus BRZ-100 na mieste A-01-02?'), findsOneWidget);
    await tester.tap(find.byKey(const Key('ask.yes')));
    await tester.pumpAndSettle();

    final picks = server.sent('pick').toList();
    expect(picks, hasLength(2));                                // 202 -> process_replan -> same step again
    expect(picks[0]['step_id'], picks[1]['step_id']);
    expect(server.sent('process_replan').single['request_id'], 77);
    expect(picks[1], containsPair('location_id', 101));
    expect(picks[1], containsPair('qty', '2'));
    expect(picks[1], containsPair('parcel_id', 50));
    expect(picks[1], containsPair('entry_method', 'scan'));
    expect(server.sent('answer_check').single, containsPair('ok', true));
    expect(server.picks, 1);

    expect(find.text('Doklad VY-001 je vychystaný'), findsWidgets);
    await tester.tap(find.byKey(const Key('pick.close_parcel')));
    await tester.pumpAndSettle();
    expect(server.sent('close_parcel').single['parcel_id'], 50);
    expect(find.byKey(const Key('pick.close_parcel')), findsNothing);   // back on the list
  });

  testWidgets('expired goods: the pick is refused, the task moves to a fresh lot, the scan is not sent again',
      (tester) async {
    final fake = FakeServer()
      ..expireFirstPick = true
      ..askAfterPick = null;
    final (server, hub) = await openOrder(tester, fake);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pumpAndSettle();
    expect(server.sent('pick'), hasLength(1));                  // not sent again after the replan
    expect(server.sent('process_replan').single['request_id'], 78);
    expect(find.text('Dávka na tomto mieste je po dátume spotreby'), findsOneWidget);   // the server's own text
    expect(prompt(tester), 'Naskenuj miesto B-05-01');           // the task now waits at the fresh lot
  });

  testWidgets('lost answer: retry sends the same step, the server writes it once', (tester) async {
    final fake = FakeServer()..askAfterPick = null;
    final (server, hub) = await openOrder(tester, fake);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'TG0000000018');                     // tag = place and item at once
    expect(prompt(tester), 'Skontroluj počet a potvrď');

    server.loseNextAnswer = true;
    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('work.retry')), findsOneWidget);
    await scan(tester, hub, '8580000000001');                     // scans wait until the step is answered
    expect(server.sent('pick'), hasLength(1));

    await tester.tap(find.byKey(const Key('work.retry')));
    await tester.pumpAndSettle();
    final picks = server.sent('pick').toList();
    expect(picks, hasLength(2));
    expect(picks[0]['step_id'], picks[1]['step_id']);
    expect(picks[1], containsPair('tag_code', 'TG0000000018'));
    expect(picks[1].containsKey('location_id'), isFalse);
    expect(server.picks, 1);
    expect(find.text('Doklad VY-001 je vychystaný'), findsWidgets);
  });

  testWidgets('typed item code is manual entry; not found and later', (tester) async {
    final fake = FakeServer()
      ..askAfterPick = null
      ..pickRows.add({
        'task_id': 8, 'order_id': 3, 'erp_doc_no': 'VY-001', 'item_id': 41, 'sku': 'FIL-200',
        'item_name': 'Olejový filter', 'uom': 'ks', 'location_id': 102, 'place_code': 'B-05-01',
        'location_code': 'B-05-01', 'qty_to_pick': '1.000', 'later_at': null,
      });
    final (server, hub) = await openOrder(tester, fake);
    await scan(tester, hub, '000000000000000123');

    await tester.tap(find.byKey(const Key('pick.later')));      // A-01-02 to the end, B-05-01 first
    await tester.pumpAndSettle();
    expect(server.sent('pick_later').single, containsPair('task_id', 7));
    expect(prompt(tester), 'Naskenuj miesto B-05-01');

    await tester.tap(find.byKey(const Key('pick.short')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('ask.yes')));
    await tester.pumpAndSettle();
    expect(server.sent('pick_short').single, containsPair('location_id', 102));
    expect(prompt(tester), 'Naskenuj miesto A-01-02');

    await scan(tester, hub, 'A-01-02');
    await tester.tap(find.byKey(const Key('scan.manual')));
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const Key('scan.manual.field')), 'BRZ-100');
    await tester.tap(find.byKey(const Key('scan.manual.ok')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pumpAndSettle();
    expect(server.sent('pick').single, containsPair('entry_method', 'manual'));
  });

  FakeServer twoRows() => FakeServer()
    ..askAfterPick = null
    ..pickRows.add({
      'task_id': 8, 'order_id': 3, 'erp_doc_no': 'VY-001', 'item_id': 41, 'sku': 'FIL-200',
      'item_name': 'Olejový filter', 'uom': 'ks', 'location_id': 102, 'place_code': 'B-05-01',
      'location_code': 'B-05-01', 'qty_to_pick': '1.000', 'later_at': null,
    });

  testWidgets('out of order: the place of another row switches to that row, no "later"', (tester) async {
    final (server, hub) = await openOrder(tester, twoRows());
    await scan(tester, hub, '000000000000000123');
    expect(prompt(tester), 'Naskenuj miesto A-01-02');

    await scan(tester, hub, 'B-05-01');                          // the picker is nearer to the second row
    expect(prompt(tester), 'Naskenuj artikel');
    expect(find.text('Najprv iný riadok dokladu: FIL-200'), findsOneWidget);
    expect(find.text('Iné miesto ako v úlohe — systém to preverí'), findsNothing);
    await scan(tester, hub, '8580000000099');
    expect(prompt(tester), 'Skontroluj počet a potvrď');
    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pumpAndSettle();

    final pick = server.sent('pick').single;
    expect(pick, containsPair('task_id', 8));
    expect(pick, containsPair('location_id', 102));
    expect(pick, containsPair('qty', '1'));
    expect(server.sent('pick_later'), isEmpty);
    expect(prompt(tester), 'Naskenuj miesto A-01-02');            // the skipped row is still there
  });

  testWidgets('out of order: an item of another row at the scanned place is taken from there', (tester) async {
    final (server, hub) = await openOrder(tester, twoRows());
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000099');                     // FIL-200 lies here too
    expect(prompt(tester), 'Skontroluj počet a potvrď');
    expect(find.text('Najprv iný riadok dokladu: FIL-200'), findsOneWidget);
    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pumpAndSettle();

    final pick = server.sent('pick').single;
    expect(pick, containsPair('task_id', 8));
    expect(pick, containsPair('location_id', 101));               // the server moves the reservation here
    expect(server.sent('pick_later'), isEmpty);
    expect(prompt(tester), 'Naskenuj miesto A-01-02');
  });
}
