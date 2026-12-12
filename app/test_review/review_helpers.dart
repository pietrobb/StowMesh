import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:stowmesh_scanner/api.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/widgets/scan_bar.dart';

import '../test/fake_server.dart';

/// The fake server behind a "Wi-Fi" that can also lose the answer of a GET (the fake server loses only commands).
class Wifi {
  Wifi(this.server);
  final FakeServer server;

  /// The next GET whose path starts with this is answered by the server, but the answer never reaches the reader.
  String? loseNextGet;

  Future<http.Response> handle(http.Request r) async {
    final lose = loseNextGet != null && r.method == 'GET' && r.url.path.startsWith(loseNextGet!);
    final res = await server.handle(r);
    if (lose) {
      loseNextGet = null;
      throw http.ClientException('connection reset');
    }
    return res;
  }
}

/// Clock the session uses for the idle limit; moved by hand.
class TestClock {
  DateTime now = DateTime(2026, 12, 11, 8);
  DateTime call() => now;
}

/// Logged-in app on the pick screen of VY-001, like pick_test.openOrder, but with [Wifi] and [TestClock].
Future<(FakeServer, ScanHub, Wifi, Session, TestClock)> openPick(WidgetTester tester, FakeServer server,
    {bool keypad = true, bool zebra = false}) async {
  if (zebra) useZebraScreen(tester);
  final wifi = Wifi(server);
  final clock = TestClock();
  final session = Session(MemoryStore(),
      clientFactory: (s) => ApiClient(s, client: MockClient(wifi.handle)), clock: clock.call);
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
  return (server, hub, wifi, session, clock);
}

/// Zebra MC3300x: 480 × 800 px, density 1.5 (320 × 533 dp), like zebra_layout_test.
void useZebraScreen(WidgetTester tester) {
  tester.view.physicalSize = const Size(480, 800);
  tester.view.devicePixelRatio = 1.5;
  tester.view.padding = const FakeViewPadding(top: 36, bottom: 72);
  tester.view.viewPadding = const FakeViewPadding(top: 36, bottom: 72);
  addTearDown(tester.view.reset);
}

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
