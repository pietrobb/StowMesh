import 'l10n/languages.dart';

export 'l10n/languages.dart' show Language, languages;

/// Texts of the app in one language (lib/l10n/). A text missing in the language falls back to English.
class T {
  T(String? lang) : _lang = find(lang) ?? _en;

  final Language _lang;

  static final Language _en = languages.first;

  String get lang => _lang.code;

  /// Codes of all languages of the app.
  static List<String> get codes => [for (final l in languages) l.code];

  /// The language for a code such as `de`, `pt-BR` or `pt_BR` (the region is ignored if there is no own file).
  static Language? find(String? code) {
    if (code == null || code.isEmpty) return null;
    final c = code.replaceAll('_', '-').toLowerCase();
    for (final candidate in [c, c.split('-').first]) {
      for (final l in languages) {
        if (l.code.toLowerCase() == candidate) return l;
      }
    }
    return null;
  }

  /// The server writes its messages in this language.
  static const serverLanguage = 'sk';

  bool has(String key) => _lang.texts.containsKey(key) || _en.texts.containsKey(key);

  String call(String key, [Map<String, Object?> args = const {}]) =>
      _fill(_lang.texts[key] ?? _en.texts[key] ?? key, args);

  /// A count with the right word form of the language: key.one, key.few, key.many or key.other; {n} = the count.
  String n(String key, num count) {
    for (final l in [_lang, _en]) {
      final s = l.texts['$key.${l.plural.of(count)}'] ?? l.texts['$key.other'];
      if (s != null) return _fill(s, {'n': count});
    }
    return key;
  }

  static String _fill(String s, Map<String, Object?> args) {
    args.forEach((k, v) => s = s.replaceAll('{$k}', '$v'));
    return s;
  }
}
