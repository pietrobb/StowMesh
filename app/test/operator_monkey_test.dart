import 'dart:io';
import 'dart:math';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/pick_order.dart' show PickOrderScreen;
import 'package:stowmesh_scanner/widgets/scan_bar.dart';
import 'package:stowmesh_scanner/widgets/stow_ui.dart';

import 'fake_server.dart';
import 'pick_test.dart' show openOrder;
import 'zebra_screen.dart';

/// Simulated careless picker: a random run of mistakes (wrong place, wrong item, unknown codes, keypad keys,
/// "later", "not found", closing the parcel, a glove beside "+", scans and Back while a question is open, lost
/// network, lost reloads, a 500 page, replans, slow Wi-Fi, random answers, impatient taps / double taps / sliding
/// taps / scans / Enter while a step is on the way, a second action before the first one is answered), then a
/// careful picker takes over. Whatever happened before, the careful picker must finish the document — the app must
/// never get stuck, throw, or lose a refusal without a red message — and at the end every accepted pick came from
/// where the goods lie, into a parcel of this order, every question after a pick was answered once, and the screen
/// says the document is picked (review v16 T3).
///
/// The run starts in a random step (parcel, place, item, quantity) and the moves are weighted by what the screen
/// shows, so every state gets its share of mistakes (review v16 T5: from the parcel step alone 72 % of the moves
/// were spent there); with 100+ seeds the run fails when a state gets less than [_minShare] of the moves.
///
/// MONKEY_SEEDS=1000 runs more seeds (release gate); the default keeps CI fast. MONKEY_SEED_BASE moves the seeds
/// (the gate takes it from the commit, so every version meets other runs — review v16 T9); the seeds in
/// [_regressionSeeds] (runs that once failed) always run too. MONKEY_SCREEN=zebra runs on the screen of the
/// Zebra MC3300x (320 × 533 dp, compact layout, font ×1.15, real fonts — review v16 T1).

/// Seeds that once found a fault; they run in every gate.
const _regressionSeeds = <int>[
  7113, 7117, 7134, 7291, 7383, // 12.12.2026: the document opened while the answer got lost — an empty screen, no Retry
  9824, // 12.12.2026: Retry of a lost "close parcel" left the closed parcel as the current one
  63432, // 12.12.2026 (Zebra): a "later" written after the app gave up (16 s) was blamed on the next Enter
  896103, // 12.12.2026: "+" right after a refused pick hid the red refusal
];

const _barcode = {'BRZ-100': '8580000000001', 'FIL-200': '8580000000099'};
const _doneText = 'Doklad VY-001 je vychystaný';

/// The document: what each task wants, where the goods lie and which tag holds which item.
const _qtyOf = {7: 2, 8: 1}, _placeOf = {7: 101, 8: 102}, _itemOf = {7: 40, 8: 41};
const _tagItem = {'TG0000000026': 40, 'TG0000000034': 41};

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

/// States of the screen whose share of the moves is measured (one move can count in two: "qty" and "question").
const _buckets = ['parcel', 'place', 'item', 'qty', 'question', 'retry'];
const _minShare = 0.03;
final _moves = <String, int>{};
var _movesTotal = 0;

class _Run {
  _Run(this.tester, this.server, this.hub, this.seed) : rnd = Random(seed);

  final WidgetTester tester;
  final FakeServer server;
  final ScanHub hub;
  final int seed;
  final Random rnd;
  final log = <String>[];
  int _sscc = 200;
  bool compound = false; // the last move was several actions (a refusal may be followed by a green banner)
  bool leftOrder = false; // the picker left the document screen at least once
  int shortAsked = 0; // times the question "not found?" came up

  String get prompt {
    final f = find.byType(ScanBar);
    return f.evaluate().isEmpty ? '' : tester.widget<ScanBar>(f).prompt;
  }

  String? get askedPlace => prompt.startsWith('Naskenuj miesto ') ? prompt.substring('Naskenuj miesto '.length) : null;

  String? get sku {
    final f = find.byKey(const Key('pick.sku'));
    if (f.evaluate().isEmpty) return null;
    final w = tester.widget<Text>(f);
    return (w.data ?? w.textSpan!.toPlainText()).trim().split(RegExp(r'\s+')).first;
  }

