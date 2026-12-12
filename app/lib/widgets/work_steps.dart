import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../api.dart';
import '../app_scope.dart';
import '../scan.dart';
import '../session.dart';
import '../steps.dart';
import '../strings.dart';
import '../theme/stow_theme.dart';
import '../ui_log.dart';
import 'scan_bar.dart';

/// Common part of the work screens: busy state, error/info banner, sending a step with "Retry" after a lost
/// answer (same step id, so the server writes it once), yes/no questions.
mixin WorkSteps<W extends StatefulWidget> on State<W> {
  bool busy = false;
  String? error;
  String? info;
  bool infoWarn = false; // the info is a warning (orange), not a success
  WorkStep? pending; // step without an answer (network) — "Retry" sends it again with the same id

  T get t => App.of(context).t;

  /// Disabled buttons while a step is on the way or waits for "Retry".
  bool get blocked => busy || pending != null;

  /// Counts what was done while the screen could not take it; [WorkScaffold] shows why at once.
  final busyInputs = ValueNotifier<int>(0);
  String? lastBusyInput; // 'tap', 'scan' or 'key'
  DateTime _buzzed = DateTime.fromMillisecondsSinceEpoch(0);

  /// A tap, scan or key while a step is on the way (or waits for "Retry"): it is not taken, but it must not vanish
  /// without a sign — the person would think the reader froze and press again and again (pilot 12.12.2026).
  void busyInput(String what, [String? code]) {
    uiLog.add('msg', {'level': 'busy_input', 'what': what, 'code': code, 'busy': busy, 'pending': pending != null});
    final now = DateTime.now();
    if (now.difference(_buzzed) > const Duration(milliseconds: 600)) {
      _buzzed = now;
      HapticFeedback.mediumImpact();
    }
    lastBusyInput = what;
    busyInputs.value++;
  }

  Session? _session; // of the last step: the screen leaves while logged in = the person gave the step up

  @override
  void dispose() {
    final s = _session;
    if (s != null && s.stage == Stage.loggedIn && pending != null && s.unsent?.step == pending) s.unsent = null;
    busyInputs.dispose();
    super.dispose();
  }

  final _keypadWrote = Expando<String>(); // what the keypad last wrote into a quantity field

  /// The device keypad at a quantity step, without tapping the field: digits type the quantity (the first one
  /// replaces a suggested quantity), backspace deletes, Enter confirms. Every work screen with a quantity uses it —
  /// the pilot of 11.12. found the reader "stuck at the quantity" on picking, review v16 (A2) on the others.
  void qtyKey(PadKey key, TextEditingController qty, Future<void> Function() confirm) {
    switch (key.kind) {
      case PadKind.char when key.isDigit:
        final typed = _keypadWrote[qty] == qty.text;
        qty.text = (typed ? qty.text : '') + key.char!.replaceAll(',', '.');
        _keypadWrote[qty] = qty.text;
      case PadKind.backspace:
        final s = qty.text;
        qty.text = s.isEmpty ? '' : s.substring(0, s.length - 1);
        _keypadWrote[qty] = qty.text;
      case PadKind.enter:
        confirm();
      default:
        break;
    }
  }

  /// A suggested quantity: the next digit from the keypad replaces it.
  void suggestQty(TextEditingController qty, String text) {
    qty.text = text;
    _keypadWrote[qty] = null;
  }

  void fail(Object e) {
    HapticFeedback.heavyImpact();
    SystemSound.play(SystemSoundType.alert);
    if (mounted) {
      setState(() {
        error = errorText(t, e);
        info = null;
      });
    }
  }

  void ok([String? text]) {
    HapticFeedback.lightImpact();
    if (text != null) uiLog.message('ok', text);
    setState(() {
      error = null;
      info = text;
      infoWarn = false;
    });
  }

  /// The step went through, but the person should notice something (orange).
  void warn(String text) {
    HapticFeedback.mediumImpact();
    uiLog.message('warn', text);
    setState(() {
      error = null;
      info = text;
      infoWarn = true;
    });
  }

  Future<void> guard(Future<void> Function() work) async {
    setState(() => busy = true);
    try {
      await work();
    } catch (e) {
      fail(e);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  /// Sends a step and returns the answer; null when it failed (the error is shown, a step without an answer
  /// stays pending for "Retry").
  /// A step without an answer survives a logout meanwhile ([Session.unsent], review v16 A6).
  Future<Map<String, dynamic>?> run(WorkStep step) async {
    pending = step;
    final session = _session = App.of(context).session;
    session.unsent = UnsentStep(step, session.user?.id);
    try {
      final r = await withSession(context, (s) => runStep(s, step));
      pending = null;
      session.unsent = null;
      error = null; // e.g. the network error before "Retry"
      return r;
    } on ApiException catch (e) {
      if (!e.isUnanswered) {
        pending = null;
        if (e.status != 401) session.unsent = null; // refused; 401 = logged out, the step waits for the login
      }
      fail(e);
      if (mounted) await onRejected(e);
      return null;
    }
  }

  /// Called after the server refused a step (e.g. reload when the task is already closed).
  Future<void> onRejected(ApiException e) async {}

  /// Sends the pending step again (or loads again what the screen could not load, see [canReload]).
  Future<void> retry();

  /// The screen has nothing to work with because its load failed: the error keeps "Retry", which loads again.
  bool get canReload => false;

  /// Error (red block), warning (orange) or success (green) above what to scan.
  /// [kind] ('error' | 'warn' | 'ok') is the key of the block (work.error …), so a test can tell a refusal from a
  /// green "done" (review v16 T8); the text keeps the key work.message.
  Widget banner(Color color, Color fg, IconData icon, String text, {bool withRetry = false, String kind = 'error'}) {
    final small = isCompact(context);
    return Material(
        key: Key('work.$kind'),
        color: color,
        child: Padding(
          padding: small ? const EdgeInsets.fromLTRB(10, 6, 8, 6) : const EdgeInsets.fromLTRB(18, 14, 12, 14),
          child: Row(children: [
            Icon(icon, size: small ? 26 : 40, color: fg),
            SizedBox(width: small ? 8 : 14),
            Expanded(
              child: Text(text,
                  key: const Key('work.message'),
                  style: TextStyle(fontSize: small ? 16 : 20, height: 1.2, fontWeight: FontWeight.w800, color: fg)),
            ),
            if (withRetry)
              OutlinedButton.icon(
                key: const Key('work.retry'),
                style: OutlinedButton.styleFrom(
                  foregroundColor: fg,
                  backgroundColor: Colors.transparent,
                  side: BorderSide(color: fg, width: 2),
                ),
                onPressed: busy ? null : retry,
                icon: const Icon(Icons.refresh),
                label: Text(t('common.retry')),
              ),
          ]),
        ),
      );
  }

  /// The current error or info, for [WorkScaffold.messages].
  List<Widget> messages(ThemeData theme) {
    final c = theme.extension<StowColors>()!;
    // a step without an answer always keeps "Retry" on screen, whatever cleared the error text meanwhile
    final again = pending != null || canReload;
    final text = error ?? (again ? t('err.network') : null);
    return [
      if (text != null) banner(c.errorBlock, Colors.white, Icons.error, text, withRetry: again),
      if (info != null && text == null)
        infoWarn
            ? banner(c.warnContainer, c.onWarnContainer, Icons.warning, info!, kind: 'warn')
            : banner(c.doneBlock, Colors.white, Icons.check_circle, info!, kind: 'ok'),
    ];
  }

  /// Yes/no question in a panel at the bottom, under the thumb; it cannot be dismissed without an answer.
  /// [careful]: see [PadAnswer.careful].
  Future<bool?> askYesNo(String text, {IconData icon = Icons.help, bool careful = false}) =>
      showModalBottomSheet<bool>(
        context: context,
        isDismissible: false,
        enableDrag: false,
        isScrollControlled: true,
        builder: (ctx) {
          final cs = Theme.of(ctx).colorScheme;
          return PadAnswer(careful: careful, child: SafeArea(
            top: false,
            child: Padding(
              padding: const EdgeInsets.fromLTRB(20, 0, 20, 20),
              child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
                Icon(icon, size: 48),
                const SizedBox(height: 12),
                Flexible(
                  child: SingleChildScrollView(
                    child: Text(text, textAlign: TextAlign.center, style: Theme.of(ctx).textTheme.headlineSmall),
                  ),
                ),
                const SizedBox(height: 24),
                Row(children: [
                  Expanded(
                    child: OutlinedButton.icon(
                      key: const Key('ask.no'),
                      style: StowTheme.answerNo(cs),
                      onPressed: () => Navigator.pop(ctx, false),
                      icon: const Icon(Icons.close),
                      label: Text(t('ask.no').toUpperCase()),
                    ),
                  ),
                  const SizedBox(width: StowSizes.gapSecondary),
                  Expanded(
                    child: Builder(
                      builder: (inPanel) => FilledButton.icon(
                        key: const Key('ask.yes'),
                        style: StowTheme.answerYes(),
                        onPressed: () => PadAnswer.yes(inPanel),
                        icon: const Icon(Icons.check),
                        label: Text(t('ask.yes').toUpperCase()),
                      ),
                    ),
                  ),
                ]),
              ]),
            ),
          ));
        },
      );
}

