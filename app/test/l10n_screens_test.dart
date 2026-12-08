import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/strings.dart';

import 'fake_server.dart';

/// Every command that opens a tile on the home screen.
const _all = ['take_next_run', 'merge_order', 'pick', 'pick_later', 'pick_short', 'open_parcel', 'close_parcel',
  'putaway', 'tag_move', 'count_scan', 'finish_location', 'receive', 'correct_receipt', 'close_receipt',
  'receive_return', 'create_return', 'cancel_return', 'lend', 'return_loan', 'lose_loan', 'issue_stock'];

const _tiles = ['menu.run', 'menu.merge', 'menu.pick', 'menu.putaway', 'menu.count', 'menu.receive', 'menu.returns',
  'menu.loans', 'menu.issue', 'menu.shelf'];

/// Texts of every language fit the screens of a small reader (Zebra: 360 × 640): no overflow anywhere.
void main() {
  for (final lang in languages) {
    testWidgets('${lang.code}: connect, login, home and every work screen fit a 360 × 640 reader', (tester) async {
      tester.view.physicalSize = const Size(720, 1280);
      tester.view.devicePixelRatio = 2;
      addTearDown(tester.view.reset);
      final problems = <String>[];
      void check(String where) {
        final e = tester.takeException();
        if (e != null) problems.add('$where: $e');
      }

      final server = FakeServer()
        ..userCommands = _all
        ..userLang = lang.code;
      final store = MemoryStore()..values['lang'] = lang.code;
      final session = newSession(server, store);
      await session.start();
      await tester.pumpWidget(StowmeshApp(session: session, scanner: ScanHub()));
      await tester.pumpAndSettle();
      check('connect');

      await session.connect('http://10.0.0.5:8080', deviceToken);
      await tester.pumpAndSettle();
      check('login');

      await session.login('jano', '1234');
      await tester.pumpAndSettle();
      check('home');
      expect(find.text(T(lang.code)('home.hello_short')), findsOneWidget);

      for (final tile in _tiles) {
        final f = find.byKey(Key(tile));
        await tester.scrollUntilVisible(f, 200, scrollable: find.byType(Scrollable).first);
        await tester.tap(f);
        await tester.pumpAndSettle();
        check(tile);
        await tester.tap(find.byType(BackButton));
        await tester.pumpAndSettle();
      }
      expect(problems, isEmpty, reason: problems.join('\n'));
    });
  }
}
