import 'dart:io';
import 'dart:math';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/widgets/scan_bar.dart';
import 'package:stowmesh_scanner/widgets/stow_ui.dart';

import '../test/fake_server.dart';
import '../test/pick_test.dart' show openOrder;
import 'review_helpers.dart' show useZebraScreen;

/// Simulated careless picker: a random run of mistakes (wrong place, wrong item, unknown codes, keypad keys,
/// "later", lost network, slow Wi-Fi, random answers, impatient taps / double taps / sliding taps / scans / Enter
/// while a step is on the way), then a careful picker takes over. Whatever happened before, the
/// careful picker must finish the document from the right places with the right quantities — the app must never
/// get stuck, throw, or lose a refusal without a message. Failures print the seed and the actions.
///
/// MONKEY_SEEDS=1000 runs more seeds (release gate); the default keeps CI fast.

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


const _barcode = {'BRZ-100': '8580000000001', 'FIL-200': '8580000000099'};

FakeServer _warehouse() => FakeServer()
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

class _Run {
  _Run(this.tester, this.server, this.hub, this.seed) : rnd = Random(seed);

  final WidgetTester tester;
  final FakeServer server;
  final ScanHub hub;
  final int seed;
  final Random rnd;
  final log = <String>[];
  int _sscc = 200;

  String get prompt {
    final f = find.byType(ScanBar);
    return f.evaluate().isEmpty ? '' : tester.widget<ScanBar>(f).prompt;
  }

  String? get sku {
    final f = find.byKey(const Key('pick.sku'));
    if (f.evaluate().isEmpty) return null;
    final w = tester.widget<Text>(f);
    return (w.data ?? w.textSpan!.toPlainText()).trim().split(RegExp(r'\s+')).first;
  }

  bool has(String key) => find.byKey(Key(key)).evaluate().isNotEmpty;

  bool enabled(String key) {
    final f = find.byKey(Key(key));
    if (f.evaluate().isEmpty) return false;
    final w = tester.widget(f);
    return w is ButtonStyleButton ? w.onPressed != null : true;
  }

  Future<void> settle() async {
    await tester.pump(const Duration(milliseconds: 150)); // keypad keys are held 80 ms
    await tester.pumpAndSettle();
  }

  Future<void> scan(String code) async {
    log.add('scan $code');
    hub.add(Scan(code, ScanSource.device));
    await settle();
  }

  Future<void> key(LogicalKeyboardKey k) async {
    log.add('key ${k.keyLabel}');
    await tester.sendKeyEvent(k);
    await settle();
  }

  Future<void> tap(String key) async {
    if (!enabled(key)) return;
    log.add('tap $key');
    await tester.tap(find.byKey(Key(key)), warnIfMissed: false);
    await settle();
  }

  /// Broken rule of a single move (checked after every move).
  String? violation;

  /// Enter must never act as the button that happens to have the focus, and a held Enter counts once
  /// (pilot 11.12.2026: a held Enter sent "Later" 60 times in 40 s).
  Future<void> enter({required bool hold, String? focus}) async {
    if (focus != null) {
      if (!enabled(focus)) return;
      log.add('focus $focus');
      final label = find.descendant(of: find.byKey(Key(focus)), matching: find.byType(Text));
      if (label.evaluate().isEmpty) return;
      Focus.of(tester.element(label.first)).requestFocus();
      await tester.pump();
    }
    log.add(hold ? 'hold Enter' : 'key Enter');
    final before = server.commands.length;
    await tester.sendKeyDownEvent(LogicalKeyboardKey.enter);
    await tester.pump(const Duration(milliseconds: 400));
    for (var i = 0; hold && i < 15; i++) {
      await tester.sendKeyRepeatEvent(LogicalKeyboardKey.enter);
      await tester.pump(const Duration(milliseconds: 50));
    }
    await tester.sendKeyUpEvent(LogicalKeyboardKey.enter);
    await settle();
    final sent = [for (final c in server.commands.skip(before)) c['command'] as String];
    if (sent.length > 1) violation = 'one Enter sent ${sent.length} commands: $sent';
    const never = {'pick_later', 'pick_short', 'open_parcel', 'close_parcel'};
    if (sent.any(never.contains)) violation = 'Enter acted as a focused button: $sent';
  }

  String nextSscc() => (_sscc++).toString().padLeft(18, '0');

  bool get busy {
    final f = find.byType(WorkScaffold);
    return f.evaluate().isNotEmpty && tester.widget<WorkScaffold>(f.first).busy;
  }

  int _picksSince(int before) => server.commands.skip(before).where((c) => c['command'] == 'pick').length;

