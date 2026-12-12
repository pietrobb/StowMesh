// Stowmesh – téma aplikácie (Material 3)
//
// Zdroj: dizajnový systém Stowmesh (plátno „Stowmesh – nový dizajn aplikácie
// pre skladníkov“, stránka Dizajnový systém). Hodnoty tu a na plátne sa musia
// zhodovať – pri zmene uprav obe.
//
// Požiadavky: Flutter 3.32 alebo novší (Dart 3), iba Flutter SDK.
//
// Písma:
//   * Roboto – systémové písmo Androidu, netreba ho pribaľovať.
//   * Roboto Mono – na kódy (miesto, artikel, doklad, SSCC). Apache 2.0.
//     Stiahni RobotoMono-Medium.ttf a RobotoMono-Bold.ttf z
//     https://github.com/googlefonts/RobotoMono a pridaj do pubspec.yaml:
//
//       flutter:
//         fonts:
//           - family: RobotoMono
//             fonts:
//               - asset: assets/fonts/RobotoMono-Medium.ttf
//                 weight: 500
//               - asset: assets/fonts/RobotoMono-Bold.ttf
//                 weight: 700
//
// Ikony: Material Symbols cez balík material_symbols_icons (Apache 2.0).
//
// Použitie:
//
//   MaterialApp(
//     theme: StowTheme.light(),
//     darkTheme: StowTheme.dark(),
//     themeMode: ThemeMode.light, // predvolená je svetlá; tmavá voliteľne
//   );
//
//   final c = context.stowColors;   // farby krokov a stavov
//   final t = context.stowText;     // veľké písmo: miesto, počet, cieľ skenu
//
// Pravidlá, ktoré téma nevynúti a treba ich dodržať vo widgetoch:
//   * Na obrazovke je iba jedno FilledButton (hlavná akcia), vždy dole
//     v SafeArea, na celú šírku. V Row ho obaľ Expanded.
//   * Nedostupné hlavné tlačidlo sa nikdy neskrýva (onPressed: null).
//   * Sken nikdy nečaká na fokus TextFieldu – číta ho globálny listener.

import 'package:flutter/material.dart';

// ---------------------------------------------------------------------------
// Paleta (surové hodnoty). Vo widgetoch používaj ColorScheme a StowColors,
// nie tieto konštanty priamo.
// ---------------------------------------------------------------------------

abstract final class StowPalette {
  // Svetlá téma – plochy a text
  static const ground = Color(0xFFEEF0EC); // pozadie obrazovky
  static const white = Color(0xFFFFFFFF); // karty, lišty
  static const ink = Color(0xFF0B0F0D); // text, hlavná akcia
  static const ink2 = Color(0xFF2C3430); // sekundárny text
  static const ink3 = Color(0xFF4A524D); // popisy, štítky (7,9:1 na bielej)
  static const outline = Color(0xFF8E978F); // obrys tlačidla
  static const outlineVariant = Color(0xFFD5D9D3); // deliaca čiara
  static const subtle = Color(0xFFF1F2EF);
  static const containerHigh = Color(0xFFE4E7E2);
  static const containerHighest = Color(0xFFDDE1DB);
  static const disabled = Color(0xFFC9CEC8);

  // Svetlá téma – typ kroku (čo skenovať)
  static const location = Color(0xFF1F4FD1); // miesto
  static const article = Color(0xFF6B2BD9); // artikel / nálepka
  static const package = Color(0xFFA3195B); // balík (SSCC)

  // Svetlá téma – stavy
  static const done = Color(0xFF13803B);
  static const doneContainer = Color(0xFFDDF3E3);
  static const onDoneContainer = Color(0xFF0A4A21);
  static const error = Color(0xFFC8102E);
  static const errorContainer = Color(0xFFFCE3E6);
  static const onErrorContainer = Color(0xFF8E0B20);
  static const warn = Color(0xFFB34D00);
  static const warnContainer = Color(0xFFFFE8D1);
  static const onWarnContainer = Color(0xFF5C2800);
  static const quarantine = Color(0xFFFFC400); // + ink pruhy

  // Tmavá téma
  static const darkGround = Color(0xFF0B0F0D);
  static const darkSurface = Color(0xFF182019);
  static const darkSurfaceHigh = Color(0xFF222B25);
  static const darkInk = Color(0xFFF2F5F1);
  static const darkInk2 = Color(0xFFB9C2BB);
  static const darkOutline = Color(0xFF6B746E);
  static const darkOutlineVariant = Color(0xFF2E3832);
  static const darkLocation = Color(0xFF2F62E8);
  static const darkLocationText = Color(0xFF7FA2FF);
  static const darkArticle = Color(0xFF7B3FF0);
  static const darkArticleText = Color(0xFFB69BFF);
  static const darkPackage = Color(0xFFB8226A);
  static const darkPackageText = Color(0xFFFF7DB8);
  static const darkDone = Color(0xFF3DBE6C);
  static const darkDoneBlock = Color(0xFF0F5A2A);
  static const darkDoneContainer = Color(0xFF12301D);
  static const darkOnDoneContainer = Color(0xFFA8F0C2);
  static const darkError = Color(0xFFFF5A6E);
  static const darkErrorBlock = Color(0xFFB3102A);
  static const darkErrorContainer = Color(0xFF3A0A12);
  static const darkOnErrorContainer = Color(0xFFFFB3BD);
  static const darkWarn = Color(0xFFFF9A3D);
  static const darkWarnContainer = Color(0xFF4A2400);
  static const darkOnWarnContainer = Color(0xFFFFD9B3);

