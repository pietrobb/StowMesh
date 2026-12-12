import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/widgets/scan_bar.dart';
import 'package:stowmesh_scanner/screens/receive.dart';

import 'fake_server.dart';
import 'review_helpers.dart' show key, typeOnKeypad;

/// Logged-in receiver on the list of receipts.
Future<(FakeServer, ScanHub)> openReceiving(WidgetTester tester) async {
  forgetReceivingPlace();
  final server = FakeServer()..userCommands = ['receive', 'correct_receipt', 'close_receipt', 'putaway'];
  final session = newSession(server);
  final scanner = ScanHub();
  scanner.startKeyboard();
  addTearDown(scanner.dispose);
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: scanner));
  await tester.pumpAndSettle();
  await tap(tester, 'menu.receive');
  return (server, scanner);
}

Future<void> scan(WidgetTester tester, ScanHub hub, String code) async {
  hub.add(Scan(code, ScanSource.device));
  await tester.pumpAndSettle();
}

Future<void> tap(WidgetTester tester, String key) async {
  await tester.tap(find.byKey(Key(key)));
  await tester.pumpAndSettle();
}

String prompt(WidgetTester tester) => tester.widget<ScanBar>(find.byType(ScanBar)).prompt;

String message(WidgetTester tester) => tester.widget<Text>(find.byKey(const Key('work.message'))).data!;

