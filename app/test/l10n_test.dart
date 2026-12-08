import 'package:flutter/material.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/l10n/plural.dart';
import 'package:stowmesh_scanner/strings.dart';

const _categories = ['one', 'few', 'many', 'other'];

/// Base key of a count text (`home.pick` for `home.pick.few`), null for a plain text.
String? _pluralBase(String key) {
  final dot = key.lastIndexOf('.');
  return dot > 0 && _categories.contains(key.substring(dot + 1)) ? key.substring(0, dot) : null;
}

Set<String> _placeholders(String s) => RegExp(r'\{(\w+)\}').allMatches(s).map((m) => m.group(1)!).toSet();

void main() {
  final en = languages.first;
  final enPlain = {for (final k in en.texts.keys) if (_pluralBase(k) == null) k};
  final enCounts = {for (final k in en.texts.keys) ?_pluralBase(k)};

  test('English is the first language; codes are unique ISO 639 codes as the server stores them', () {
    expect(en.code, 'en');
    final codes = T.codes;
    expect(codes.toSet().length, codes.length);
    for (final c in codes) {
      expect(RegExp(r'^[a-z]{2,3}$').hasMatch(c), isTrue, reason: c);
    }
    expect(codes, containsAll(['en', 'de', 'fr', 'es', 'it', 'pt', 'nl', 'pl', 'cs', 'sk', 'hu', 'ro', 'uk']));
  });

  for (final lang in languages) {
    group('language ${lang.code}', () {
      test('has every text of English and nothing else', () {
        final plain = {for (final k in lang.texts.keys) if (_pluralBase(k) == null) k};
        expect(enPlain.difference(plain), isEmpty, reason: 'missing in ${lang.code}');
        expect(plain.difference(enPlain), isEmpty, reason: 'unknown keys in ${lang.code}');
      });

      test('count texts have exactly the plural forms of the language', () {
        final expected = {for (final b in enCounts) for (final c in lang.plural.categories) '$b.$c'};
        final present = {for (final k in lang.texts.keys) if (_pluralBase(k) != null) k};
        expect(expected.difference(present), isEmpty, reason: 'missing in ${lang.code}');
        expect(present.difference(expected), isEmpty, reason: 'unused plural forms in ${lang.code}');
      });

      test('every text keeps the {placeholders} of English and is not empty', () {
        lang.texts.forEach((k, v) {
          final base = _pluralBase(k);
          final ref = en.texts[k] ?? en.texts['$base.other']!;
          expect(v.trim(), isNotEmpty, reason: '${lang.code} $k');
          expect(_placeholders(v), _placeholders(ref), reason: '${lang.code} $k: "$v"');
        });
      });

      test('Flutter has dialogs and the date picker in this language', () {
        expect(GlobalMaterialLocalizations.delegate.isSupported(Locale(lang.code)), isTrue);
        expect(lang.name.trim(), isNotEmpty);
      });
    });
  }

  test('plural rules', () {
    String sk(int n) => czechSlovak.of(n);
    expect([sk(1), sk(2), sk(4), sk(5), sk(0), sk(22)], ['one', 'few', 'few', 'other', 'other', 'other']);
    expect([for (final n in [1, 2, 5, 12, 22, 25, 0]) polish.of(n)], ['one', 'few', 'many', 'many', 'few', 'many', 'many']);
    expect([for (final n in [1, 21, 11, 3, 13, 24, 5]) eastSlavic.of(n)], ['one', 'one', 'many', 'few', 'many', 'few', 'many']);
    expect([for (final n in [1, 0, 2, 19, 20, 101, 102]) romanian.of(n)], ['one', 'few', 'few', 'few', 'other', 'other', 'few']);
    expect([zeroOneOther.of(0), zeroOneOther.of(1), zeroOneOther.of(2)], ['one', 'one', 'other']);
    expect([oneOther.of(0), oneOther.of(1), oneOther.of(2)], ['other', 'one', 'other']);
    expect(polish.of(1.5), 'other');
  });

  test('a count picks the form of the language; a missing language falls back to English', () {
    expect(T('en').n('home.pick', 1), '1 task');
    expect(T('en').n('home.pick', 3), '3 tasks');
    expect(T('sk').n('home.pick', 3), T('sk')('home.pick.few', {'n': 3}));
    expect(T('sk').n('home.pick', 7), T('sk')('home.pick.other', {'n': 7}));
    expect(T('pl').n('home.pick', 5), '5 zadań');
    expect(T('pl').n('home.pick', 22), '22 zadania');
    expect(T('uk').n('home.pick', 21), '21 завдання');
    expect(T('ro').n('home.pick', 3), '3 sarcini');
    expect(T('ro').n('home.pick', 20), '20 de sarcini');
    expect(T('fr').n('home.pick', 0), '0 tâche');
    expect(T('xx').lang, 'en');
    expect(T(null).lang, 'en');
    expect(T('SK').lang, 'sk');
    expect(T('sk-SK').lang, 'sk');
    expect(T('en_GB').lang, 'en');
  });
}
