import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/receive.dart';
import 'package:stowmesh_scanner/widgets/work_steps.dart' show formatQty;

import 'fake_server.dart';
import 'sim_operator.dart';
import 'zebra_screen.dart';

/// Simulated careless receiver of PR-7 (10 brake pads and 5 filters expected; 10 and 4 came, a third line is in
/// error): a random run of mistakes (other places, a tag as the place, unknown items, digits on the keypad, Enter and
/// a held Enter, ESC, backspace, a new tag and a tag of another item at the quantity, the expiry and FIFO date in
/// their modal window, "take back the last scan", changing the receiving place, closing with differences, answers,
/// a lost answer, a lost reload, a step lost on the way, a 500 page, slow Wi-Fi, impatient and overlapping presses,
/// Back), then a careful receiver takes over: receives what came and closes the receipt, confirming the difference.
///
/// After every move: no exception, a refusal says so in red, one action writes at most one receipt and one take
/// back, a scan in a modal window does not vanish, and what the server wrote is told to the person (the green "received
/// … together …" or "taken back") or waits for Retry — never written silently. At the end the lines have what came
/// (more only when the careless receiver received more and was told so), every take back took back exactly the last
/// receipt, and the receipt was closed once.
///
/// The careless run starts in a random state (place, item, quantity, a question, Retry) and its moves are weighted by
/// what the screen shows; with 100+ seeds every state must get 5 % of the moves. Environment: see [SimEnv]
/// (MONKEY_SEEDS, MONKEY_SEED_BASE, MONKEY_SCREEN=zebra, MONKEY_STATS=1).

/// Seeds that once found a fault; they run in every gate.
const _regressionSeeds = <int>[
  30, // 12.12.2026: S01 a scan while the date picker is open vanishes
  6, // 12.12.2026: S02 the receipt opened while its answer got lost: no lines, no Retry
  10, // 12.12.2026: S03 a receipt written while the reload after it is lost: only the network error
  739383, // 12.12.2026: S05 receiving into a receipt closed meanwhile: every receipt refused
];

/// What came in the delivery, by line: 10 brake pads (line 61), 4 filters of 5 (line 62).
const _came = {61: 10, 62: 4};
const _codeOf = {61: '8580000000001', 62: '8580000000099'};
const _skuOf = {61: 'BRZ-100', 62: 'FIL-200'};

final _states = StateTable('receive simulator', const ['place', 'item', 'qty', 'question', 'retry']);

FakeServer _warehouse() => FakeServer()..userCommands = ['receive', 'correct_receipt', 'close_receipt'];

Future<(FakeServer, ScanHub)> _open(WidgetTester tester) async {
  forgetReceivingPlace();
  final server = _warehouse();
  final session = newSession(server);
  final hub = ScanHub();
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.receive')));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('recv.order.7')));
  await tester.pumpAndSettle();
  hub.startKeyboard();
  addTearDown(hub.dispose);
  return (server, hub);
}

class _Receiver extends Operator {
  _Receiver(super.tester, super.server, super.hub, super.seed);

  int _tag = 100;
  Map<int, num>? afterCareless; // what the lines had when the careful receiver took over
  bool closedCareless = false;

  bool get onOrder => find.byType(ReceiveOrderScreen).evaluate().isNotEmpty;
  bool get onList => !onOrder && find.byType(ReceiveListScreen).evaluate().isNotEmpty;
  bool get datePicker => find.byType(DatePickerDialog).evaluate().isNotEmpty;
  bool get open => server.inboundOrders.any((o) => o['order_id'] == 7);

  num received(int line) => num.parse('${server.inboundLines.firstWhere((l) => l['line_id'] == line)['qty_received']}');

  String get stage => switch (prompt) {
        'Naskenuj miesto príjmu (rampu)' => 'place',
        'Naskenuj artikel z príjemky' => 'item',
        'Spočítaj a zadaj počet (môžeš naskenovať aj nálepku)' => 'qty',
        final p => p,
      };

  /// The state of the screen, e.g. "qty+retry", "item+question", "date", "list".
  String get state {
    if (!onOrder) return onList ? 'list' : 'home';
    if (datePicker) return 'date';
    return [stage, if (has('ask.yes')) 'question', if (has('work.retry')) 'retry'].join('+');
  }

