import 'cs.dart';
import 'de.dart';
import 'en.dart';
import 'es.dart';
import 'fr.dart';
import 'hu.dart';
import 'it.dart';
import 'nl.dart';
import 'plural.dart';
import 'pl.dart';
import 'pt.dart';
import 'ro.dart';
import 'sk.dart';
import 'uk.dart';

/// One language of the app.
///
/// Adding a language:
///   1. copy en.dart to <code>.dart and translate the values (keys and {placeholders} stay as they are;
///      count texts need one key per plural category of the language, see plural.dart),
///   2. add one line to [languages] below,
///   3. run `flutter test` — test/l10n_test.dart checks that nothing is missing.
class Language {
  const Language(this.code, this.name, this.plural, this.texts);

  /// ISO 639-1 code; the server stores the same code for each user.
  final String code;

  /// Name of the language in the language itself, shown in the language menu.
  final String name;

  final Plural plural;
  final Map<String, String> texts;
}

/// Every language of the app, in the order of the language menu. English is the reference and the fallback.
const languages = <Language>[
  Language('en', 'English', oneOther, en),
  Language('cs', 'Čeština', czechSlovak, cs),
  Language('de', 'Deutsch', oneOther, de),
  Language('es', 'Español', oneOther, es),
  Language('fr', 'Français', zeroOneOther, fr),
  Language('it', 'Italiano', oneOther, it),
  Language('hu', 'Magyar', oneOther, hu),
  Language('nl', 'Nederlands', oneOther, nl),
  Language('pl', 'Polski', polish, pl),
  Language('pt', 'Português', zeroOneOther, pt),
  Language('ro', 'Română', romanian, ro),
  Language('sk', 'Slovenčina', czechSlovak, sk),
  Language('uk', 'Українська', eastSlavic, uk),
];
