import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:stowmesh_scanner/scan.dart';

import 'fake_server.dart';
import 'pick_test.dart' show openOrder, prompt, scan;

/// Mistakes a picker makes on purpose or by accident, each one found on a real device. Every scenario must end
/// with the goods picked from the right place — never stuck, never "not found" for goods that are on the shelf.
/// Add a scenario here for every new finding before fixing it.

/// The server knows that brake pads (40) lie only at A-01-02 and filters (41) only at B-05-01.
FakeServer strict() => FakeServer()..itemPlaces = {40: {101}, 41: {102}};

/// The pick screen with the device keypad attached (a Zebra has keys besides the scanner).
Future<(FakeServer, ScanHub)> open(WidgetTester tester, FakeServer fake) async {
  final (server, hub) = await openOrder(tester, fake);
  hub.startKeyboard();
  addTearDown(hub.dispose);
  return (server, hub);
}

Future<void> key(WidgetTester tester, LogicalKeyboardKey k) async {
  await tester.sendKeyEvent(k);
  await tester.pump(const Duration(milliseconds: 150)); // a person: longer than a scanner between two keys
  await tester.pumpAndSettle();
}

String? message(WidgetTester tester) {
  final f = find.byKey(const Key('work.message'));
  return f.evaluate().isEmpty ? null : tester.widget<Text>(f).data;
}

