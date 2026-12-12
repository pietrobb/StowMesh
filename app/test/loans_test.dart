import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';

import 'fake_server.dart';
import 'review_helpers.dart' show typeOnKeypad;

Future<(FakeServer, ScanHub)> open(WidgetTester tester, List<String> commands, String tile) async {
  final server = FakeServer()..userCommands = commands;
  final session = newSession(server);
  final scanner = ScanHub();
  scanner.startKeyboard();
  addTearDown(scanner.dispose);
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: scanner));
  await tester.pumpAndSettle();
  await tap(tester, tile);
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

String message(WidgetTester tester) => tester.widget<Text>(find.byKey(const Key('work.message'))).data!;

void main() {
  testWidgets('issue without a document: lines from places, the reason is required, one step for all', (tester) async {
    final (server, hub) = await open(tester, ['issue_stock'], 'menu.issue');
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '2'); // the keypad of the reader, no tap into the field
    await tap(tester, 'iss.add');
    await scan(tester, hub, '8580000000099');                              // same place, next item
    await typeOnKeypad(tester, '1'); // the keypad of the reader, no tap into the field
    await tap(tester, 'iss.add');
    expect(find.text('2 riadky'), findsOneWidget);

    await tap(tester, 'iss.send');
    expect(message(tester), 'Vyber dôvod výdaja');
    expect(server.sent('issue_stock'), isEmpty);
    await tap(tester, 'iss.reason.DAMAGED');
    await tester.enterText(find.byKey(const Key('iss.recipient')), 'likvidácia');
    await tap(tester, 'iss.send');
    await tap(tester, 'ask.yes');
    final sent = server.sent('issue_stock').single;
    expect((sent['reason'], sent['recipient']), ('DAMAGED', 'likvidácia'));
    expect(sent['issue_lines'], [
      {'location_id': 102, 'item_id': 40, 'qty': '2'},
      {'location_id': 102, 'item_id': 41, 'qty': '1'},
    ]);
    expect(message(tester), 'Vydané — VY31');
    expect(find.byKey(const Key('iss.line.0')), findsNothing);
  });

  testWidgets('a tagged piece is issued by its tag; the shelf alone asks for the tag', (tester) async {
    final (server, hub) = await open(tester, ['issue_stock'], 'menu.issue');
    await tap(tester, 'iss.reason.DAMAGED');
    await scan(tester, hub, 'A-01-02');                                    // the shelf: the server asks for the tag
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '1'); // the keypad of the reader, no tap into the field
    await tap(tester, 'iss.add');
    await tap(tester, 'iss.send');
    await tap(tester, 'ask.yes');
    expect(message(tester), 'Artikel je tu na nálepke — naskenuj nálepku (TG0000000026)');
    await tap(tester, 'iss.remove.0');

    await scan(tester, hub, 'TG0000000026');                               // the tag names the piece: no item scan
    expect(find.byKey(const Key('iss.sku')), findsOneWidget);
    await tap(tester, 'iss.add');
    await scan(tester, hub, 'TG0000000034');                               // next piece: its own tag, at once
    await tap(tester, 'iss.add');
    await tap(tester, 'iss.send');
    await tap(tester, 'ask.yes');
    expect(server.sent('issue_stock').last['issue_lines'], [
      {'location_id': 104, 'item_id': 40, 'qty': '1'},
      {'location_id': 105, 'item_id': 41, 'qty': '1'},
    ]);
    expect(message(tester), 'Vydané — VY31');
  });

  testWidgets('lend to a new borrower, then return a damaged thing to quarantine', (tester) async {
    final (server, hub) = await open(tester, ['lend', 'return_loan'], 'menu.loans');
    expect(find.text('FIL-200'), findsOneWidget);
    expect(find.text('po termíne od 2026-12-01'), findsOneWidget);

    await tap(tester, 'loan.lend');
    await scan(tester, hub, 'ext-9');                                      // unknown card: a new borrower
    await tester.enterText(find.byKey(const Key('loan.name')), 'Technik Ext');
    await tap(tester, 'loan.continue');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await tap(tester, 'loan.confirm');
    final first = server.sent('lend').single;
    expect((first['ident'], first['name'], first['location_id'], first['item_id'], first['qty']),
        ('EXT-9', 'Technik Ext', 101, 40, '1'));
    expect(first.containsKey('borrower_id'), isFalse);
    expect(message(tester), 'Požičané 1 ks BRZ-100 — Technik Ext (VP81)');
    await scan(tester, hub, '8580000000001');                              // more for the same person
    await tap(tester, 'loan.confirm');
    expect(server.sent('lend').last['borrower_id'], 5);
    await tap(tester, 'loan.done');
    expect(find.text('3 nevrátené výpožičky'), findsOneWidget);

    await scan(tester, hub, '8580000000099');                              // the only loan of filters
    expect(find.byKey(const Key('loan.cond.lost')), findsNothing);          // writing off needs the right
    await tap(tester, 'loan.cond.damaged');
    await scan(tester, hub, 'RAMPA');
    expect(message(tester), 'Poškodený tovar patrí iba do karantény — RAMPA nie je karanténa');
    await scan(tester, hub, 'KARANTENA');
    final back = server.sent('return_loan').single;
    expect((back['loan_id'], back['qty'], back['location_id'], back['condition']), (80, '2', 106, 'damaged'));
    expect(message(tester), 'Vrátené 2 ks FIL-200 na KARANTENA');

    await scan(tester, hub, '8580000000001');                              // two loans of brake pads: choose
    expect(message(tester), 'Túto vec má viac ľudí — vyber výpožičku');
    await scan(tester, hub, 'OS-42');                                      // a known card starts lending to him
    expect(find.text('Ján Kováč'), findsOneWidget);
  });

  testWidgets('lend three, return one, write the rest off as lost with a reason', (tester) async {
    final (server, hub) = await open(tester, ['lend', 'return_loan', 'lose_loan'], 'menu.loans');
    await scan(tester, hub, 'OS-42');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '3'); // the keypad of the reader, no tap into the field
    await tap(tester, 'loan.confirm');
    expect(server.sent('lend').single['borrower_id'], 3);
    await tap(tester, 'loan.done');

    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '1'); // the keypad of the reader, no tap into the field
    await scan(tester, hub, 'A-01-02');
    expect(message(tester), 'Vrátené 1 ks BRZ-100 na A-01-02');

    await scan(tester, hub, '8580000000001');
    expect(find.text('nevrátené 2 ks'), findsOneWidget);
    await tap(tester, 'loan.cond.lost');
    await scan(tester, hub, 'A-01-02');                                    // nothing goes back: no place
    expect(server.sent('return_loan'), hasLength(1));
    await tap(tester, 'loan.lose');
    expect(message(tester), 'Vyber dôvod výdaja');
    await tap(tester, 'loan.reason.DAMAGED');
    await tap(tester, 'loan.lose');
    expect(find.text('Odpísať 2 ks BRZ-100 ako stratené? Dôvod: Poškodené'), findsOneWidget);
    await tap(tester, 'ask.yes');
    final lost = server.sent('lose_loan').single;
    expect((lost['loan_id'], lost['qty'], lost['reason']), (81, '2', 'DAMAGED'));
    expect(message(tester), 'Odpísané 2 ks BRZ-100 — VY32');
    expect(find.text('BRZ-100'), findsNothing);
  });

  testWidgets('a tagged piece is lent by its tag and goes back into the same tag', (tester) async {
    final (server, hub) = await open(tester, ['lend', 'return_loan'], 'menu.loans');
    await scan(tester, hub, 'OS-42');
    await scan(tester, hub, 'TG0000000026');                               // the tag names the piece: no item scan
    expect(find.byKey(const Key('loan.sku')), findsOneWidget);
    await tap(tester, 'loan.confirm');
    final lent = server.sent('lend').single;
    expect((lent['location_id'], lent['item_id'], lent['qty']), (104, 40, '1'));
    await scan(tester, hub, 'TG0000000034');                               // next piece: scanned at once
    await tap(tester, 'loan.confirm');
    expect(server.sent('lend').last['location_id'], 105);
    await tap(tester, 'loan.done');

    await scan(tester, hub, 'TG0000000026');                               // its tag opens exactly that loan
    expect(find.text('Naskenuj jej nálepku TG0000000026 (alebo miesto)'), findsOneWidget);
    await scan(tester, hub, 'TG0000000034');
    expect(message(tester), 'Nálepka TG0000000034 patrí inému artiklu');
    await scan(tester, hub, 'TG0000000026');
    final back = server.sent('return_loan').single;
    expect((back['location_id'], back['qty']), (104, '1'));
    expect(message(tester), 'Vrátené 1 ks BRZ-100 na TG0000000026');
  });
}