  String newTag() => 'TG${(_tag++).toString().padLeft(10, '0')}';
  String randomItem() => _codeOf[rnd.nextBool() ? 61 : 62]!;

  Future<void> tapText(String text) async {
    final f = find.text(text);
    if (f.evaluate().isEmpty) return;
    log.add('tap "$text"');
    await tester.tap(f.first, warnIfMissed: false);
    await settle();
  }

  List<(int, Future<void> Function())> moves() {
    final st = state;
    if (st == 'home') return [(1, () => tap('menu.receive'))];
    if (st == 'list') return [(4, () => tap('recv.order.7')), (1, () => scan(randomItem()))];
    if (datePicker) {
      return [
        (3, () => scanWhileModal(randomItem(), 'the date picker', knownFinding: 'S01')),
        (3, () => tapText('OK')),
        (2, () => tapText('Zrušiť')),
        (1, () => enter()),
        (1, () => key(LogicalKeyboardKey.escape)),
      ];
    }
    if (has('ask.yes')) {
      return [
        (2, () => tap('ask.yes')),
        (2, () => tap('ask.no')),
        (3, () => scanWhileModal(randomItem(), 'the question')),
        (1, () => key(LogicalKeyboardKey.escape)),
        (1, () => enter()),
        (1, back),
        (1, () => tap('work.retry')),
      ];
    }
    final common = <(int, Future<void> Function())>[
      ...networkMoves('/v1/inbound-orders/'),
      (1, back),
    ];
    final retry = [if (enabled('work.retry')) (5, () => tap('work.retry'))];
    switch (stage) {
      case 'place':
        return [
          ...retry, ...common,
          (5, () => scan('RAMPA')),
          (1, () => scan('rampa')),
          (1, () => scan('A-01-02')),                                // a shelf as the receiving place
          (1, () => scan('TG0000000026')),                           // a tag is not a place
          (1, () => scan('ZZ-99-99')),
          (1, () => scan(randomItem())),
          (1, () => type('${rnd.nextInt(10)}')),
          (1, () => enter()),
        ];
      case 'item':
        return [
          ...retry, ...common,
          (6, () => scan(randomItem())),
          (1, () => scan('8580000000555')),                          // an item not on the receipt
          (1, () => scan(' ]E0${randomItem()}\r')),                   // symbology prefix, CR
          (1, () => scan(newTag())),
          (5, () => tap('recv.undo')),                               // "take back the last scan?"
          (5, () => tap('recv.close')),                              // differences: "close anyway?"
          (2, () => tapText('Zmeniť')),                              // another receiving place
          (1, () => type('${rnd.nextInt(10)}')),
          (1, () => enter()),
          (1, () => key(LogicalKeyboardKey.escape)),
        ];
      case 'qty':
        final code = randomItem();
        return [
          ...retry, ...common,
          (5, () => type('${1 + rnd.nextInt(12)}')),
          (3, () => enter()),
          (1, () => enter(hold: true)),
          (3, () => tap('recv.confirm')),
          (2, () => tap('recv.cancel')),
          (2, () => scan(newTag())),                                 // receive into a new tag
          (1, () => scan(rnd.nextBool() ? 'TG0000000026' : 'TG0000000034')), // a tag of one of the items
          (2, () => tap('recv.best_before')),                        // the date picker
          (1, () => tap('recv.fifo')),
          (1, () => scan(code)),
          (1, () => key(LogicalKeyboardKey.backspace)),
          (1, () => key(LogicalKeyboardKey.escape)),
          (2, () => impatient('recv.confirm', code, 'receive')),
          (2, () => overlap([
                ('tap recv.confirm', () async {
                  if (has('recv.confirm')) await tester.tap(find.byKey(const Key('recv.confirm')), warnIfMissed: false);
                }),
                ('key Enter', () => tester.sendKeyEvent(LogicalKeyboardKey.enter)),
              ], [
                ('scan $code', () async => hub.add(Scan(code, ScanSource.device))),
                ('tap recv.cancel', () async {
                  if (has('recv.cancel')) await tester.tap(find.byKey(const Key('recv.cancel')), warnIfMissed: false);
                }),
                ('key 3', () => tester.sendKeyEvent(LogicalKeyboardKey.digit3)),
                ('tap recv.confirm', () async {
                  if (has('recv.confirm')) await tester.tap(find.byKey(const Key('recv.confirm')), warnIfMissed: false);
                }),
              ], 'receive')),
        ];
      default:
        return [...retry, ...common];
    }
  }