void main() {
  testWidgets('wrong place, then the right place while the item is expected: the place is taken, not an item',
      (tester) async {
    final (server, hub) = await open(tester, strict()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-03');
    expect(message(tester), 'Iné miesto ako v úlohe — systém to preverí');
    expect(prompt(tester), 'Naskenuj artikel');

    await scan(tester, hub, 'A-01-02');
    expect(message(tester), isNot(contains('Iný artikel')));
    expect(message(tester), isNot('Iné miesto ako v úlohe — systém to preverí'));
    expect(prompt(tester), 'Naskenuj artikel');

    await scan(tester, hub, '8580000000001');
    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pumpAndSettle();
    expect(server.sent('pick').single, containsPair('location_id', 101));
    expect(server.refused, 0);
  });

  testWidgets('at the quantity step a scan of the right place goes back to the place', (tester) async {
    final (server, hub) = await open(tester, strict()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-03');
    await scan(tester, hub, '8580000000001');
    expect(prompt(tester), 'Skontroluj počet a potvrď');

    await scan(tester, hub, 'A-01-02');
    expect(prompt(tester), 'Naskenuj artikel');
    await scan(tester, hub, '8580000000001');
    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pumpAndSettle();
    expect(server.sent('pick').single, containsPair('location_id', 101));
  });

  testWidgets('the server refuses the place: back to scanning the place, the right place then works',
      (tester) async {
    final (server, hub) = await open(tester, strict()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-03');
    await scan(tester, hub, '8580000000001');
    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pumpAndSettle();
    expect(server.refused, 1);
    expect(message(tester), 'Na naskenovanom mieste systém tento artikel neeviduje');
    expect(prompt(tester), 'Naskenuj miesto A-01-02');

    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pumpAndSettle();
    expect(server.picks, 1);
    expect(server.sent('pick_short'), isEmpty);
    expect(find.text('Doklad VY-001 je vychystaný'), findsWidgets);
  });

  // A pilot video: nothing found, the done screen offered only "Close parcel", the server refused the
  // empty parcel ("cancel it") and a picker may not cancel parcels — he tapped four times and gave up.
  testWidgets('the whole document not found: "Close parcel" on the empty parcel goes back to the list',
      (tester) async {
    final (server, hub) = await open(tester, strict()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await tester.tap(find.byKey(const Key('pick.short')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('ask.yes')));
    await tester.pumpAndSettle();
    expect(server.sent('pick_short'), hasLength(1));
    expect(find.text('Doklad VY-001 je vychystaný'), findsWidgets);

    await tester.tap(find.byKey(const Key('pick.close_parcel')));
    await tester.pumpAndSettle();
    expect(server.sent('close_parcel').single['parcel_id'], 50);
    expect(server.parcels['000000000000000123']!['status'], 'cancelled');
    expect(find.byKey(const Key('work.error')), findsNothing);
    expect(find.byKey(const Key('pick.close_parcel')), findsNothing); // back on the list
  });

  testWidgets('keypad: digits typed by hand set the quantity, Enter confirms', (tester) async {
    final (server, hub) = await open(tester, strict()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    final qty = find.byKey(const Key('pick.qty'));
    expect(tester.widget<TextField>(qty).controller!.text, '2');

    await key(tester, LogicalKeyboardKey.digit1);                  // the first digit replaces the proposal
    expect(tester.widget<TextField>(qty).controller!.text, '1');
    await key(tester, LogicalKeyboardKey.digit5);
    expect(tester.widget<TextField>(qty).controller!.text, '15');
    await key(tester, LogicalKeyboardKey.backspace);
    expect(tester.widget<TextField>(qty).controller!.text, '1');
    expect(message(tester), isNull);                               // no "scan" of a single digit

    await key(tester, LogicalKeyboardKey.enter);
    expect(server.sent('pick').single, containsPair('qty', '1'));
  });

  testWidgets('keypad: digits outside the quantity step are not scans', (tester) async {
    final (server, hub) = await open(tester, strict());
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await key(tester, LogicalKeyboardKey.digit5);
    await key(tester, LogicalKeyboardKey.enter);
    expect(message(tester), isNot(contains('Iný artikel')));
    expect(prompt(tester), 'Naskenuj artikel');
    expect(server.commands.where((c) => c['command'] == 'pick'), isEmpty);
  });

  testWidgets('keypad: ESC goes one step back (item -> place)', (tester) async {
    final (_, hub) = await open(tester, strict());
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-03');
    expect(prompt(tester), 'Naskenuj artikel');
    await key(tester, LogicalKeyboardKey.escape);
    expect(prompt(tester), 'Naskenuj miesto A-01-02');
  });

  testWidgets('the answer to the question is lost on the network: Retry stays, the screen is not blocked',
      (tester) async {
    final (server, hub) = await open(tester, strict());
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pumpAndSettle();
    server.loseNextAnswer = true;
    await tester.tap(find.byKey(const Key('ask.yes')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('work.retry')), findsOneWidget);

    await tester.tap(find.byKey(const Key('work.retry')));
    await tester.pumpAndSettle();
    expect(server.sent('answer_check'), hasLength(2));
    expect(find.byKey(const Key('work.retry')), findsNothing);
    expect(find.text('Doklad VY-001 je vychystaný'), findsWidgets);
  });

  testWidgets('lost answer, then keys, scans and other buttons: Retry stays until the step is answered',
      (tester) async {
    final (server, hub) = await open(tester, strict()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    server.loseNextAnswer = true;
    await tester.tap(find.byKey(const Key('pick.later')));
    await tester.pumpAndSettle();
    await key(tester, LogicalKeyboardKey.escape);
    await key(tester, LogicalKeyboardKey.enter);
    await scan(tester, hub, '8580000000099');
    await tester.tap(find.byKey(const Key('pick.new_parcel')), warnIfMissed: false);
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('work.retry')), findsOneWidget);

    await tester.tap(find.byKey(const Key('work.retry')));
    await tester.pumpAndSettle();
    expect(server.sent('pick_later'), hasLength(2));
    expect(find.byKey(const Key('work.retry')), findsNothing);
    await scan(tester, hub, 'A-01-02');
    expect(prompt(tester), 'Naskenuj artikel');
  });

  // Pilot 11.12.2026: Enter held down sent "Later" 60 times in 40 s — the focused button took every repeat.
  Future<void> holdEnter(WidgetTester tester, {int repeats = 20}) async {
    await tester.sendKeyDownEvent(LogicalKeyboardKey.enter);
    await tester.pump(const Duration(milliseconds: 400));
    for (var i = 0; i < repeats; i++) {
      await tester.sendKeyRepeatEvent(LogicalKeyboardKey.enter);
      await tester.pump(const Duration(milliseconds: 50));
    }
    await tester.sendKeyUpEvent(LogicalKeyboardKey.enter);
    await tester.pumpAndSettle();
  }

  testWidgets('Enter held down with "Later" focused: no button fires, nothing is sent', (tester) async {
    final (server, hub) = await open(tester, strict());
    await scan(tester, hub, '000000000000000123');
    final later = find.descendant(of: find.byKey(const Key('pick.later')), matching: find.byType(Text)).first;
    Focus.of(tester.element(later)).requestFocus();
    await tester.pump();
    await holdEnter(tester);
    expect(server.sent('pick_later'), isEmpty);
    expect(server.sent('pick_short'), isEmpty);
    expect(prompt(tester), 'Naskenuj miesto A-01-02');
  });

  testWidgets('Enter held down at the quantity: one pick, the question after it is not answered by the repeats',
      (tester) async {
    final (server, hub) = await open(tester, strict());
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await holdEnter(tester);
    expect(server.picks, 1);
    expect(server.sent('answer_check'), isEmpty);
    expect(find.text('Bol to posledný kus BRZ-100 na mieste A-01-02?'), findsOneWidget);
  });

  testWidgets('the question after the pick names the item; Enter answers yes, ESC no', (tester) async {
    final fake = strict()
      ..pickRows.add({
        'task_id': 8, 'order_id': 3, 'erp_doc_no': 'VY-001', 'item_id': 41, 'sku': 'FIL-200',
        'item_name': 'Olejový filter', 'uom': 'ks', 'location_id': 102, 'place_code': 'B-05-01',
        'location_code': 'B-05-01', 'qty_to_pick': '1.000', 'later_at': null,
      });
    final (server, hub) = await open(tester, fake);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await key(tester, LogicalKeyboardKey.enter);
    expect(find.text('Bol to posledný kus BRZ-100 na mieste A-01-02?'), findsOneWidget);
    await key(tester, LogicalKeyboardKey.enter);
    expect(server.sent('answer_check').single, containsPair('ok', true));

    server.askAfterPick = {'question': 'empty', 'location_id': 102, 'item_id': 41};
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '8580000000099');
    await key(tester, LogicalKeyboardKey.enter);
    await key(tester, LogicalKeyboardKey.escape);
    expect(server.sent('answer_check').last, containsPair('ok', false));
    expect(server.picks, 2);
  });
}