  static const scrim = Color(0x9E0B0F0D); // 62 % ink pod spodným panelom
}

// ---------------------------------------------------------------------------
// Rozmery a časy
// ---------------------------------------------------------------------------

/// The small screen of a reader (Zebra MC3300x, 320 dp wide): the compact theme and compact layouts.
bool isCompact(BuildContext context) => MediaQuery.sizeOf(context).width < 380;

abstract final class StowSizes {
  static const double touchMin = 56; // minimum každej dotykovej plochy
  static const double primaryButton = 72; // hlavná akcia
  static const double answerButton = 88; // Áno / Nie v otázke
  static const double qtyButton = 80; // −/+ pri počte
  static const double appBar = 64;
  // čítačka Zebra (úzka a nízka obrazovka): menšie, stále pohodlné na dotyk v rukavici
  static const double appBarCompact = 48;
  static const double primaryCompact = 52;
  static const double touchCompact = 44;
  static const double qtyButtonCompact = 52;
  static const double progressBar = 4; // načítavanie pod hlavičkou
  static const double stepBar = 8; // pruh postupu krokov
  static const double errorFrame = 8; // červený rám obrazovky pri chybe

  static const double gapPrimary = 16; // medzi hlavnou a vedľajšou akciou
  static const double gapSecondary = 12; // medzi vedľajšími akciami
  static const double screenPadding = 16;

  static const double radiusButton = 12;
  static const double radiusPrimary = 16;
  static const double radiusAnswer = 18;
  static const double radiusCard = 20;
  static const double radiusSheet = 28;

  static const Duration successFlash = Duration(milliseconds: 1500);
  static const Duration errorFrameFlash = Duration(milliseconds: 1500);
  static const Duration stepChange = Duration(milliseconds: 200);
  static const Duration waitShown = Duration(milliseconds: 400); // potom karta „Čakám na server…“
}

/// Typ kroku – určuje farbu a ikonu pruhu „Čo skenovať“.
///
/// Ikony (material_symbols_icons): location → Symbols.shelves,
/// article → Symbols.barcode, package → Symbols.package_2,
/// count → Symbols.pin (alebo „123“).
enum ScanKind { location, article, package, count }

// ---------------------------------------------------------------------------
// StowColors – farby, ktoré ColorScheme nemá
// ---------------------------------------------------------------------------

@immutable
class StowColors extends ThemeExtension<StowColors> {
  const StowColors({
    required this.location,
    required this.article,
    required this.package,
    required this.count,
    required this.onScan,
    required this.onCount,
    required this.locationText,
    required this.articleText,
    required this.packageText,
    required this.done,
    required this.doneBlock,
    required this.doneContainer,
    required this.onDoneContainer,
    required this.error,
    required this.errorBlock,
    required this.errorContainer,
    required this.onErrorContainer,
    required this.warn,
    required this.warnContainer,
    required this.onWarnContainer,
    required this.quarantine,
    required this.onQuarantine,
    required this.disabled,
    required this.onDisabled,
  });

  /// Výplne pruhu „Čo skenovať“ (text na nich je [onScan], pri počte [onCount]).
  final Color location;
  final Color article;
  final Color package;
  final Color count;
  final Color onScan;
  final Color onCount;

  /// Farba kódu na karte (napr. veľké „A-01-1“), keď sa práve skenuje.
  final Color locationText;
  final Color articleText;
  final Color packageText;

  /// Hotovo: [done] na ikony a text na ploche, [doneBlock] ako výplň s bielym
  /// textom (pruh úspechu, obrazovka Hotovo).
  final Color done;
  final Color doneBlock;
  final Color doneContainer;
  final Color onDoneContainer;

  /// Chyba: [errorBlock] je plný červený blok s bielym textom a rám obrazovky.
  final Color error;
  final Color errorBlock;
  final Color errorContainer;
  final Color onErrorContainer;

  /// Pozor: oranžový podklad [warnContainer] s okrajmi [warn].
  final Color warn;
  final Color warnContainer;
  final Color onWarnContainer;

  /// Karanténa a poškodený tovar: žlto-čierne pruhy (QuarantineStripesPainter).
  final Color quarantine;
  final Color onQuarantine;

  /// Nedostupné hlavné tlačidlo (sivé, nikdy nezmizne).
  final Color disabled;
  final Color onDisabled;

  Color scanFill(ScanKind kind) => switch (kind) {
        ScanKind.location => location,
        ScanKind.article => article,
        ScanKind.package => package,
        ScanKind.count => count,
      };

  Color onScanFill(ScanKind kind) =>
      kind == ScanKind.count ? onCount : onScan;

  Color scanText(ScanKind kind) => switch (kind) {
        ScanKind.location => locationText,
        ScanKind.article => articleText,
        ScanKind.package => packageText,
        ScanKind.count => count,
      };

