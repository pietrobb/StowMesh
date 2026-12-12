import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/testing.dart';
import 'package:stowmesh_scanner/api.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/widgets/scan_bar.dart';

import 'fake_server.dart';
import 'zebra_screen.dart';

/// Helpers of the situations from the review of 12.12.2026 (review_v16_test.dart).

/// Clock the session uses for the idle limit; moved by hand.
class TestClock {
  DateTime now = DateTime(2026, 12, 11, 8);
  DateTime call() => now;
}

/// Logged-in app on the pick screen of VY-001, like pick_test.openOrder, with a hand-moved clock.
Future<(FakeServer, ScanHub, Session, TestClock)> openPick(WidgetTester tester, FakeServer server,
    {bool keypad = true, bool zebra = false, double fontScale = 1.0}) async {
  if (zebra) useZebraScreen(tester, fontScale: fontScale);
  final clock = TestClock();
  final session = Session(MemoryStore(),
      clientFactory: (s) => ApiClient(s, client: MockClient(server.handle)), clock: clock.call);
  final hub = ScanHub();
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.pick')));
  await tester.pumpAndSettle();
  await tester.tap(find.text('A-01-02'));
  await tester.pumpAndSettle();
  if (keypad) hub.startKeyboard();
  addTearDown(hub.dispose);
  return (server, hub, session, clock);
}

/// Logged-in app with the keypad of the reader, on the screen of a menu tile.
Future<(FakeServer, ScanHub)> openTile(WidgetTester tester, FakeServer server, String tile) async {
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

/// Types on the keypad of the reader like a person: one key after another, 150 ms apart (review v16 T6: the
/// tests typed with tester.enterText, which focuses the field itself — the reader does not).
Future<void> typeOnKeypad(WidgetTester tester, String text) async {
  const keys = {
    '0': LogicalKeyboardKey.digit0, '1': LogicalKeyboardKey.digit1, '2': LogicalKeyboardKey.digit2,
    '3': LogicalKeyboardKey.digit3, '4': LogicalKeyboardKey.digit4, '5': LogicalKeyboardKey.digit5,
    '6': LogicalKeyboardKey.digit6, '7': LogicalKeyboardKey.digit7, '8': LogicalKeyboardKey.digit8,
    '9': LogicalKeyboardKey.digit9, '.': LogicalKeyboardKey.period, ',': LogicalKeyboardKey.comma,
  };
  for (final ch in text.split('')) {
    await key(tester, keys[ch]!);
  }
}

String field(WidgetTester tester, String k) => tester.widget<TextField>(find.byKey(Key(k))).controller!.text;

Future<void> scan(WidgetTester tester, ScanHub hub, String code) async {
  hub.add(Scan(code, ScanSource.device));
  await tester.pumpAndSettle();
}

Future<void> key(WidgetTester tester, LogicalKeyboardKey k) async {
  await tester.sendKeyEvent(k);
  await tester.pump(const Duration(milliseconds: 150));
  await tester.pumpAndSettle();
}

String prompt(WidgetTester tester) {
  final f = find.byType(ScanBar);
  return f.evaluate().isEmpty ? '' : tester.widget<ScanBar>(f.first).prompt;
}

String? message(WidgetTester tester) {
  final f = find.byKey(const Key('work.message'));
  return f.evaluate().isEmpty ? null : tester.widget<Text>(f.first).data;
}

/// Two rows: brake pads (2) at A-01-02, filters (1) at B-05-01; the server knows where each item lies.
FakeServer twoRows() => FakeServer()
  ..itemPlaces = {40: {101}, 41: {102}}
  ..pickRows = [
    {
      'task_id': 7, 'order_id': 3, 'erp_doc_no': 'VY-001', 'item_id': 40, 'sku': 'BRZ-100',
      'item_name': 'Brzdové platničky', 'uom': 'ks', 'location_id': 101, 'place_code': 'A-01-02',
      'location_code': 'A-01-02', 'qty_to_pick': '2.000', 'later_at': null,
    },
    {
      'task_id': 8, 'order_id': 3, 'erp_doc_no': 'VY-001', 'item_id': 41, 'sku': 'FIL-200',
      'item_name': 'Olejový filter', 'uom': 'ks', 'location_id': 102, 'place_code': 'B-05-01',
      'location_code': 'B-05-01', 'qty_to_pick': '1.000', 'later_at': null,
    },
  ];
