import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../app_scope.dart';
import '../screens/camera_scan.dart';
import '../theme/stow_theme.dart';
import 'scan_bar.dart';
import 'work_steps.dart';

/// Frame of every work screen: header (process, document, progress), optional strip, messages, what to scan,
/// the content, and at the bottom the side actions above the one main action.
///
/// Phones without a scanner get the camera at the bottom: the big SKENOVAŤ button when the screen has no main
/// action, otherwise a square camera button next to it. Devices with a scanner scan with the trigger.
class WorkScaffold extends StatefulWidget {
  const WorkScaffold({
    super.key,
    required this.title,
    required this.body,
    this.docNo,
    this.progress,
    this.actions = const [],
    this.busy = false,
    this.strip,
    this.messages = const [],
    this.scanBar,
    this.secondary = const [],
    this.primary,
    this.error,
  });

  final String title;
  final String? docNo; // shown big under the process name
  final Widget? progress; // right side of the header
  final List<Widget> actions;
  final bool busy;
  final Widget? strip; // white strip under the header (parcel, receiving place …)
  final List<Widget> messages;
  final Widget? scanBar;
  final Widget body;
  final List<Widget> secondary;
  final Widget? primary;
  final String? error; // a new error flashes the red frame around the screen

  @override
  State<WorkScaffold> createState() => _WorkScaffoldState();
}

class _WorkScaffoldState extends State<WorkScaffold> with SingleTickerProviderStateMixin {
  late final _frame = AnimationController(vsync: this, duration: StowSizes.errorFrameFlash);
  WorkSteps? _steps;

  // waiting for the server: after [StowSizes.waitShown] (or at once when the person does something meanwhile)
  // a card in the middle says so, with the seconds; a quick answer does not flash it
  int _secs = 0;
  Timer? _waitTimer, _tick;
  bool _waitShown = false;
  String? _hint;

