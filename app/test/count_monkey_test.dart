import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/count.dart';
import 'package:stowmesh_scanner/widgets/work_steps.dart' show formatQty;

import 'fake_server.dart';
import 'sim_operator.dart';
import 'zebra_screen.dart';

/// Simulated careless counter at the place A-01-02: a random run of mistakes (other places, unknown codes, items and
/// tags of the place and from elsewhere, digits on the keypad, Enter and a held Enter, ESC, backspace, the buttons
/// the screen shows, answers to "finish anyway?", a lost answer, a lost reload, a step lost on the way, a 500 page,
/// slow Wi-Fi, impatient and overlapping presses, a second reader entering meanwhile, the goods moved between two
/// entries, Back), then a careful counter takes over and counts the place as it is.
///
/// Counting is blind: what is wrong does not show on the shelf, only later in the stock. So after every move:
/// no exception, a refusal says so in red, one action writes at most one entry, and an entry the server wrote is
/// either told to the person (its total in the green message, or the recount warning) or waits for Retry — never
/// written silently. At the end the entries of the place are what the careful counter found, the place was
/// finished once per round, and the list says the place is counted.
///
/// The careless run starts in a random state (list, place, item, quantity, the question, Retry) and its moves are
/// weighted by what the screen shows; with 100+ seeds every state must get 5 % of the moves. Environment: see
/// [SimEnv] (MONKEY_SEEDS, MONKEY_SEED_BASE, MONKEY_SCREEN=zebra, MONKEY_STATS=1).

/// Seeds that once found a fault; they run in every gate.
const _regressionSeeds = <int>[
  994555, // 12.12.2026: S04 counting a round finished meanwhile: every entry refused
];

const _place = 'A-01-02', _locationId = 101;

/// What lies at A-01-02: 7 brake pads loose, 3 in their tag, and 2 filters nobody recorded there.
const _physical = {'i40': 7, 'TG0000000026': 3, 'i41': 2};
const _codeOf = {'i40': '8580000000001', 'i41': '8580000000099'};

String _keyOf(Map<String, Object?> e) => (e['tag_code'] as String?) ?? 'i${e['item_id']}';
String _code(String key) => _codeOf[key] ?? key;

final _states = StateTable('count simulator', const ['place', 'item', 'qty', 'question', 'retry']);

FakeServer _warehouse() => FakeServer()
  ..userCommands = ['count_scan', 'finish_location']
  ..countRows = [
    {'count_location_id': 301, 'count_id': 9, 'location_id': _locationId, 'location_code': _place, 'scope': 'full',
     'status': 'pending', 'sku': null},
  ];

Future<(FakeServer, ScanHub)> _open(WidgetTester tester) async {
  final server = _warehouse();
  final session = newSession(server);
  final hub = ScanHub();
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.count')));
  await tester.pumpAndSettle();
  hub.startKeyboard();
  addTearDown(hub.dispose);
  return (server, hub);
}

class _Counter extends Operator {
  _Counter(super.tester, super.server, super.hub, super.seed);

  /// The careful counter asked to finish the place (tapped "counted" or said yes to "finish anyway?").
  bool carefulFinished = false;

  bool get onPlace => find.byType(CountPlaceScreen).evaluate().isNotEmpty;
  bool get onList => !onPlace && find.byType(CountListScreen).evaluate().isNotEmpty;

  /// The open round of the place on the server (a new one after "finish" with something not counted).
  Map<String, Object?>? get round => server.countRows.where((r) => r['location_id'] == _locationId).firstOrNull;

  String get stage => switch (prompt) {
        'Naskenuj miesto $_place' => 'place',
        'Naskenuj artikel alebo nálepku' => 'item',
        'Spočítaj a zadaj počet' => 'qty',
        final p => p,
      };

  /// The state of the screen, e.g. "qty+retry", "item+question", "list".
  String get state {
    if (!onPlace) return onList ? 'list' : 'home';
    return [stage, if (has('ask.yes')) 'question', if (has('work.retry')) 'retry'].join('+');
  }

  /// Entries of the place the server still misses (not entered, to recount) — what "finish" would ask about.
  bool get serverTodo => server.entries.any((e) => e['entered'] != true || e['needs_recount'] == true);

