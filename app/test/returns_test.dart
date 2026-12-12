import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/widgets/scan_bar.dart';
import 'package:stowmesh_scanner/screens/returns.dart';

import 'fake_server.dart';
import 'review_helpers.dart' show typeOnKeypad;

Future<(FakeServer, ScanHub)> openReturns(WidgetTester tester) async {
  forgetReturnPlaces();
  final server = FakeServer()
    ..userCommands = ['receive_return', 'create_return', 'cancel_return', 'close_receipt', 'correct_receipt'];
  final session = newSession(server);
  final scanner = ScanHub();
  scanner.startKeyboard();
  addTearDown(scanner.dispose);
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: scanner));
  await tester.pumpAndSettle();
  await tap(tester, 'menu.returns');
  return (server, scanner);
}

Future<void> scan(WidgetTester tester, ScanHub hub, String code) async {
  hub.add(Scan(code, ScanSource.device));
  await tester.pumpAndSettle();
}

Future<void> tap(WidgetTester tester, String key) async {
  await tester.ensureVisible(find.byKey(Key(key)));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(Key(key)));
  await tester.pumpAndSettle();
}

String prompt(WidgetTester tester) => tester.widget<ScanBar>(find.byType(ScanBar)).prompt;

String message(WidgetTester tester) => tester.widget<Text>(find.byKey(const Key('work.message'))).data!;

Future<void> details(WidgetTester tester, String qty, String condition, String reason) async {
  await typeOnKeypad(tester, qty); // the keypad of the reader, no tap into the field
  await tap(tester, 'ret.cond.$condition');
  await tap(tester, 'ret.reason.$reason');
  await tap(tester, 'ret.confirm');
}

void main() {
  testWidgets('new return without a document: reason and condition, damaged goods only to quarantine', (tester) async {
    final (server, hub) = await openReturns(tester);
    expect(server.lastInboundQuery['kind'], 'customer_return');
    expect(find.text('DV-5'), findsOneWidget);

    await tap(tester, 'ret.new');
    await tester.enterText(find.byKey(const Key('ret.orig')), 'FA-2026-15');
    await tap(tester, 'ret.create');
    expect(server.sent('create_return').single['orig_doc_no'], 'FA-2026-15');
    expect(find.text('VR70'), findsOneWidget);
    expect(prompt(tester), 'Naskenuj vrátený artikel');
    expect(find.byKey(const Key('ret.close')), findsNothing);              // nothing received: cancel, not close
    expect(find.byKey(const Key('ret.cancel')), findsOneWidget);

    await scan(tester, hub, '8580000000001');
    expect(find.byKey(const Key('ret.sku')), findsOneWidget);
    await typeOnKeypad(tester, '2'); // the keypad of the reader, no tap into the field
    await tap(tester, 'ret.confirm');
    expect(message(tester), 'Vyber stav tovaru');                         // the condition is required, no default
    await tap(tester, 'ret.cond.sellable');
    await tap(tester, 'ret.confirm');
    expect(message(tester), 'Vyber dôvod vrátenia');                      // the reason is required
    await tap(tester, 'ret.reason.WRONG_PART');
    await tap(tester, 'ret.confirm');
    expect(prompt(tester), 'Naskenuj miesto pre predajný tovar');
    await scan(tester, hub, 'RAMPA');
    final first = server.sent('receive_return').single;
    expect((first['order_id'], first['item_id'], first['qty'], first['location_id'], first['reason'], first['condition']),
        (70, 40, '2', 103, 'WRONG_PART', 'sellable'));
    expect(message(tester), 'Prijaté 2 ks BRZ-100 — Predajný, Nesprávny diel, na RAMPA');
    expect(find.byKey(const Key('ret.cancel')), findsNothing);

    await scan(tester, hub, '8580000000099');
    await details(tester, '1', 'damaged', 'TRANSPORT');
    expect(prompt(tester), 'Naskenuj miesto karantény');
    await scan(tester, hub, 'RAMPA');
    expect(message(tester), 'Poškodený tovar patrí iba do karantény — RAMPA nie je karanténa');
    expect(server.sent('receive_return'), hasLength(1));
    await scan(tester, hub, 'KARANTENA');
    expect(server.sent('receive_return').last, containsPair('location_id', 106));
    expect(find.text('Poškodený · Poškodené pri preprave'), findsOneWidget);

    await scan(tester, hub, '8580000000001');                              // next item: nothing carried over
    await typeOnKeypad(tester, '1'); // the keypad of the reader, no tap into the field
    await tap(tester, 'ret.confirm');
    expect(message(tester), 'Vyber stav tovaru');
    await tap(tester, 'ret.cond.sellable');
    await tap(tester, 'ret.confirm');
    expect(message(tester), 'Vyber dôvod vrátenia');
    expect(server.sent('receive_return'), hasLength(2));

    expect(first.containsKey('best_before'), isFalse);
    await scan(tester, hub, '8580000000001');                              // places are remembered
    await tap(tester, 'ret.best_before');                                  // expiry date from the package
    await tester.tap(find.text('15').last);
    await tester.tap(find.text('OK'));
    await tester.pumpAndSettle();
    final now = DateTime.now();
    final bb = '${now.year}-${now.month.toString().padLeft(2, '0')}-15';
    await details(tester, '1', 'sellable', 'WRONG_PART');
    expect(server.sent('receive_return').last, containsPair('location_id', 103));
    expect(server.sent('receive_return').last, containsPair('best_before', bb));
    expect(server.sent('receive_return'), hasLength(3));

    await tap(tester, 'ret.close');
    expect(server.sent('close_receipt').single['order_id'], 70);
    expect(message(tester), 'Vratka VR70 je uzavretá');
  });

  testWidgets('new return opened by mistake is cancelled and leaves the list', (tester) async {
    final (server, _) = await openReturns(tester);
    await tap(tester, 'ret.new');
    await tap(tester, 'ret.create');
    await tap(tester, 'ret.cancel');
    await tap(tester, 'ask.yes');
    expect(server.sent('cancel_return').single['order_id'], 70);
    expect(message(tester), 'Vratka VR70 je zrušená');
    expect(find.text('VR70'), findsNothing);
    expect(find.text('DV-5'), findsOneWidget);
  });

  testWidgets('announced return: the scanned item fills the line from the ERP', (tester) async {
    final (server, hub) = await openReturns(tester);
    await tap(tester, 'ret.order.5');
    await scan(tester, hub, 'BRZ-100');
    await details(tester, '2', 'sellable', 'WRONG_PART');
    await scan(tester, hub, 'RAMPA');
    expect(server.sent('receive_return').single['order_id'], 5);
    expect(find.text('2 / 2 ks'), findsOneWidget);
    expect(find.byKey(const Key('ret.places')), findsOneWidget);
  });
}
