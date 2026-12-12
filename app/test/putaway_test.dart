import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/widgets/scan_bar.dart';

import 'fake_server.dart';
import 'review_helpers.dart' show typeOnKeypad;

/// Logged-in app on the put away screen.
Future<(FakeServer, ScanHub)> openPutaway(WidgetTester tester) async {
  final server = FakeServer();
  final session = newSession(server);
  final scanner = ScanHub();
  scanner.startKeyboard();
  addTearDown(scanner.dispose);
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: scanner));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.putaway')));
  await tester.pumpAndSettle();
  return (server, scanner);
}

Future<void> scan(WidgetTester tester, ScanHub hub, String code, [ScanSource source = ScanSource.device]) async {
  hub.add(Scan(code, source));
  await tester.pumpAndSettle();
}

String prompt(WidgetTester tester) => tester.widget<ScanBar>(find.byType(ScanBar)).prompt;

String message(WidgetTester tester) => tester.widget<Text>(find.byKey(const Key('work.message'))).data!;

void main() {
  testWidgets('ramp: item, suggested place, new tag after the place, quantity', (tester) async {
    final (server, hub) = await openPutaway(tester);
    expect(prompt(tester), 'Naskenuj artikel z rampy alebo miesto, odkiaľ presúvaš');
    expect(find.byKey(const Key('put.row.201')), findsOneWidget);
    expect(find.byKey(const Key('put.row.202')), findsOneWidget);
    expect(find.byKey(const Key('put.row.203')), findsNothing);             // not on the ramp

    await scan(tester, hub, '8580000000001');
    expect(find.byKey(const Key('put.sku')), findsOneWidget);
    expect(find.text('A-01-02 (6 ks)'), findsOneWidget);                   // where the item already lies
    expect(prompt(tester), 'Naskenuj, kam to ide');

    await scan(tester, hub, 'TG0000000099');
    expect(message(tester), 'Nová nálepka TG0000000099: najprv naskenuj miesto, potom nálepku');
    await scan(tester, hub, 'a-01-02');
    expect(tester.widget<TextField>(find.byKey(const Key('put.qty'))).controller!.text, '10');
    await typeOnKeypad(tester, '4'); // the keypad of the reader, no tap into the field
    await scan(tester, hub, 'TG0000000099');
    expect(find.text('Do novej nálepky TG0000000099'), findsOneWidget);
    expect(find.byKey(const Key('put.whole_tag')), findsNothing);          // item was not picked up by its tag

    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    final step = server.sent('putaway').single;
    expect(step, containsPair('stock_id', 201));
    expect(step, containsPair('qty', '4'));
    expect(step, containsPair('to_location_id', 101));
    expect(step, containsPair('tag_code', 'TG0000000099'));
    expect(step, containsPair('entry_method', 'scan'));
    expect(step['step_id'], isNotNull);
    expect(message(tester), 'Presunuté 4 ks na TG0000000099');
    expect(prompt(tester), 'Naskenuj artikel z rampy alebo miesto, odkiaľ presúvaš');
    expect(find.text('6 ks'), findsOneWidget);                              // what is left on the ramp
  });

  testWidgets('lost answer: retry sends the same step, stock moves once', (tester) async {
    final (server, hub) = await openPutaway(tester);
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, 'A-01-02');
    server.loseNextAnswer = true;
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('work.retry')), findsOneWidget);
    await scan(tester, hub, 'B-05-01');                                     // scans wait for the answer
    expect(find.text('Na miesto A-01-02'), findsOneWidget);

    await tester.tap(find.byKey(const Key('work.retry')));
    await tester.pumpAndSettle();
    final steps = server.sent('putaway').toList();
    expect(steps, hasLength(2));
    expect(steps[0]['step_id'], steps[1]['step_id']);
    expect(num.parse('${server.stock.first['qty']}'), 0);                   // 10 - 10, written once
    expect(message(tester), 'Presunuté 10 ks na A-01-02');
    expect(find.text('Na rampe nič nie je'), findsNothing);                 // the tag with filters is still there
  });

  testWidgets('M16: proxy 504 after the step is written: retry sends the same step', (tester) async {
    final (server, hub) = await openPutaway(tester);
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, 'A-01-02');
    server.proxyNextAnswer = 504;
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('work.retry')), findsOneWidget);
    await tester.tap(find.byKey(const Key('work.retry')));
    await tester.pumpAndSettle();
    final steps = server.sent('putaway').toList();
    expect(steps, hasLength(2));
    expect(steps[0]['step_id'], steps[1]['step_id']);
    expect(num.parse('${server.stock.first['qty']}'), 0);                   // written once
  });

  testWidgets('move from a place: wrong item, typed item, same place, tag of the item as target', (tester) async {
    final (server, hub) = await openPutaway(tester);
    await scan(tester, hub, 'B-05-01');
    expect(prompt(tester), 'Naskenuj artikel na mieste B-05-01');
    expect(find.text('2 ks'), findsOneWidget);                              // 3 on hand, 1 reserved

    await scan(tester, hub, '8580000000099');
    expect(message(tester), '8580000000099 nie je na mieste B-05-01');
    await tester.tap(find.byKey(const Key('scan.manual')));
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const Key('scan.manual.field')), 'BRZ-100');
    await tester.tap(find.byKey(const Key('scan.manual.ok')));
    await tester.pumpAndSettle();
    expect(prompt(tester), 'Naskenuj, kam to ide');

    await scan(tester, hub, 'B-05-01');
    expect(message(tester), 'Na tomto mieste to leží teraz');
    await scan(tester, hub, 'TG0000000026');
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    final step = server.sent('putaway').single;
    expect(step, containsPair('stock_id', 203));
    expect(step, containsPair('qty', '2'));
    expect(step, containsPair('to_location_id', 104));
    expect(step.containsKey('tag_code'), isFalse);
    expect(step, containsPair('entry_method', 'manual'));
    expect(prompt(tester), 'Naskenuj artikel z rampy alebo miesto, odkiaľ presúvaš');   // nothing free left there
  });

  testWidgets('tag on the ramp: tag of another item refused, whole tag moved', (tester) async {
    final (server, hub) = await openPutaway(tester);
    await scan(tester, hub, 'TG0000000034');
    expect(find.text('FIL-200'), findsOneWidget);
    expect(find.text('Z miesta TG0000000034'), findsOneWidget);

    await scan(tester, hub, 'TG0000000026');
    expect(message(tester), 'Nálepka TG0000000026 patrí inému artiklu');
    await scan(tester, hub, 'A-01-02');
    await tester.tap(find.byKey(const Key('put.whole_tag')));
    await tester.pumpAndSettle();
    final step = server.sent('tag_move').single;
    expect(step, containsPair('tag_code', 'TG0000000034'));
    expect(step, containsPair('to_location_id', 101));
    expect(server.sent('putaway'), isEmpty);
    expect(message(tester), 'Nálepka TG0000000034 presunutá na A-01-02');
    expect(find.byKey(const Key('put.row.202')), findsNothing);             // left the ramp
  });
}