  /// Keys of the rows "to count" / "counted" the screen shows.
  List<String> rows(String prefix) => [
        for (final e in find.byWidgetPredicate((w) => w.key is ValueKey<String> &&
                (w.key! as ValueKey<String>).value.startsWith(prefix)).evaluate())
          (e.widget.key! as ValueKey<String>).value,
      ];

  String randomCode() => _code(const ['i40', 'TG0000000026', 'i41'][rnd.nextInt(3)]);

  Future<void> tapRow(String prefix) async {
    final keys = rows(prefix);
    if (keys.isNotEmpty) await tap(keys[rnd.nextInt(keys.length)]);
  }

  String get primary => has('count.recount_btn') ? 'count.recount_btn' : (has('count.add') ? 'count.add' : 'count.confirm');

  /// A colleague's reader enters the same item meanwhile (the next "add" sees another total: count_conflict).
  Future<void> secondReader() async {
    if (server.entries.isEmpty) return;
    final e = server.entries[rnd.nextInt(server.entries.length)];
    final q = 1 + rnd.nextInt(9);
    log.add('another reader enters ${_keyOf(e)} = $q');
    e
      ..['qty_counted'] = '$q'
      ..['entered'] = true;
    server.countStarted = true;
  }

  List<(int, Future<void> Function())> moves() {
    final st = state;
    if (st == 'home') return [(1, () => tap('menu.count'))];
    if (st == 'list') {
      final id = round?['count_location_id'];
      return [
        if (id != null) (3, () => tap('count.row.$id')),
        (3, () => scan(_place)),
        (1, () => scan('B-05-01')),
        (1, () => scan('ZZ-99-99')),
        (1, () => scan(' ]C0${_place.toLowerCase()}\r')),
      ];
    }
    final common = <(int, Future<void> Function())>[
      ...operatorNetwork(),
      (1, secondReader),
      (1, () async {
        log.add('the goods move before the next entry');
        server.moveBetweenEntries = true;
      }),
      (1, back),
    ];
    if (has('ask.yes')) {
      return [
        (3, () => tap('ask.yes')),
        (3, () => tap('ask.no')),
        (3, () => scanWhileModal(randomCode(), 'the question')),
        (1, () => key(LogicalKeyboardKey.escape)),
        (1, () => enter()),
        (1, back),
        (1, () => tap('work.retry')),
      ];
    }
    final retry = [if (enabled('work.retry')) (5, () => tap('work.retry'))];
    switch (stage) {
      case 'place':
        return [
          ...retry, ...common,
          (5, () => scan(_place)),
          (1, () => scan('B-05-01')),
          (1, () => scan(randomCode())),
          (1, () => scan('ZZ-99-99')),
          (1, () => type('${rnd.nextInt(10)}')),
          (1, () => enter()),
        ];
      case 'item':
        return [
          ...retry, ...common,
          (6, () => scan(randomCode())),
          (1, () => scan('TG0000000034')),                           // a tag from the ramp found here
          (1, () => scan('8580000000555')),                          // an item not in the system
          (1, () => scan('TG0000009999')),                           // a tag not in the system
          (1, () => scan(_place)),
          (1, () => scan(' ]E0${_codeOf['i40']}\r')),                // symbology prefix, CR
          (2, () => tapRow('count.todo.')),
          (2, () => tapRow('count.done.')),
          if (serverTodo) (8, () => tap('count.finish')),            // the question "finish anyway?"
          (1, () => type('${rnd.nextInt(10)}')),
          (1, () => enter()),
          (1, () => key(LogicalKeyboardKey.escape)),
        ];
      case 'qty':
        final code = randomCode();
        return [
          ...retry, ...common,
          (5, () => type('${rnd.nextInt(12)}')),
          (3, () => enter()),
          (1, () => enter(hold: true)),
          (3, () => tap(primary)),
          (2, () => tap('count.set')),
          (2, () => tap('count.cancel')),
          (1, () => key(LogicalKeyboardKey.backspace)),
          (1, () => key(LogicalKeyboardKey.escape)),
          (2, () => scan(randomCode())),                             // the same item again: "add" next
          (2, () => impatient(primary, code, 'count_scan')),
          (2, () => overlap([
                ('tap $primary', () async {
                  if (has(primary)) await tester.tap(find.byKey(Key(primary)).first, warnIfMissed: false);
                }),
                ('key Enter', () => tester.sendKeyEvent(LogicalKeyboardKey.enter)),
              ], [
                ('scan $code', () async => hub.add(Scan(code, ScanSource.device))),
                ('tap count.cancel', () async {
                  if (has('count.cancel')) await tester.tap(find.byKey(const Key('count.cancel')), warnIfMissed: false);
                }),
                ('key 3', () => tester.sendKeyEvent(LogicalKeyboardKey.digit3)),
                ('tap $primary', () async {
                  if (has(primary)) await tester.tap(find.byKey(Key(primary)).first, warnIfMissed: false);
                }),
              ], 'count_scan')),
        ];
      default:
        return [...retry, ...common];
    }
  }