  @override
  void initState() {
    super.initState();
    if (widget.busy) _busyChanged();
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_steps == null) {
      _steps = context.findAncestorStateOfType<WorkSteps>();
      _steps?.busyInputs.addListener(_onBusyInput);
    }
  }

  @override
  void didUpdateWidget(WorkScaffold old) {
    super.didUpdateWidget(old);
    if (widget.error != null && widget.error != old.error) _frame.forward(from: 0);
    if (widget.busy != old.busy) _busyChanged();
  }

  void _busyChanged() {
    _waitTimer?.cancel();
    _tick?.cancel();
    _tick = null;
    _waitShown = false;
    _hint = null;
    _secs = 0;
    if (!widget.busy) return;
    _waitTimer = Timer(StowSizes.waitShown, _showWait);
    _tick = Timer.periodic(const Duration(seconds: 1), (_) {
      _secs++;
      if (mounted && _waitShown) setState(() {});
    });
  }

  void _showWait() {
    if (mounted && widget.busy) setState(() => _waitShown = true);
  }

  void _onBusyInput() {
    if (!mounted) return;
    if (!widget.busy) {
      _frame.forward(from: 0); // waits for "Retry": the red frame points at the message
      return;
    }
    _hint = _steps?.lastBusyInput == 'scan' ? 'wait.scan_again' : 'wait.no_repeat';
    _showWait();
  }

  @override
  void dispose() {
    _steps?.busyInputs.removeListener(_onBusyInput);
    _waitTimer?.cancel();
    _tick?.cancel();
    _frame.dispose();
    super.dispose();
  }

  Widget _waitCard(BuildContext context) {
    final t = App.of(context).t;
    final cs = Theme.of(context).colorScheme;
    final small = isCompact(context);
    final secs = _secs;
    final fg = cs.onInverseSurface;
    return Center(
      child: IgnorePointer(
        child: Container(
          key: const Key('work.wait'),
          margin: const EdgeInsets.symmetric(horizontal: 20),
          padding: EdgeInsets.all(small ? 14 : 20),
          constraints: const BoxConstraints(maxWidth: 420),
          decoration: BoxDecoration(color: cs.inverseSurface, borderRadius: BorderRadius.circular(16)),
          child: Column(mainAxisSize: MainAxisSize.min, children: [
            Row(mainAxisSize: MainAxisSize.min, children: [
              SizedBox.square(dimension: small ? 26 : 34, child: CircularProgressIndicator(color: fg, strokeWidth: 4)),
              SizedBox(width: small ? 12 : 16),
              Flexible(
                child: Text('${t('wait.server')}${secs >= 2 ? '  $secs s' : ''}',
                    style: TextStyle(color: fg, fontSize: small ? 19 : 24, fontWeight: FontWeight.w800)),
              ),
            ]),
            if (_hint != null) ...[
              SizedBox(height: small ? 8 : 12),
              Text(t(_hint!),
                  textAlign: TextAlign.center,
                  style: TextStyle(color: fg, fontSize: small ? 16 : 19, fontWeight: FontWeight.w600)),
            ],
          ]),
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final c = context.stowColors;
    final w = widget;
    final bar = Theme.of(context).appBarTheme.foregroundColor ?? Theme.of(context).colorScheme.onSurface;
    final small = isCompact(context);
    final scaffold = Scaffold(
      appBar: AppBar(
        title: w.docNo == null
            ? Text(w.title)
            : Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(w.title,
                    style: TextStyle(
                        fontSize: small ? 11 : 13, fontWeight: FontWeight.w600, color: bar.withValues(alpha: 0.8))),
                Text(w.docNo!,
                    style: TextStyle(fontFamily: kStowMono, fontSize: small ? 17 : 21, fontWeight: FontWeight.w700)),
              ]),
        actions: [
          ...w.actions,
          if (w.progress != null) Padding(padding: const EdgeInsets.only(right: 12), child: w.progress),
        ],
        bottom: PreferredSize(
          preferredSize: const Size.fromHeight(StowSizes.progressBar),
          child: w.busy
              ? LinearProgressIndicator(color: bar, backgroundColor: bar.withValues(alpha: 0.25))
              : const SizedBox(height: StowSizes.progressBar),
        ),
      ),
      body: LayoutBuilder(
        builder: (context, box) => Column(children: [
          ?w.strip,
          if (w.messages.isNotEmpty)
            ConstrainedBox(   // a long message scrolls; what to scan stays on the screen
              constraints: BoxConstraints(maxHeight: box.maxHeight * (small ? 0.22 : 0.3)),
              child: SingleChildScrollView(child: Column(children: w.messages)),
            ),
          ?w.scanBar,
          Expanded(child: w.body),
        ]),
      ),
      bottomNavigationBar: _Footer(
          secondary: w.secondary, primary: w.primary, camera: w.scanBar != null,
          want: w.scanBar is ScanBar ? w.scanBar as ScanBar : null),
    );
    return Stack(children: [
      Listener(
        behavior: HitTestBehavior.translucent,
        onPointerDown: (_) {
          if (w.busy) _steps?.busyInput('tap'); // the button is off now: say why instead of nothing
        },
        child: scaffold,
      ),
      if (w.busy && _waitShown) Positioned.fill(child: _waitCard(context)),
      Positioned.fill(
        child: IgnorePointer(
          child: FadeTransition(
            opacity: TweenSequence<double>([
              TweenSequenceItem(tween: Tween(begin: 0, end: 1), weight: 10),
              TweenSequenceItem(tween: ConstantTween(1), weight: 70),
              TweenSequenceItem(tween: Tween(begin: 1, end: 0), weight: 20),
            ]).animate(_frame),
            child: DecoratedBox(
              decoration: BoxDecoration(border: Border.all(color: c.errorBlock, width: StowSizes.errorFrame)),
            ),
          ),
        ),
      ),
    ]);
  }
}

class _Footer extends StatelessWidget {
  const _Footer({required this.secondary, required this.primary, required this.camera, this.want});

  final List<Widget> secondary;
  final Widget? primary;
  final bool camera; // the screen takes scans
  final ScanBar? want; // what to scan, shown in the camera

