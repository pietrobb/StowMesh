import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/widgets/scan_bar.dart';

import 'fake_server.dart';
import 'pick_test.dart' show openOrder, scan;

/// Zebra MC3300x: 480 × 800 px at density 1.5 = 320 × 533 dp, minus the status bar (24 dp) and, to be safe, an
/// on-screen navigation bar (48 dp). What the picker needs in each step must be on the screen whole — not cut off,
/// not scrolled away. ZEBRA_SHOTS=1 also saves pictures of the steps (build/zebra_shots, Ahem font = boxes).

const _status = 24.0, _nav = 48.0;
final _screen = Rect.fromLTRB(0, _status, 320, 533 - _nav);

void _zebra(WidgetTester tester) {
  tester.view.physicalSize = const Size(480, 800);
  tester.view.devicePixelRatio = 1.5;
  tester.view.padding = const FakeViewPadding(top: _status * 1.5, bottom: _nav * 1.5);
  tester.view.viewPadding = const FakeViewPadding(top: _status * 1.5, bottom: _nav * 1.5);
  addTearDown(tester.view.reset);
}

/// The widget is whole on the screen and not cut off by the list it is in.
void _whole(WidgetTester tester, Finder f, String what) {
  expect(f, findsWidgets, reason: '$what is not on the screen');
  final r = tester.getRect(f.first);
  bool inside(Rect box) =>
      r.top >= box.top - 0.5 && r.bottom <= box.bottom + 0.5 && r.left >= box.left - 0.5 && r.right <= box.right + 0.5;
  expect(inside(_screen), isTrue, reason: '$what $r is not inside the screen $_screen');
  final list = find.ancestor(of: f.first, matching: find.byType(Scrollable));
  if (list.evaluate().isNotEmpty) {
    final box = tester.getRect(list.first);
    expect(inside(box), isTrue, reason: '$what $r is cut off by its list $box');
  }
}

/// Real fonts (Roboto from the Flutter SDK, RobotoMono of the app): with the test font every letter is a square,
/// far wider than on the device, so cut-off texts could not be judged.
Future<void> _fonts() async {
  var dir = File(Platform.resolvedExecutable).parent;
  while (!Directory('${dir.path}/material_fonts').existsSync() && dir.parent.path != dir.path) {
    dir = dir.parent;
  }
  final sdk = '${dir.path}/material_fonts';
  Future<void> load(String family, List<String> files) async {
    final l = FontLoader(family);
    for (final f in files) {
      if (File(f).existsSync()) l.addFont(File(f).readAsBytes().then(ByteData.sublistView));
    }
    await l.load();
  }

  final roboto = [for (final w in ['regular', 'medium', 'bold', 'black']) '$sdk/roboto-$w.ttf'];
  await load('Roboto', roboto);
  await load('FlutterTest', roboto); // texts without a font family: on Android they are Roboto too
  await load('RobotoMono', ['assets/fonts/RobotoMono-Medium.ttf', 'assets/fonts/RobotoMono-Bold.ttf']);
  await load('MaterialIcons', ['$sdk/MaterialIcons-Regular.otf']);
}

/// No text inside is cut off with "…" or lines over its limit.
void _noCut(WidgetTester tester, Finder f, String what) {
  void visit(RenderObject r) {
    if (r is RenderParagraph && Platform.environment['ZEBRA_FONTS'] == '1') {
      // ignore: avoid_print
      print('FONT "${r.text.toPlainText()}" ${r.text.style?.fontFamily} ${r.text.style?.fontWeight} '
          '${(r.text as TextSpan).children?.map((c) => c.style?.fontFamily)}');
    }
    if (r is RenderParagraph) {
      expect(r.didExceedMaxLines, isFalse, reason: '$what: text "${r.text.toPlainText()}" is cut off');
    }
    r.visitChildren(visit);
  }

  visit(tester.renderObject(f.first));
}

