import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/widgets/scan_bar.dart';

import 'fake_server.dart';
import 'review_helpers.dart' show typeOnKeypad;

/// Logged-in app on the counting list.
Future<(FakeServer, ScanHub)> openCounting(WidgetTester tester) async {
  final server = FakeServer()..userCommands = ['count_scan', 'finish_location'];   // counter
  final session = newSession(server);
  final scanner = ScanHub();
  scanner.startKeyboard();
  addTearDown(scanner.dispose);
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: scanner));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.count')));
  await tester.pumpAndSettle();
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

String qtyField(WidgetTester tester) =>
    tester.widget<TextField>(find.byKey(const Key('count.qty'))).controller!.text;

void main() {
  testWidgets('blind count: item, add to it, a recorded tag entered as 0, place counted', (tester) async {
    final (server, hub) = await openCounting(tester);
    expect(find.text('A-01-02'), findsOneWidget);
    await scan(tester, hub, 'C-09-09');
    expect(message(tester), 'Miesto C-09-09 nie je v zozname na počítanie');

    await scan(tester, hub, 'a-01-02');                                    // scanned place opens it
    expect(prompt(tester), 'Naskenuj artikel alebo nálepku');
    expect(find.byKey(const Key('count.todo.40')), findsOneWidget);         // recorded here, no quantity shown
    expect(find.byKey(const Key('count.todo.TG0000000026')), findsOneWidget);

    await scan(tester, hub, '8580000000001');
    expect(qtyField(tester), '');                                           // blind: nothing prefilled
    await typeOnKeypad(tester, '5'); // the keypad of the reader, no tap into the field
    await tap(tester, 'count.confirm');
    final first = server.sent('count_scan').single;
    expect(first, containsPair('item_id', 40));
    expect(first, containsPair('qty', '5'));
    expect(first, containsPair('mode', 'set'));
    expect(first.containsKey('from_qty'), isFalse);
    expect(first.containsKey('tag_code'), isFalse);
    expect(message(tester), 'BRZ-100: 5 ks');
    expect(find.byKey(const Key('count.done.40')), findsOneWidget);

    await scan(tester, hub, '8580000000001');                               // second box of the same item
    expect(find.text('Doteraz zadané: 5 ks'), findsOneWidget);
    await typeOnKeypad(tester, '3'); // the keypad of the reader, no tap into the field
    await tap(tester, 'count.add');
    final add = server.sent('count_scan').last;
    expect((add['mode'], add['qty'], add['from_qty']), ('add', '3', '5'));
    expect(message(tester), 'BRZ-100: 8 ks');

    await tap(tester, 'count.todo.TG0000000026');                           // the tag is not there: 0
    await typeOnKeypad(tester, '0'); // the keypad of the reader, no tap into the field
    await tap(tester, 'count.confirm');
    final zero = server.sent('count_scan').last;
    expect((zero['tag_code'], zero['qty'], zero.containsKey('item_id')), ('TG0000000026', '0', false));

    await tap(tester, 'count.finish');                                      // nothing left: no question
    expect(server.sent('finish_location').single, containsPair('location_id', 101));
    expect(message(tester), 'Miesto A-01-02 je spočítané');
    expect(find.text('A-01-02'), findsNothing);
    expect(find.text('B-05-01'), findsOneWidget);
  });

  testWidgets('place must be scanned; moved item counted again; conflict; finish not fully counted', (tester) async {
    final (server, hub) = await openCounting(tester);
    await tap(tester, 'count.row.302');
    expect(prompt(tester), 'Naskenuj miesto B-05-01');
    await scan(tester, hub, '8580000000001');
    expect(message(tester), 'Toto nie je miesto B-05-01');
    await scan(tester, hub, 'B-05-01');

    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '4'); // the keypad of the reader, no tap into the field
    await tap(tester, 'count.confirm');
    server.moveBetweenEntries = true;
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '1'); // the keypad of the reader, no tap into the field
    await tap(tester, 'count.add');
    expect(message(tester), 'BRZ-100 sa medzitým pohol — spočítaj celý artikel znova');

    await tap(tester, 'count.todo.40');
    await typeOnKeypad(tester, '5'); // the keypad of the reader, no tap into the field
    await tap(tester, 'count.recount_btn');
    final recount = server.sent('count_scan').last;
    expect((recount['mode'], recount['qty'], recount.containsKey('from_qty')), ('recount', '5', false));
    expect(find.byKey(const Key('count.done.40')), findsOneWidget);

    server.entries.first['qty_counted'] = '7';                              // a colleague entered meanwhile
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '1'); // the keypad of the reader, no tap into the field
    await tap(tester, 'count.add');
    expect(message(tester), 'Medzitým zadal niekto iný');
    expect(find.text('7 ks'), findsOneWidget);                              // reloaded: the new total

    await tap(tester, 'count.cancel');
    await tap(tester, 'count.finish');                                      // the tag has no quantity
    expect(find.textContaining('Artikle bez zadaného počtu: 1.'), findsOneWidget);
    await tap(tester, 'ask.yes');
    expect(message(tester), 'Miesto B-05-01 je nedopočítané — bude sa počítať znova');
  });
}