  @override
  Widget build(BuildContext context) {
    final app = App.of(context);
    return ValueListenableBuilder<bool>(
      valueListenable: app.scanner.hasScanner,
      builder: (context, hasScanner, _) {
        final cam = camera && !hasScanner;
        Widget? main;
        if (primary != null && cam) {
          main = Row(children: [
            SizedBox.square(
              dimension: StowSizes.primaryButton,
              child: OutlinedButton(
                key: const Key('scan.big'),
                style: OutlinedButton.styleFrom(
                  padding: EdgeInsets.zero,
                  shape: const RoundedRectangleBorder(
                      borderRadius: BorderRadius.all(Radius.circular(StowSizes.radiusPrimary))),
                ),
                onPressed: () => scanWithCamera(context, want),
                child: Icon(Icons.qr_code_scanner, size: 32, semanticLabel: app.t('scan.camera')),
              ),
            ),
            const SizedBox(width: StowSizes.gapSecondary),
            Expanded(child: primary!),
          ]);
        } else if (cam) {
          main = FilledButton.icon(
            key: const Key('scan.big'),
            onPressed: () => scanWithCamera(context, want),
            icon: const Icon(Icons.qr_code_scanner),
            label: Text(app.t('scan.big')),
          );
        } else {
          main = primary;
        }
        if (main == null && secondary.isEmpty) return const SizedBox.shrink();
        final cs = Theme.of(context).colorScheme;
        final small = isCompact(context);
        return Material(
          color: cs.surfaceContainerLowest,
          child: DecoratedBox(
            decoration: BoxDecoration(border: Border(top: BorderSide(color: cs.outlineVariant))),
            child: SafeArea(
              top: false,
              child: Padding(
                padding: small ? const EdgeInsets.fromLTRB(10, 6, 10, 8) : const EdgeInsets.fromLTRB(16, 12, 16, 16),
                child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
                  if (secondary.isNotEmpty) _secondaryRow(small),
                  if (secondary.isNotEmpty && main != null) SizedBox(height: small ? 6 : StowSizes.gapPrimary),
                  ?main,
                ]),
              ),
            ),
          ),
        );
      },
    );
  }

  Widget _secondaryRow(bool small) {
    if (secondary.length == 1) return secondary.first;
    return Row(children: [
      for (var i = 0; i < secondary.length; i++) ...[
        if (i > 0) SizedBox(width: small ? 6 : StowSizes.gapSecondary),
        Expanded(child: secondary[i]),
      ],
    ]);
  }
}

/// Progress in the header: "0 / 3" and what is counted.
class HeaderProgress extends StatelessWidget {
  const HeaderProgress({super.key, required this.done, required this.total, required this.label});

  final int done;
  final int total;
  final String label;

  @override
  Widget build(BuildContext context) {
    final ink = Theme.of(context).appBarTheme.foregroundColor ?? Theme.of(context).colorScheme.onSurface;
    final muted = ink.withValues(alpha: 0.8);
    final small = isCompact(context);
    return Column(mainAxisAlignment: MainAxisAlignment.center, crossAxisAlignment: CrossAxisAlignment.end, children: [
      Text.rich(TextSpan(children: [
        TextSpan(text: '$done', style: TextStyle(fontSize: small ? 19 : 24, fontWeight: FontWeight.w900, color: ink)),
        TextSpan(text: ' / $total', style: TextStyle(fontSize: small ? 14 : 16, fontWeight: FontWeight.w600, color: muted)),
      ]), style: const TextStyle(height: 1.1)),
      Text(label, style: TextStyle(fontSize: small ? 11 : 12, height: 1.1, fontWeight: FontWeight.w600, color: muted)),
    ]);
  }
}

/// White strip under the header (current parcel, receiving place, places of returns).
class InfoStrip extends StatelessWidget {
  const InfoStrip(
      {super.key, required this.child, this.icon, this.iconColor, this.actions = const [], this.actionGap = 8});

  final Widget child;
  final IconData? icon;
  final Color? iconColor;
  final List<Widget> actions;
  final double actionGap; // between the child and each action

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final small = isCompact(context);
    return Material(
      color: cs.surfaceContainerLowest,
      child: Container(
        constraints: BoxConstraints(minHeight: small ? 44 : 64),
        padding: small ? const EdgeInsets.fromLTRB(10, 2, 8, 2) : const EdgeInsets.fromLTRB(16, 6, 12, 6),
        decoration: BoxDecoration(border: Border(bottom: BorderSide(color: cs.outlineVariant))),
        child: Row(children: [
          if (icon != null) ...[Icon(icon, size: 26, color: iconColor ?? cs.onSurfaceVariant), const SizedBox(width: 10)],
          Expanded(child: child),
          for (final a in actions) ...[SizedBox(width: actionGap), a],
        ]),
      ),
    );
  }
}

