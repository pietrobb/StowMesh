import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/count.dart';
import 'package:stowmesh_scanner/screens/receive.dart';
import 'package:stowmesh_scanner/ui_log.dart';

import 'fake_server.dart';
import 'review_helpers.dart' show key, message, prompt, scan, typeOnKeypad;

/// Faults of the app found by the careless-operator simulators (count_monkey_test, receive_monkey_test), one test
/// each, red until the fix in main. They are skipped so that `flutter test` passes, and the release gate refuses a
/// skipped test on purpose: a finding cannot be forgotten. The fix removes the skip (and the "known finding" note
/// in the simulator). The list is in README_sim.md.

/// The receiver on PR-7 (10 brake pads, 5 filters), with the keypad of the reader.
Future<FakeServer> _receipt(WidgetTester tester, ScanHub hub, {bool open = true}) async {
  forgetReceivingPlace();
  final server = FakeServer()..userCommands = ['receive', 'correct_receipt', 'close_receipt'];
  final session = newSession(server);
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.receive')));
  await tester.pumpAndSettle();
  hub.startKeyboard();
  addTearDown(hub.dispose);
  if (open) {
    await tester.tap(find.byKey(const Key('recv.order.7')));
    await tester.pumpAndSettle();
  }
  return server;
}

void main() {
  // S01 (receive simulator): the receiver opens "best before" to type the date from the package, sees the next carton
  // and scans it. The date picker is on top, the scan goes nowhere: no buzz, no word, nothing in the record of the
  // app use. After closing the picker the reader shows the old item as if the scan never happened — the same
  // "it does not react" as the pilot video (a yes/no question already says such a scan was not taken).
  group('S01', () {
    testWidgets('S01 a scan while the date picker is open does not vanish without a sign', (tester) async {
      final hub = ScanHub();
      await _receipt(tester, hub);
      await scan(tester, hub, 'RAMPA');
      await scan(tester, hub, '8580000000001');
      await tester.tap(find.byKey(const Key('recv.best_before')));
      await tester.pumpAndSettle();
      expect(find.byType(DatePickerDialog), findsOneWidget);
      uiLog.queue.clear();

      hub.add(const Scan('8580000000099', ScanSource.device));
      await tester.pumpAndSettle();
      final noticed = uiLog.queue.any((e) => e['k'] == 'msg' && (e['d'] as Map)['level'] == 'busy_input');
      expect(noticed, isTrue, reason: 'the scan vanished: no buzz, no word in the picker, no record');
    });
  }, skip: 'nález S01 — oprava v main');

  // S02 (receive simulator): the receiver opens the receipt where the Wi-Fi is weak and the answer with its lines is
  // lost. The screen shows the receipt without lines and without Retry; every item the receiver scans is "not on
  // this receipt" — the wrong reason, so they put the goods aside as not ordered. Only Back and opening the receipt
  // again help, and nothing says so (a pick document opened that way offers Retry).
  group('S02', () {
    testWidgets(
      'S02 a receipt opened while its answer got lost offers Retry, and an item is not "not on the receipt"',
      (tester) async {
        final hub = ScanHub();
        final server = await _receipt(tester, hub, open: false);
        server.loseNextGet = '/v1/inbound-orders/';
        await tester.tap(find.byKey(const Key('recv.order.7')));
        await tester.pumpAndSettle();
        await scan(tester, hub, 'RAMPA');
        await scan(tester, hub, '8580000000001');
        expect(
          message(tester),
          isNot(contains('nie je na tejto príjemke')),
          reason: 'the brake pads are on the receipt; the lines only did not load',
        );
        expect(find.byKey(const Key('work.retry')), findsOneWidget, reason: 'no way to load the lines but Back');
      },
    );
  }, skip: 'nález S02 — oprava v main');

  // S03 (receive simulator): the receiver counts 3 brake pads and confirms; the receipt is written, but the reload of
  // the lines after it is lost. The screen shows only the red "server not reachable", the quantity step is gone,
  // the green "received 3" never comes — it looks like nothing was received, so the receiver scans and confirms
  // again: 6 in the system, 3 on the ramp. "Take back the last scan" has the same reload after it. Picking had
  // the same once (now it says in orange "list did not load, the server checks the step").
  group('S03', () {
    testWidgets('S03 a receipt written while the reload after it is lost is told to the receiver', (tester) async {
      final hub = ScanHub();
      final server = await _receipt(tester, hub);
      await scan(tester, hub, 'RAMPA');
      await scan(tester, hub, '8580000000001');
      await typeOnKeypad(tester, '3');
      server.loseNextGet = '/v1/inbound-orders/';
      await key(tester, LogicalKeyboardKey.enter);
      expect(server.sent('receive'), hasLength(1));
      expect(server.inboundLines.first['qty_received'], isNot('0.000'), reason: 'the server has the receipt');
      expect(
        message(tester),
        contains('Prijaté 3 ks BRZ-100'),
        reason: 'the screen says "${message(tester)}" at "${prompt(tester)}" — as if nothing was received',
      );
    });
  }, skip: 'nález S03 — oprava v main');

  // S04 (count simulator): the counter says "finish anyway?" yes, the place is finished on the server but the answer
  // is lost (Retry). They press Back; the list does not load (a 500 page) and still shows the old round. They open the
  // place again from it and count it all: every entry is refused with "Lokácia 101 nemá v inventúre 9 otvorené kolo".
  // Nothing says the place was finished meanwhile and has a new round; they count on, refused again and again.
  group('S04', () {
    testWidgets('S04 entries into a round finished meanwhile lead back to the list instead of a refusal each', (
      tester,
    ) async {
      final hub = ScanHub();
      final server = FakeServer()
        ..userCommands = ['count_scan', 'finish_location']
        ..countRows = [
          {
            'count_location_id': 301,
            'count_id': 9,
            'location_id': 101,
            'location_code': 'A-01-02',
            'scope': 'full',
            'status': 'pending',
            'sku': null,
          },
        ];
      final session = newSession(server);
      await session.start();
      await session.connect('http://10.0.0.5:8080', deviceToken);
      await session.login('jano', '1234');
      await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('menu.count')));
      await tester.pumpAndSettle();
      hub.startKeyboard();
      addTearDown(hub.dispose);

      await scan(tester, hub, 'A-01-02');
      await tester.tap(find.byKey(const Key('count.finish'))); // nothing entered: "finish anyway?"
      await tester.pumpAndSettle();
      server.loseNextAnswer = true; // the place is finished, the answer is lost
      await tester.tap(find.byKey(const Key('ask.yes')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('work.retry')), findsOneWidget);
      server.failNext = (500, '<html><body>Internal Server Error</body></html>'); // the list does not load
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();

      await scan(tester, hub, 'A-01-02'); // the old round, from the list that did not reload
      await scan(tester, hub, '8580000000001');
      await typeOnKeypad(tester, '7');
      await key(tester, LogicalKeyboardKey.enter);
      expect(server.lastRefusal, contains('nemá v inventúre 9 otvorené kolo'));
      expect(
        find.byType(CountPlaceScreen),
        findsNothing,
        reason: 'still counting the finished round, the screen says "${message(tester)}"',
      );
    });
  }, skip: 'nález S04 — oprava v main');

  // S05 (receive simulator): the receiver closes the receipt, it is closed on the server but the answer is lost
  // (Retry). They press Back; the list does not load (a 500 page) and still shows PR-7. They open it again and go on
  // receiving: every receipt is refused with "Príjemka PR-7 je closed" (the status word in English), and nothing says
  // the receipt was closed meanwhile. The same as S04 in counting.
  group('S05', () {
    testWidgets('S05 receiving into a receipt closed meanwhile leads back to the list instead of a refusal each', (
      tester,
    ) async {
      final hub = ScanHub();
      final server = await _receipt(tester, hub);
      await scan(tester, hub, 'RAMPA');
      for (final (code, qty) in [('8580000000001', '10'), ('8580000000099', '5')]) {
        await scan(tester, hub, code);
        await typeOnKeypad(tester, qty);
        await key(tester, LogicalKeyboardKey.enter);
      }
      server.loseNextAnswer = true; // the receipt is closed, the answer is lost
      await tester.tap(find.byKey(const Key('recv.close')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('work.retry')), findsOneWidget);
      server.failNext = (500, '<html><body>Internal Server Error</body></html>'); // the list does not load
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();

      await tester.tap(find.byKey(const Key('recv.order.7'))); // from the list that did not reload
      await tester.pumpAndSettle();
      await scan(tester, hub, '8580000000001');
      await typeOnKeypad(tester, '1');
      await key(tester, LogicalKeyboardKey.enter);
      expect(server.lastRefusal, contains('je closed'));
      expect(
        find.byType(ReceiveOrderScreen),
        findsNothing,
        reason: 'still receiving into the closed receipt, the screen says "${message(tester)}"',
      );
    });
  }, skip: 'nález S05 — oprava v main');
}