  static const light = StowColors(
    location: StowPalette.location,
    article: StowPalette.article,
    package: StowPalette.package,
    count: StowPalette.ink,
    onScan: StowPalette.white,
    onCount: StowPalette.white,
    locationText: StowPalette.location,
    articleText: StowPalette.article,
    packageText: StowPalette.package,
    done: StowPalette.done,
    doneBlock: StowPalette.done,
    doneContainer: StowPalette.doneContainer,
    onDoneContainer: StowPalette.onDoneContainer,
    error: StowPalette.error,
    errorBlock: StowPalette.error,
    errorContainer: StowPalette.errorContainer,
    onErrorContainer: StowPalette.onErrorContainer,
    warn: StowPalette.warn,
    warnContainer: StowPalette.warnContainer,
    onWarnContainer: StowPalette.onWarnContainer,
    quarantine: StowPalette.quarantine,
    onQuarantine: StowPalette.ink,
    disabled: StowPalette.disabled,
    onDisabled: StowPalette.ink3,
  );

  static const dark = StowColors(
    location: StowPalette.darkLocation,
    article: StowPalette.darkArticle,
    package: StowPalette.darkPackage,
    count: StowPalette.darkInk,
    onScan: StowPalette.white,
    onCount: StowPalette.ink,
    locationText: StowPalette.darkLocationText,
    articleText: StowPalette.darkArticleText,
    packageText: StowPalette.darkPackageText,
    done: StowPalette.darkDone,
    doneBlock: StowPalette.darkDoneBlock,
    doneContainer: StowPalette.darkDoneContainer,
    onDoneContainer: StowPalette.darkOnDoneContainer,
    error: StowPalette.darkError,
    errorBlock: StowPalette.darkErrorBlock,
    errorContainer: StowPalette.darkErrorContainer,
    onErrorContainer: StowPalette.darkOnErrorContainer,
    warn: StowPalette.darkWarn,
    warnContainer: StowPalette.darkWarnContainer,
    onWarnContainer: StowPalette.darkOnWarnContainer,
    quarantine: StowPalette.quarantine,
    onQuarantine: StowPalette.ink,
    disabled: StowPalette.darkOutlineVariant,
    onDisabled: StowPalette.outline,
  );

  @override
  StowColors copyWith({
    Color? location,
    Color? article,
    Color? package,
    Color? count,
    Color? onScan,
    Color? onCount,
    Color? locationText,
    Color? articleText,
    Color? packageText,
    Color? done,
    Color? doneBlock,
    Color? doneContainer,
    Color? onDoneContainer,
    Color? error,
    Color? errorBlock,
    Color? errorContainer,
    Color? onErrorContainer,
    Color? warn,
    Color? warnContainer,
    Color? onWarnContainer,
    Color? quarantine,
    Color? onQuarantine,
    Color? disabled,
    Color? onDisabled,
  }) {
    return StowColors(
      location: location ?? this.location,
      article: article ?? this.article,
      package: package ?? this.package,
      count: count ?? this.count,
      onScan: onScan ?? this.onScan,
      onCount: onCount ?? this.onCount,
      locationText: locationText ?? this.locationText,
      articleText: articleText ?? this.articleText,
      packageText: packageText ?? this.packageText,
      done: done ?? this.done,
      doneBlock: doneBlock ?? this.doneBlock,
      doneContainer: doneContainer ?? this.doneContainer,
      onDoneContainer: onDoneContainer ?? this.onDoneContainer,
      error: error ?? this.error,
      errorBlock: errorBlock ?? this.errorBlock,
      errorContainer: errorContainer ?? this.errorContainer,
      onErrorContainer: onErrorContainer ?? this.onErrorContainer,
      warn: warn ?? this.warn,
      warnContainer: warnContainer ?? this.warnContainer,
      onWarnContainer: onWarnContainer ?? this.onWarnContainer,
      quarantine: quarantine ?? this.quarantine,
      onQuarantine: onQuarantine ?? this.onQuarantine,
      disabled: disabled ?? this.disabled,
      onDisabled: onDisabled ?? this.onDisabled,
    );
  }

  @override
  StowColors lerp(ThemeExtension<StowColors>? other, double t) {
    if (other is! StowColors) return this;
    Color l(Color a, Color b) => Color.lerp(a, b, t)!;
    return StowColors(
      location: l(location, other.location),
      article: l(article, other.article),
      package: l(package, other.package),
      count: l(count, other.count),
      onScan: l(onScan, other.onScan),
      onCount: l(onCount, other.onCount),
      locationText: l(locationText, other.locationText),
      articleText: l(articleText, other.articleText),
      packageText: l(packageText, other.packageText),
      done: l(done, other.done),
      doneBlock: l(doneBlock, other.doneBlock),
      doneContainer: l(doneContainer, other.doneContainer),
      onDoneContainer: l(onDoneContainer, other.onDoneContainer),
      error: l(error, other.error),
      errorBlock: l(errorBlock, other.errorBlock),
      errorContainer: l(errorContainer, other.errorContainer),
      onErrorContainer: l(onErrorContainer, other.onErrorContainer),
      warn: l(warn, other.warn),
      warnContainer: l(warnContainer, other.warnContainer),
      onWarnContainer: l(onWarnContainer, other.onWarnContainer),
      quarantine: l(quarantine, other.quarantine),
      onQuarantine: l(onQuarantine, other.onQuarantine),
      disabled: l(disabled, other.disabled),
      onDisabled: l(onDisabled, other.onDisabled),
    );
  }
}

// ---------------------------------------------------------------------------
// StowText – veľké písmo, ktoré TextTheme nemá
// ---------------------------------------------------------------------------

const String kStowMono = 'RobotoMono';
// the Android font, named everywhere: the tests of the reader layout then measure with the same font
const String kStowSans = 'Roboto';
const List<String> _monoFallback = ['monospace'];
const List<FontFeature> _tabular = [FontFeature.tabularFigures()];

