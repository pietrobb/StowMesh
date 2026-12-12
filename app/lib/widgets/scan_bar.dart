import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../app_scope.dart';
import '../scan.dart';
import '../screens/camera_scan.dart';
import '../strings.dart';
import '../theme/stow_theme.dart';
import '../ui_log.dart';
import 'work_steps.dart';

export '../theme/stow_theme.dart' show ScanKind;

/// Icon of what is scanned.
IconData scanIcon(ScanKind kind) => switch (kind) {
      ScanKind.location => Icons.shelves,
      ScanKind.article => Icons.view_week,
      ScanKind.package => Icons.inventory_2,
      ScanKind.count => Icons.pin,
    };

/// What to scan now — a coloured block (blue place, violet item, purple parcel, black quantity) with the two
/// fallbacks of a scanner: the camera and typing the code by hand. The scanner itself needs no button — its
/// scans arrive through [ScanHub]; on phones without a scanner the big button at the bottom opens the camera.
///
/// [prompt] is the whole sentence (title of the "type the code" dialog); the block shows [label] (small, e.g.
/// NASKENUJ MIESTO) and the [target] code in mono, or a [title] in words, and an optional [hint].
class ScanBar extends StatelessWidget {
  const ScanBar({
    super.key,
    required this.prompt,
    this.kind = ScanKind.article,
    this.label,
    this.target,
    this.title,
    this.hint,
    this.icon,
    this.keyboardType = TextInputType.text,
  });

  final String prompt;
  final ScanKind kind;
  final String? label;
  final String? target;
  final String? title;
  final String? hint;
  final IconData? icon;
  final TextInputType keyboardType;

  @override
  Widget build(BuildContext context) {
    final app = App.of(context);
    final t = app.t;
    final c = context.stowColors;
    final st = context.stowText;
    final fg = c.onScanFill(kind);
    final small = isCompact(context);
    final btn = small
        ? StowTheme.onScanBar(fg).copyWith(
            minimumSize: const WidgetStatePropertyAll(Size.square(StowSizes.touchCompact)),
            iconSize: const WidgetStatePropertyAll(24))
        : StowTheme.onScanBar(fg);
    final big = target != null
        ? Text(target!, key: const Key('scan.target'), style: st.scanTarget.copyWith(color: fg))
        : (title == '' ? null : Text(title ?? prompt, style: st.scanTitle.copyWith(color: fg)));
    return Semantics(
      label: prompt,
      container: true,
      child: Material(
        color: c.scanFill(kind),
        child: Padding(
          padding: small ? const EdgeInsets.fromLTRB(10, 4, 6, 4) : const EdgeInsets.fromLTRB(18, 12, 10, 12),
          child: Row(children: [
            Icon(icon ?? scanIcon(kind), size: small ? 30 : 44, color: fg),
            SizedBox(width: small ? 8 : 14),
            Expanded(
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, mainAxisSize: MainAxisSize.min, children: [
                Text(label ?? _defaultLabel(t), style: st.scanLabel.copyWith(color: fg)),
                ?big,
                if (hint != null)
                  Padding(
                    padding: const EdgeInsets.only(top: 2),
                    child: Text(hint!,
                        style: TextStyle(fontSize: big == null ? 18 : 14, color: fg.withValues(alpha: 0.9))),
                  ),
              ]),
            ),
            ValueListenableBuilder<bool>(   // without a scanner the big button below does this
              valueListenable: app.scanner.hasScanner,
              builder: (context, hasScanner, _) => !hasScanner
                  ? const SizedBox.shrink()
                  : Padding(
                      padding: const EdgeInsets.only(right: 8),
                      child: IconButton.outlined(
                        key: const Key('scan.camera'),
                        tooltip: t('scan.camera'),
                        style: btn,
                        icon: const Icon(Icons.photo_camera_outlined),
                        onPressed: () => scanWithCamera(context, this),
                      ),
                    ),
            ),
            IconButton.outlined(
              key: const Key('scan.manual'),
              tooltip: t('scan.manual'),
              style: btn,
              icon: const Icon(Icons.keyboard_outlined),
              onPressed: () async {
                final code = await askCode(context, prompt, keyboardType);
                if (code != null) app.scanner.add(Scan(code, ScanSource.manual));
              },
            ),
          ]),
        ),
      ),
    );
  }

  String _defaultLabel(T t) => switch (kind) {
        ScanKind.location => t('scan.l.location'),
        ScanKind.article => t('scan.l.article'),
        ScanKind.package => t('scan.l.package'),
        ScanKind.count => t('scan.l.count'),
      };
}

/// Screens that take scans: only the screen on top gets them.
mixin ScanListener<W extends StatefulWidget> on State<W> {
  StreamSubscription<Scan>? _scans;
  StreamSubscription<PadKey>? _keys;

  void onScan(Scan scan);

  /// A key of the device keypad pressed by hand (quantity digits, Enter, ESC).
  void onKey(PadKey key) {}

  bool get _onTop => mounted && (ModalRoute.of(context)?.isCurrent ?? true);

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    final hub = App.of(context).scanner;
    // a work screen that waits for the server takes nothing, but says so (WorkSteps.busyInput)
    final Object self = this;
    _scans ??= hub.scans.listen((s) {
      if (!_onTop) return;
      if (self is WorkSteps && self.blocked) return self.busyInput('scan', s.code);
      onScan(s);
    });
    _keys ??= hub.keys.listen((k) {
      if (!_onTop) return;
      if (self is WorkSteps && self.blocked) return self.busyInput('key', k.kind.name);
      onKey(k);
    });
  }

  @override
  void dispose() {
    _scans?.cancel();
    _keys?.cancel();
    super.dispose();
  }
}

