import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/ui_log.dart';

import 'review_helpers.dart';

/// Review 12.12.2026: operator situations the suite does not simulate. Each test describes what a picker on the
/// floor needs; a red test = a gap in the app, a green one = the behaviour is right but nothing in test/ guards it.

Iterable<Map> _busyInput() => [
      for (final e in uiLog.queue)
        if (e['k'] == 'msg' && (e['d'] as Map)['level'] == 'busy_input') e['d'] as Map,
    ];

void main() {
  // R1 — a scan while the question after the pick is open
  testWidgets('R1 scan while the question "last piece?" is open is not lost without a sign', (tester) async {
    final (server, hub, _, _, _) = await openPick(tester, twoRows());
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await key(tester, LogicalKeyboardKey.enter); // pick 2 -> question
    expect(find.byKey(const Key('ask.yes')), findsOneWidget);
    uiLog.queue.clear();

    await scan(tester, hub, 'B-05-01'); // the picker already walked on and scans the next place
    final noticed = _busyInput().isNotEmpty || find.textContaining('B-05-01').evaluate().length > 1;
    expect(noticed, isTrue, reason: 'the scan vanished: no buzz, no record, no text (the question covers the screen)');
    uiLog.queue.clear();
  });

  // R2 — the pick is written, the reload of the rows is lost: the screen must not offer the same pick again
  testWidgets('R2 pick written, reload lost: the screen does not look like the pick failed', (tester) async {
    final (server, hub, wifi, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await key(tester, LogicalKeyboardKey.digit1); // only 1 of 2 on the shelf now
    wifi.loseNextGet = '/v1/work/pick';
    await key(tester, LogicalKeyboardKey.enter);
    expect(server.pickedQty, {7: 1});

    // what the picker sees: red "network" banner, the same item, the same quantity, the confirm button
    final confirm = find.byKey(const Key('pick.confirm'));
    final looksUnsent = confirm.evaluate().isNotEmpty && tester.widget<ButtonStyleButton>(confirm).onPressed != null;
    final seen = 'message "${message(tester)}", prompt "${prompt(tester)}", '
        'confirm "${looksUnsent ? tester.widget<Text>(find.descendant(of: confirm, matching: find.byType(Text)).first).data : '-'}"';
    if (looksUnsent) {
      await key(tester, LogicalKeyboardKey.enter); // "it did not go through" -> again
    }
    expect(server.pickedQty, {7: 1}, reason: 'one piece in the hand, the system has ${server.pickedQty[7]} '
        '(screen after the lost reload: $seen)');
  });

  // R3 — 401 while "Retry" waits: the unsent step vanishes with the screen
  testWidgets('R3 session ended on the server while a step waits for Retry: the person is told', (tester) async {
    final (server, hub, _, session, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    server.loseNextAnswer = true;
    await key(tester, LogicalKeyboardKey.enter);
    expect(find.byKey(const Key('work.retry')), findsOneWidget);
    server.session = null; // the admin ended the session / the same login on another reader
    await tester.tap(find.byKey(const Key('work.retry')));
    await tester.pumpAndSettle();
    expect(session.stage, Stage.loggedOut);
    final told = find.textContaining('odhlás').evaluate().isNotEmpty || find.textContaining('Prihlásenie vypršalo').evaluate().isNotEmpty;
    expect(told, isTrue, reason: 'login screen without a word why; the pick of 2 is written, the picker does not know');
  });

  // R4 — the reader goes to the pocket with "Retry" on screen, back after the idle limit
  testWidgets('R4 back from the pocket after the idle limit while a step waits for Retry', (tester) async {
    final (server, hub, _, session, clock) = await openPick(tester, twoRows()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    server.loseNextAnswer = true;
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
    expect(session.stage, Stage.loggedIn,
        reason: 'logged out with an unanswered step; the step id is lost, the next try is a new step');
  });

  // R5 — Android Back (or a swipe) while the question is open
  testWidgets('R5 Back while the question after the pick is open: the answer is not silently skipped', (tester) async {
    final (server, hub, _, _, _) = await openPick(tester, twoRows());
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await key(tester, LogicalKeyboardKey.enter);
    expect(find.byKey(const Key('ask.yes')), findsOneWidget);
    // the system Back key, as Android sends it
    await tester.binding.defaultBinaryMessenger.handlePlatformMessage('flutter/navigation',
        SystemChannels.navigation.codec.encodeMethodCall(const MethodCall('popRoute')), (_) {});
    await tester.pumpAndSettle();
    final stillAsked = find.byKey(const Key('ask.yes')).evaluate().isNotEmpty;
    expect(stillAsked || server.sent('answer_check').isNotEmpty, isTrue,
        reason: 'the question vanished, no answer_check was sent; prompt now "${prompt(tester)}"');
  });

  // R6 — the answer comes after the 15 s timeout of the app (weak signal at the end of an aisle)
  testWidgets('R6 answer after 20 s: Retry after the timeout, the pick is written once', (tester) async {
    final (server, hub, _, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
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

  // R7 — the place is refused by a server error that is not a refusal (500 from the application)
  testWidgets('R7 HTTP 500 with an HTML page during a pick: the picker gets words, not "HTTP 500"', (tester) async {
    final (server, hub, _, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    server.proxyNextAnswer = 500; // the step is written, the answer is an error page
    await key(tester, LogicalKeyboardKey.enter);
    expect(message(tester), isNot(contains('HTTP')), reason: 'message: "${message(tester)}"');
    expect(find.byKey(const Key('work.retry')), findsOneWidget,
        reason: 'a 500 after the write leaves the step unknown; without Retry the next try is a new step id');
  });

  // R8 — a digit typed by hand and Enter pressed right after it (gloves: both keys almost at once)
  testWidgets('R8 digit then Enter within 50 ms is a quantity and a confirm, not a scan of "1"', (tester) async {
    final (server, hub, _, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await tester.sendKeyEvent(LogicalKeyboardKey.digit1);
    await tester.pump(const Duration(milliseconds: 50));
    await tester.sendKeyEvent(LogicalKeyboardKey.enter);
    await tester.pump(const Duration(milliseconds: 150));
    await tester.pumpAndSettle();
    expect(message(tester), isNot(contains('1')), reason: 'message "${message(tester)}"');
    expect(server.sent('pick').map((c) => c['qty']), ['1']);
  });

  // R9 — a keyboard (Bluetooth) scanner that pauses 100 ms inside the code at the quantity step
  testWidgets('R9 keyboard scanner with a 100 ms hiccup inside the code does not type into the quantity',
      (tester) async {
    final (server, hub, _, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    final qty = find.byKey(const Key('pick.qty'));
    const keys = {'8': LogicalKeyboardKey.digit8, '5': LogicalKeyboardKey.digit5, '0': LogicalKeyboardKey.digit0,
                  '1': LogicalKeyboardKey.digit1};
    for (final (i, ch) in '8580000000001'.split('').indexed) {
      await tester.sendKeyEvent(keys[ch]!);
      await tester.pump(Duration(milliseconds: i == 6 ? 100 : 5));
    }
    await tester.sendKeyEvent(LogicalKeyboardKey.enter);
    await tester.pump(const Duration(milliseconds: 150));
    await tester.pumpAndSettle();
    expect(tester.widget<TextField>(qty).controller!.text, '2',
        reason: 'the quantity became part of the EAN; message "${message(tester)}"');
  });

  // R10 — SSCC label printed as GS1-128 with AI (00): the scanner sends 00 + 18 digits
  testWidgets('R10 parcel label GS1-128 "]C100…" (AI 00 + SSCC) is taken as the SSCC', (tester) async {
    final (server, hub, _, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await scan(tester, hub, ']C100000000000000000123');
    expect(prompt(tester), startsWith('Naskenuj miesto'), reason: 'message "${message(tester)}"');
  });

}