@immutable
class StowText extends ThemeExtension<StowText> {
  const StowText({
    required this.locationHero,
    required this.countHero,
    required this.countUnit,
    required this.scanLabel,
    required this.scanTarget,
    required this.scanTitle,
    required this.code,
    required this.label,
    required this.headline,
  });

  /// Miesto v karte úlohy: „A-01-1“, Mono 76/700. Na Zebre použi 52.
  final TextStyle locationHero;

  /// Počet: „4“, Roboto 68/900, tabuľkové číslice. Na Zebre 52.
  final TextStyle countHero;

  /// Jednotka za počtom: „ks“, 26/700.
  final TextStyle countUnit;

  /// „NASKENUJ MIESTO“ v pruhu, 15/800, prestrkané.
  final TextStyle scanLabel;

  /// Cieľ skenu v pruhu: „A-01-1“, Mono 36/700.
  final TextStyle scanTarget;

  /// Cieľ skenu slovom: „Štítok balíka“, 28/900.
  final TextStyle scanTitle;

  /// Kód v riadku a v texte: „ZS-K6“, Mono 22/700.
  final TextStyle code;

  /// Štítok nad údajom: „MIESTO“, „POČET“, 13/700, veľké písmená.
  final TextStyle label;

  /// Nadpis chyby / otázky: „Iný artikel“, 30/900.
  final TextStyle headline;

  factory StowText.forColors({required Color ink, required Color muted}) {
    return StowText(
      locationHero: TextStyle(
        fontFamily: kStowMono,
        fontFamilyFallback: _monoFallback,
        fontSize: 76,
        height: 1,
        fontWeight: FontWeight.w700,
        letterSpacing: -1.5,
        color: ink,
      ),
      countHero: TextStyle(
        fontFamily: kStowSans,
        fontSize: 68,
        height: 0.95,
        fontWeight: FontWeight.w900,
        fontFeatures: _tabular,
        color: ink,
      ),
      countUnit: TextStyle(
        fontFamily: kStowSans,
        fontSize: 26,
        fontWeight: FontWeight.w700,
        color: ink,
      ),
      scanLabel: const TextStyle(
        fontFamily: kStowSans,
        fontSize: 15,
        fontWeight: FontWeight.w800,
        letterSpacing: 1.5,
      ),
      scanTarget: const TextStyle(
        fontFamily: kStowMono,
        fontFamilyFallback: _monoFallback,
        fontSize: 36,
        height: 1.1,
        fontWeight: FontWeight.w700,
      ),
      scanTitle: const TextStyle(
        fontFamily: kStowSans,
        fontSize: 28,
        height: 1.1,
        fontWeight: FontWeight.w900,
      ),
      code: TextStyle(
        fontFamily: kStowMono,
        fontFamilyFallback: _monoFallback,
        fontSize: 22,
        fontWeight: FontWeight.w700,
        color: ink,
      ),
      label: TextStyle(
        fontFamily: kStowSans,
        fontSize: 13,
        fontWeight: FontWeight.w700,
        letterSpacing: 1.0,
        color: muted,
      ),
      headline: const TextStyle(
        fontFamily: kStowSans,
        fontSize: 30,
        height: 1.1,
        fontWeight: FontWeight.w900,
      ),
    );
  }

  /// Menšia verzia pre čítačku Zebra (~360 dp šírka).
  StowText compact() => copyWith(
        locationHero: locationHero.copyWith(fontSize: 40),
        countHero: countHero.copyWith(fontSize: 40),
        countUnit: countUnit.copyWith(fontSize: 20),
        scanLabel: scanLabel.copyWith(fontSize: 13),
        scanTarget: scanTarget.copyWith(fontSize: 24),
        scanTitle: scanTitle.copyWith(fontSize: 19),
        code: code.copyWith(fontSize: 18),
        headline: headline.copyWith(fontSize: 24),
      );

  @override
  StowText copyWith({
    TextStyle? locationHero,
    TextStyle? countHero,
    TextStyle? countUnit,
    TextStyle? scanLabel,
    TextStyle? scanTarget,
    TextStyle? scanTitle,
    TextStyle? code,
    TextStyle? label,
    TextStyle? headline,
  }) {
    return StowText(
      locationHero: locationHero ?? this.locationHero,
      countHero: countHero ?? this.countHero,
      countUnit: countUnit ?? this.countUnit,
      scanLabel: scanLabel ?? this.scanLabel,
      scanTarget: scanTarget ?? this.scanTarget,
      scanTitle: scanTitle ?? this.scanTitle,
      code: code ?? this.code,
      label: label ?? this.label,
      headline: headline ?? this.headline,
    );
  }

  @override
  StowText lerp(ThemeExtension<StowText>? other, double t) {
    if (other is! StowText) return this;
    TextStyle l(TextStyle a, TextStyle b) => TextStyle.lerp(a, b, t)!;
    return StowText(
      locationHero: l(locationHero, other.locationHero),
      countHero: l(countHero, other.countHero),
      countUnit: l(countUnit, other.countUnit),
      scanLabel: l(scanLabel, other.scanLabel),
      scanTarget: l(scanTarget, other.scanTarget),
      scanTitle: l(scanTitle, other.scanTitle),
      code: l(code, other.code),
      label: l(label, other.label),
      headline: l(headline, other.headline),
    );
  }
}

// ---------------------------------------------------------------------------
// Téma
// ---------------------------------------------------------------------------