  /// Where the careless run starts.
  Future<void> startAt(int where) async {
    log.add('start at ${const ['place', 'item', 'qty', 'undo question', 'close question', 'retry'][where]}');
    if (where == 0) return;
    await scan('RAMPA');
    if (where == 1) return;
    if (where == 4) return tap('recv.close');
    await scan(randomItem());
    if (where == 2) return;
    await type('${1 + rnd.nextInt(5)}');
    if (where == 5) server.loseNextAnswer = true;
    await enter();
    if (where == 3) await tap('recv.undo');
  }

  Future<void> mistake() async {
    compound = false;
    _states.add(state);
    await oneOf(moves());
  }

  /// The careful receiver: answers (take back: no; close with the difference: yes), retries, closes a date picker,
  /// receives on the ramp what came and is not received yet, then closes the receipt.
  Future<bool> finish() async {
    int? want;
    for (var i = 0; i < 120; i++) {
      if (datePicker) {
        await tapText('Zrušiť');
      } else if (has('ask.yes')) {
        final done = _came.keys.every((l) => received(l) >= _came[l]!);
        await tap(shows('sa líšia') && done ? 'ask.yes' : 'ask.no');
      } else if (has('work.retry')) {
        await tap('work.retry');
      } else if (!onOrder) {
        if (onList && !open) return true;
        await tap(onList ? 'recv.order.7' : 'menu.receive');
      } else if (stage == 'place') {
        await scan('RAMPA');
      } else if (stage == 'qty') {
        if (want == null) {
          await tap('recv.cancel');
          continue;
        }
        await type('${(_came[want]! - received(want)).round()}');
        await tap('recv.confirm');
        want = null;
        if ((banner ?? '').contains('je closed')) {
          // known finding S05: the receipt was closed meanwhile (the answer to "close" got lost, the list did not
          // reload) — every receipt is refused "Príjemka PR-7 je closed"; the careful receiver goes back to the list
          log.add('  known finding S05: "${banner ?? '-'}" — back to the list');
          await back();
        }
      } else if (stage == 'item') {
        final missing = [for (final l in _came.keys) if (received(l) < _came[l]!) l];
        if (missing.isEmpty) {
          await tap('recv.close');
        } else {
          want = missing.first;
          await scan(_codeOf[want]!);
          if (stage == 'item' && (banner ?? '').contains('nie je na tejto príjemke') &&
              find.byWidgetPredicate((w) => '${w.key}'.contains('recv.line.')).evaluate().isEmpty) {
            // known finding S02: the receipt opened while its answer got lost shows no lines, no Retry, and says
            // every item is not on the receipt; the careful receiver leaves it and opens it again
            log.add('  known finding S02: no lines, "${banner ?? '-'}" — back and open again');
            await back();
          }
        }
      } else {
        log.add('?? prompt "$prompt"');
        return false;
      }
    }
    return false;
  }

  /// After a move: one action writes one receipt and one take back at most, and what the server wrote is told to
  /// the person or waits for Retry.
  void checkMove(int before, {bool reloadLost = false}) {
    final got = written('receive', before), undone = written('correct_receipt', before);
    if (got.length > 1 || undone.length > 1) {
      violation = 'one move wrote ${got.length} receipts and ${undone.length} take backs';
      return;
    }
    // after several actions the green total may be gone already (the next scan replaced it): one receipt is enough
    if (!onOrder || has('work.retry') || compound) return;
    final text = banner ?? '-';
    for (final step in got) {
      final c = server.commands.firstWhere((c) => c['step_id'] == step);
      final line = c['inbound_line_id'] as int;
      final total = formatQty('${server.stepResults[step]!['qty_received']}');
      if (reloadLost && !text.contains('Prijaté') && !has('work.retry')) {
        // known finding S03: the receipt is written, the reload of the lines after it is lost, and the screen
        // shows only the red network error — as if nothing was received (picking says it in orange)
        log.add('  known finding S03: ${c['qty']} ${_skuOf[line]} written, the screen says "$text"');
        continue;
      }
      if (!text.contains('Prijaté ${c['qty']} ks ${_skuOf[line]} — spolu $total ')) {
        violation = 'the server received ${c['qty']} ${_skuOf[line]} (together $total), the screen says "$text"';
      }
    }
    if (undone.isNotEmpty && reloadLost && !text.contains('vrátený')) {
      log.add('  known finding S03: a take back written, the screen says "$text"'); // the same reload after it
    } else if (undone.isNotEmpty && !text.contains('Posledný sken je vrátený')) {
      violation = 'the server took back a receipt, the screen says "$text"';
    }
  }