/// Inside a question panel: Enter answers yes, ESC no (the keypad of the device). The question needs an answer:
/// the system Back does not close it, and a scan while it is open is not taken but said so, with a buzz — the
/// picker who already walked on to the next place must notice the question (review v16 A3, A7).
/// A [careful] question (after a button that cannot be undone: "not found", close the parcel) takes "yes" only
/// from a tap, and not in the first [armAfter]: a slip of the glove followed by the habitual Enter, or by a second
/// tap where "Later" was a moment ago (now "Yes"), wrote a "not found" (simulator, review v16).
class PadAnswer extends StatefulWidget {
  const PadAnswer({super.key, required this.child, this.careful = false});

  final Widget child;
  final bool careful;

  static const armAfter = Duration(milliseconds: 700);

  /// "Yes" tapped in the panel around [context]; false when the panel did not take it (a careful one too early).
  static bool yes(BuildContext context) {
    final s = context.findAncestorStateOfType<_PadAnswerState>();
    if (s == null || s._armed) {
      Navigator.pop(context, true);
      return true;
    }
    s._refuse('early');
    return false;
  }

  @override
  State<PadAnswer> createState() => _PadAnswerState();
}

class _PadAnswerState extends State<PadAnswer> {
  StreamSubscription<PadKey>? _keys;
  StreamSubscription<Scan>? _scans;
  Timer? _arm;
  late bool _armed = !widget.careful;
  String? _refused; // why the last input was not taken: 'scan', 'back', 'enter' or 'early'

  @override
  void initState() {
    super.initState();
    if (!_armed) _arm = Timer(PadAnswer.armAfter, () => _armed = true);
  }

  bool get _onTop => mounted && (ModalRoute.of(context)?.isCurrent ?? true);

  void _refuse(String what, [String? code]) {
    uiLog.add('msg', {'level': 'busy_input', 'what': what, 'code': code, 'question': true});
    HapticFeedback.heavyImpact();
    SystemSound.play(SystemSoundType.alert);
    setState(() => _refused = what);
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    final hub = App.of(context).scanner;
    _keys ??= hub.keys.listen((k) {
      if (!mounted || !_onTop) return;
      if (k.kind == PadKind.enter) widget.careful ? _refuse('enter') : Navigator.pop(context, true);
      if (k.kind == PadKind.escape) Navigator.pop(context, false);
    });
    _scans ??= hub.scans.listen((s) {
      if (_onTop) _refuse('scan', s.code);
    });
  }

  @override
  void dispose() {
    _arm?.cancel();
    _keys?.cancel();
    _scans?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final t = App.of(context).t;
    final c = context.stowColors;
    return PopScope(
      canPop: false,
      onPopInvokedWithResult: (didPop, _) {
        if (!didPop) _refuse('back');
      },
      child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        if (_refused != null)
          Material(
            color: c.errorBlock,
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
              child: Text(t(switch (_refused) { 'scan' => 'ask.answer_first_scan', 'enter' => 'ask.answer_tap',
                                                 _ => 'ask.answer_first' }),
                  key: const Key('ask.answer_first'),
                  textAlign: TextAlign.center,
                  style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w800, color: Colors.white)),
            ),
          ),
        Flexible(child: widget.child),
      ]),
    );
  }
}

/// Dialog for typing a code or a number by hand.
Future<String?> askCode(BuildContext context, String title, [TextInputType type = TextInputType.text]) {
  final t = App.of(context).t;
  final c = TextEditingController();
  return showModalBottomSheet<String>(
    context: context,
    isScrollControlled: true,
    builder: (ctx) => Padding(
      padding: EdgeInsets.fromLTRB(16, 0, 16, 16 + MediaQuery.viewInsetsOf(ctx).bottom),
      child: SafeArea(
        top: false,
        child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Text(title, style: Theme.of(ctx).textTheme.titleLarge),
          const SizedBox(height: 12),
          TextField(
            key: const Key('scan.manual.field'),
            controller: c,
            autofocus: true,
            keyboardType: type,
            style: const TextStyle(fontFamily: kStowMono, fontSize: 24, fontWeight: FontWeight.w700),
            onSubmitted: (v) => Navigator.pop(ctx, v),
          ),
          const SizedBox(height: StowSizes.gapPrimary),
          Row(children: [
            Expanded(child: OutlinedButton(onPressed: () => Navigator.pop(ctx), child: Text(t('common.cancel')))),
            const SizedBox(width: StowSizes.gapSecondary),
            Expanded(
              flex: 2,
              child: FilledButton(
                  key: const Key('scan.manual.ok'),
                  onPressed: () => Navigator.pop(ctx, c.text),
                  child: Text(t('common.ok'))),
            ),
          ]),
        ]),
      ),
    ),
  );
}
