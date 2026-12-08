import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'pick_test.dart' as pick show openOrder, scan;
import 'putaway_test.dart' show openPutaway, scan;

LogicalKeyboardKey _key(String ch) => RegExp(r'[0-9]').hasMatch(ch)
    ? LogicalKeyboardKey(LogicalKeyboardKey.digit0.keyId + int.parse(ch))
    : LogicalKeyboardKey(LogicalKeyboardKey.keyA.keyId + ch.toLowerCase().codeUnitAt(0) - 0x61);

/// A keyboard scanner (bluetooth, HID mode): a fast run of keys ending with Enter.
Future<void> typeScan(WidgetTester tester, String code) async {
  for (final ch in code.split('')) {
    await tester.sendKeyDownEvent(_key(ch), character: ch);
    await tester.sendKeyUpEvent(_key(ch));
  }
  await tester.sendKeyEvent(LogicalKeyboardKey.enter);
  await tester.pumpAndSettle();
}

/// A person on a hardware keypad: one key, then a pause.
Future<void> typeByHand(WidgetTester tester, String text) async {
  for (final ch in text.split('')) {
    await tester.sendKeyDownEvent(_key(ch), character: ch);
    await tester.sendKeyUpEvent(_key(ch));
    await tester.pump(const Duration(milliseconds: 200));
  }
}

String qty(WidgetTester tester, String key) => tester.widget<TextField>(find.byKey(Key(key))).controller!.text;

bool qtyFocused() => FocusManager.instance.primaryFocus?.context?.findAncestorWidgetOfExactType<EditableText>() != null;

void main() {
  testWidgets('putaway: keyboard scanner reaches the step while the quantity has focus, keypad still types',
      (tester) async {
    final (server, hub) = await openPutaway(tester);
    hub.startKeyboard();
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, 'A-01-02');
    await tester.tap(find.byKey(const Key('put.qty')));                     // worker edits the quantity
    await tester.enterText(find.byKey(const Key('put.qty')), '');
    await tester.pump();
    expect(qtyFocused(), isTrue);

    await typeByHand(tester, '4');
    expect(qty(tester, 'put.qty'), '4');

    await typeScan(tester, 'TG0000000099');
    expect(find.text('Do novej nálepky TG0000000099'), findsOneWidget);     // same as from the built-in scanner
    expect(qty(tester, 'put.qty'), '4');
    await tester.tap(find.byKey(const Key('put.confirm')));
    await tester.pumpAndSettle();
    final step = server.sent('putaway').single;
    expect(step, containsPair('qty', '4'));
    expect(step, containsPair('tag_code', 'TG0000000099'));
    hub.dispose();
  });

  testWidgets('pick: a keyboard scan in the quantity step is not typed into the quantity', (tester) async {
    final (_, hub) = await pick.openOrder(tester);
    hub.startKeyboard();
    await pick.scan(tester, hub, '000000000000000123');
    await pick.scan(tester, hub, 'A-01-02');
    await pick.scan(tester, hub, '8580000000001');
    await tester.tap(find.byKey(const Key('pick.qty')));
    await tester.pump();
    expect(qtyFocused(), isTrue);

    await typeScan(tester, '8580000000001');
    expect(qty(tester, 'pick.qty'), '2');
    hub.dispose();
  });
}