/// Small button for the strip (Nový, Uzavrieť, Zmeniť).
ButtonStyle get stripButton => OutlinedButton.styleFrom(
      padding: const EdgeInsets.symmetric(horizontal: 12),
      textStyle: const TextStyle(fontFamily: kStowSans, fontSize: 15, fontWeight: FontWeight.w600),
    );

/// "MIESTO", "POČET" above a value.
class FieldLabel extends StatelessWidget {
  const FieldLabel(this.text, {super.key, this.color, this.align});

  final String text;
  final Color? color;
  final TextAlign? align;

  @override
  Widget build(BuildContext context) =>
      Text(text.toUpperCase(), textAlign: align, style: context.stowText.label.copyWith(color: color));
}

/// White rounded card of the current task.
class TaskCard extends StatelessWidget {
  const TaskCard({super.key, required this.children, this.padding = const EdgeInsets.fromLTRB(18, 16, 18, 18)});

  final List<Widget> children;
  final EdgeInsets padding;

  @override
  Widget build(BuildContext context) => Card(
        child: Padding(
          padding: isCompact(context) ? const EdgeInsets.fromLTRB(12, 10, 12, 10) : padding,
          child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: children),
        ),
      );
}

/// Highlighted box around the value that is being scanned now.
class ScanFocus extends StatelessWidget {
  const ScanFocus({super.key, required this.active, required this.color, required this.child});

  final bool active;
  final Color color;
  final Widget child;

  @override
  Widget build(BuildContext context) => Container(
        padding: const EdgeInsets.fromLTRB(12, 8, 12, 10),
        decoration: BoxDecoration(
          border: Border.all(color: active ? color : Colors.transparent, width: 3),
          borderRadius: BorderRadius.circular(14),
        ),
        child: child,
      );
}

/// Big quantity: "4 ks".
class QtyHero extends StatelessWidget {
  const QtyHero(this.qty, this.uom, {super.key, this.size});

  final String qty;
  final String uom;
  final double? size;

  @override
  Widget build(BuildContext context) {
    final t = context.stowText;
    return Text.rich(TextSpan(children: [
      TextSpan(text: qty, style: size == null ? t.countHero : t.countHero.copyWith(fontSize: size)),
      TextSpan(text: ' $uom', style: t.countUnit),
    ]));
  }
}

/// Yellow-black stripes: damaged goods, quarantine.
class DamagedPill extends StatelessWidget {
  const DamagedPill({super.key, this.expand = false});

  final bool expand;

  @override
  Widget build(BuildContext context) {
    final c = context.stowColors;
    final t = App.of(context).t;
    final pill = CustomPaint(
      painter: const QuarantineStripesPainter(),
      child: Padding(
        padding: const EdgeInsets.all(4),
        child: Container(
          alignment: Alignment.center,
          padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
          decoration: BoxDecoration(color: c.onQuarantine, borderRadius: BorderRadius.circular(8)),
          child: Row(mainAxisSize: MainAxisSize.min, children: [
            Icon(Icons.heart_broken, size: 22, color: c.quarantine),
            const SizedBox(width: 6),
            Flexible(
              child: FittedBox(
                fit: BoxFit.scaleDown,
                child: Text(t('ret.cond.damaged').toUpperCase(),
                    style: TextStyle(fontSize: 16, fontWeight: FontWeight.w900, letterSpacing: 0.6, color: c.quarantine)),
              ),
            ),
          ]),
        ),
      ),
    );
    return ClipRRect(
      borderRadius: BorderRadius.circular(StowSizes.radiusButton),
      child: expand ? SizedBox.expand(child: pill) : pill,
    );
  }
}

enum StepMark { todo, current, done, warn, error }

/// Progress of the steps: a bar and a word for every step.
class StepBar extends StatelessWidget {
  const StepBar({super.key, required this.steps, this.current});

  final List<(String, StepMark)> steps;
  final Color? current; // colour of the current step (what is being scanned)