  /// The lines have what came; every take back took back the receipt right before it; closed once.
  void checkWritten() {
    final seen = <String>{};
    final stack = <(int, String)>[]; // receipts written, in order: (stock id, qty)
    for (final c in server.commands) {
      final step = c['step_id'] as String;
      if (!server.acceptedSteps.contains(step) || !seen.add(step)) continue;
      if (c['command'] == 'receive') stack.add((server.stepResults[step]!['stock_id'] as int, '${c['qty']}'));
      if (c['command'] == 'correct_receipt') {
        expect(stack, isNotEmpty, reason: 'a take back with no receipt before it\n$report');
        final (stock, qty) = stack.removeLast();
        expect((c['stock_id'], c['qty']), (stock, qty),
            reason: 'the take back did not take back the last receipt (stock $stock, $qty)\n$report');
      }
    }
    final closes = {
      for (final c in server.commands)
        if (c['command'] == 'close_receipt' && server.acceptedSteps.contains(c['step_id'])) c['step_id'],
    };
    expect(closes, hasLength(1), reason: 'the receipt closed ${closes.length} times\n$report');
    expect(open, isFalse, reason: 'the receipt is still open\n$report');
    if (closedCareless) return; // closed by the careless receiver: nothing more came in
    for (final l in _came.keys) {
      final got = received(l), before = afterCareless![l]!;
      expect(got == _came[l] || (got > _came[l]! && got == before), isTrue,
          reason: 'line $l received $got, came ${_came[l]} (careless left $before)\n$report');
    }
    expect(shows('Príjemka PR-7 je uzavretá'), isTrue, reason: 'the list does not say the receipt is closed\n$report');
  }
}

void main() {
  final env = SimEnv(_regressionSeeds);
  const steps = 25;
  if (env.zebra) setUpAll(loadRealFonts);
  tearDownAll(() => _states.report(env));

  for (final seed in env.seeds) {
    testWidgets('careless receiver, seed $seed${env.zebra ? ' (Zebra)' : ''}', (tester) async {
      if (env.zebra) useZebraScreen(tester, fontScale: 1.15);
      final (server, hub) = await _open(tester);
      final run = _Receiver(tester, server, hub, seed);
      _states.runs++;
      await run.startAt(const [0, 1, 2, 3, 3, 4, 4, 5][run.rnd.nextInt(8)]); // a question twice as often

      for (var i = 0; i < steps; i++) {
        final refusedBefore = server.refused, before = server.commands.length;
        final reloadArmed = server.loseNextGet != null;
        await run.mistake();
        final e = tester.takeException() ?? run.exception;
        expect(e, isNull, reason: 'exception $e\n${run.report}');
        run.checkMove(before, reloadLost: reloadArmed && server.loseNextGet == null);
        expect(run.violation, isNull, reason: run.report);
        if (server.refused > refusedBefore && run.onOrder && !run.has('ask.yes') && !run.datePicker && !run.compound) {
          expect(find.byKey(const Key('work.error')), findsOneWidget,
              reason: 'the server refused a step (${server.lastRefusal}) without a red message\n${run.report}');
        }
      }
      run
        ..calmNetwork()
        ..log.add('--- careful receiver');
      // a step of the careless receiver that waits for Retry is theirs: the careful one sends it first
      for (var i = 0; i < 5 && run.has('work.retry'); i++) {
        await run.tap('work.retry');
      }
      run
        ..closedCareless = !run.open
        ..afterCareless = {for (final l in _came.keys) l: run.received(l)};

      expect(await run.finish(), isTrue, reason: 'stuck: "${run.prompt}" (${run.state})\n${run.report}');
      final e = tester.takeException() ?? run.exception;
      expect(e, isNull, reason: 'exception $e\n${run.report}');
      run.checkWritten();
      _states.met(seed, run.knownMet);
      await tester.pump(const Duration(seconds: 20)); // a slow answer still on the way
    });
  }
}
