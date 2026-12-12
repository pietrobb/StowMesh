import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/receive.dart';

import '../test/fake_server.dart';
import 'review_helpers.dart';

/// Pilot 11.12.2026: "stuck at the quantity" was fixed on the pick screen only. The other screens are tested with
/// tester.enterText (the test types straight into the field), never with the keypad of the reader.

Future<(FakeServer, ScanHub)> _open(WidgetTester tester, FakeServer server, String tile) async {
  final session = newSession(server);
  final hub = ScanHub();
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(Key(tile)));
  await tester.pumpAndSettle();
  hub.startKeyboard();
  addTearDown(hub.dispose);
  return (server, hub);
}

String _field(WidgetTester tester, String k) => tester.widget<TextField>(find.byKey(Key(k))).controller!.text;

Future<void> _type(WidgetTester tester, List<LogicalKeyboardKey> keys) async {
  for (final k in keys) {
    await key(tester, k);
  }
}

void main() {
  testWidgets('count: the counted quantity typed on the keypad, Enter confirms', (tester) async {
    final (server, hub) =
        await _open(tester, FakeServer()..userCommands = ['count_scan', 'finish_location'], 'menu.count');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await _type(tester, [LogicalKeyboardKey.digit1, LogicalKeyboardKey.digit2]);
    expect(_field(tester, 'count.qty'), '12', reason: 'the keys of the reader did nothing (no focused field)');
    await key(tester, LogicalKeyboardKey.enter);
    expect(server.sent('count_scan'), hasLength(1));
  });

  testWidgets('receive: the received quantity typed on the keypad, Enter confirms', (tester) async {
    forgetReceivingPlace();
    final (server, hub) = await _open(
        tester, FakeServer()..userCommands = ['receive', 'correct_receipt', 'close_receipt', 'putaway'], 'menu.receive');
    await tester.tap(find.byKey(const Key('recv.order.7')));
    await tester.pumpAndSettle();
    await scan(tester, hub, 'rampa');
    await scan(tester, hub, '8580000000099');
    await _type(tester, [LogicalKeyboardKey.digit5]);
    expect(_field(tester, 'recv.qty'), '5', reason: 'the keys of the reader did nothing (no focused field)');
    await key(tester, LogicalKeyboardKey.enter);
    expect(server.sent('receive'), hasLength(1));
  });

  testWidgets('putaway: a smaller quantity typed on the keypad, Enter confirms', (tester) async {
    final (server, hub) = await _open(tester, FakeServer(), 'menu.putaway');
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, 'A-01-02');
    expect(_field(tester, 'put.qty'), '10');
    await _type(tester, [LogicalKeyboardKey.digit4]);
    expect(_field(tester, 'put.qty'), '4', reason: 'the keys of the reader did nothing (no focused field)');
    await key(tester, LogicalKeyboardKey.enter);
    expect(server.sent('putaway'), hasLength(1));
  });

  testWidgets('putaway: Enter held down sends one step', (tester) async {
    final (server, hub) = await _open(tester, FakeServer(), 'menu.putaway');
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
    expect(server.sent('putaway'), hasLength(1), reason: 'Enter must confirm once (it confirms nothing now?)');
  });

  testWidgets('count: after tapping the field the keypad types, Enter confirms', (tester) async {
    final (server, hub) =
        await _open(tester, FakeServer()..userCommands = ['count_scan', 'finish_location'], 'menu.count');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await tester.tap(find.byKey(const Key('count.qty')));
    await tester.pumpAndSettle();
    expect(tester.testTextInput.isVisible, isTrue, reason: 'soft keyboard requested');
    for (final k in [LogicalKeyboardKey.digit1, LogicalKeyboardKey.digit2]) {
      await key(tester, k);
    }
    expect(tester.widget<TextField>(find.byKey(const Key('count.qty'))).controller!.text, '12');
    await key(tester, LogicalKeyboardKey.enter);
    expect(server.sent('count_scan'), hasLength(1), reason: 'Enter in the focused field confirms nothing');
  });
}