abstract final class StowTheme {
  static ThemeData light() => _build(_lightScheme, StowColors.light);
  static ThemeData dark() => _build(_darkScheme, StowColors.dark);

  /// Téma pre čítačku Zebra (MC3300x: 320 × 533 dp): rovnaké farby, menšie veľké písmo, nižšia hlavička
  /// a tlačidlá, aby sa na obrazovku zmestila aj karta úlohy.
  static ThemeData compact(ThemeData base) {
    final text = base.extension<StowText>()!;
    final primary = base.filledButtonTheme.style!;
    final secondary = base.outlinedButtonTheme.style!;
    final icon = base.iconButtonTheme.style!;
    return base.copyWith(
      materialTapTargetSize: MaterialTapTargetSize.shrinkWrap,
      appBarTheme: base.appBarTheme.copyWith(
        toolbarHeight: StowSizes.appBarCompact,
        titleTextStyle: base.appBarTheme.titleTextStyle!.copyWith(fontSize: 19),
      ),
      filledButtonTheme: FilledButtonThemeData(
        style: primary.copyWith(
          minimumSize: const WidgetStatePropertyAll(Size.fromHeight(StowSizes.primaryCompact)),
          textStyle: const WidgetStatePropertyAll(
              TextStyle(fontFamily: kStowSans, fontSize: 19, fontWeight: FontWeight.w800, letterSpacing: 0.6)),
          iconSize: const WidgetStatePropertyAll(26),
          padding: const WidgetStatePropertyAll(EdgeInsets.symmetric(horizontal: 12)),
        ),
      ),
      outlinedButtonTheme: OutlinedButtonThemeData(
        style: secondary.copyWith(
          minimumSize: const WidgetStatePropertyAll(Size(StowSizes.touchCompact, StowSizes.touchCompact)),
          padding: const WidgetStatePropertyAll(EdgeInsets.symmetric(horizontal: 8)),
          textStyle: const WidgetStatePropertyAll(TextStyle(fontFamily: kStowSans, fontSize: 15, fontWeight: FontWeight.w600)),
          iconSize: const WidgetStatePropertyAll(20),
        ),
      ),
      iconButtonTheme: IconButtonThemeData(
        style: icon.copyWith(
          minimumSize: const WidgetStatePropertyAll(Size(StowSizes.touchCompact, StowSizes.touchCompact)),
          iconSize: const WidgetStatePropertyAll(24),
        ),
      ),
      extensions: <ThemeExtension<dynamic>>[
        base.extension<StowColors>()!,
        text.compact(),
      ],
    );
  }

  static const ColorScheme _lightScheme = ColorScheme(
    brightness: Brightness.light,
    primary: StowPalette.ink,
    onPrimary: StowPalette.white,
    primaryContainer: StowPalette.containerHighest,
    onPrimaryContainer: StowPalette.ink,
    secondary: StowPalette.location,
    onSecondary: StowPalette.white,
    tertiary: StowPalette.article,
    onTertiary: StowPalette.white,
    error: StowPalette.error,
    onError: StowPalette.white,
    errorContainer: StowPalette.errorContainer,
    onErrorContainer: StowPalette.onErrorContainer,
    surface: StowPalette.ground,
    onSurface: StowPalette.ink,
    onSurfaceVariant: StowPalette.ink3,
    surfaceContainerLowest: StowPalette.white,
    surfaceContainerLow: StowPalette.white,
    surfaceContainer: StowPalette.subtle,
    surfaceContainerHigh: StowPalette.containerHigh,
    surfaceContainerHighest: StowPalette.containerHighest,
    outline: StowPalette.outline,
    outlineVariant: StowPalette.outlineVariant,
    inverseSurface: StowPalette.ink,
    onInverseSurface: StowPalette.darkInk,
    inversePrimary: StowPalette.darkInk,
    shadow: Color(0xFF000000),
    scrim: StowPalette.scrim,
    surfaceTint: Color(0x00000000),
  );

  static const ColorScheme _darkScheme = ColorScheme(
    brightness: Brightness.dark,
    primary: StowPalette.darkInk,
    onPrimary: StowPalette.ink,
    primaryContainer: StowPalette.darkSurfaceHigh,
    onPrimaryContainer: StowPalette.darkInk,
    secondary: StowPalette.darkLocationText,
    onSecondary: StowPalette.ink,
    tertiary: StowPalette.darkArticleText,
    onTertiary: StowPalette.ink,
    error: StowPalette.darkError,
    onError: StowPalette.ink,
    errorContainer: StowPalette.darkErrorContainer,
    onErrorContainer: StowPalette.darkOnErrorContainer,
    surface: StowPalette.darkGround,
    onSurface: StowPalette.darkInk,
    onSurfaceVariant: StowPalette.darkInk2,
    surfaceContainerLowest: StowPalette.darkSurface,
    surfaceContainerLow: StowPalette.darkSurface,
    surfaceContainer: StowPalette.darkSurface,
    surfaceContainerHigh: StowPalette.darkSurfaceHigh,
    surfaceContainerHighest: StowPalette.darkSurfaceHigh,
    outline: StowPalette.darkOutline,
    outlineVariant: StowPalette.darkOutlineVariant,
    inverseSurface: StowPalette.darkInk,
    onInverseSurface: StowPalette.ink,
    inversePrimary: StowPalette.ink,
    shadow: Color(0xFF000000),
    scrim: StowPalette.scrim,
    surfaceTint: Color(0x00000000),
  );

