import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:stowmesh_scanner/screens/receive.dart';
import 'package:stowmesh_scanner/screens/returns.dart';

import 'fake_server.dart';
import 'review_helpers.dart';
import 'zebra_screen.dart';

/// Review of the app tests 12.12.2026 (v16): situations of the floor the suite did not simulate. Every test was red
/// on b3a4330 (or guards a behaviour nothing else guarded) and stays as a regression test.
void main() {
  setUpAll(loadRealFonts);

  // A1 — the pick is written, the reload of the rows is lost: the screen must not offer the same pick again
  testWidgets('R2 pick written, reload lost: the screen does not look like the pick failed', (tester) async {
    final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await key(tester, LogicalKeyboardKey.digit1); // only 1 of 2 on the shelf now
    server.loseNextGet = '/v1/work/pick';
    await key(tester, LogicalKeyboardKey.enter);
    expect(server.pickedQty, {7: 1});
    expect(message(tester), 'Vychystané 1 ks. Zoznam sa nenačítal — pokračuj, server krok skontroluje');

    final confirm = find.byKey(const Key('pick.confirm'));
    if (confirm.evaluate().isNotEmpty && tester.widget<ButtonStyleButton>(confirm).onPressed != null) {
      await key(tester, LogicalKeyboardKey.enter); // "it did not go through" -> again
    }
    expect(server.pickedQty, {7: 1}, reason: 'one piece in the hand, the system has ${server.pickedQty[7]}');
    expect(prompt(tester), 'Naskenuj miesto A-01-02'); // the rest (1) is still to pick, from the place again
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    expect(tester.widget<TextField>(find.byKey(const Key('pick.qty'))).controller!.text, '1');
  });

  testWidgets('R2b "later" written, reload lost: the row goes last here too', (tester) async {
    final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    server.loseNextGet = '/v1/work/pick';
    await tester.tap(find.byKey(const Key('pick.later')));
    await tester.pumpAndSettle();
    expect(server.sent('pick_later'), hasLength(1));
    expect(prompt(tester), 'Naskenuj miesto B-05-01');
  });

  // T2 — the fake server refuses what the real one refuses
  testWidgets('P2 fake server: a pick of the brake pads from the filters\' tag is refused', (tester) async {
    final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'TG0000000034'); // tag with FILTERS on the ramp, the task wants brake pads
    await key(tester, LogicalKeyboardKey.enter);
    expect(server.refused, 1, reason: 'brake pads accepted from a tag of filters: ${server.sent('pick').last}');
    expect(message(tester), 'Nálepka TG0000000034 patrí inému artiklu');
    expect(server.pickedQty, isEmpty);
  });

  testWidgets('P2b fake server: "later" for a row closed meanwhile is refused, not applied to another row',
      (tester) async {
    final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    server.pickRows.removeAt(0); // brake pads picked on the other reader
    await tester.tap(find.byKey(const Key('pick.later')));
    await tester.pumpAndSettle();
    expect(server.refused, 1);
    expect(prompt(tester), 'Naskenuj miesto B-05-01'); // reloaded: the filters are next
  });

  // A2 — the keypad of the reader at the quantity on the other work screens (the pilot fix was on picking only)
  group('A2 keypad at the quantity', () {
    setUp(forgetReceivingPlace);

    testWidgets('count: the counted quantity typed on the keypad, Enter confirms', (tester) async {
      final (server, hub) =
          await openTile(tester, FakeServer()..userCommands = ['count_scan', 'finish_location'], 'menu.count');
      await scan(tester, hub, 'A-01-02');
      await scan(tester, hub, '8580000000001');
      await typeOnKeypad(tester, '12');
      expect(field(tester, 'count.qty'), '12', reason: 'the keys of the reader did nothing (no focused field)');
      await key(tester, LogicalKeyboardKey.enter);
      expect(server.sent('count_scan').single['qty'], '12');
      await key(tester, LogicalKeyboardKey.enter); // a second Enter at the next item step adds nothing
      expect(server.sent('count_scan'), hasLength(1));
    });

    testWidgets('count: after tapping the field the keypad types, Enter confirms', (tester) async {
      final (server, hub) =
          await openTile(tester, FakeServer()..userCommands = ['count_scan', 'finish_location'], 'menu.count');
      await scan(tester, hub, 'A-01-02');
      await scan(tester, hub, '8580000000001');
      await tester.tap(find.byKey(const Key('count.qty')));
      await tester.pumpAndSettle();
      await typeOnKeypad(tester, '12');
      expect(field(tester, 'count.qty'), '12');
      await key(tester, LogicalKeyboardKey.enter);
      expect(server.sent('count_scan'), hasLength(1), reason: 'Enter in the focused field confirmed nothing');
    });

    testWidgets('receive: the received quantity typed on the keypad, Enter confirms', (tester) async {
      final (server, hub) = await openTile(tester,
          FakeServer()..userCommands = ['receive', 'correct_receipt', 'close_receipt', 'putaway'], 'menu.receive');
      await tester.tap(find.byKey(const Key('recv.order.7')));
      await tester.pumpAndSettle();
      await scan(tester, hub, 'rampa');
      await scan(tester, hub, '8580000000099');
      await typeOnKeypad(tester, '5');
      expect(field(tester, 'recv.qty'), '5');
      await key(tester, LogicalKeyboardKey.enter);
      expect(server.sent('receive').single['qty'], '5');
    });

    testWidgets('putaway: the first digit replaces the suggested quantity, Enter confirms', (tester) async {
      final (server, hub) = await openTile(tester, FakeServer(), 'menu.putaway');
      await scan(tester, hub, '8580000000001');
      await scan(tester, hub, 'A-01-02');
      expect(field(tester, 'put.qty'), '10');
      await typeOnKeypad(tester, '4');
      expect(field(tester, 'put.qty'), '4');
      await key(tester, LogicalKeyboardKey.enter);
      expect(server.sent('putaway').single['qty'], '4');
    });

    testWidgets('putaway: Enter held down sends one step', (tester) async {
      final (server, hub) = await openTile(tester, FakeServer(), 'menu.putaway');
      await scan(tester, hub, '8580000000001');
      await scan(tester, hub, 'A-01-02');
      await tester.sendKeyDownEvent(LogicalKeyboardKey.enter);
      await tester.pump(const Duration(milliseconds: 400));
      for (var i = 0; i < 15; i++) {
        await tester.sendKeyRepeatEvent(LogicalKeyboardKey.enter);
        await tester.pump(const Duration(milliseconds: 50));
      }
      await tester.sendKeyUpEvent(LogicalKeyboardKey.enter);
      await tester.pumpAndSettle();
      expect(server.sent('putaway'), hasLength(1));
    });

    testWidgets('putaway: Enter held down in the tapped field sends one step', (tester) async {
      final (server, hub) = await openTile(tester, FakeServer(), 'menu.putaway');
      await scan(tester, hub, '8580000000001');
      await scan(tester, hub, 'A-01-02');
      await tester.tap(find.byKey(const Key('put.qty')));
      await tester.pumpAndSettle();
      await tester.sendKeyDownEvent(LogicalKeyboardKey.enter);
      for (var i = 0; i < 10; i++) {
        await tester.sendKeyRepeatEvent(LogicalKeyboardKey.enter);
        await tester.pump(const Duration(milliseconds: 50));
      }
      await tester.sendKeyUpEvent(LogicalKeyboardKey.enter);
      await tester.pumpAndSettle();
      expect(server.sent('putaway'), hasLength(1));
    });

    testWidgets('customer return: the quantity typed on the keypad, Enter confirms', (tester) async {
      forgetReturnPlaces();
      final (server, hub) = await openTile(tester,
          FakeServer()..userCommands = ['receive_return', 'correct_receipt', 'close_receipt'], 'menu.returns');
      await tester.tap(find.byKey(const Key('ret.order.5')));
      await tester.pumpAndSettle();
      await scan(tester, hub, '8580000000001');
      await typeOnKeypad(tester, '2');
      expect(field(tester, 'ret.qty'), '2');
      for (final k in ['ret.cond.sellable', 'ret.reason.WRONG_PART']) {
        await tester.ensureVisible(find.byKey(Key(k)));
        await tester.pumpAndSettle();
        await tester.tap(find.byKey(Key(k)));
        await tester.pumpAndSettle();
      }
      await key(tester, LogicalKeyboardKey.enter);
      expect(prompt(tester), 'Naskenuj miesto pre predajný tovar'); // Enter = confirm: the place comes next
      await scan(tester, hub, 'RAMPA');
      expect(server.sent('receive_return').single['qty'], '2');
    });

    testWidgets('lend: the quantity typed on the keypad, Enter lends', (tester) async {
      final (server, hub) = await openTile(tester, FakeServer()..userCommands = ['lend', 'return_loan'], 'menu.loans');
      await scan(tester, hub, 'OS-42'); // a known card starts lending to him
      await scan(tester, hub, 'A-01-02');
      await scan(tester, hub, '8580000000001');
      await typeOnKeypad(tester, '3');
      expect(field(tester, 'loan.qty'), '3');
      await key(tester, LogicalKeyboardKey.enter);
      expect(server.sent('lend').single['qty'], '3');
    });
  });

  // Green on b3a4330, but nothing guarded them
  testWidgets('P1 the row was picked on another reader meanwhile: a clear message, then the next row',
      (tester) async {
    final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    server.pickRows.removeAt(0); // the colleague's reader picked the brake pads
    await key(tester, LogicalKeyboardKey.enter);
    expect(message(tester), 'Úloha je už uzavretá');
    expect(prompt(tester), 'Naskenuj miesto B-05-01');
    expect(server.picks, 0);
  });

  testWidgets('R6 answer after 20 s: Retry after the timeout, the pick is written once', (tester) async {
    final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    server.latency = const Duration(seconds: 20);
    await tester.sendKeyEvent(LogicalKeyboardKey.enter);
    await tester.pump();
    await tester.pump();
    await tester.pump(const Duration(seconds: 10));
    expect(find.textContaining('10 s'), findsOneWidget, reason: 'seconds of waiting');
    await tester.pump(const Duration(seconds: 6)); // 16 s: the app gave up
    expect(find.byKey(const Key('work.retry')), findsOneWidget);
    server.latency = const Duration(seconds: 1);
    await tester.tap(find.byKey(const Key('work.retry')));
    await tester.pump(const Duration(seconds: 30));
    await tester.pumpAndSettle();
    expect(server.sent('pick'), hasLength(2));
    expect(server.picks, 1, reason: 'the late first try and Retry carry the same step id');
    expect(find.byKey(const Key('work.retry')), findsNothing);
  });

  testWidgets('P5 Zebra, font ×1.15: the question after the pick shows the text and both answers', (tester) async {
    final (_, hub, _, _) = await openPick(tester, twoRows(), zebra: true, fontScale: 1.15);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await key(tester, LogicalKeyboardKey.enter);
    expect(tester.takeException(), isNull);
    for (final k in ['ask.yes', 'ask.no']) {
      final r = tester.getRect(find.byKey(Key(k)));
      expect(r.bottom <= 533 - zebraNav && r.top >= zebraStatus, isTrue, reason: '$k at $r');
    }
  });

  testWidgets('P6 Zebra, font ×1.15: the lost-answer banner shows the text and "Retry" whole', (tester) async {
    final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null, zebra: true, fontScale: 1.15);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    server.loseNextAnswer = true;
    await key(tester, LogicalKeyboardKey.enter);
    expect(tester.takeException(), isNull);
    final retry = tester.getRect(find.byKey(const Key('work.retry')));
    expect(retry.width >= 44 && retry.height >= 44, isTrue, reason: 'Retry $retry is smaller than a finger');
    expect(retry.bottom <= 533 - zebraNav, isTrue, reason: 'Retry $retry below the screen');
  });
}
