import 'dart:io';
import 'dart:math';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/ui_log.dart';
import 'package:stowmesh_scanner/widgets/scan_bar.dart';
import 'package:stowmesh_scanner/widgets/stow_ui.dart';

import 'fake_server.dart';

/// What the careless-operator simulators of counting and receiving share (count_monkey_test, receive_monkey_test;
/// picking has its own, operator_monkey_test): the environment, the actions of a person at a reader, the network
/// moves, the weighted choice of the next move and the table of screen states.
///
/// MONKEY_SEEDS runs this many seeds (default 60; the release gate runs 1000), MONKEY_SEED_BASE moves them (the gate
/// takes it from the commit), MONKEY_SCREEN=zebra runs on the Zebra MC3300x screen (320 × 533 dp, font ×1.15, real
/// fonts), MONKEY_STATS=1 prints the share of the moves made in each state of the screen.
class SimEnv {
  SimEnv(List<int> regressionSeeds) {
    final env = Platform.environment;
    count = int.tryParse(env['MONKEY_SEEDS'] ?? '') ?? 60;
    final base = int.tryParse(env['MONKEY_SEED_BASE'] ?? '') ?? 0;
    zebra = env['MONKEY_SCREEN'] == 'zebra';
    stats = env['MONKEY_STATS'] == '1';
    seeds = {for (var i = 1; i <= count; i++) base + i, ...regressionSeeds};
  }

  late final int count;
  late final bool zebra;
  late final bool stats;
  late final Set<int> seeds;
}

/// How many moves the careless operator made in each state of the screen. With 100+ seeds a required state with less
/// than [minShare] of the moves fails the run: a simulator that never gets somewhere tests nothing there.
class StateTable {
  StateTable(this.name, this.required, {this.minShare = 0.05});

  final String name;
  final List<String> required;
  final double minShare;
  final moves = <String, int>{};
  var total = 0;
  var runs = 0;
  final known = <String, List<int>>{}; // known finding -> seeds of the runs that met it

  /// The run [seed] met these known findings.
  void met(int seed, Set<String> findings) {
    for (final f in findings) {
      (known[f] ??= []).add(seed);
    }
  }

  /// One move made in [state] ("qty+retry" counts in "qty" and in "retry").
  void add(String state) {
    total++;
    for (final b in state.split('+')) {
      moves.update(b, (v) => v + 1, ifAbsent: () => 1);
    }
  }

  String share(String b) => '${(100 * (moves[b] ?? 0) / max(total, 1)).toStringAsFixed(1)} %';

  /// The table (MONKEY_STATS=1), and the check of the shares.
  void report(SimEnv env) {
    if (env.stats) {
      final names = [...required, for (final k in moves.keys) if (!required.contains(k)) k];
      final w = names.fold(5, (m, n) => max(m, n.length));
      // ignore: avoid_print
      print([
        '$name: $total moves of the careless operator, $runs runs${env.zebra ? ', Zebra' : ', phone'}',
        '${'state'.padRight(w)}  moves    share',
        for (final n in names)
          '${n.padRight(w)}  ${'${moves[n] ?? 0}'.padLeft(5)}  ${share(n).padLeft(7)}${required.contains(n) ? '' : '  (not required)'}',
        for (final MapEntry(:key, :value) in (known.entries.toList()..sort((a, b) => a.key.compareTo(b.key))))
          'known finding $key met in ${value.length} runs (first seed ${value.first})',
      ].join('\n'));
    }
    if (runs < 100) return; // a few runs say little about the shares
    for (final b in required) {
      expect((moves[b] ?? 0) / max(total, 1), greaterThanOrEqualTo(minShare),
          reason: '$name: the careless operator spent too few moves in the state "$b": ${share(b)}');
    }
  }
}

/// A person at the reader: scans, keys of the keypad, taps, Back; the Wi-Fi around them. Every action is logged,
/// so a failure prints the seed and what happened.
class Operator {
  Operator(this.tester, this.server, this.hub, this.seed) : rnd = Random(seed);

  final WidgetTester tester;
  final FakeServer server;
  final ScanHub hub;
  final int seed;
  final Random rnd;
  final log = <String>[];

  /// Broken rule of a single move (checked after every move).
  String? violation;

  /// The last move was several actions (a refusal may be followed by another message).
  bool compound = false;

  /// Known findings this run met (logged as "known finding Sxx").
  Set<String> get knownMet => {for (final l in log) ...RegExp(r'known finding (S\d+)').allMatches(l).map((m) => m[1]!)};

  String get report => 'seed $seed\n  ${log.join('\n  ')}';

  String get prompt {
    final f = find.byType(ScanBar);
    return f.evaluate().isEmpty ? '' : tester.widget<ScanBar>(f.first).prompt;
  }