  static ThemeData _build(ColorScheme cs, StowColors sc) {
    final isDark = cs.brightness == Brightness.dark;
    final card = cs.surfaceContainerLowest;

    final textTheme = TextTheme(
      headlineMedium: const TextStyle(fontFamily: kStowSans, fontSize: 30, height: 1.1, fontWeight: FontWeight.w900),
      headlineSmall: const TextStyle(fontFamily: kStowSans, fontSize: 26, height: 1.2, fontWeight: FontWeight.w800),
      titleLarge: const TextStyle(fontFamily: kStowSans, fontSize: 22, fontWeight: FontWeight.w700),
      titleMedium: const TextStyle(fontFamily: kStowSans, fontSize: 18, fontWeight: FontWeight.w700),
      bodyLarge: const TextStyle(fontFamily: kStowSans, fontSize: 18, height: 1.3),
      bodyMedium: const TextStyle(fontFamily: kStowSans, fontSize: 16, height: 1.4),
      bodySmall: TextStyle(fontFamily: kStowSans, fontSize: 14, height: 1.4, color: cs.onSurfaceVariant),
      labelLarge: const TextStyle(fontFamily: kStowSans, fontSize: 17, fontWeight: FontWeight.w600),
      labelMedium: TextStyle(
        fontFamily: kStowSans,
        fontSize: 13,
        fontWeight: FontWeight.w700,
        letterSpacing: 1.0,
        color: cs.onSurfaceVariant,
      ),
    ).apply(bodyColor: cs.onSurface, displayColor: cs.onSurface);

    return ThemeData(
      useMaterial3: true,
      fontFamily: kStowSans,
      colorScheme: cs,
      scaffoldBackgroundColor: cs.surface,
      textTheme: textTheme,
      materialTapTargetSize: MaterialTapTargetSize.padded,
      visualDensity: VisualDensity.standard,
      extensions: <ThemeExtension<dynamic>>[
        sc,
        StowText.forColors(ink: cs.onSurface, muted: cs.onSurfaceVariant),
      ],

      // Hlavička 64 dp: späť, malý názov procesu, číslo dokladu.
      appBarTheme: AppBarTheme(
        toolbarHeight: StowSizes.appBar,
        backgroundColor: card,
        foregroundColor: cs.onSurface,
        surfaceTintColor: Colors.transparent,
        elevation: 0,
        scrolledUnderElevation: 0,
        centerTitle: false,
        titleSpacing: 0,
        iconTheme: IconThemeData(color: cs.onSurface, size: 28),
        actionsIconTheme: IconThemeData(color: cs.onSurface, size: 28),
        titleTextStyle: TextStyle(
          fontFamily: kStowSans,
          fontSize: 22,
          fontWeight: FontWeight.w700,
          color: cs.onSurface,
        ),
      ),

      // Hlavná akcia: 72 dp, ink, celá šírka, VEĽKÉ písmená v texte.
      filledButtonTheme: FilledButtonThemeData(style: _primaryStyle(cs, sc)),

      // Vedľajšia akcia: 56 dp, obrys 2 dp.
      outlinedButtonTheme: OutlinedButtonThemeData(
        style: _secondaryStyle(cs, isDark),
      ),

      textButtonTheme: TextButtonThemeData(
        style: ButtonStyle(
          minimumSize: const WidgetStatePropertyAll(
            Size(StowSizes.touchMin, StowSizes.touchMin),
          ),
          foregroundColor: WidgetStatePropertyAll(cs.onSurface),
          textStyle: const WidgetStatePropertyAll(
            TextStyle(fontFamily: kStowSans, fontSize: 17, fontWeight: FontWeight.w700),
          ),
          shape: const WidgetStatePropertyAll(
            RoundedRectangleBorder(
              borderRadius: BorderRadius.all(
                Radius.circular(StowSizes.radiusButton),
              ),
            ),
          ),
        ),
      ),

      iconButtonTheme: IconButtonThemeData(
        style: ButtonStyle(
          minimumSize: const WidgetStatePropertyAll(
            Size(StowSizes.touchMin, StowSizes.touchMin),
          ),
          iconSize: const WidgetStatePropertyAll(28),
          foregroundColor: WidgetStatePropertyAll(cs.onSurface),
          shape: const WidgetStatePropertyAll(
            RoundedRectangleBorder(
              borderRadius: BorderRadius.all(
                Radius.circular(StowSizes.radiusButton),
              ),
            ),
          ),
        ),
      ),

      iconTheme: IconThemeData(color: cs.onSurface, size: 28),

      cardTheme: CardThemeData(
        color: card,
        surfaceTintColor: Colors.transparent,
        elevation: isDark ? 0 : 1,
        shadowColor: const Color(0x33000000),
        margin: EdgeInsets.zero,
        clipBehavior: Clip.antiAlias,
        shape: RoundedRectangleBorder(
          borderRadius: const BorderRadius.all(
            Radius.circular(StowSizes.radiusCard),
          ),
          side: isDark
              ? BorderSide(color: cs.outlineVariant)
              : BorderSide.none,
        ),
      ),

      // Otázky áno/nie a dialógy idú do spodného panelu (pod palec).
      bottomSheetTheme: BottomSheetThemeData(
        backgroundColor: card,
        modalBackgroundColor: card,
        surfaceTintColor: Colors.transparent,
        modalBarrierColor: StowPalette.scrim,
        showDragHandle: true,
        dragHandleColor: cs.outlineVariant,
        dragHandleSize: const Size(48, 5),
        elevation: 0,
        modalElevation: 0,
        shape: const RoundedRectangleBorder(
          borderRadius: BorderRadius.vertical(
            top: Radius.circular(StowSizes.radiusSheet),
          ),
        ),
      ),

      // Načítavanie: tenký pruh pod hlavičkou, nikdy neblokuje sken.
      progressIndicatorTheme: ProgressIndicatorThemeData(
        color: cs.onSurface,
        linearTrackColor: cs.outlineVariant,
        linearMinHeight: StowSizes.progressBar,
        circularTrackColor: cs.outlineVariant,
      ),

      dividerTheme: DividerThemeData(
        color: cs.outlineVariant,
        thickness: 1,
        space: 1,
      ),

      // Polia (pripojenie, prihlásenie, ručné zadanie kódu).
      inputDecorationTheme: InputDecorationTheme(
        filled: true,
        fillColor: card,
        contentPadding: const EdgeInsets.symmetric(horizontal: 16, vertical: 18),
        labelStyle: TextStyle(
          fontFamily: kStowSans,
          fontSize: 17,
          fontWeight: FontWeight.w600,
          color: cs.onSurfaceVariant,
        ),
        floatingLabelStyle: TextStyle(
          fontFamily: kStowSans,
          fontSize: 17,
          fontWeight: FontWeight.w700,
          color: cs.onSurface,
        ),
        hintStyle: TextStyle(fontFamily: kStowSans, fontSize: 19, color: cs.onSurfaceVariant),
        errorStyle: TextStyle(
          fontFamily: kStowSans,
          fontSize: 15,
          fontWeight: FontWeight.w700,
          color: cs.error,
        ),
        border: _inputBorder(cs.outline, 2),
        enabledBorder: _inputBorder(cs.outline, 2),
        focusedBorder: _inputBorder(cs.onSurface, 3),
        errorBorder: _inputBorder(cs.error, 3),
        focusedErrorBorder: _inputBorder(cs.error, 3),
        disabledBorder: _inputBorder(cs.outlineVariant, 2),
      ),

      // Odznak s počtom práce na dlaždici Domov.
      badgeTheme: BadgeThemeData(
        backgroundColor: cs.primary,
        textColor: cs.onPrimary,
        largeSize: 40,
        smallSize: 10,
        padding: const EdgeInsets.symmetric(horizontal: 10),
        textStyle: const TextStyle(
          fontFamily: kStowSans,
          fontSize: 22,
          fontWeight: FontWeight.w900,
          fontFeatures: _tabular,
        ),
      ),
    );
  }

