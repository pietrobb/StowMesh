import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/ui_log.dart';

import 'fake_server.dart';
import 'pick_test.dart' show openOrder, prompt, scan;

/// Pilot 12.12.2026 (Peter, video of the first test): the picker tapped three or four times before the reader
/// reacted. While a step is on the way the buttons are off and scans and keys are not taken — that must never look
/// like a frozen app: after a short moment the screen says it waits for the server (with the seconds), and anything
/// done meanwhile shows it at once and is recorded, instead of disappearing without a sign.

const _wait = Key('work.wait');

Iterable<Map> _busyInput() => [
      for (final e in uiLog.queue)
        if (e['k'] == 'msg' && (e['d'] as Map)['level'] == 'busy_input') e['d'] as Map,
    ];

void main() {
  testWidgets('slow server: the screen says it waits; a scan meanwhile is not taken silently', (tester) async {
    final (server, hub) = await openOrder(tester, FakeServer()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    server.latency = const Duration(seconds: 3);
    uiLog.queue.clear();

    hub.add(Scan('A-01-02', ScanSource.device));
    await tester.pump(); // the scan arrives
    await tester.pump(); // the screen is busy from here
    await tester.pump(const Duration(milliseconds: 200));
    expect(find.byKey(_wait), findsNothing, reason: 'a quick answer does not flash the card');
    await tester.pump(const Duration(milliseconds: 300));
    expect(find.byKey(_wait), findsOneWidget);
    expect(find.textContaining('Čakám na server'), findsOneWidget);

    hub.add(Scan('8580000000001', ScanSource.device)); // the item, before the place was answered
    await tester.pump();
    expect(find.textContaining('zopakuj'), findsOneWidget, reason: 'the card says the scan was not taken');
    await tester.pump(const Duration(seconds: 2));
    expect(find.textContaining('2 s'), findsOneWidget, reason: 'the seconds of waiting');

    await tester.pumpAndSettle();
    expect(find.byKey(_wait), findsNothing);
    expect(prompt(tester), 'Naskenuj artikel', reason: 'the early item scan was not taken');
    expect(_busyInput().map((d) => (d['what'], d['code'])), [('scan', '8580000000001')]);

    server.latency = Duration.zero;
    await scan(tester, hub, '8580000000001'); // done again after the answer: works
    expect(prompt(tester), 'Skontroluj počet a potvrď');
    uiLog.queue.clear();
  });

  testWidgets('slow pick: taps and Enter while it waits send nothing more and show the wait at once', (tester) async {
    final (server, hub) = await openOrder(tester, FakeServer()..askAfterPick = null);
    hub.startKeyboard();
    addTearDown(hub.dispose);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    server.latency = const Duration(seconds: 2);
    uiLog.queue.clear();

    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));
    expect(find.byKey(_wait), findsNothing);
    await tester.tap(find.byKey(const Key('pick.confirm')), warnIfMissed: false); // "it does not react"
    await tester.pump();
    expect(find.byKey(_wait), findsOneWidget, reason: 'a tap while waiting shows the wait at once');
    await tester.sendKeyEvent(LogicalKeyboardKey.enter);
    await tester.pump(const Duration(milliseconds: 150));

    await tester.pumpAndSettle();
    expect(find.byKey(_wait), findsNothing);
    expect(server.sent('pick'), hasLength(1), reason: 'one pick, whatever was pressed while it was on the way');
    expect(_busyInput().map((d) => d['what']), containsAll(['tap', 'key']));
    uiLog.queue.clear();
  });
}