  List<(int, Future<void> Function())> operatorNetwork() => networkMoves('/v1/work/count/');

  /// Where the careless run starts.
  Future<void> startAt(int where) async {
    log.add('start at ${const ['list', 'place', 'item', 'qty', 'question', 'retry'][where]}');
    if (where == 0) return;
    if (where == 1) return tap('count.row.301');
    await scan(_place);
    if (where == 2) return;
    if (where == 4) return tap('count.finish');
    await scan(_code('i40'));
    if (where == 5) {
      await type('5');
      server.loseNextAnswer = true;
      await enter();
    }
  }

  /// One random mistake (or a correct move — careless people also do things right).
  Future<void> mistake() async {
    compound = false;
    _states.add(state);
    await oneOf(moves());
  }

  /// What the careful counter still has to enter: every thing at the place and every entry the server has.
  List<String> remaining() {
    final byKey = {for (final e in server.entries) _keyOf(e): e};
    return [
      for (final k in {..._physical.keys, ...byKey.keys})
        if (byKey[k] == null || byKey[k]!['entered'] != true || byKey[k]!['needs_recount'] == true ||
            num.parse('${byKey[k]!['qty_counted']}') != (_physical[k] ?? 0))
          k,
    ];
  }

  /// The careful counter: answers, retries, opens the place, enters every thing as it is ("set" over what is
  /// there, the whole item again when asked), then finishes the place.
  Future<bool> finish() async {
    String? want;
    for (var i = 0; i < 120; i++) {
      if (has('ask.yes')) {
        final yes = remaining().isEmpty;
        carefulFinished |= yes;
        await tap(yes ? 'ask.yes' : 'ask.no');
      } else if (has('work.retry')) {
        await tap('work.retry');
      } else if (!onPlace) {
        if (!onList) {
          await tap('menu.count');
          continue;
        }
        final r = round;
        if (r == null) return true;
        if (rnd.nextBool()) {
          await tap('count.row.${r['count_location_id']}');
        } else {
          await scan(_place);
        }
      } else if (stage == 'place') {
        await scan(_place);
      } else if (stage == 'qty') {
        if (want == null) {
          await tap('count.cancel');
          continue;
        }
        final button = has('count.recount_btn') ? 'count.recount_btn' : (has('count.set') ? 'count.set' : 'count.confirm');
        await type('${_physical[want] ?? 0}');
        await tap(button);
        want = null;
        if ((banner ?? '').contains('otvorené kolo')) {
          // known finding S04: a round finished meanwhile (the answer to "finish" got lost, the list did not
          // reload) — every entry is refused, nothing says the place has a new round; the careful counter goes back
          log.add('  known finding S04: "${banner ?? '-'}" — back to the list');
          await back();
        }
      } else if (stage == 'item') {
        final r = remaining();
        if (r.isEmpty) {
          carefulFinished = true;
          await tap('count.finish');
        } else {
          want = r[rnd.nextInt(r.length)];
          await scan(_code(want));
        }
      } else {
        log.add('?? prompt "$prompt"');
        return false;
      }
    }
    return false;
  }