  static OutlineInputBorder _inputBorder(Color color, double width) {
    return OutlineInputBorder(
      borderRadius: const BorderRadius.all(
        Radius.circular(StowSizes.radiusButton),
      ),
      borderSide: BorderSide(color: color, width: width),
    );
  }

  static ButtonStyle _primaryStyle(ColorScheme cs, StowColors sc) {
    Color fg(Set<WidgetState> s) =>
        s.contains(WidgetState.disabled) ? sc.onDisabled : cs.onPrimary;
    return ButtonStyle(
      minimumSize: const WidgetStatePropertyAll(
        Size.fromHeight(StowSizes.primaryButton),
      ),
      padding: const WidgetStatePropertyAll(
        EdgeInsets.symmetric(horizontal: 20),
      ),
      shape: const WidgetStatePropertyAll(
        RoundedRectangleBorder(
          borderRadius: BorderRadius.all(
            Radius.circular(StowSizes.radiusPrimary),
          ),
        ),
      ),
      elevation: const WidgetStatePropertyAll(0),
      textStyle: const WidgetStatePropertyAll(
        TextStyle(fontFamily: kStowSans, fontSize: 22, fontWeight: FontWeight.w800, letterSpacing: 0.9),
      ),
      iconSize: const WidgetStatePropertyAll(32),
      backgroundColor: WidgetStateProperty.resolveWith(
        (s) => s.contains(WidgetState.disabled) ? sc.disabled : cs.primary,
      ),
      foregroundColor: WidgetStateProperty.resolveWith(fg),
      iconColor: WidgetStateProperty.resolveWith(fg),
      overlayColor: WidgetStateProperty.resolveWith(
        (s) => s.contains(WidgetState.pressed)
            ? cs.onPrimary.withValues(alpha: 0.16)
            : null,
      ),
    );
  }

  static ButtonStyle _secondaryStyle(ColorScheme cs, bool isDark) {
    Color fg(Set<WidgetState> s) =>
        s.contains(WidgetState.disabled) ? cs.onSurfaceVariant : cs.onSurface;
    return ButtonStyle(
      minimumSize: const WidgetStatePropertyAll(
        Size(StowSizes.touchMin, StowSizes.touchMin),
      ),
      padding: const WidgetStatePropertyAll(
        EdgeInsets.symmetric(horizontal: 14),
      ),
      shape: const WidgetStatePropertyAll(
        RoundedRectangleBorder(
          borderRadius: BorderRadius.all(
            Radius.circular(StowSizes.radiusButton),
          ),
        ),
      ),
      side: WidgetStateProperty.resolveWith(
        (s) => BorderSide(
          width: 2,
          color: s.contains(WidgetState.disabled) ? cs.outlineVariant : cs.outline,
        ),
      ),
      backgroundColor: WidgetStatePropertyAll(
        isDark ? Colors.transparent : cs.surfaceContainerLowest,
      ),
      textStyle: const WidgetStatePropertyAll(
        TextStyle(fontFamily: kStowSans, fontSize: 17, fontWeight: FontWeight.w600),
      ),
      iconSize: const WidgetStatePropertyAll(22),
      foregroundColor: WidgetStateProperty.resolveWith(fg),
      iconColor: WidgetStateProperty.resolveWith(fg),
    );
  }