  bool has(String key) => find.byKey(Key(key)).evaluate().isNotEmpty;
  bool shows(String text) => find.textContaining(text).evaluate().isNotEmpty;
  bool get onOrder => find.byType(PickOrderScreen).evaluate().isNotEmpty;
  bool get askedShort => shows('Miesto sa prepočíta');
  bool get askedClose => shows('Ďalšie kusy pôjdu do nového balíka');

  bool enabled(String key) {
    final f = find.byKey(Key(key));
    if (f.evaluate().isEmpty) return false;
    final w = tester.widget(f);
    return w is ButtonStyleButton ? w.onPressed != null : true;
  }

  /// The state of the screen, e.g. "qty+question", "place+retry", "list".
  String get state {
    if (!onOrder) return 'list';
    final p = prompt;
    final stage = p.startsWith('Naskenuj miesto ') ? 'place' : p == 'Naskenuj artikel' ? 'item'
        : p == 'Skontroluj počet a potvrď' ? 'qty' : p == 'Naskenuj štítok balíka' ? 'parcel' : p.isEmpty ? 'done' : p;
    return [stage, if (has('ask.yes')) 'question', if (has('work.retry')) 'retry'].join('+');
  }

  Future<void> settle() async {
    await tester.pump(const Duration(milliseconds: 150)); // keypad keys are held 80 ms
    await tester.pumpAndSettle();
  }

