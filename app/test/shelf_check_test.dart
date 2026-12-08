import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_scanner/mobile_scanner.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/shelf_photo.dart';
import 'package:stowmesh_scanner/shelf_check.dart';

import 'fake_server.dart';

List<String> s(List<Object> xs) => [for (final x in xs) '$x'];

void main() {
  group('compareShelf', () {
    const stock = [
      PlaceStock(1, 'BRZ-100'),                  // loose
      PlaceStock(1, 'BRZ-100', 'TG0000000018'),  // the same item also in a tag
      PlaceStock(2, 'FIL-200', 'TG0000000026'),  // only in a tag
      PlaceStock(3, 'OLJ-300'),                  // loose
    ];
    const items = {
      '8580000000001': [ItemRef(1, 'BRZ-100')],
      'BRZ-100': [ItemRef(1, 'BRZ-100')],
      '8580000000002': [ItemRef(2, 'FIL-200')],
      '8580000000009': [ItemRef(9, 'ZAM-900')],
      '1234': <ItemRef>[],
    };

    test('everything seen: clean; two codes of one item count once', () {
      final r = compareShelf(stock, {'8580000000001', 'BRZ-100', 'TG0000000018', 'TG0000000026', '8580000000003'},
          {...items, '8580000000003': [const ItemRef(3, 'OLJ-300')]});
      expect(r.clean, isTrue);
      expect(s(r.ok), ['BRZ-100', 'OLJ-300', 'TG0000000018 (BRZ-100)', 'TG0000000026 (FIL-200)']);
    });

    test('missing loose item and tag, extra item and tag, unknown code', () {
      final r = compareShelf(stock, {'8580000000001', '8580000000002', '8580000000009', 'TG0000000034', '1234'}, items);
      expect(s(r.ok), ['BRZ-100', 'FIL-200']);                 // FIL-200 lies here (in its tag)
      expect(s(r.missing), ['OLJ-300', 'TG0000000018 (BRZ-100)', 'TG0000000026 (FIL-200)']);
      expect(s(r.extra), ['ZAM-900', 'TG0000000034']);
      expect(r.unknown, ['1234']);
      expect(r.clean, isFalse);
    });

    test('item in a tag only: the tag is enough, the item is not missing', () {
      final r = compareShelf(const [PlaceStock(2, 'FIL-200', 'TG0000000026')], {'TG0000000026'}, const {});
      expect(r.clean, isTrue);
    });

    test('empty place: everything seen is extra', () {
      final r = compareShelf(const [], {'8580000000001'}, items);
      expect(s(r.extra), ['BRZ-100']);
      expect(r.missing, isEmpty);
    });
  });

  testWidgets('shelf check screen: place, codes from the scanner, nothing written', (tester) async {
    final server = FakeServer();
    final session = newSession(server);
    final hub = ScanHub();
    await session.start();
    await session.connect('http://10.0.0.5:8080', deviceToken);
    await session.login('jano', '1234');
    await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('menu.shelf')));
    await tester.pumpAndSettle();

    Future<void> scan(String code) async {
      hub.add(Scan(code, ScanSource.device));
      await tester.pumpAndSettle();
    }

    String section(String id) => tester
        .widgetList<Text>(find.descendant(of: find.byKey(Key('shelf.$id')), matching: find.byType(Text)))
        .map((t) => t.data!)
        .join('|');

    await scan('rampa');                                     // brake pads loose, filters in TG0000000034
    expect(tester.widget<Text>(find.byKey(const Key('shelf.place'))).data, 'RAMPA');
    expect(tester.widget<Text>(find.byKey(const Key('shelf.rows'))).data, '2');
    await scan('8580000000099');
    await scan('tg0000000026');
    await scan('1234');
    expect(section('ok'), 'Sedí (1)|FIL-200');
    expect(section('missing'), 'Chýba — evidované tu, nevidno (2)|BRZ-100|TG0000000034 (FIL-200)');
    expect(section('extra'), 'Navyše — vidno, tu nie je evidované (1)|TG0000000026');
    expect(section('unknown'), 'Neznáme kódy (1)|1234');

    await scan('8580000000001');
    await scan('TG0000000034');
    expect(find.byKey(const Key('shelf.missing')), findsNothing);
    expect(find.text('Prečítané kódy: 5'), findsOneWidget);
    expect(server.commands, isEmpty);                        // only a check
  });

  testWidgets('shelf photo with place labels in the frame: own place dropped, neighbour shown apart, still clean',
      (tester) async {
    final server = FakeServer();
    final session = newSession(server);
    final hub = ScanHub();
    await session.start();
    await session.connect('http://10.0.0.5:8080', deviceToken);
    await session.login('jano', '1234');
    await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('menu.shelf')));
    await tester.pumpAndSettle();

    Future<void> scan(String code) async {
      hub.add(Scan(code, ScanSource.device));
      await tester.pumpAndSettle();
    }

    await scan('RAMPA');
    // what the camera returns from one shot: the place label, a neighbour's label and the two things on the ramp
    for (final c in ['rampa', 'B-05-01', '8580000000001', 'TG0000000034']) {
      await scan(c);
    }
    expect(find.byKey(const Key('shelf.clean')), findsOneWidget);
    expect(find.byKey(const Key('shelf.unknown')), findsNothing);
    expect(find.text('Iné miesta v zábere (ignorované): B-05-01'), findsOneWidget);
    expect(find.text('Prečítané kódy: 2'), findsOneWidget);
  });

  testWidgets('whole shelf from ONE full-resolution photo: all codes of that shot, a retake replaces it',
      (tester) async {
    Barcode at(String v, double x) =>
        Barcode(rawValue: v, corners: [Offset(x, 100), Offset(x + 150, 100), Offset(x + 150, 160), Offset(x, 160)]);
    final shots = {
      'close.jpg': ['8580000000001', 'X-1', 'X-2'],
      // the retake: the place label, both things on the ramp and nine more labels — 12 codes in one photo
      'shelf.jpg': ['rampa', '8580000000001', 'TG0000000034', for (var i = 1; i <= 9; i++) '99900$i'],
    };
    final taken = ['close.jpg', 'shelf.jpg'];
    final asked = <bool>[];
    takePhoto = ({required bool gallery}) async {
      asked.add(gallery);
      return taken.removeAt(0);
    };
    readPhoto = (path) async => (
          [for (final (i, c) in shots[path]!.indexed) at(c, 200.0 * i)],
          const Size(4032, 3024),
        );
    addTearDown(() {
      takePhoto = ({required bool gallery}) async => null;
    });

    final server = FakeServer();
    final session = newSession(server);
    final hub = ScanHub();
    await session.start();
    await session.connect('http://10.0.0.5:8080', deviceToken);
    await session.login('jano', '1234');
    await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('menu.shelf')));
    await tester.pumpAndSettle();
    hub.add(Scan('RAMPA', ScanSource.device));
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('shelf.photo')));
    await tester.pumpAndSettle();                            // the photo is taken right away
    expect(find.textContaining('Prečítané kódy: 3'), findsOneWidget);
    await tester.tap(find.byKey(const Key('shelf.retake')));
    await tester.pumpAndSettle();
    expect(asked, [false, false]);                           // camera both times, not the gallery
    expect(find.textContaining('Prečítané kódy: 12'), findsOneWidget);
    await tester.tap(find.byKey(const Key('shelf.use')));
    await tester.pumpAndSettle();

    // only the retaken photo counts (no codes left over from the first one); own place label dropped
    expect(find.text('Prečítané kódy: 11'), findsOneWidget);
    expect(find.byKey(const Key('shelf.missing')), findsNothing);
    expect(find.byKey(const Key('shelf.extra')), findsNothing);
    expect(find.textContaining('Neznáme kódy (9)'), findsOneWidget);
    expect(server.commands, isEmpty);
  });

  testWidgets('shelf photo cancelled in the camera: back on the shelf check, nothing added', (tester) async {
    takePhoto = ({required bool gallery}) async => null;
    final server = FakeServer();
    final session = newSession(server);
    final hub = ScanHub();
    await session.start();
    await session.connect('http://10.0.0.5:8080', deviceToken);
    await session.login('jano', '1234');
    await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('menu.shelf')));
    await tester.pumpAndSettle();
    hub.add(Scan('RAMPA', ScanSource.device));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('shelf.photo')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('shelf.photo')), findsOneWidget);
    expect(find.byKey(const Key('shelf.codes')), findsNothing);
  });
}
