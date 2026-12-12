import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

/// Zebra MC3300x: 480 × 800 px at density 1.5 = 320 × 533 dp, minus the status bar (24 dp) and, to be safe, an
/// on-screen navigation bar (48 dp).
const zebraStatus = 24.0, zebraNav = 48.0;

/// The reader's screen in this test, with the font size the person set (the pilot photo of 11.12.: about ×1.15).
void useZebraScreen(WidgetTester tester, {double fontScale = 1.0}) {
  tester.platformDispatcher.textScaleFactorTestValue = fontScale;
  addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
  tester.view.physicalSize = const Size(480, 800);
  tester.view.devicePixelRatio = 1.5;
  tester.view.padding = const FakeViewPadding(top: zebraStatus * 1.5, bottom: zebraNav * 1.5);
  tester.view.viewPadding = const FakeViewPadding(top: zebraStatus * 1.5, bottom: zebraNav * 1.5);
  addTearDown(tester.view.reset);
}

/// Real fonts (Roboto from the Flutter SDK, RobotoMono of the app): with the test font every letter is a square,
/// far wider than on the device, so cut-off texts could not be judged. A missing font file fails the test — a
/// layout silently measured with the test font proves nothing (review v16 T7: the SDK names the files
/// Roboto-Regular.ttf on one version and roboto-regular.ttf on another, so they are looked up in any case).
Future<void> loadRealFonts() async {
  var dir = File(Platform.resolvedExecutable).parent;
  while (!Directory('${dir.path}/material_fonts').existsSync() && dir.parent.path != dir.path) {
    dir = dir.parent;
  }
  final sdk = Directory('${dir.path}/material_fonts');
  expect(sdk.existsSync(), isTrue, reason: 'material_fonts of the Flutter SDK not found');
  final sdkFiles = [for (final e in sdk.listSync()) e.path];
  String inSdk(String name) => sdkFiles.firstWhere(
        (p) => p.replaceAll('\\', '/').toLowerCase().endsWith('/${name.toLowerCase()}'),
        orElse: () => fail('font $name not found in ${sdk.path} — the layout would be measured with the test font'),
      );

  Future<void> load(String family, List<String> files) async {
    final l = FontLoader(family);
    for (final f in files) {
      expect(File(f).existsSync(), isTrue, reason: 'font $f not found');
      l.addFont(File(f).readAsBytes().then(ByteData.sublistView));
    }
    await l.load();
  }

  final roboto = [for (final w in ['Regular', 'Medium', 'Bold', 'Black']) inSdk('Roboto-$w.ttf')];
  await load('Roboto', roboto);
  await load('FlutterTest', roboto); // texts without a font family: on Android they are Roboto too
  await load('RobotoMono', ['assets/fonts/RobotoMono-Medium.ttf', 'assets/fonts/RobotoMono-Bold.ttf']);
  await load('MaterialIcons', [inSdk('MaterialIcons-Regular.otf')]);
}