  // -------------------------------------------------------------------------
  // Štýly pre konkrétne miesta. Odovzdaj ich do `style:` tlačidla – zlúčia sa
  // s témou (vyplnené hodnoty majú prednosť).
  // -------------------------------------------------------------------------

  /// ÁNO v spodnom paneli otázky: FilledButton.icon(style: answerYes(...)).
  static ButtonStyle answerYes() => const ButtonStyle(
        minimumSize: WidgetStatePropertyAll(
          Size.fromHeight(StowSizes.answerButton),
        ),
        shape: WidgetStatePropertyAll(
          RoundedRectangleBorder(
            borderRadius: BorderRadius.all(
              Radius.circular(StowSizes.radiusAnswer),
            ),
          ),
        ),
        textStyle: WidgetStatePropertyAll(
          TextStyle(fontFamily: kStowSans, fontSize: 24, fontWeight: FontWeight.w900, letterSpacing: 0.7),
        ),
        iconSize: WidgetStatePropertyAll(32),
      );

  /// NIE v spodnom paneli otázky: OutlinedButton.icon(style: answerNo(cs)).
  static ButtonStyle answerNo(ColorScheme cs) => answerYes().copyWith(
        side: WidgetStatePropertyAll(BorderSide(color: cs.onSurface, width: 3)),
      );

  /// Nevratná akcia (Vrátiť posledný sken, Zrušiť vratku): červený obrys.
  /// Vždy s potvrdením.
  static ButtonStyle destructive(StowColors sc) => ButtonStyle(
        side: WidgetStatePropertyAll(BorderSide(color: sc.error, width: 2)),
        foregroundColor: WidgetStatePropertyAll(sc.error),
        iconColor: WidgetStatePropertyAll(sc.error),
      );

  /// −/+ pri počte: IconButton.outlined(style: qtyButton(cs)).
  static ButtonStyle qtyButton(ColorScheme cs) => ButtonStyle(
        minimumSize: const WidgetStatePropertyAll(
          Size.square(StowSizes.qtyButton),
        ),
        iconSize: const WidgetStatePropertyAll(44),
        shape: const WidgetStatePropertyAll(CircleBorder()),
        side: WidgetStatePropertyAll(BorderSide(color: cs.onSurface, width: 3)),
        foregroundColor: WidgetStatePropertyAll(cs.onSurface),
      );

  /// Ikonové tlačidlá na farebnom pruhu „Čo skenovať“ (klávesnica, fotoaparát).
  static ButtonStyle onScanBar(Color onFill) => ButtonStyle(
        minimumSize: const WidgetStatePropertyAll(
          Size.square(StowSizes.touchMin),
        ),
        iconSize: const WidgetStatePropertyAll(28),
        foregroundColor: WidgetStatePropertyAll(onFill),
        backgroundColor: WidgetStatePropertyAll(onFill.withValues(alpha: 0.12)),
        side: WidgetStatePropertyAll(
          BorderSide(color: onFill.withValues(alpha: 0.55), width: 2),
        ),
        shape: const WidgetStatePropertyAll(
          RoundedRectangleBorder(
            borderRadius: BorderRadius.all(
              Radius.circular(StowSizes.radiusButton),
            ),
          ),
        ),
      );
}

// ---------------------------------------------------------------------------
// Pomôcky
// ---------------------------------------------------------------------------

extension StowThemeContext on BuildContext {
  StowColors get stowColors => Theme.of(this).extension<StowColors>()!;
  StowText get stowText => Theme.of(this).extension<StowText>()!;
}

/// Žlto-čierne pruhy pre karanténu a poškodený tovar (45°, 12 dp).
///
///   CustomPaint(
///     painter: const QuarantineStripesPainter(),
///     child: Padding(padding: const EdgeInsets.all(4), child: ...),
///   )
class QuarantineStripesPainter extends CustomPainter {
  const QuarantineStripesPainter({
    this.stripe = 12,
    this.background = StowPalette.quarantine,
    this.foreground = StowPalette.ink,
  });

  final double stripe;
  final Color background;
  final Color foreground;

  @override
  void paint(Canvas canvas, Size size) {
    final rect = Offset.zero & size;
    canvas.save();
    canvas.clipRect(rect);
    canvas.drawRect(rect, Paint()..color = background);
    final paint = Paint()..color = foreground;
    final h = size.height;
    for (double x = -h; x < size.width + h; x += stripe * 2) {
      final path = Path()
        ..moveTo(x, h)
        ..lineTo(x + stripe, h)
        ..lineTo(x + stripe + h, 0)
        ..lineTo(x + h, 0)
        ..close();
      canvas.drawPath(path, paint);
    }
    canvas.restore();
  }

  @override
  bool shouldRepaint(QuarantineStripesPainter oldDelegate) =>
      oldDelegate.stripe != stripe ||
      oldDelegate.background != background ||
      oldDelegate.foreground != foreground;
}
