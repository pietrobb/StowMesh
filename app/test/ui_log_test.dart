import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:stowmesh_scanner/api.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/ui_log.dart';

import 'fake_server.dart';

class SettingsScreen extends StatelessWidget {
  const SettingsScreen({super.key});

  @override
  Widget build(BuildContext context) => Scaffold(
    body: Column(
      children: [
        FilledButton(key: const Key('ask.yes'), onPressed: () {}, child: const Text('ÁNO')),
        IconButton(tooltip: 'Späť', onPressed: () {}, icon: const Icon(Icons.arrow_back)),
        const SizedBox(
          width: 200,
          child: TextField(decoration: InputDecoration(labelText: 'Množstvo')),
        ),
      ],
    ),
  );
}

void main() {
  test('every server call is recorded with its time; the PIN and the batch call itself never', () async {
    uiLog.queue.clear();
    final api = ApiClient(
      'wms.test',
      client: MockClient((r) async {
        if (r.url.path == '/v1/commands/pick') {
          return http.Response.bytes(utf8.encode(jsonEncode({'error': 'wrong_item', 'message': 'Iný artikel'})), 409);
        }
        return http.Response(jsonEncode({'ok': true}), r.url.path == '/v1/auth/login' ? 200 : 202);
      }),
    );
    await api.post('/v1/auth/login', token: 'd', body: {'login': 'jano', 'pin': '123456'});
    await api.get('/v1/items', token: 's', query: {'code': '4251475129659'});
    await expectLater(
      api.post('/v1/commands/pick', token: 's', body: {'task_id': 5, 'qty': 1}),
      throwsA(isA<ApiException>()),
    );
    await api.post('/v1/ui-events', token: 's', body: {'events': []});
    final d = [for (final e in uiLog.queue) e['d'] as Map];
    expect(uiLog.queue.map((e) => e['k']).toSet(), {'api'});
    expect(d.map((x) => x['p']), ['/v1/auth/login', '/v1/items', '/v1/commands/pick']);
    expect(d[0]['body'], '{"login":"jano"}');
    expect(jsonEncode(uiLog.queue), isNot(contains('123456')));
    expect((d[1]['q'], d[1]['st']), ('code=4251475129659', 202));
    expect((d[2]['st'], d[2]['err'], d[2]['msg']), (409, 'wrong_item', 'Iný artikel'));
    expect(d[2]['body'], contains('"task_id":5'));
    uiLog.queue.clear();
  });

  test('the server consents at login; the next server call takes the waiting events along', () async {
    uiLog.queue.clear();
    final server = FakeServer()..uiEvents = true;
    final s = Session(MemoryStore(), clientFactory: (u) => ApiClient(u, client: MockClient(server.handle)));
    await s.connect('wms.test', deviceToken);
    uiLog.add('scan', {'code': 'A-01'}, 'LoginScreen');
    await s.login('jano', '1234');
    expect((uiLog.enabled, uiLog.sessionId), (true, 9));
    await Future<void>.delayed(const Duration(milliseconds: 100));
    final sent = [for (final b in server.uiBatches) ...(b['events'] as List).cast<Map>()];
    expect(sent.map((e) => e['k']), containsAll(['api', 'scan']));
    expect(sent.any((e) => (e['d'] as Map)['p'] == '/v1/auth/login'), true);
    expect(uiLog.queue, isEmpty);
    expect(server.uiBatches.first['sent'], isA<int>());
    uiLog
      ..enabled = null
      ..sessionId = null;
  });

  test('events wait until the server agrees, then go in batches; a refused batch is dropped', () async {
    final log = UiLog();
    final sent = <Map<String, Object?>>[];
    var answer = <String, dynamic>{'accepted': 1, 'enabled': true};
    Object? fail;
    log.sender = (body) async {
      final f = fail;
      if (f != null) throw f;
      sent.add(body);
      return answer;
    };
    log.add('tap', {'label': 'Hotovo'}, 'PickOrderScreen');
    await log.flush();
    expect(sent, isEmpty, reason: 'the server has not said yet');
    log.setEnabled(true);
    log.sessionId = 7;
    log.add('scan', {'code': 'A-01'}, 'PickOrderScreen');
    await log.flush();
    expect(sent.single['events'], hasLength(2));
    expect((sent.single['events'] as List).last, containsPair('w', 7));
    expect(log.queue, isEmpty);

    fail = ApiException(0, 'network', 'down');
    log.add('back');
    await log.flush();
    expect(log.queue, hasLength(1), reason: 'without network the events wait');
    fail = ApiException(422, 'invalid_request', 'bad');
    await log.flush();
    expect(log.queue, isEmpty, reason: 'a batch the server never takes must not block the next ones');

    fail = null;
    answer = {'accepted': 0, 'enabled': false};
    log.add('tap');
    await log.flush();
    expect(log.enabled, false);
    expect(log.queue, isEmpty);
    log.add('tap');
    expect(log.queue, isEmpty, reason: 'the server said no: nothing more is recorded');
  });

  test('events not yet sent survive a restart of the app; the consent too', () async {
    final dir = await Directory.systemTemp.createTemp('uilog');
    final store = MemoryStore();
    final a = UiLog();
    await a.open(store, dir: dir);
    a.setEnabled(true);
    a.add('scan', {'code': 'A-01'}, 'PickOrderScreen');
    a.add('scan', {'code': 'B-02'}, 'PickOrderScreen');
    await Future<void>.delayed(const Duration(milliseconds: 200));
    final b = UiLog();
    await b.open(store, dir: dir);
    expect(b.enabled, true);
    expect(b.queue.map((e) => (e['d'] as Map)['code']), ['A-01', 'B-02']);
    expect(b.run, isNot(a.run));
    b.setEnabled(false);
    await Future<void>.delayed(const Duration(milliseconds: 200));
    expect(File('${dir.path}/ui_events.jsonl').existsSync(), false);
    await dir.delete(recursive: true);
  });

  testWidgets('taps name the button under the finger and the screen; connect codes are hidden', (tester) async {
    final log = UiLog();
    await tester.pumpWidget(
      MaterialApp(
        navigatorObservers: [log.observer],
        builder: (context, child) => log.wrap(child!),
        home: const SettingsScreen(),
      ),
    );
    await tester.pumpAndSettle();
    expect(log.queue.single['k'], 'screen');
    expect(log.queue.single['s'], 'SettingsScreen');

    await tester.tap(find.text('ÁNO'));
    await tester.tap(find.byType(IconButton));
    await tester.tap(find.byType(TextField));
    await tester.pump();
    final taps = [
      for (final e in log.queue)
        if (e['k'] == 'tap') e['d'] as Map,
    ];
    expect(taps[0], containsPair('w', 'FilledButton'));
    expect(taps[0], containsPair('key', 'ask.yes'));
    expect(taps[0], containsPair('label', 'ÁNO'));
    expect(taps[1], containsPair('tip', 'Späť'));
    expect(taps[2], containsPair('label', 'Množstvo'));
    expect(log.queue.where((e) => e['k'] == 'tap').every((e) => e['s'] == 'SettingsScreen'), true);

    log.scan('4251475129659', 'device', 'EAN13');
    log.scan('stowmesh://connect?server=x&token=secret', 'camera', null);
    final scans = [
      for (final e in log.queue)
        if (e['k'] == 'scan') e['d'] as Map,
    ];
    expect(scans[0]['code'], '4251475129659');
    expect(scans[1]['code'], '[40]');
  });

  // pilot 12.12.2026: the picker tapped three or four times — the record must tell a touch the screen never reported
  // (missing here) from a button that was off, a finger that slid off the tap, or a palm on the screen
  testWidgets('every touch is recorded: off button, slid finger, a second finger, cancelled', (tester) async {
    final log = UiLog(clock: () => tester.binding.clock.now());
    await tester.pumpWidget(
      MaterialApp(
        builder: (context, child) => log.wrap(child!),
        home: Scaffold(
          body: Column(
            children: [
              const FilledButton(key: Key('pick.confirm'), onPressed: null, child: Text('POTVRDIŤ')),
              const SizedBox(height: 40),
              FilledButton(key: const Key('ask.yes'), onPressed: () {}, child: const Text('ÁNO')),
            ],
          ),
        ),
      ),
    );
    log.queue.clear();

    await tester.tap(find.text('POTVRDIŤ'), warnIfMissed: false);
    final yes = tester.getCenter(find.text('ÁNO'));
    await tester.timedDragFrom(yes, const Offset(0, 30), const Duration(milliseconds: 300));
    final hold = await tester.startGesture(yes);
    final palm = await tester.startGesture(yes + const Offset(0, 200));
    await palm.up();
    await hold.cancel();
    await tester.pump();

    final taps = [
      for (final e in log.queue)
        if (e['k'] == 'tap') e['d'] as Map,
    ];
    expect(taps, hasLength(4));
    expect((taps[0]['key'], taps[0]['off'], taps[0]['mv']), ('pick.confirm', true, 0));
    expect((taps[1]['key'], taps[1]['off'], taps[1]['mv']), ('ask.yes', null, 30));
    expect(taps[1]['ms'], greaterThanOrEqualTo(250));
    expect(taps[2]['fingers'], 2);
    expect((taps[3]['key'], taps[3]['cancel']), ('ask.yes', true));
  });

  test('keypad keys and app faults are recorded; the fault with the top of the stack', () {
    final log = UiLog();
    log.key('5');
    try {
      throw StateError('boom');
    } catch (e, s) {
      log.crash(e, s, 'async');
    }
    expect(log.queue[0], containsPair('k', 'tap'));
    expect(log.queue[0]['d'], {'w': 'key', 'label': '5'});
    final d = log.queue[1]['d'] as Map;
    expect(log.queue[1]['k'], 'error');
    expect(d['code'], 'crash');
    expect(d['text'], 'CRASH: Bad state: boom');
    expect(d['where'], 'async');
    expect(d['stack'], contains('ui_log_test.dart'));
  });

  testWidgets('the start of the app records the screen: pixels, density and font size of the device', (tester) async {
    tester.view.physicalSize = const Size(480, 800);
    tester.view.devicePixelRatio = 1.5;
    tester.platformDispatcher.textScaleFactorTestValue = 1.15;
    addTearDown(tester.view.reset);
    addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
    expect(UiLog.displayProfile(), {'px': '480x800', 'dpr': 1.5, 'font': 1.15});
  });

  test('a fault with a huge message still fits one event of the server (2000 characters)', () {
    final log = UiLog();
    log.crash(
      FlutterError('x' * 5000),
      StackTrace.fromString(List.filled(40, '#0 ${'y' * 300}').join('\n')),
      'z' * 1000,
    );
    expect(jsonEncode(log.queue.single['d']).length, lessThanOrEqualTo(2000));
  });
}
