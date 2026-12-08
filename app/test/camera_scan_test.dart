import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_scanner/mobile_scanner.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/camera_scan.dart';

import 'fake_server.dart';

Barcode code(String v, Offset at) => Barcode(rawValue: v, corners: [
      at + const Offset(-20, -10),
      at + const Offset(20, -10),
      at + const Offset(20, 10),
      at + const Offset(-20, 10),
    ]);

void main() {
  group('nearestToCenter', () {
    const image = Size(720, 1280);

    test('of several codes in the frame, the one nearest the middle', () {
      final codes = [code('A-01-1', const Offset(100, 200)), code('8580000000011', const Offset(370, 650)),
                     code('8580000000028', const Offset(600, 1100))];
      expect(nearestToCenter(codes, image)?.rawValue, '8580000000011');
    });

    test('empty codes are skipped, unknown picture size = the first code', () {
      expect(nearestToCenter([const Barcode(rawValue: ' '), code('B', const Offset(5, 5))], image)?.rawValue, 'B');
      expect(nearestToCenter([code('A', const Offset(5, 5)), code('B', const Offset(360, 640))], Size.zero)?.rawValue,
          'A');
      expect(nearestToCenter(const [], image), isNull);
    });
  });

  testWidgets('phone without a scanner: big scan button; after a scanner scans, only the small camera icon',
      (tester) async {
    final server = FakeServer();
    final session = newSession(server);
    final scanner = ScanHub();
    await tester.pumpWidget(StowmeshApp(session: session, scanner: scanner));
    await session.start();
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('scan.big')), findsOneWidget);       // connect screen
    expect(find.byKey(const Key('scan.camera')), findsNothing);

    scanner.add(const Scan('x', ScanSource.keyboard));                // a bluetooth scanner did its job
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('scan.big')), findsNothing);
    expect(find.byKey(const Key('scan.camera')), findsOneWidget);
  });
}