  /// The impatient picker (pilot 12.12.2026, slow Wi-Fi): presses something, and while the answer is on the way
  /// taps the button again (also twice quickly or with a sliding finger), scans the same code again or presses
  /// Enter. Nothing done meanwhile may send a second pick, and a wait over 0.6 s must say "waiting for the server".
  Future<void> impatient() async {
    final before = server.commands.length;
    final place = prompt.startsWith('Naskenuj miesto ') ? prompt.substring('Naskenuj miesto '.length) : null;
    final code = place ?? _barcode[sku] ?? '8580000000001';
    final latency = server.latency;
    if (latency == Duration.zero) server.latency = Duration(milliseconds: const [800, 2000, 4000][rnd.nextInt(3)]);
    log.add('impatient (latency ${server.latency.inMilliseconds} ms)');
    Future<void> press(int what) async {
      final confirm = find.byKey(const Key('pick.confirm'));
      switch (what) {
        case 0 when confirm.evaluate().isNotEmpty:
          log.add('  tap pick.confirm');
          await tester.tap(confirm, warnIfMissed: false);
        case 1 when confirm.evaluate().isNotEmpty:
          log.add('  slid tap pick.confirm');
          await tester.timedDragFrom(tester.getCenter(confirm), Offset(0, 6.0 + rnd.nextInt(10)),
              const Duration(milliseconds: 120));
        case 2 when confirm.evaluate().isNotEmpty:
          log.add('  double tap pick.confirm');
          await tester.tap(confirm, warnIfMissed: false);
          await tester.pump(const Duration(milliseconds: 60));
          if (confirm.evaluate().isNotEmpty) await tester.tap(confirm, warnIfMissed: false);
        case 3:
          log.add('  scan $code');
          hub.add(Scan(code, ScanSource.device));
        default:
          log.add('  key Enter');
          await tester.sendKeyEvent(LogicalKeyboardKey.enter);
      }
    }

    await press(rnd.nextInt(5));
    await tester.pump(); // the press arrives
    await tester.pump(); // the screen is busy from here
    await tester.pump(const Duration(milliseconds: 600)); // the person only waits
    if (busy && !has('work.wait')) violation = 'busy for 0.6 s without "waiting for the server"';
    for (var i = 2 + rnd.nextInt(4); i > 0; i--) {
      final wasBusy = busy;
      await press(rnd.nextInt(5));
      await tester.pump();
      await tester.pump();
      if (wasBusy && busy && !has('work.wait')) violation = 'pressed while busy, no sign of waiting';
      await tester.pump(Duration(milliseconds: 100 + rnd.nextInt(400)));
    }
    await settle();
    server.latency = latency;
    final picks = _picksSince(before);
    if (picks > 1) violation = 'impatient presses sent $picks picks';
  }

  /// One random mistake (or a correct move — careless people also do things right).
  Future<void> mistake() async {
    final place = prompt.startsWith('Naskenuj miesto ') ? prompt.substring('Naskenuj miesto '.length) : 'A-01-02';
    final moves = <Future<void> Function()>[
      () => scan(place),
      () => scan('A-01-03'),                                   // the shelf next to it
      () => scan(place == 'A-01-02' ? 'B-05-01' : 'A-01-02'),   // the place of the other row
      () => scan('ZZ-99-99'),                                   // unknown code
      () => scan(_barcode[sku] ?? '8580000000001'),
      () => scan('8580000000099'),
      () => scan('8580000000555'),                              // an item not in the system
      () => scan('TG0000000026'),                               // tag of the brake pads
      () => scan(nextSscc()),
      () => scan('12345'),
      () => key([LogicalKeyboardKey.digit0, LogicalKeyboardKey.digit1, LogicalKeyboardKey.digit5,
                 LogicalKeyboardKey.digit9][rnd.nextInt(4)]),
      () => enter(hold: false),
      () => enter(hold: true),
      () => enter(hold: rnd.nextBool(),
          focus: ['pick.later', 'pick.short', 'pick.new_parcel', 'pick.close_parcel_now'][rnd.nextInt(4)]),
      () => key(LogicalKeyboardKey.escape),
      () => key(LogicalKeyboardKey.backspace),
      () => tap('pick.confirm'),
      () => tap('pick.later'),
      () => tap('pick.new_parcel'),
      () => tap('work.retry'),
      () => tap('ask.yes'),
      () => tap('ask.no'),
      () async {
        log.add('network drop');
        server.loseNextAnswer = true;
      },
      () async {
        server.latency = Duration(milliseconds: const [0, 0, 800, 2000, 4000][rnd.nextInt(5)]);
        log.add('wifi latency ${server.latency.inMilliseconds} ms');
      },
      impatient,
      impatient,
    ];
    final i = rnd.nextInt(moves.length);
    final st = state;
    final n = log.length;
    await moves[i]();
    final did = log.length != n || i == 22 || i == 23;
    _cov.update('$st | move $i${did ? '' : ' (no-op)'}', (v) => v + 1, ifAbsent: () => 1);
    _states.update(st, (v) => v + 1, ifAbsent: () => 1);
  }