  @override
  Widget build(BuildContext context) {
    final c = context.stowColors;
    final cs = Theme.of(context).colorScheme;
    return Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
      for (var i = 0; i < steps.length; i++) ...[
        if (i > 0) const SizedBox(width: 6),
        Expanded(child: _step(steps[i].$1, steps[i].$2, c, cs)),
      ],
    ]);
  }

  Widget _step(String label, StepMark mark, StowColors c, ColorScheme cs) {
    final (Color bar, Color text, IconData icon) = switch (mark) {
      StepMark.done => (c.done, c.done, Icons.check_circle),
      StepMark.current => (current ?? cs.onSurface, current ?? cs.onSurface, Icons.arrow_circle_right),
      StepMark.warn => (c.warn, c.warn, Icons.warning),
      StepMark.error => (c.error, c.error, Icons.cancel),
      StepMark.todo => (c.disabled, cs.onSurfaceVariant, Icons.radio_button_unchecked),
    };
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Container(
        height: StowSizes.stepBar,
        decoration: BoxDecoration(color: bar, borderRadius: BorderRadius.circular(4)),
      ),
      const SizedBox(height: 6),
      Row(children: [
        Icon(icon, size: 18, color: text),
        const SizedBox(width: 3),
        Flexible(
          child: Text(label,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(
                  fontSize: 14, color: text, fontWeight: mark == StepMark.todo ? FontWeight.w600 : FontWeight.w800)),
        ),
      ]),
    ]);
  }
}

/// Thin segments under the header: one per place of the document, dark = done.
class SegmentBar extends StatelessWidget {
  const SegmentBar({super.key, required this.done, required this.total});

  final int done;
  final int total;

  @override
  Widget build(BuildContext context) {
    if (total <= 0) return const SizedBox.shrink();
    final c = context.stowColors;
    final cs = Theme.of(context).colorScheme;
    return Container(
      height: 6,
      color: cs.surfaceContainerLowest,
      child: Row(children: [
        for (var i = 0; i < total; i++) ...[
          if (i > 0) const SizedBox(width: 3),
          Expanded(child: ColoredBox(color: i < done ? c.done : c.disabled)),
        ],
      ]),
    );
  }
}

/// One row of a list (document, place, task): white card, tap opens it.
class ListCard extends StatelessWidget {
  const ListCard({super.key, required this.child, this.leading, this.trailing, this.onTap, this.muted = false});

  final Widget child;
  final Widget? leading;
  final Widget? trailing;
  final VoidCallback? onTap;
  final bool muted;

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.only(bottom: 10),
        child: Card(
          child: InkWell(
            onTap: onTap,
            child: Container(
              decoration: BoxDecoration(
                border: Border(
                  left: BorderSide(
                      color: muted ? Theme.of(context).colorScheme.outlineVariant : Theme.of(context).colorScheme.primary,
                      width: 6),
                ),
              ),
              padding: const EdgeInsets.fromLTRB(14, 14, 8, 14),
              child: Row(children: [
                if (leading != null) ...[
                  IconTheme.merge(data: IconThemeData(color: Theme.of(context).colorScheme.primary), child: leading!),
                  const SizedBox(width: 14),
                ],
                Expanded(child: child),
                if (trailing != null) ...[const SizedBox(width: 8), trailing!],
                if (onTap != null)
                  Icon(Icons.chevron_right, color: Theme.of(context).colorScheme.onSurfaceVariant),
              ]),
            ),
          ),
        ),
      );
}

/// "0 / 8" with a word under it, on the right of a list row.
class CountOf extends StatelessWidget {
  const CountOf({super.key, required this.value, this.of, this.label});

  final String value;
  final String? of;
  final String? label;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final muted = cs.onSurfaceVariant;
    return Column(crossAxisAlignment: CrossAxisAlignment.end, mainAxisSize: MainAxisSize.min, children: [
      Text.rich(TextSpan(children: [
        TextSpan(text: value, style: TextStyle(fontSize: 26, fontWeight: FontWeight.w900, color: cs.primary)),
        if (of != null) TextSpan(text: ' / $of', style: TextStyle(fontSize: 16, fontWeight: FontWeight.w600, color: muted)),
      ])),
      if (label != null) Text(label!, style: TextStyle(fontSize: 13, color: muted)),
    ]);
  }
}

