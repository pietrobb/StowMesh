import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/receive.dart';
import 'package:stowmesh_scanner/screens/returns.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/ui_log.dart';
import 'package:stowmesh_scanner/widgets/scan_bar.dart' show PadAnswer;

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

  // R5 — the small gaps A3–A10
  group('R5', () {
    Iterable<Map> busyInput() => [
          for (final e in uiLog.queue)
            if (e['k'] == 'msg' && (e['d'] as Map)['level'] == 'busy_input') e['d'] as Map,
        ];

    Future<void> toQty(WidgetTester tester, ScanHub hub) async {
      await scan(tester, hub, '000000000000000123');
      await scan(tester, hub, 'A-01-02');
      await scan(tester, hub, '8580000000001');
    }

    // A3
    testWidgets('R1 scan while the question "last piece?" is open is not lost without a sign', (tester) async {
      final (server, hub, _, _) = await openPick(tester, twoRows());
      await toQty(tester, hub);
      await key(tester, LogicalKeyboardKey.enter); // pick 2 -> question
      expect(find.byKey(const Key('ask.yes')), findsOneWidget);
      uiLog.queue.clear();
      await scan(tester, hub, 'B-05-01'); // the picker already walked on and scans the next place
      expect(busyInput(), isNotEmpty, reason: 'the scan vanished: no buzz, no record');
      expect(find.byKey(const Key('ask.answer_first')), findsOneWidget, reason: 'the panel does not say why');
      expect(find.byKey(const Key('ask.yes')), findsOneWidget);
      await key(tester, LogicalKeyboardKey.enter); // the answer still works
      expect(server.sent('answer_check'), hasLength(1));
      uiLog.queue.clear();
    });

    // A7
    testWidgets('R5 Back while the question after the pick is open: the question stays', (tester) async {
      final (server, hub, _, _) = await openPick(tester, twoRows());
      await toQty(tester, hub);
      await key(tester, LogicalKeyboardKey.enter);
      expect(find.byKey(const Key('ask.yes')), findsOneWidget);
      await tester.binding.handlePopRoute(); // the system Back key, as Android sends it
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('ask.yes')), findsOneWidget, reason: 'the question vanished without an answer');
      expect(find.byKey(const Key('ask.answer_first')), findsOneWidget);
      await tester.tap(find.byKey(const Key('ask.no')));
      await tester.pumpAndSettle();
      expect(server.sent('answer_check').single['ok'], false);
    });

    // R4 simulator (seeds 7117, 7134, 7291): the document opened while the Wi-Fi dropped the answer
    testWidgets('R4 a document whose rows did not load offers Retry, and a scan does not make it "done"',
        (tester) async {
      final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
      await tester.binding.handlePopRoute(); // back to the list
      await tester.pumpAndSettle();
      server.loseNextGet = '/v1/work/pick';
      await tester.tap(find.byKey(const Key('pick.7.A-01-02')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('work.error')), findsOneWidget);
      await scan(tester, hub, '000000000000000123');
      expect(prompt(tester), isNot(isEmpty), reason: 'an empty screen without rows, with nothing to do');
      expect(find.byKey(const Key('work.retry')), findsOneWidget, reason: 'no way to load the rows again');
      await tester.tap(find.byKey(const Key('work.retry')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('work.error')), findsNothing);
      await scan(tester, hub, '000000000000000123');
      expect(prompt(tester), 'Naskenuj miesto A-01-02');
    });

    // R4 simulator (seed 9824): the answer to "close the parcel" got lost
    testWidgets('R4 Retry of a closed parcel whose answer got lost finishes the closing', (tester) async {
      final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
      await scan(tester, hub, '000000000000000123');
      server.loseNextAnswer = true;
      await tester.tap(find.byKey(const Key('pick.close_parcel_now')));
      await tester.pump(PadAnswer.armAfter);
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('ask.yes')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('work.retry')), findsOneWidget);
      await tester.tap(find.byKey(const Key('work.retry')));
      await tester.pumpAndSettle();
      expect(server.sent('close_parcel'), hasLength(2)); // the same step again
      expect(prompt(tester), 'Naskenuj štítok balíka', reason: 'the closed parcel is still the current one');
      expect(find.byKey(const Key('work.error')), findsNothing);
    });

    testWidgets('R4 Retry of an opened parcel whose answer got lost takes the parcel', (tester) async {
      final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
      server.loseNextAnswer = true;
      await scan(tester, hub, '000000000000000123');
      await tester.tap(find.byKey(const Key('work.retry')));
      await tester.pumpAndSettle();
      expect(server.sent('open_parcel'), hasLength(2));
      expect(prompt(tester), 'Naskenuj miesto A-01-02', reason: 'Retry went through but the parcel was not taken');
    });

    // R4 simulator: a slip on "not found" / "close", then the habitual Enter wrote it
    testWidgets('R4 Enter does not answer "not found?" and "close the parcel?", a tap does', (tester) async {
      final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
      await scan(tester, hub, '000000000000000123');
      await scan(tester, hub, 'A-01-02');
      await tester.tap(find.byKey(const Key('pick.short')));
      await tester.pumpAndSettle();
      await key(tester, LogicalKeyboardKey.enter);
      expect(server.sent('pick_short'), isEmpty, reason: 'Enter wrote "not found"');
      expect(find.byKey(const Key('ask.yes')), findsOneWidget);
      expect(find.text('Tu Enter neplatí — ťukni Áno alebo Nie'), findsOneWidget);
      await key(tester, LogicalKeyboardKey.escape); // ESC is "no"
      expect(find.byKey(const Key('ask.yes')), findsNothing);
      await tester.tap(find.byKey(const Key('pick.close_parcel_now')));
      final opened = tester.binding.clock.now();
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 300)); // the panel slid up
      await tester.tap(find.byKey(const Key('ask.yes'))); // a second tap at once: where "Later" was is now "Yes"
      await tester.pumpAndSettle();
      expect(server.sent('close_parcel'), isEmpty,
          reason: 'a tap ${tester.binding.clock.now().difference(opened).inMilliseconds} ms after the question '
              'appeared closed the parcel');
      expect(find.text('Najprv odpovedz na otázku'), findsOneWidget);
      await key(tester, LogicalKeyboardKey.enter);
      expect(server.sent('close_parcel'), isEmpty, reason: 'Enter closed the parcel');
      await tester.pump(PadAnswer.armAfter); // the person reads the question
      await tester.tap(find.byKey(const Key('ask.yes')));
      await tester.pumpAndSettle();
      expect(server.sent('close_parcel'), hasLength(1));
    });

    // A4
    testWidgets('P3 Zebra: "+" and "close parcel" are far apart and closing asks first', (tester) async {
      final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null, zebra: true);
      await scan(tester, hub, '000000000000000123');
      final plus = tester.getRect(find.byKey(const Key('pick.new_parcel')));
      final close = tester.getRect(find.byKey(const Key('pick.close_parcel_now')));
      expect(close.left - plus.right, greaterThanOrEqualTo(16), reason: '+ $plus, close $close');
      await tester.tapAt(plus.centerRight + const Offset(10, 0)); // a glove beside the aim
      await tester.pumpAndSettle();
      expect(server.sent('close_parcel'), isEmpty);
      await tester.tap(find.byKey(const Key('pick.close_parcel_now')));
      await tester.pumpAndSettle();
      expect(server.sent('close_parcel'), isEmpty, reason: 'closed without a question');
      await tester.tap(find.byKey(const Key('ask.no')));
      await tester.pumpAndSettle();
      expect(server.sent('close_parcel'), isEmpty);
      await tester.tap(find.byKey(const Key('pick.close_parcel_now')));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('ask.yes')));
      await tester.pumpAndSettle();
      expect(server.sent('close_parcel'), hasLength(1));
      expect(prompt(tester), 'Naskenuj štítok balíka');
    });

    // A5
    testWidgets('R8 digit then Enter within 50 ms is a quantity and a confirm, not a scan of "1"', (tester) async {
      final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
      await toQty(tester, hub);
      await tester.sendKeyEvent(LogicalKeyboardKey.digit1);
      await tester.pump(const Duration(milliseconds: 50));
      await tester.sendKeyEvent(LogicalKeyboardKey.enter);
      await tester.pump(const Duration(milliseconds: 150));
      await tester.pumpAndSettle();
      expect(server.sent('pick').map((c) => c['qty']), ['1'], reason: 'message "${message(tester)}"');
    });

    testWidgets('R9 keyboard scanner with a 100 ms hiccup inside the code does not type into the quantity',
        (tester) async {
      final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
      await toQty(tester, hub);
      final codes = <String>[];
      final sub = hub.scans.listen((s) => codes.add(s.code));
      addTearDown(sub.cancel);
      const keys = {'8': LogicalKeyboardKey.digit8, '5': LogicalKeyboardKey.digit5, '0': LogicalKeyboardKey.digit0,
                    '1': LogicalKeyboardKey.digit1};
      for (final (i, ch) in '8580000000001'.split('').indexed) {
        await tester.sendKeyEvent(keys[ch]!);
        await tester.pump(Duration(milliseconds: i == 6 ? 100 : 5));
      }
      await tester.sendKeyEvent(LogicalKeyboardKey.enter);
      await tester.pump(const Duration(milliseconds: 150));
      await tester.pumpAndSettle();
      expect(codes, ['8580000000001']);
      expect(field(tester, 'pick.qty'), isNot(contains('858')), reason: 'the quantity became part of the EAN');
    });

    testWidgets('a keyboard scanner without Enter at the end still gives a scan, not typed digits', (tester) async {
      final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
      await scan(tester, hub, '000000000000000123');
      await scan(tester, hub, 'A-01-02');
      for (final ch in '8580000000001'.split('')) {
        await tester.sendKeyEvent(ch == '8' ? LogicalKeyboardKey.digit8 : ch == '5' ? LogicalKeyboardKey.digit5
            : ch == '1' ? LogicalKeyboardKey.digit1 : LogicalKeyboardKey.digit0);
        await tester.pump(const Duration(milliseconds: 5));
      }
      await tester.pump(const Duration(seconds: 1));
      await tester.pumpAndSettle();
      expect(prompt(tester), 'Skontroluj počet a potvrď');
    });

    // A6
    testWidgets('R3 session ended on the server while a step waits for Retry: told, the step kept', (tester) async {
      final (server, hub, session, _) = await openPick(tester, twoRows()..askAfterPick = null);
      await toQty(tester, hub);
      server.loseNextAnswer = true;
      await key(tester, LogicalKeyboardKey.enter);
      expect(find.byKey(const Key('work.retry')), findsOneWidget);
      final step = server.sent('pick').single['step_id'];
      server.session = null; // the admin ended the session / the same login on another reader
      await tester.tap(find.byKey(const Key('work.retry')));
      await tester.pumpAndSettle();
      expect(session.stage, Stage.loggedOut);
      // the login screen speaks the language of the device (English in the tests), not of the person
      expect(tester.widget<Text>(find.byKey(const Key('login.why'))).data,
          'The server logged you out. The last step may not have gone through — when you log in, it is sent again.');
      await session.login('jano', '1234');
      await tester.pumpAndSettle();
      expect(server.sent('pick').last['step_id'], step, reason: 'the same step id, never a new step');
      expect(server.picks, 1);
      expect(tester.widget<Text>(find.byKey(const Key('home.notice'))).data,
          'Posledný krok pred odhlásením je zapísaný');
    });

    testWidgets('R4 back from the pocket after the idle limit while a step waits for Retry', (tester) async {
      final (server, hub, session, clock) = await openPick(tester, twoRows()..askAfterPick = null);
      await toQty(tester, hub);
      server.loseNextRequest = true; // this time the step never reached the server
      await key(tester, LogicalKeyboardKey.enter);
      expect(find.byKey(const Key('work.retry')), findsOneWidget);
      for (final s in [AppLifecycleState.inactive, AppLifecycleState.hidden, AppLifecycleState.paused]) {
        tester.binding.handleAppLifecycleStateChanged(s);
      }
      clock.now = clock.now.add(const Duration(minutes: 31));
      for (final s in [AppLifecycleState.hidden, AppLifecycleState.inactive, AppLifecycleState.resumed]) {
        tester.binding.handleAppLifecycleStateChanged(s);
      }
      await tester.pumpAndSettle();
      expect(session.stage, Stage.loggedOut);
      expect(tester.widget<Text>(find.byKey(const Key('login.why'))).data,
          'Logged out after a long idle time. The last step may not have gone through — when you log in, it is sent again.');
      await session.login('jano', '1234');
      await tester.pumpAndSettle();
      expect(server.picks, 1, reason: 'the step was sent after the login');
      expect(server.sent('pick').map((c) => c['step_id']).toSet(), hasLength(1));
    });

    testWidgets('A6 another person logs in: the step is not sent under their name', (tester) async {
      final (server, hub, session, _) = await openPick(tester, twoRows()..askAfterPick = null);
      await toQty(tester, hub);
      server.loseNextRequest = true;
      await key(tester, LogicalKeyboardKey.enter);
      server.session = null;
      await tester.tap(find.byKey(const Key('work.retry')));
      await tester.pumpAndSettle();
      await session.login('fero', '1234'); // another person on the same reader
      await tester.pumpAndSettle();
      expect(server.picks, 0);
      expect(tester.widget<Text>(find.byKey(const Key('home.notice'))).data,
          'Posledný krok predchádzajúceho človeka nemusel prejsť — nech ho skontroluje');
    });

    // A8
    testWidgets('P4 the reader is locked upright: a turned reader does not break the quantity step', (tester) async {
      final calls = <MethodCall>[];
      tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(SystemChannels.platform, (c) async {
        calls.add(c);
        return null;
      });
      addTearDown(() => tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(SystemChannels.platform, null));
      await openPick(tester, twoRows()..askAfterPick = null, zebra: true);
      expect(
          calls.where((c) => c.method == 'SystemChrome.setPreferredOrientations').map((c) => c.arguments).toList(),
          [['DeviceOrientation.portraitUp']]);
      final manifest = File('android/app/src/main/AndroidManifest.xml').readAsStringSync();
      expect(manifest, contains('android:screenOrientation="portrait"'));
    });

    // A9
    testWidgets('R7 HTTP 500 with an HTML page during a pick: words and Retry with the same step', (tester) async {
      final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
      await toQty(tester, hub);
      server.proxyNextAnswer = 500; // the step is written, the answer is an error page
      await key(tester, LogicalKeyboardKey.enter);
      expect(message(tester), isNot(contains('HTTP')), reason: 'message: "${message(tester)}"');
      expect(find.byKey(const Key('work.retry')), findsOneWidget);
      await tester.tap(find.byKey(const Key('work.retry')));
      await tester.pumpAndSettle();
      expect(server.picks, 1);
      expect(server.sent('pick').map((c) => c['step_id']).toSet(), hasLength(1));
    });

    // A10
    testWidgets('R10 parcel label GS1-128 "]C100…" (AI 00 + SSCC) is taken as the SSCC', (tester) async {
      final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
      await scan(tester, hub, ']C100000000000000000123');
      expect(prompt(tester), startsWith('Naskenuj miesto'), reason: 'message "${message(tester)}"');
      expect(server.sent('open_parcel').single['sscc'], '000000000000000123');
    });
  });
}