  Future<void> scan(String code) async {
    log.add('scan ${code.replaceAll('\r', r'\r')}');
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

  /// A glove: the finger lands up to [spread] dp beside the centre of the button.
  Future<void> tapNear(String key, double spread) async {
    final f = find.byKey(Key(key));
    if (f.evaluate().isEmpty) return;
    final d = Offset((rnd.nextDouble() * 2 - 1) * spread, (rnd.nextDouble() * 2 - 1) * spread);
    log.add('glove tap $key ${d.dx.toStringAsFixed(0)},${d.dy.toStringAsFixed(0)}');
    await tester.tapAt(tester.getCenter(f.first) + d);
    await settle();
  }

  /// The system Back key: it never closes a question unanswered (review v16 A7); without a question it leaves
  /// the document for the list.
  Future<void> back() async {
    if (!onOrder) return;
    final asked = has('ask.yes');
    log.add('back${asked ? ' (question open)' : ''}');
    await tester.binding.handlePopRoute();
    await settle();
    if (asked && !has('ask.yes')) violation = 'Back closed the question unanswered';
    if (!onOrder) {
      leftOrder = true;
      log.add('  left the document');
    }
  }

  /// A scan while a yes/no question is open is not taken, and the question stays (review v16 A3).
  Future<void> scanWhileAsked() async {
    if (!has('ask.yes')) return;
    final before = server.commands.length;
    await scan(rnd.nextBool() ? 'A-01-02' : _barcode[sku] ?? '8580000000001');
    if (!has('ask.yes')) violation = 'a scan closed the question';
    if (server.commands.length != before) violation = 'a scan while asked sent ${server.commands.skip(before).toList()}';
  }

  /// Back on the list: the picker opens the document again.
  Future<void> reopen() async {
    final row = find.byWidgetPredicate((w) => w.key is ValueKey<String> &&
        RegExp(r'^pick\.\d+\.').hasMatch((w.key! as ValueKey<String>).value));
    if (row.evaluate().isEmpty) return;
    log.add('open the document again');
    await tester.tap(row.first, warnIfMissed: false);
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
    // a replan (202) sends the same step again after process_replan: still one step
    final steps = {
      for (final c in server.commands.skip(before)) if (c['command'] != 'process_replan') c['step_id']: c['command'],
    };
    final sent = [for (final c in server.commands.skip(before)) c['command'] as String];
    if (steps.length > 1) violation = 'one Enter sent ${steps.length} steps: $sent';
    const never = {'pick_later', 'pick_short', 'open_parcel', 'close_parcel'};
    if (sent.any(never.contains)) violation = 'Enter acted as a focused button: $sent';
  }

  String nextSscc() => (_sscc++).toString().padLeft(18, '0');

  bool get busy {
    final f = find.byType(WorkScaffold);
    return f.evaluate().isNotEmpty && tester.widget<WorkScaffold>(f.first).busy;
  }

  /// Picks sent since [before] (a step sent again — Retry, replan — is one pick).
  int _picksSince(int before) =>
      {for (final c in server.commands.skip(before)) if (c['command'] == 'pick') c['step_id']}.length;

  /// The impatient picker (pilot 12.12.2026, slow Wi-Fi): presses something, and while the answer is on the way
  /// taps the button again (also twice quickly or with a sliding finger), scans the same code again or presses
  /// Enter. Nothing done meanwhile may send a second pick, and a wait over 0.6 s must say "waiting for the server".
  Future<void> impatient() async {
    compound = true;
    final before = server.commands.length;
    final code = askedPlace ?? _barcode[sku] ?? '8580000000001';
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

  /// The fast picker (review v16 T4): does the next thing before the answer to the first one came — scans the
  /// place and at once the item, or confirms and at once taps "later", "+", "close" or a scan. The Wi-Fi is fast,
  /// slow, or slower than the app waits (16 s > 15 s: the answer is lost, the step written later).
  Future<void> overlap() async {
    compound = true;
    final before = server.commands.length;
    final latency = server.latency;
    server.latency = Duration(milliseconds: const [300, 800, 16000][rnd.nextInt(3)]);
    final place = askedPlace ?? 'A-01-02';
    final item = _barcode[sku] ?? '8580000000001';
    Future<void> tapIf(String key) async {
      if (has(key)) await tester.tap(find.byKey(Key(key)).first, warnIfMissed: false);
    }

    final first = <(String, Future<void> Function())>[
      ('scan $place', () async => hub.add(Scan(place, ScanSource.device))),
      ('tap pick.confirm', () => tapIf('pick.confirm')),
      ('key Enter', () => tester.sendKeyEvent(LogicalKeyboardKey.enter)),
    ];
    final second = <(String, Future<void> Function())>[
      ('scan $item', () async => hub.add(Scan(item, ScanSource.device))),
      ('tap pick.later', () => tapIf('pick.later')),
      ('tap pick.new_parcel', () => tapIf('pick.new_parcel')),
      ('tap pick.close_parcel_now', () => tapIf('pick.close_parcel_now')),
      ('tap pick.confirm', () => tapIf('pick.confirm')),
    ];
    final (a, doA) = first[rnd.nextInt(first.length)];
    final (b, doB) = second[rnd.nextInt(second.length)];
    final gap = 50 + rnd.nextInt(300);
    log.add('overlap (latency ${server.latency.inMilliseconds} ms): $a, after $gap ms $b');
    await doA();
    await tester.pump();
    await tester.pump(Duration(milliseconds: gap));
    await doB();
    await settle();
    // slower than the app waits: the server writes the steps after the app gave up — within this move, so the
    // next move is not blamed for them
    if (server.latency > const Duration(seconds: 15)) {
      await tester.pump(server.latency);
      await settle();
    }
    server.latency = latency;
    final picks = _picksSince(before);
    if (picks > 1) violation = 'overlapping actions sent $picks picks';
  }

  /// The moves that make sense now, weighted: what the screen asks for and the buttons it shows are done more
  /// often than the rest (review v16 T5).
  List<(int, Future<void> Function())> moves() {
    final p = prompt;
    final place = askedPlace ?? 'A-01-02';
    return [
      if (p == 'Naskenuj štítok balíka') (6, () => scan(nextSscc())),
      if (askedPlace != null) (3, () => scan(place)),
      if (p == 'Naskenuj artikel') (3, () => scan(_barcode[sku] ?? '8580000000001')),
      for (final k in ['pick.confirm', 'pick.later', 'pick.short', 'pick.new_parcel', 'pick.close_parcel_now',
                       'pick.close_parcel', 'work.retry', 'ask.yes', 'ask.no'])
        if (enabled(k)) (3, () => tap(k)),
      if (has('pick.new_parcel')) (2, () => tapNear('pick.new_parcel', 15)),
      if (has('ask.yes')) (2, scanWhileAsked),
      (1, () => scan(place)),
      (1, () => scan('A-01-03')),                                   // the shelf next to it
      (1, () => scan(place == 'A-01-02' ? 'B-05-01' : 'A-01-02')),   // the place of the other row
      (1, () => scan('ZZ-99-99')),                                   // unknown code
      (1, () => scan(' ]C0${place.toLowerCase()}\r')),               // symbology prefix, lower case, CR
      (1, () => scan(_barcode[sku] ?? '8580000000001')),
      (1, () => scan('8580000000099')),
      (1, () => scan('8580000000555')),                              // an item not in the system
      (1, () => scan('TG0000000026')),                               // tag of the brake pads
      (1, () => scan('TG0000000034')),                               // tag of the filters on the ramp
      (1, () => scan(nextSscc())),
      (1, () => scan('12345')),
      (1, () => key([LogicalKeyboardKey.digit0, LogicalKeyboardKey.digit1, LogicalKeyboardKey.digit5,
                     LogicalKeyboardKey.digit9][rnd.nextInt(4)])),
      (1, () => enter(hold: false)),
      (1, () => enter(hold: true)),
      (1, () => enter(hold: rnd.nextBool(),
          focus: ['pick.later', 'pick.short', 'pick.new_parcel', 'pick.close_parcel_now'][rnd.nextInt(4)])),
      (1, () => key(LogicalKeyboardKey.escape)),
      (1, () => key(LogicalKeyboardKey.backspace)),
      (1, back),
      (1, () async {
        log.add('network drop');
        server.loseNextAnswer = true;
      }),
      (1, () async {
        log.add('lost reload');
        server.loseNextGet = '/v1/work/pick';
      }),
      (1, () async {
        log.add('next answer is a 500 page');
        server.failNext = (500, '<html><body>Internal Server Error</body></html>');
      }),
      (1, () async {
        server.latency = Duration(milliseconds: const [0, 0, 800, 2000, 4000][rnd.nextInt(5)]);
        log.add('wifi latency ${server.latency.inMilliseconds} ms');
      }),
      (1, () async {
        log.add('the server asks how much is left');
        server.askAfterPick = {'question': 'remaining', 'qty': '3', 'location_id': 101, 'item_id': 40};
      }),
      (1, () async {
        log.add('the next pick waits for a replan');
        server.replanFirstPick = true;
      }),
      (2, impatient),
      (2, overlap),
    ];
  }

  /// One random mistake (or a correct move — careless people also do things right).
  Future<void> mistake() async {
    compound = false;
    final st = state;
    _movesTotal++;
    for (final b in st.split('+')) {
      _moves.update(b, (v) => v + 1, ifAbsent: () => 1);
    }
    if (!onOrder) {
      if (server.pickRows.isNotEmpty) await reopen();
      return;
    }
    final all = moves();
    final asked = askedShort;
    var r = rnd.nextInt(all.fold(0, (s, m) => s + m.$1));
    for (final (w, move) in all) {
      if (r < w) {
        await move();
        break;
      }
      r -= w;
    }
    if (!asked && askedShort) shortAsked++;
  }

  /// Where the careless run starts: the parcel step, or further on (open parcel, place, item scanned).
  Future<void> startAt(int stage) async {
    log.add('start at step $stage');
    if (stage >= 1) await scan(nextSscc());
    if (stage >= 2 && askedPlace != null) await scan(askedPlace!);
    if (stage >= 3 && prompt == 'Naskenuj artikel') await scan(_barcode[sku]!);
  }

  /// The careful picker answers a question as it is: the place is empty, the rest is there, the goods were
  /// found, the parcel stays open.
  Future<void> answer() => tap(askedShort || askedClose ? 'ask.no' : 'ask.yes');

  /// The careful picker: answers, retries, scans what the screen asks for and confirms the proposed quantity.
  Future<bool> finish() async {
    for (var i = 0; i < 80; i++) {
      final p = prompt;
      if (!onOrder) {
        if (server.pickRows.isEmpty) return true;
        await reopen();
        if (!onOrder) {
          log.add('?? cannot open the document again');
          return false;
        }
      } else if (has('ask.yes')) {
        await answer();
      } else if (has('work.retry')) {
        await tap('work.retry');
      } else if (p.isEmpty) {
        if (!shows(_doneText)) {
          log.add('?? no prompt and not "$_doneText" (server rows ${server.pickRows.length})');
          return false;
        }
        if (server.pickRows.isNotEmpty) {
          log.add('?? "$_doneText" while the server still has ${server.pickRows.length} rows');
          return false;
        }
        await tap(has('pick.close_parcel') ? 'pick.close_parcel' : 'pick.to_list');
        if (onOrder) {
          log.add('?? the document screen stays after closing');
          return false;
        }
        return true;
      } else if (p == 'Naskenuj štítok balíka') {
        await scan(nextSscc());
      } else if (askedPlace != null) {
        await scan(askedPlace!);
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

  /// What the server wrote must match the warehouse (review v16 T3).
  void checkWritten() {
    final accepted = <String, Map<String, dynamic>>{
      for (final c in server.commands)
        if (server.acceptedSteps.contains(c['step_id'])) c['step_id'] as String: c,
    }.values;
    final shorted = {for (final c in accepted) if (c['command'] == 'pick_short') c['task_id']};
    expect(shorted.length <= shortAsked, isTrue, reason: '"not found" written without its question\n$report');
    for (final t in _qtyOf.keys) {
      final q = server.pickedQty[t] ?? 0;
      expect(shorted.contains(t) ? q <= _qtyOf[t]! : q == _qtyOf[t], isTrue,
          reason: 'task $t picked $q of ${_qtyOf[t]}${shorted.contains(t) ? ' (not found)' : ''}\n$report');
    }
    var asked = 0;
    for (final c in accepted.where((c) => c['command'] == 'pick')) {
      final task = c['task_id'] as int;
      final tag = c['tag_code'] as String?;
      expect(tag == null ? c['location_id'] == _placeOf[task] : _tagItem[tag] == _itemOf[task], isTrue,
          reason: 'pick of task $task from ${c['location_id'] ?? tag}\n$report');
      expect(server.parcels.values.any((p) => p['parcel_id'] == c['parcel_id'] && p['outbound_order_id'] == 3), isTrue,
          reason: 'pick of task $task into parcel ${c['parcel_id']}\n$report');
      if (server.stepResults[c['step_id']]?['ask'] != null) asked++;
    }
    final answered = accepted.where((c) => c['command'] == 'answer_check').length;
    // leaving the document while the answer to a question is lost drops that answer (a check, not stock)
    expect(leftOrder ? answered <= asked : answered == asked, isTrue,
        reason: '$asked questions after a pick, $answered answers written\n$report');
  }

  String get report => 'seed $seed\n  ${log.join('\n  ')}';
}

void main() {
  final env = Platform.environment;
  final count = int.tryParse(env['MONKEY_SEEDS'] ?? '') ?? 60;
  final base = int.tryParse(env['MONKEY_SEED_BASE'] ?? '') ?? 0;
  final zebra = env['MONKEY_SCREEN'] == 'zebra';
  final seeds = {for (var i = 1; i <= count; i++) base + i, ..._regressionSeeds};
  const steps = 25;
  if (zebra) setUpAll(loadRealFonts);
  tearDownAll(() {
    String share(String b) => '$b ${(100 * (_moves[b] ?? 0) / max(_movesTotal, 1)).toStringAsFixed(1)} %';
    // ignore: avoid_print
    print('SIMULATOR STATES ($_movesTotal moves${zebra ? ', Zebra' : ''}): ${_buckets.map(share).join(' | ')}'
        ' | other: ${[for (final e in _moves.entries) if (!_buckets.contains(e.key)) '${e.key} ${e.value}'].join(', ')}');
    if (count < 100) return; // a few seeds say little about the shares
    for (final b in _buckets) {
      expect((_moves[b] ?? 0) / _movesTotal, greaterThanOrEqualTo(_minShare),
          reason: 'the careless picker spent too few moves in the state "$b": ${share(b)}');
    }
  });

  for (final seed in seeds) {
    testWidgets('careless picker, seed $seed${zebra ? ' (Zebra)' : ''}', (tester) async {
      if (zebra) useZebraScreen(tester, fontScale: 1.15);
      final (server, hub) = await openOrder(tester, _warehouse());
      hub.startKeyboard();
      addTearDown(hub.dispose);
      final run = _Run(tester, server, hub, seed);
      await run.startAt(run.rnd.nextInt(4));

      for (var i = 0; i < steps; i++) {
        final refusedBefore = server.refused;
        await run.mistake();
        final e = tester.takeException();
        expect(e, isNull, reason: 'exception $e\n${run.report}');
        expect(run.violation, isNull, reason: run.report);
        if (server.refused > refusedBefore && run.onOrder) {
          // a refusal says so in red (review v16 T8); after several actions a later one may have replaced it
          expect(find.byKey(Key(run.compound ? 'work.message' : 'work.error')), findsOneWidget,
              reason: 'the server refused a step (${server.lastRefusal}) without a red message\n${run.report}');
        }
      }
      server
        ..loseNextAnswer = false
        ..loseNextGet = null
        ..failNext = null
        ..latency = Duration.zero;
      run.log.add('--- careful picker');

      expect(await run.finish(), isTrue, reason: 'stuck: "${run.prompt}" (${run.state})\n${run.report}');
      expect(tester.takeException(), isNull, reason: run.report);
      run.checkWritten();
      await tester.pump(const Duration(seconds: 20)); // a slow answer still on the way (list of documents)
    });
  }
}