/// Summary line above a list: "2 otvorené príjemky".
class ListHeader extends StatelessWidget {
  const ListHeader(this.text, {super.key});

  final String text;

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.fromLTRB(4, 4, 4, 12),
        child: Text(text, style: const TextStyle(fontSize: 20, fontWeight: FontWeight.w800)),
      );
}

/// Nothing to do: icon, sentence and the refresh button.
class EmptyState extends StatelessWidget {
  const EmptyState({super.key, required this.icon, required this.title, this.text});

  final IconData icon;
  final String title;
  final String? text;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 48),
      child: Column(children: [
        Container(
          width: 120,
          height: 120,
          decoration: BoxDecoration(color: cs.primaryContainer, shape: BoxShape.circle),
          child: Icon(icon, size: 64, color: cs.primary),
        ),
        const SizedBox(height: 16),
        Text(title, textAlign: TextAlign.center, style: Theme.of(context).textTheme.headlineSmall),
        if (text != null) ...[
          const SizedBox(height: 8),
          Text(text!, textAlign: TextAlign.center, style: Theme.of(context).textTheme.bodyLarge),
        ],
      ]),
    );
  }
}

/// Code in mono: "ZS-K6".
TextStyle monoStyle(BuildContext context, double size, [Color? color]) =>
    context.stowText.code.copyWith(fontSize: size, color: color);

/// Dark band at the top of the home, login and connect screens: the brand, a big title and what belongs to it.
class BrandHeader extends StatelessWidget {
  const BrandHeader({super.key, required this.title, this.titleKey, this.over, this.under, this.trailing});

  final String title;
  final Key? titleKey;
  final String? over; // small line above the title ("Dobrý deň,")
  final Widget? under; // below the title (server, waiting work)
  final Widget? trailing; // top right (log out, menu)

  static const yellow = Color(0xFFFFC400);

  @override
  Widget build(BuildContext context) {
    const white = Colors.white;
    return AnnotatedRegion<SystemUiOverlayStyle>(
      value: SystemUiOverlayStyle.light,
      child: Container(
        decoration: const BoxDecoration(
          gradient: LinearGradient(
            begin: Alignment.topLeft,
            end: Alignment.bottomRight,
            colors: [Color(0xFF0B0F0D), Color(0xFF1E3A34)],
          ),
          borderRadius: BorderRadius.vertical(bottom: Radius.circular(StowSizes.radiusSheet)),
        ),
        padding: EdgeInsets.fromLTRB(20, MediaQuery.paddingOf(context).top + 12, 8, 22),
        child: IconTheme.merge(
          data: const IconThemeData(color: white),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Row(children: [
              Container(
                width: 30,
                height: 30,
                decoration: const BoxDecoration(color: yellow, shape: BoxShape.circle),
                child: const Icon(Icons.hub, size: 20, color: Color(0xFF0B0F0D)),
              ),
              const SizedBox(width: 8),
              const Text('Stowmesh',
                  style: TextStyle(fontSize: 17, fontWeight: FontWeight.w900, letterSpacing: 0.4, color: white)),
              const Spacer(),
              if (trailing != null) trailing! else const SizedBox(height: StowSizes.touchMin),
            ]),
            const SizedBox(height: 6),
            if (over != null)
              Text(over!, style: TextStyle(fontSize: 16, fontWeight: FontWeight.w500, color: white.withValues(alpha: 0.75))),
            Padding(
              padding: const EdgeInsets.only(right: 12),
              child: Text(title,
                  key: titleKey,
                  style: const TextStyle(fontSize: 30, height: 1.1, fontWeight: FontWeight.w900, color: white)),
            ),
            if (under != null) ...[const SizedBox(height: 10), under!],
          ]),
        ),
      ),
    );
  }
}

/// Yellow pill in the brand header ("Čakajúca práca: 11").
class BrandPill extends StatelessWidget {
  const BrandPill(this.text, {super.key});

  final String text;

  @override
  Widget build(BuildContext context) => Container(
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 5),
        decoration: BoxDecoration(color: BrandHeader.yellow, borderRadius: BorderRadius.circular(20)),
        child: Text(text, style: const TextStyle(fontSize: 15, fontWeight: FontWeight.w800, color: Color(0xFF0B0F0D))),
      );
}