  /// After a move: one action writes one entry at most, and an entry the server wrote is told to the person or
  /// waits for Retry.
  void checkMove(int before) {
    final steps = written('count_scan', before);
    if (steps.length > 1) {
      violation = 'one move wrote ${steps.length} entries';
      return;
    }
    // after several actions the green total may be gone already (the next scan replaced it): one entry is enough
    if (steps.isEmpty || !onPlace || compound) return;
    final r = server.stepResults[steps.single]!;
    final total = formatQty('${r['qty_counted']}');
    final text = banner ?? '';
    final told = has('work.retry') || text.contains(': $total') || text.contains('sa medzitým pohol');
    if (!told) violation = 'the server wrote an entry (total $total), the screen says "${banner ?? '-'}"';
  }

  /// What the server has at the end must be the place as it is (the careful counter's entries), finished once.
  void checkWritten() {
    final finishes = <Object?, List<Map<String, dynamic>>>{};
    for (final c in server.commands.where((c) => c['command'] == 'finish_location')) {
      if (server.acceptedSteps.contains(c['step_id'])) (finishes[c['count_id']] ??= []).add(c);
    }
    for (final MapEntry(:key, :value) in finishes.entries) {
      expect({for (final c in value) c['step_id']}, hasLength(1), reason: 'round $key finished more than once\n$report');
    }
    final last = server.commands.lastWhere((c) => c['command'] == 'finish_location' &&
        server.acceptedSteps.contains(c['step_id']));
    expect(round, isNull, reason: 'the place is still to count\n$report');
    if (!carefulFinished) {
      // the careless counter said "finish anyway", its step waited for Retry and the careful one sent it: the place
      // is finished with what was entered then (also by another reader) — a person's decision, not a fault
      log.add('finished by the careless counter\'s step');
      return;
    }
    expect(server.stepResults[last['step_id']]!['status'], 'done', reason: 'the last finish is not "done"\n$report');
    final byKey = {for (final e in server.entries) _keyOf(e): e};
    for (final k in {..._physical.keys, ...byKey.keys}) {
      final e = byKey[k];
      expect(e?['entered'] == true && e?['needs_recount'] != true, isTrue, reason: '$k not entered\n$report');
      expect(num.parse('${e!['qty_counted']}'), _physical[k] ?? 0, reason: '$k counted\n$report');
    }
    expect(shows('Miesto $_place je spočítané'), isTrue, reason: 'the list does not say the place is counted\n$report');
  }
}

void main() {
  final env = SimEnv(_regressionSeeds);
  const steps = 25;
  if (env.zebra) setUpAll(loadRealFonts);
  tearDownAll(() => _states.report(env));

  for (final seed in env.seeds) {
    testWidgets('careless counter, seed $seed${env.zebra ? ' (Zebra)' : ''}', (tester) async {
      if (env.zebra) useZebraScreen(tester, fontScale: 1.15);
      final (server, hub) = await _open(tester);
      final run = _Counter(tester, server, hub, seed);
      _states.runs++;
      await run.startAt(run.rnd.nextInt(6));

      for (var i = 0; i < steps; i++) {
        final refusedBefore = server.refused, before = server.commands.length;
        await run.mistake();
        final e = tester.takeException() ?? run.exception;
        expect(e, isNull, reason: 'exception $e\n${run.report}');
        run.checkMove(before);
        expect(run.violation, isNull, reason: run.report);
        if (server.refused > refusedBefore && run.onPlace && !run.has('ask.yes') && !run.compound) {
          expect(find.byKey(const Key('work.error')), findsOneWidget,
              reason: 'the server refused a step (${server.lastRefusal}) without a red message\n${run.report}');
        }
      }
      run
        ..calmNetwork()
        ..log.add('--- careful counter');
      server.moveBetweenEntries = false;

      expect(await run.finish(), isTrue, reason: 'stuck: "${run.prompt}" (${run.state})\n${run.report}');
      final e = tester.takeException() ?? run.exception;
      expect(e, isNull, reason: 'exception $e\n${run.report}');
      run.checkWritten();
      _states.met(seed, run.knownMet);
      await tester.pump(const Duration(seconds: 20)); // a slow answer still on the way
    });
  }
}
