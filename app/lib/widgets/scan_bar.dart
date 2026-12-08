import 'dart:async';

import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../scan.dart';
import '../screens/camera_scan.dart';
import '../strings.dart';
import '../theme/stow_theme.dart';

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
    final big = target != null
        ? Text(target!, key: const Key('scan.target'), style: st.scanTarget.copyWith(color: fg))
        : (title == '' ? null : Text(title ?? prompt, style: st.scanTitle.copyWith(color: fg)));
    return Semantics(
      label: prompt,
      container: true,
      child: Material(
        color: c.scanFill(kind),
        child: Padding(
          padding: const EdgeInsets.fromLTRB(18, 12, 10, 12),
          child: Row(children: [
            Icon(icon ?? scanIcon(kind), size: 44, color: fg),
            const SizedBox(width: 14),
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
                        style: StowTheme.onScanBar(fg),
                        icon: const Icon(Icons.photo_camera_outlined),
                        onPressed: () => scanWithCamera(context, this),
                      ),
                    ),
            ),
            IconButton.outlined(
              key: const Key('scan.manual'),
              tooltip: t('scan.manual'),
              style: StowTheme.onScanBar(fg),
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

  void onScan(Scan scan);

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    _scans ??= App.of(context).scanner.scans.listen((s) {
      if (mounted && (ModalRoute.of(context)?.isCurrent ?? true)) onScan(s);
    });
  }

  @override
  void dispose() {
    _scans?.cancel();
    super.dispose();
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