Future<void> _shot(WidgetTester tester, String name) async {
  if (Platform.environment['ZEBRA_SHOTS'] != '1') return;
  await expectLater(find.byType(MaterialApp), matchesGoldenFile('../build/zebra_shots/$name.png'));
}

void main() {
  setUpAll(_fonts);

  testWidgets('pick on a Zebra: every step shows what to scan, the task and the main button', (tester) async {
    _zebra(tester);
    final fake = FakeServer()
      ..itemPlaces = {40: {101}, 41: {102}}
      ..askAfterPick = null;
    final (_, hub) = await openOrder(tester, fake);
    final bar = find.byType(ScanBar);

    await _shot(tester, '1_parcel');
    _whole(tester, bar, 'what to scan');
    _whole(tester, find.byKey(const Key('pick.place')), 'the place');
    _whole(tester, find.byKey(const Key('pick.sku')), 'the item');

    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'ZZ-99-99');                          // unknown place: a red message
    await _shot(tester, '2_place_error');
    _whole(tester, bar, 'what to scan');
    _whole(tester, find.byKey(const Key('work.message')), 'the message');
    _whole(tester, find.byKey(const Key('pick.place')), 'the place');
    _whole(tester, find.byKey(const Key('pick.sku')), 'the item');

    await scan(tester, hub, 'A-01-03');                           // other place: an orange warning
    await _shot(tester, '3_item_warn');
    _whole(tester, bar, 'what to scan');
    _whole(tester, find.byKey(const Key('work.message')), 'the warning');
    _whole(tester, find.byKey(const Key('pick.sku')), 'the item');
    _whole(tester, find.byKey(const Key('pick.short')), 'Nenašiel som');
    _whole(tester, find.byKey(const Key('pick.later')), 'Neskôr');
    _noCut(tester, find.byKey(const Key('pick.short')), 'Nenašiel som');

    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, '8580000000555');                     // unknown item at the quantity: red message
    await _shot(tester, '4_qty_error');
    _whole(tester, bar, 'what to scan');
    _whole(tester, find.byKey(const Key('work.message')), 'the message');
    _whole(tester, find.byKey(const Key('pick.qty')), 'the quantity');
    _whole(tester, find.byKey(const Key('pick.sku')), 'the item');
    _whole(tester, find.byKey(const Key('pick.confirm')), 'Potvrdiť');
    _whole(tester, find.byKey(const Key('pick.parcel')), 'the parcel');
    _noCut(tester, find.byKey(const Key('pick.confirm')), 'Potvrdiť');
    _noCut(tester, bar, 'what to scan');
    expect(tester.takeException(), isNull);
  });

  testWidgets('home on a Zebra: every tile of the menu can be read whole', (tester) async {
    _zebra(tester);
    final server = FakeServer()
      ..userCommands = ['pick', 'pick_later', 'pick_short', 'putaway', 'tag_move', 'open_parcel', 'close_parcel',
                        'receive', 'count_scan', 'issue_stock', 'lend', 'receive_return'];
    final session = newSession(server);
    await session.start();
    await session.connect('http://10.0.0.5:8080', deviceToken);
    await session.login('jano', '1234');
    await tester.pumpWidget(StowmeshApp(session: session, scanner: ScanHub()));
    await tester.pumpAndSettle();
    await _shot(tester, '0_home');
    final tiles = find.byWidgetPredicate((w) => w.key is ValueKey<String> &&
        (w.key! as ValueKey<String>).value.startsWith('menu.'));
    expect(tiles, findsWidgets);
    for (final e in tiles.evaluate().toList()) {
      final key = (e.widget.key! as ValueKey<String>).value;
      Scrollable.ensureVisible(tester.element(find.byKey(Key(key))), alignment: 0.5); // scrolled to the middle
      await tester.pumpAndSettle();
      _whole(tester, find.byKey(Key(key)), key);
      _noCut(tester, find.byKey(Key(key)), key);
    }
    expect(tester.takeException(), isNull);
  });
}