/// Quantity with big round − / + buttons; the number can also be typed.
class QtyField extends StatelessWidget {
  const QtyField({super.key, required this.controller, required this.uom, required this.fieldKey, this.small = false});

  final TextEditingController controller;
  final String uom;
  final Key fieldKey;
  final bool small; // one line inside a card (returns)

  void _add(int d) {
    final q = (num.tryParse(controller.text.replaceAll(',', '.')) ?? 0) + d;
    if (q >= 0) controller.text = formatQty(q.toString());
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final st = context.stowText;
    final size = small ? 56.0 : StowSizes.qtyButton;
    final style = StowTheme.qtyButton(cs).copyWith(
      minimumSize: WidgetStatePropertyAll(Size.square(size)),
      iconSize: WidgetStatePropertyAll(small ? 28 : 44),
    );
    return Row(children: [
      IconButton.outlined(style: style, onPressed: () => _add(-1), icon: const Icon(Icons.remove)),
      const SizedBox(width: 8),
      Expanded(
        child: ScanThrough(
          controller: controller,
          child: TextField(
            key: fieldKey,
            controller: controller,
            textAlign: TextAlign.center,
            style: small ? st.countHero.copyWith(fontSize: 34) : st.countHero,
            keyboardType: const TextInputType.numberWithOptions(decimal: true),
            decoration: InputDecoration(
              filled: false,
              isDense: true,
              contentPadding: const EdgeInsets.symmetric(vertical: 4),
              suffixText: uom,
              suffixStyle: small ? st.countUnit.copyWith(fontSize: 16) : st.countUnit,
              hintText: '0',
              hintStyle: (small ? st.countHero.copyWith(fontSize: 34) : st.countHero).copyWith(color: cs.outlineVariant),
              border: InputBorder.none,
              enabledBorder: InputBorder.none,
              focusedBorder: UnderlineInputBorder(borderSide: BorderSide(color: cs.onSurface, width: 3)),
            ),
          ),
        ),
      ),
      const SizedBox(width: 8),
      IconButton.outlined(style: style, onPressed: () => _add(1), icon: const Icon(Icons.add)),
    ]);
  }
}

