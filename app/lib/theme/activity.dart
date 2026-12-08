import 'package:flutter/material.dart';

/// Every kind of work has its own colour: the tile on the home screen, the header, the main button and the
/// stripe of list rows. What to scan keeps its own colours (place blue, article violet, parcel magenta), so no work
/// takes those hues.
enum StowActivity {
  pick(Color(0xFF0F766E), Color(0xFFD7F3EE)),
  putaway(Color(0xFF4D7C0F), Color(0xFFE8F2D6)),
  count(Color(0xFFB45309), Color(0xFFFCEBCF)),
  receive(Color(0xFF0369A1), Color(0xFFD9EEFA)),
  returns(Color(0xFFBE185D), Color(0xFFFCE7F3)),
  issue(Color(0xFF9A3412), Color(0xFFFDE6D8)),
  loans(Color(0xFF0E7490), Color(0xFFD5F1F8)),
  shelf(Color(0xFF334155), Color(0xFFE2E8F0));

  const StowActivity(this.color, this.container);

  final Color color; // white text on it
  final Color container; // light background, text in [color]

  /// The app theme of this work: coloured header and main button, everything else stays.
  ThemeData theme(ThemeData base) {
    const on = Colors.white;
    final cs = base.colorScheme.copyWith(
      primary: color,
      onPrimary: on,
      primaryContainer: container,
      onPrimaryContainer: color,
    );
    final bar = base.appBarTheme;
    final main = base.filledButtonTheme.style;
    return base.copyWith(
      colorScheme: cs,
      appBarTheme: bar.copyWith(
        backgroundColor: color,
        foregroundColor: on,
        iconTheme: bar.iconTheme?.copyWith(color: on),
        actionsIconTheme: bar.actionsIconTheme?.copyWith(color: on),
        titleTextStyle: bar.titleTextStyle?.copyWith(color: on),
        toolbarTextStyle: base.textTheme.bodyMedium?.copyWith(color: on),
      ),
      filledButtonTheme: FilledButtonThemeData(
        style: main?.copyWith(
          backgroundColor: WidgetStateProperty.resolveWith(
            (s) => s.contains(WidgetState.disabled) ? main.backgroundColor?.resolve(s) : color,
          ),
        ),
      ),
      progressIndicatorTheme: base.progressIndicatorTheme.copyWith(color: color, linearTrackColor: container),
      badgeTheme: base.badgeTheme.copyWith(backgroundColor: color, textColor: on),
    );
  }
}

/// A page that keeps the colours of the work it was opened from (a pushed page does not inherit the theme).
Route<T> stowRoute<T>(BuildContext context, WidgetBuilder builder) {
  final themes = InheritedTheme.capture(from: context, to: Navigator.of(context).context);
  return MaterialPageRoute<T>(builder: (c) => themes.wrap(builder(c)));
}
