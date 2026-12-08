import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../strings.dart';

/// Globe with the code of the current language (top right of the dark header); opens the list of languages.
///
/// Each language is listed by its own name, so a person who does not read the current language finds theirs.
class LanguageButton extends StatelessWidget {
  const LanguageButton({super.key});

  @override
  Widget build(BuildContext context) {
    final t = App.of(context).t;
    return TextButton.icon(
      key: const Key('lang.button'),
      style: TextButton.styleFrom(foregroundColor: Colors.white, minimumSize: const Size(48, 48)),
      icon: const Icon(Icons.language),
      label: Text(t.lang.toUpperCase(), style: const TextStyle(fontWeight: FontWeight.w800)),
      onPressed: () => _choose(context),
    );
  }

  Future<void> _choose(BuildContext context) async {
    final app = App.of(context);
    final t = app.t;
    final current = app.session.lang;
    final picked = await showDialog<_Pick>(
      context: context,
      builder: (c) => SimpleDialog(
        title: Text(t('lang.title')),
        children: [
          _option(c, const _Pick(null), t('lang.device'), current == null),
          for (final l in languages) _option(c, _Pick(l.code), l.name, current == l.code),
        ],
      ),
    );
    if (picked == null || !context.mounted) return;
    try {
      await app.session.setLang(picked.code);
    } catch (e) {
      if (context.mounted) {
        ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(errorText(app.t, e))));
      }
    }
  }

  Widget _option(BuildContext c, _Pick value, String label, bool selected) => SimpleDialogOption(
        key: Key('lang.${value.code ?? 'device'}'),
        onPressed: () => Navigator.pop(c, value),
        padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 14),
        child: Row(children: [
          Expanded(child: Text(label, style: TextStyle(fontSize: 18, fontWeight: selected ? FontWeight.w800 : null))),
          if (selected) const Icon(Icons.check),
        ]),
      );
}

/// A choice in the dialog; code null = the language of the device.
class _Pick {
  const _Pick(this.code);

  final String? code;
}
