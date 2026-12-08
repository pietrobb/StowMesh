/// Plural forms of a language (CLDR categories): which form a count takes, e.g. 1 task / 2 tasks.
///
/// A count text exists once per category the language uses: key.one, key.few, key.many, key.other.
/// Rules follow the CLDR plural rules for whole numbers; a fraction always takes `other`.
class Plural {
  const Plural(this.categories, this._select);

  /// Categories this language needs a text for (always includes `other`).
  final List<String> categories;
  final String Function(int n) _select;

  String of(num count) => count == count.roundToDouble() ? _select(count.abs().toInt()) : 'other';
}

String _oneOther(int n) => n == 1 ? 'one' : 'other';
String _zeroOneOther(int n) => n <= 1 ? 'one' : 'other';

String _czSk(int n) => n == 1 ? 'one' : (n >= 2 && n <= 4 ? 'few' : 'other');

String _pl(int n) {
  if (n == 1) return 'one';
  final d = n % 10, h = n % 100;
  return d >= 2 && d <= 4 && (h < 12 || h > 14) ? 'few' : 'many';
}

String _eastSlavic(int n) {
  final d = n % 10, h = n % 100;
  if (d == 1 && h != 11) return 'one';
  if (d >= 2 && d <= 4 && (h < 12 || h > 14)) return 'few';
  return 'many';
}

String _ro(int n) {
  if (n == 1) return 'one';
  final h = n % 100;
  return n == 0 || (h >= 2 && h <= 19) ? 'few' : 'other';
}

/// English, German, Dutch, Italian, Spanish, Hungarian … : 1 / everything else.
const oneOther = Plural(['one', 'other'], _oneOther);

/// French, Portuguese: 0 and 1 / everything else.
const zeroOneOther = Plural(['one', 'other'], _zeroOneOther);

/// Czech, Slovak: 1 / 2–4 / everything else.
const czechSlovak = Plural(['one', 'few', 'other'], _czSk);

/// Polish: 1 / 2–4, 22–24 … / everything else (many); fractions take other.
const polish = Plural(['one', 'few', 'many', 'other'], _pl);

/// Ukrainian, Russian, Belarusian: 1, 21 … / 2–4, 22–24 … / everything else (many); fractions take other.
const eastSlavic = Plural(['one', 'few', 'many', 'other'], _eastSlavic);

/// Romanian: 1 / 0, 2–19, 102–119 … / everything else.
const romanian = Plural(['one', 'few', 'other'], _ro);