/// Expiry date ("best before") from the package of the goods; the earliest usable lot is picked first.
Future<DateTime?> pickBestBefore(BuildContext context, DateTime? current) {
  final now = DateTime.now();
  return showDatePicker(
      context: context, initialDate: current ?? now, firstDate: DateTime(now.year - 5), lastDate: DateTime(now.year + 20));
}

/// "2026-12-05" — a date as the server takes it.
String isoDate(DateTime d) =>
    '${d.year}-${d.month.toString().padLeft(2, '0')}-${d.day.toString().padLeft(2, '0')}';

/// Code of a tag (sticker on a place or a pallet): TG + 10 digits.
final tagRe = RegExp(r'^TG[0-9]{10}$');

final _ssccRe = RegExp(r'^(?:00)?([0-9]{18})$');

/// SSCC of a parcel label: 18 digits, also printed as GS1-128 with the application identifier (00) in front
/// (review v16 A10); null when the code is not a parcel label.
String? ssccOf(String code) => _ssccRe.firstMatch(code)?.group(1);

/// A line with a check mark: done or still to do.
Widget checkLine(bool done, String text) => Builder(
      builder: (context) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 4),
        child: Row(children: [
          Icon(done ? Icons.check_circle : Icons.radio_button_unchecked,
              size: 26, color: done ? context.stowColors.done : Theme.of(context).colorScheme.onSurfaceVariant),
          const SizedBox(width: 10),
          Expanded(child: Text(text, style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w600))),
        ]),
      ),
    );

/// Quantity from the field; null when it is not a number greater than zero.
num? parseQty(String text) {
  final q = num.tryParse(text.replaceAll(',', '.'));
  return q == null || q <= 0 ? null : q;
}

/// "2.000" -> "2", "1.500" -> "1.5".
String formatQty(String q) {
  if (!q.contains('.')) return q;
  var s = q.replaceFirst(RegExp(r'0+$'), '');
  if (s.endsWith('.')) s = s.substring(0, s.length - 1);
  return s;
}