  String get state {
    final q = has('ask.yes') ? 'question' : '';
    final r = has('work.retry') ? 'retry' : '';
    final p = prompt;
    final stage = p.startsWith('Naskenuj miesto') ? 'place' : p == 'Naskenuj artikel' ? 'item'
        : p == 'Skontroluj počet a potvrď' ? 'qty' : p == 'Naskenuj štítok balíka' ? 'parcel' : p.isEmpty ? 'done' : p;
    return [stage, q, r].where((x) => x.isNotEmpty).join('+');
  }

  /// The careful picker: answers, retries, scans what the screen asks for and confirms the proposed quantity.
  Future<bool> finish() async {
    for (var i = 0; i < 60; i++) {
      final p = prompt;
      if (has('ask.yes')) {
        await tap('ask.yes');
      } else if (has('work.retry')) {
        await tap('work.retry');
      } else if (has('pick.close_parcel')) {
        await tap('pick.close_parcel');
      } else if (server.pickRows.isEmpty && !has('pick.confirm')) {
        return true;
      } else if (p == 'Naskenuj štítok balíka') {
        await scan(nextSscc());
      } else if (p.startsWith('Naskenuj miesto ')) {
        await scan(p.substring('Naskenuj miesto '.length));
      } else if (p == 'Naskenuj artikel' || p == 'Skontroluj počet a potvrď') {
        if (p == 'Naskenuj artikel' || rnd.nextBool()) {
          await scan(_barcode[sku]!);                           // again: the proposal replaces typed digits
        }
        if (prompt == 'Skontroluj počet a potvrď') await tap('pick.confirm');
      } else {
        log.add('?? prompt "$p"');
        return false;
      }
    }
    return false;
  }

  String get report => 'seed $seed\n  ${log.join('\n  ')}';
}

final _cov = <String, int>{};
final _states = <String, int>{};
var _wrongTag = 0, _seeds = 0;
final _wrongTagSeeds = <int>[];

void main() {
  if (Platform.environment['ZEBRA'] == '1') setUpAll(_fonts);
  tearDownAll(() {
    // ignore: avoid_print
    print('WRONG_TAG $_wrongTag of $_seeds seeds passed with a pick of filters (task 8) sent with the brake pads tag TG0000000026: ${_wrongTagSeeds.take(10)}');
    // ignore: avoid_print
    print('STATES ${(_states.entries.toList()..sort((a, b) => b.value - a.value)).map((e) => '${e.key}=${e.value}').join(', ')}');
    // ignore: avoid_print
    for (final e in (_cov.entries.toList()..sort((a, b) => a.key.compareTo(b.key)))) { print('COV ${e.key} = ${e.value}'); }
  });
  final seeds = int.tryParse(Platform.environment['MONKEY_SEEDS'] ?? '') ?? 60;
  const steps = 25;

  for (var seed = 1; seed <= seeds; seed++) {
    testWidgets('careless picker, seed $seed', (tester) async {
      if (Platform.environment['ZEBRA'] == '1') useZebraScreen(tester);
      final (server, hub) = await openOrder(tester, _warehouse());
      hub.startKeyboard();
      addTearDown(hub.dispose);
      final run = _Run(tester, server, hub, seed);

      for (var i = 0; i < steps; i++) {
        final refusedBefore = server.refused;
        await run.mistake();
        final e = tester.takeException();
        expect(e, isNull, reason: 'exception $e\n${run.report}');
        expect(run.violation, isNull, reason: run.report);
        if (server.refused > refusedBefore) {
          expect(find.byKey(const Key('work.message')), findsOneWidget,
              reason: 'the server refused a step without a message\n${run.report}');
        }
      }
      server.loseNextAnswer = false;
      run.log.add('--- careful picker');

      expect(await run.finish(), isTrue, reason: 'stuck: "${run.prompt}"\n${run.report}');
      expect(tester.takeException(), isNull, reason: run.report);
      expect(server.sent('pick_short'), isEmpty, reason: 'goods on the shelf reported missing\n${run.report}');
      expect(server.pickedQty, {7: 2, 8: 1}, reason: 'picked quantities\n${run.report}');
      _seeds++;
      final bad = server.sent('pick').where((c) => c['task_id'] == 8 && c['tag_code'] == 'TG0000000026');
      if (bad.isNotEmpty) {
        _wrongTag++;
        _wrongTagSeeds.add(seed);
      }
      await tester.pump(const Duration(seconds: 20)); // a slow answer still on the way (list of documents)
    });
  }
}
