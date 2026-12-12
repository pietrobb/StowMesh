import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'review_helpers.dart';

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

  final roboto = [
    for (final w in ['regular', 'medium', 'bold', 'black']) '$sdk/roboto-$w.ttf',
  ];
  await load('Roboto', roboto);
  await load('FlutterTest', roboto); // texts without a font family: on Android they are Roboto too
  await load('RobotoMono', ['assets/fonts/RobotoMono-Medium.ttf', 'assets/fonts/RobotoMono-Bold.ttf']);
  await load('MaterialIcons', ['$sdk/MaterialIcons-Regular.otf']);
}


void main() {
  setUpAll(_fonts);

  // P1 — two readers on one document
  testWidgets('P1 the row was picked on another reader meanwhile: a clear message, then the next row',
      (tester) async {
    final (server, hub, _, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    server.pickRows.removeAt(0); // the colleague's reader picked the brake pads
    await key(tester, LogicalKeyboardKey.enter);
    expect(message(tester), 'Úloha je už uzavretá');
    expect(prompt(tester), 'Naskenuj miesto B-05-01');
    expect(server.picks, 0);
  });

  // P2 — the fake server is kinder than the real one
  testWidgets('P2 fake server: a pick of the brake pads from the filters\' tag is refused', (tester) async {
    final (server, hub, _, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'TG0000000034'); // tag with FILTERS on the ramp, the task wants brake pads
    expect(prompt(tester), 'Skontroluj počet a potvrď', reason: 'the app takes any tag and goes to the quantity');
    await key(tester, LogicalKeyboardKey.enter);
    expect(server.refused, 1, reason: 'the fake server accepted brake pads from a tag of filters: '
        '${server.sent('pick').last}; picked ${server.pickedQty}');
  });

  testWidgets('P2b fake server: "later" for a row closed meanwhile is refused, not applied to another row',
      (tester) async {
    final (server, hub, _, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    server.pickRows.removeAt(0); // brake pads picked on the other reader
    await tester.tap(find.byKey(const Key('pick.later')));
    await tester.pumpAndSettle();
    expect(server.refused, 1, reason: 'the fake answered OK and moved the filters to the end');
  });

  // P3 — gloves on a Zebra: where are the small parcel buttons and does "close" ask first
  testWidgets('P3 Zebra: "+" and "close parcel" are far enough apart and closing asks first', (tester) async {
    final (server, hub, _, _, _) = await openPick(tester, twoRows()..askAfterPick = null, zebra: true);
    await scan(tester, hub, '000000000000000123');
    final plus = tester.getRect(find.byKey(const Key('pick.new_parcel')));
    final close = tester.getRect(find.byKey(const Key('pick.close_parcel_now')));
    // ignore: avoid_print
    print('P3 new_parcel $plus close_parcel_now $close gap ${close.left - plus.right}');
    // a glove lands ~7 mm (≈ 10 dp at 160 dpi … here 1 dp = 1/160 in) beside the aim
    await tester.tapAt(plus.centerRight + const Offset(10, 0));
    await tester.pumpAndSettle();
    expect(server.sent('close_parcel'), isEmpty,
        reason: 'a tap 10 dp right of "+" closed the parcel without a question');
  });

  // P4 — the reader turned sideways (no orientation lock, auto-rotate is on by default)
  testWidgets('P4 Zebra in landscape: the quantity step still shows the quantity and the confirm button',
      (tester) async {
    final (server, hub, _, _, _) = await openPick(tester, twoRows()..askAfterPick = null, zebra: true);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    tester.view.physicalSize = const Size(800, 480);
    tester.view.padding = const FakeViewPadding(top: 36);
    tester.view.viewPadding = const FakeViewPadding(top: 36);
    await tester.pumpAndSettle();
    final e = tester.takeException();
    expect(e, isNull, reason: 'landscape: $e');
    final r = tester.getRect(find.byKey(const Key('pick.confirm')));
    expect(r.bottom <= 320, isTrue, reason: 'confirm at $r on a 533 × 320 dp screen');
  });

  // P5 — the question panel at the reader's font size: both answers on the screen
  testWidgets('P5 Zebra, font ×1.15: the question after the pick shows the text and both answers', (tester) async {
    tester.platformDispatcher.textScaleFactorTestValue = 1.15;
    addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
    final (server, hub, _, _, _) = await openPick(tester, twoRows(), zebra: true);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await key(tester, LogicalKeyboardKey.enter);
    expect(tester.takeException(), isNull);
    for (final k in ['ask.yes', 'ask.no']) {
      final r = tester.getRect(find.byKey(Key(k)));
      expect(r.bottom <= 533 - 48 && r.top >= 24, isTrue, reason: '$k at $r');
    }
  });

  // P6 — Retry banner on a Zebra: the long network text and the Retry button fit
  testWidgets('P6 Zebra, font ×1.15: the lost-answer banner shows the text and "Retry" whole', (tester) async {
    tester.platformDispatcher.textScaleFactorTestValue = 1.15;
    addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
    final (server, hub, _, _, _) = await openPick(tester, twoRows()..askAfterPick = null, zebra: true);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    server.loseNextAnswer = true;
    await key(tester, LogicalKeyboardKey.enter);
    expect(tester.takeException(), isNull);
    final retry = tester.getRect(find.byKey(const Key('work.retry')));
    final confirm = find.byKey(const Key('pick.confirm'));
    // ignore: avoid_print
    print('P6 retry $retry confirm ${confirm.evaluate().isEmpty ? '-' : tester.getRect(confirm)}');
    expect(retry.width >= 44 && retry.height >= 44, isTrue, reason: 'Retry $retry is smaller than a finger');
  });
}