  bool has(String key) => find.byKey(Key(key)).evaluate().isNotEmpty;
  bool shows(String text) => find.textContaining(text).evaluate().isNotEmpty;

  bool enabled(String key) {
    final f = find.byKey(Key(key));
    if (f.evaluate().isEmpty) return false;
    final w = tester.widget(f.first);
    return w is ButtonStyleButton ? w.onPressed != null : (w is ListCard ? w.onTap != null : true);
  }

  /// Text of the banner above what to scan (error, warning or success), or null.
  String? get banner {
    final f = find.byKey(const Key('work.message'));
    if (f.evaluate().isEmpty) return null;
    final w = tester.widget<Text>(f.first);
    return w.data ?? w.textSpan?.toPlainText();
  }

  bool get busy {
    final f = find.byType(WorkScaffold);
    return f.evaluate().isNotEmpty && tester.widget<WorkScaffold>(f.last).busy;
  }

  /// The first fault of the app (an exception, an overflow) and the action after which it came.
  Object? exception;

  Future<void> settle() async {
    await tester.pump(const Duration(milliseconds: 150)); // keypad keys are held 80 ms
    await tester.pumpAndSettle();
    final e = tester.takeException();
    if (e != null) {
      exception ??= e;
      log.add('  !! $e');
    }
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

  /// A number typed on the keypad of the reader, keys 150 ms apart, no tap into the field.
  Future<void> type(String digits) async {
    log.add('type $digits');
    const keys = [
      LogicalKeyboardKey.digit0, LogicalKeyboardKey.digit1, LogicalKeyboardKey.digit2, LogicalKeyboardKey.digit3,
      LogicalKeyboardKey.digit4, LogicalKeyboardKey.digit5, LogicalKeyboardKey.digit6, LogicalKeyboardKey.digit7,
      LogicalKeyboardKey.digit8, LogicalKeyboardKey.digit9,
    ];
    for (final ch in digits.split('')) {
      await tester.sendKeyEvent(keys[int.parse(ch)]);
      await tester.pump(const Duration(milliseconds: 150));
    }
    await settle();
  }

  Future<void> tap(String key) async {
    if (!enabled(key)) return;
    log.add('tap $key');
    await tester.tap(find.byKey(Key(key)).first, warnIfMissed: false);
    await settle();
  }

  /// Enter, or Enter held down (15 repeats): it counts once.
  Future<void> enter({bool hold = false}) async {
    log.add(hold ? 'hold Enter' : 'key Enter');
    await tester.sendKeyDownEvent(LogicalKeyboardKey.enter);
    await tester.pump(const Duration(milliseconds: 400));
    for (var i = 0; hold && i < 15; i++) {
      await tester.sendKeyRepeatEvent(LogicalKeyboardKey.enter);
      await tester.pump(const Duration(milliseconds: 50));
    }
    await tester.sendKeyUpEvent(LogicalKeyboardKey.enter);
    await settle();
  }

  /// The system Back key.
  Future<void> back() async {
    log.add('back');
    await tester.binding.handlePopRoute();
    await settle();
  }

  /// A scan while a modal window is open (question, date picker) is not taken, but never without a sign: a buzz
  /// and a word in the window, or the record of the app use (msg busy_input) at the least (as a yes/no question does).
  ///
  /// [knownFinding]: the app still loses such a scan (a finding of the simulator, red in found_by_sim_test.dart and
  /// fixed in main); the run logs it and goes on, so that it finds the next one. Drop it with the fix.
  Future<void> scanWhileModal(String code, String what, {String? knownFinding}) async {
    final before = server.commands.length;
    uiLog.queue.clear();
    await scan(code);
    final noticed = uiLog.queue.any((e) => e['k'] == 'msg' && (e['d'] as Map)['level'] == 'busy_input');
    if (!noticed && knownFinding != null) {
      log.add('  known finding $knownFinding: the scan vanished without a sign');
    } else if (!noticed) {
      violation = 'a scan while $what was open vanished without a sign';
    }
    if (server.commands.length != before) {
      violation = 'a scan while $what was open sent ${server.commands.skip(before).map((c) => c['command']).toList()}';
    }
  }

  /// Moves of the Wi-Fi and of the server: a lost answer (the step is written), a lost reload, a step lost on the
  /// way (never written), a 500 page, a slow answer.
  List<(int, Future<void> Function())> networkMoves(String reloadPath) => [
        (1, () async {
          log.add('network drop: the next answer is lost');
          server.loseNextAnswer = true;
        }),
        (1, () async {
          log.add('the next reload ($reloadPath) is lost');
          server.loseNextGet = reloadPath;
        }),
        (1, () async {
          log.add('the next step is lost on the way');
          server.loseNextRequest = true;
        }),
        (1, () async {
          log.add('the next answer is a 500 page');
          server.failNext = (500, '<html><body>Internal Server Error</body></html>');
        }),
        (1, () async {
          server.latency = Duration(milliseconds: const [0, 0, 800, 2000, 4000][rnd.nextInt(5)]);
          log.add('wifi latency ${server.latency.inMilliseconds} ms');
        }),
      ];

  /// The Wi-Fi is fine again for the careful operator.
  void calmNetwork() => server
    ..loseNextAnswer = false
    ..loseNextGet = null
    ..loseNextRequest = false
    ..failNext = null
    ..latency = Duration.zero;

  /// Does one of the weighted moves.
  Future<void> oneOf(List<(int, Future<void> Function())> moves) async {
    var r = rnd.nextInt(moves.fold(0, (s, m) => s + m.$1));
    for (final (w, move) in moves) {
      if (r < w) return move();
      r -= w;
    }
  }

  /// Step ids of [command] the server wrote since the command at index [since] (a step sent again is one step).
  Set<String> written(String command, int since) => {
        for (final c in server.commands.skip(since))
          if (c['command'] == command && server.acceptedSteps.contains(c['step_id'])) c['step_id'] as String,
      };

  /// The impatient operator (pilot 12.12.2026, slow Wi-Fi): confirms, and while the answer is on the way taps the
  /// button again, presses Enter or scans [code] again. At most one step of [command] may be written, and a wait
  /// over 0.6 s must say "waiting for the server".
  Future<void> impatient(String confirmKey, String code, String command) async {
    compound = true;
    final before = server.commands.length;
    final latency = server.latency;
    if (latency == Duration.zero) server.latency = Duration(milliseconds: const [800, 2000, 4000][rnd.nextInt(3)]);
    log.add('impatient (latency ${server.latency.inMilliseconds} ms)');
    Future<void> press(int what) async {
      final confirm = find.byKey(Key(confirmKey));
      switch (what) {
        case 0 when confirm.evaluate().isNotEmpty:
          log.add('  tap $confirmKey');
          await tester.tap(confirm.first, warnIfMissed: false);
        case 1 when confirm.evaluate().isNotEmpty:
          log.add('  double tap $confirmKey');
          await tester.tap(confirm.first, warnIfMissed: false);
          await tester.pump(const Duration(milliseconds: 60));
          if (confirm.evaluate().isNotEmpty) await tester.tap(confirm.first, warnIfMissed: false);
        case 2:
          log.add('  scan $code');
          hub.add(Scan(code, ScanSource.device));
        default:
          log.add('  key Enter');
          await tester.sendKeyEvent(LogicalKeyboardKey.enter);
      }
    }

    await press(rnd.nextInt(4));
    await tester.pump(); // the press arrives
    await tester.pump(); // the screen is busy from here
    await tester.pump(const Duration(milliseconds: 600)); // the person only waits
    if (busy && !has('work.wait')) violation = 'busy for 0.6 s without "waiting for the server"';
    for (var i = 2 + rnd.nextInt(3); i > 0; i--) {
      final wasBusy = busy, sent = server.commands.length;
      await press(rnd.nextInt(4));
      await tester.pump();
      await tester.pump();
      // the answer may come just before the press: then the press is a new step, not a press while busy
      final fresh = server.commands.length > sent;
      if (wasBusy && busy && !fresh && !has('work.wait')) violation = 'pressed while busy, no sign of waiting';
      await tester.pump(Duration(milliseconds: 100 + rnd.nextInt(400)));
    }
    await settle();
    server.latency = latency;
    final steps = written(command, before);
    if (steps.length > 1) violation = 'impatient presses wrote ${steps.length} steps of $command';
  }

  /// The fast operator: does the next thing before the answer to the first one came. The Wi-Fi is fast, slow, or
  /// slower than the app waits (16 s > 15 s: the answer is lost, the step written later). One step of [command] at
  /// most.
  Future<void> overlap(List<(String, Future<void> Function())> first, List<(String, Future<void> Function())> second,
      String command) async {
    compound = true;
    final before = server.commands.length;
    final latency = server.latency;
    server.latency = Duration(milliseconds: const [300, 800, 16000][rnd.nextInt(3)]);
    final (a, doA) = first[rnd.nextInt(first.length)];
    final (b, doB) = second[rnd.nextInt(second.length)];
    final gap = 50 + rnd.nextInt(300);
    log.add('overlap (latency ${server.latency.inMilliseconds} ms): $a, after $gap ms $b');
    await doA();
    await tester.pump();
    await tester.pump(Duration(milliseconds: gap));
    await doB();
    await settle();
    server.latency = latency;
    final steps = written(command, before);
    if (steps.length > 1) violation = 'overlapping actions wrote ${steps.length} steps of $command';
  }
}