void main() {
  testWidgets('receive into a tag, more than expected, take back, close with confirmed differences', (tester) async {
    final (server, hub) = await openReceiving(tester);
    expect(server.lastInboundQuery['status'], 'expected,receiving');
    expect(server.lastInboundQuery['kind'], 'purchase,transfer_in');      // returns have their own screen
    await tap(tester, 'recv.order.7');
    expect(prompt(tester), 'Naskenuj miesto príjmu (rampu)');
    expect(find.text('Neznámy artikel'), findsOneWidget);                   // line with an error, not receivable

    await scan(tester, hub, 'TG0000000026');
    expect(message(tester), 'Miesto TG0000000026 nie je v systéme');      // a tag is not a receiving place
    await scan(tester, hub, 'rampa');
    expect(find.text('Príjem na RAMPA'), findsOneWidget);

    await scan(tester, hub, '8580000000099');
    expect(find.byKey(const Key('recv.sku')), findsOneWidget);
    expect(tester.widget<TextField>(find.byKey(const Key('recv.qty'))).controller!.text, '');   // count, not copy
    await typeOnKeypad(tester, '6'); // the keypad of the reader, no tap into the field
    await scan(tester, hub, 'TG0000000077');
    expect(find.text('Do novej nálepky TG0000000077'), findsOneWidget);
    await tap(tester, 'recv.confirm');
    final rcv = server.sent('receive').single;
    expect((rcv['inbound_line_id'], rcv['qty'], rcv['location_id'], rcv['tag_code']), (62, '6', 103, 'TG0000000077'));
    expect(rcv.containsKey('fifo_date'), isFalse);
    expect(rcv.containsKey('best_before'), isFalse);                         // no date: goods without a shelf life
    expect(message(tester), 'Prijaté 6 ks FIL-200 — spolu 6 z 5 (1 navyše)');

    await tap(tester, 'recv.undo');
    await tap(tester, 'ask.yes');
    final undo = server.sent('correct_receipt').single;
    expect((undo['stock_id'], undo['qty'], undo['reason']), (900, '6', 'scan_error'));
    expect(message(tester), 'Posledný sken je vrátený');
    expect(find.byKey(const Key('recv.undo')), findsNothing);

    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '10'); // the keypad of the reader, no tap into the field
    await tap(tester, 'recv.best_before');                                  // expiry date from the package
    await tester.tap(find.text('15').last);
    await tester.tap(find.text('OK'));
    await tester.pumpAndSettle();
    final now = DateTime.now();
    final bb = '${now.year}-${now.month.toString().padLeft(2, '0')}-15';
    expect(find.text('Spotrebujte do $bb'), findsOneWidget);
    await tap(tester, 'recv.confirm');
    expect(server.sent('receive').last, containsPair('inbound_line_id', 61));
    expect(server.sent('receive').last, containsPair('best_before', bb));

    await tap(tester, 'recv.close');                                        // filters missing: confirm differences
    expect(find.textContaining('FIL-200: prijaté 0, očakávané 5'), findsOneWidget);
    await tap(tester, 'ask.yes');
    final closes = server.sent('close_receipt').toList();
    expect(closes, hasLength(2));
    expect(closes[0].containsKey('confirm_discrepancies'), isFalse);
    expect(closes[1], containsPair('confirm_discrepancies', true));
    expect(message(tester), 'Príjemka PR-7 je uzavretá');
    expect(find.text('Nie sú očakávané príjemky'), findsOneWidget);
  });

  testWidgets('item not on the receipt; the receiving place is remembered', (tester) async {
    final (server, hub) = await openReceiving(tester);
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'RAMPA');
    await scan(tester, hub, '8580000000077');
    expect(message(tester), 'Artikel 8580000000077 nie je na tejto príjemke');
    await scan(tester, hub, '8580000000001');
    await tap(tester, 'recv.cancel');
    expect(prompt(tester), 'Naskenuj artikel z príjemky');

    await tester.tap(find.byType(BackButton));   // pageBack() looks for the English tooltip
    await tester.pumpAndSettle();
    await tap(tester, 'recv.order.7');
    expect(prompt(tester), 'Naskenuj artikel z príjemky');                 // no need to scan the ramp again
    expect(server.sent('receive'), isEmpty);
  });

  testWidgets('damaged on arrival: into quarantine on hold, the quarantine is remembered (Z67)', (tester) async {
    final (server, hub) = await openReceiving(tester);
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'RAMPA');
    await scan(tester, hub, '8580000000099');
    await typeOnKeypad(tester, '2');
    await tap(tester, 'recv.damaged');
    await key(tester, LogicalKeyboardKey.enter);                            // confirm asks for the quarantine first
    expect(prompt(tester), 'Naskenuj miesto karantény');
    expect(server.sent('receive'), isEmpty);
    await scan(tester, hub, 'RAMPA');
    expect(message(tester), 'Poškodený tovar patrí iba do karantény — RAMPA nie je karanténa');
    expect(server.sent('receive'), isEmpty);
    await scan(tester, hub, 'KARANTENA');                                   // the scan finishes the confirm
    final dmg = server.sent('receive').single;
    expect((dmg['inbound_line_id'], dmg['qty'], dmg['location_id'], dmg['condition']), (62, '2', 106, 'damaged'));
    expect(message(tester), 'Prijaté 2 ks FIL-200 — spolu 2 z 5 Poškodený — do karantény KARANTENA');

    await scan(tester, hub, '8580000000099');                                // the rest is fine: to the ramp
    expect(find.byKey(const Key('recv.quarantine')), findsNothing);         // not damaged by default
    await typeOnKeypad(tester, '3');
    await key(tester, LogicalKeyboardKey.enter);
    final good = server.sent('receive').last;
    expect((good['qty'], good['location_id'], good.containsKey('condition')), ('3', 103, false));

    await scan(tester, hub, '8580000000099');                                // damaged again: no second scan
    await typeOnKeypad(tester, '1');
    await tap(tester, 'recv.damaged');
    expect(find.text('Poškodený — do karantény KARANTENA'), findsOneWidget);
    await key(tester, LogicalKeyboardKey.enter);
    final again = server.sent('receive').last;
    expect((again['qty'], again['location_id'], again['condition']), ('1', 106, 'damaged'));
    expect(server.sent('receive'), hasLength(3));
  });

  testWidgets('damaged into a tag lying on the ramp is refused even after scanning the quarantine (Z67)',
      (tester) async {
    final (server, hub) = await openReceiving(tester);
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'RAMPA');
    await scan(tester, hub, '8580000000099');
    await typeOnKeypad(tester, '1');
    await scan(tester, hub, 'TG0000000077');                                 // a pallet on the ramp
    await key(tester, LogicalKeyboardKey.enter);
    expect(server.sent('receive').single, containsPair('location_id', 103));

    await scan(tester, hub, '8580000000099');
    await typeOnKeypad(tester, '1');
    await scan(tester, hub, 'TG0000000077');                                 // the same pallet, still on the ramp
    await tap(tester, 'recv.damaged');
    await key(tester, LogicalKeyboardKey.enter);
    await scan(tester, hub, 'KARANTENA');
    final dmg = server.sent('receive').last;
    expect((dmg['location_id'], dmg['tag_code'], dmg['condition']), (106, 'TG0000000077', 'damaged'));
    expect(server.refused, 1);
    expect(message(tester), contains('Poškodený tovar patrí do karantény'));
  });

  testWidgets('damaged switched off again goes to the ramp; cancel in the quarantine step keeps the quantity',
      (tester) async {
    final (server, hub) = await openReceiving(tester);
    await tap(tester, 'recv.order.7');
    await scan(tester, hub, 'RAMPA');
    await scan(tester, hub, '8580000000099');
    await typeOnKeypad(tester, '4');
    await tap(tester, 'recv.damaged');
    await key(tester, LogicalKeyboardKey.enter);
    expect(prompt(tester), 'Naskenuj miesto karantény');
    await tap(tester, 'recv.cancel');                                       // back to the quantity, nothing sent
    expect(prompt(tester), 'Spočítaj a zadaj počet (môžeš naskenovať aj nálepku)');
    expect(tester.widget<TextField>(find.byKey(const Key('recv.qty'))).controller!.text, '4');
    await tap(tester, 'recv.damaged');                                      // not damaged after all
    await key(tester, LogicalKeyboardKey.enter);
    final r = server.sent('receive').single;
    expect((r['qty'], r['location_id'], r.containsKey('condition')), ('4', 103, false));
  });
}
