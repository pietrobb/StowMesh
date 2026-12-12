import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../scan.dart';
import '../theme/stow_theme.dart';
import '../widgets/language_button.dart';
import '../widgets/scan_bar.dart';
import '../widgets/stow_ui.dart';

/// A person logs in on the connected device with name and PIN, or scans the personal card instead of the name.
class LoginScreen extends StatefulWidget {
  const LoginScreen({super.key});

  @override
  State<LoginScreen> createState() => _LoginScreenState();
}

class _LoginScreenState extends State<LoginScreen> with ScanListener {
  final _login = TextEditingController();
  final _pin = TextEditingController();
  final _pinFocus = FocusNode();
  bool _busy = false;
  String? _error;
  String? _badge; // the scanned personal card stands in for the name

  @override
  void onScan(Scan scan) {
    if (_busy) return;
    setState(() {
      _badge = scan.code;
      _error = null;
    });
    _login.clear();
    _pinFocus.requestFocus();
  }

  @override
  void dispose() {
    _login.dispose();
    _pin.dispose();
    _pinFocus.dispose();
    super.dispose();
  }

  Future<void> _submit() async {
    final app = App.of(context);
    if ((_badge == null && _login.text.trim().isEmpty) || _pin.text.isEmpty) return;
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await app.session.login(_login.text, _pin.text, badge: _badge);
    } catch (e) {
      if (mounted) {
        setState(() => _error = errorText(app.t, e));
        _pin.clear();
        _pinFocus.requestFocus();
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _disconnect() async {
    final app = App.of(context);
    final t = app.t;
    final ok = await showDialog<bool>(
      context: context,
      builder: (c) => AlertDialog(
        content: Text(t('login.disconnect_q')),
        actions: [
          TextButton(onPressed: () => Navigator.pop(c, false), child: Text(t('common.cancel'))),
          TextButton(onPressed: () => Navigator.pop(c, true), child: Text(t('common.ok'))),
        ],
      ),
    );
    if (ok == true) await app.session.disconnect();
  }

  void _key(String k) {
    final v = _pin.text;
    _pin.text = switch (k) {
      'clear' => '',
      'back' => v.isEmpty ? v : v.substring(0, v.length - 1),
      _ => v + k,
    };
    _pin.selection = TextSelection.collapsed(offset: _pin.text.length);
  }

  @override
  Widget build(BuildContext context) {
    final app = App.of(context);
    final t = app.t;
    final c = context.stowColors;
    final cs = Theme.of(context).colorScheme;
    final server = app.session.api?.baseUrl.replaceFirst(RegExp(r'^https?://'), '') ?? '';
    Widget key(String label, {String? value, IconData? icon, bool muted = false}) => SizedBox(
      height: 68,
      child: FilledButton(
        key: Key('login.key.${value ?? label}'),
        style: FilledButton.styleFrom(
          backgroundColor: muted ? cs.surfaceContainerHighest : cs.surfaceContainerLowest,
          foregroundColor: cs.onSurface,
          minimumSize: const Size.fromHeight(68),
          elevation: muted ? 0 : 1,
          textStyle: TextStyle(fontSize: muted ? 17 : 30, fontWeight: muted ? FontWeight.w600 : FontWeight.w800),
        ),
        onPressed: _busy ? null : () => _key(value ?? label),
        child: icon == null ? Text(label) : Icon(icon, size: 30),
      ),
    );
    return Scaffold(
      body: ListView(
        padding: EdgeInsets.zero,
        children: [
          BrandHeader(
            title: t('login.title'),
            under: Row(
              children: [
                Icon(Icons.dns, size: 18, color: Colors.white.withValues(alpha: 0.75)),
                const SizedBox(width: 6),
                Flexible(
                  child: Text(
                    server,
                    style: TextStyle(fontFamily: kStowMono, fontSize: 14, color: Colors.white.withValues(alpha: 0.75)),
                  ),
                ),
              ],
            ),
            trailing: Row(mainAxisSize: MainAxisSize.min, children: [
              const LanguageButton(),
              PopupMenuButton<String>(
                iconColor: Colors.white,
                onSelected: (_) => _disconnect(),
                itemBuilder: (_) => [PopupMenuItem(value: 'disconnect', child: Text(t('login.disconnect')))],
              ),
            ]),
          ),
          Padding(
            padding: const EdgeInsets.fromLTRB(20, 18, 20, 16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                if (app.session.loggedOutWhy != null && _error == null)
                  Container(
                    margin: const EdgeInsets.only(bottom: 14),
                    padding: const EdgeInsets.all(14),
                    decoration: BoxDecoration(
                      color: c.warnContainer,
                      borderRadius: BorderRadius.circular(StowSizes.radiusButton),
                    ),
                    child: Row(children: [
                      Icon(Icons.info, size: 32, color: c.onWarnContainer),
                      const SizedBox(width: 12),
                      Expanded(
                        child: Text(
                          [
                            t('login.why.${app.session.loggedOutWhy}'),
                            if (app.session.unsent != null) t('login.why.unsent'),
                          ].join(' '),
                          key: const Key('login.why'),
                          style: TextStyle(fontSize: 18, fontWeight: FontWeight.w800, color: c.onWarnContainer),
                        ),
                      ),
                    ]),
                  ),
                if (_error != null)
                  Container(
                    margin: const EdgeInsets.only(bottom: 14),
                    padding: const EdgeInsets.all(14),
                    decoration: BoxDecoration(
                      color: c.errorBlock,
                      borderRadius: BorderRadius.circular(StowSizes.radiusButton),
                    ),
                    child: Row(
                      children: [
                        const Icon(Icons.lock, size: 32, color: Colors.white),
                        const SizedBox(width: 12),
                        Expanded(
                          child: Text(
                            _error!,
                            key: const Key('login.error'),
                            style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w800, color: Colors.white),
                          ),
                        ),
                      ],
                    ),
                  ),
                if (_badge != null)
                  Container(
                    key: const Key('login.badge'),
                    padding: const EdgeInsets.fromLTRB(14, 6, 4, 6),
                    decoration: BoxDecoration(
                      color: cs.secondaryContainer,
                      borderRadius: BorderRadius.circular(StowSizes.radiusButton),
                    ),
                    child: Row(
                      children: [
                        Icon(Icons.badge, size: 32, color: cs.onSecondaryContainer),
                        const SizedBox(width: 12),
                        Expanded(
                          child: Text(
                            t('login.badge'),
                            style: TextStyle(fontSize: 18, fontWeight: FontWeight.w800, color: cs.onSecondaryContainer),
                          ),
                        ),
                        IconButton(
                          key: const Key('login.badge_clear'),
                          icon: const Icon(Icons.close),
                          color: cs.onSecondaryContainer,
                          onPressed: _busy ? null : () => setState(() => _badge = null),
                        ),
                      ],
                    ),
                  )
                else ...[
                  ScanThrough( // a keyboard scanner's card goes to onScan, typed keys into the field
                    controller: _login,
                    child: TextField(
                      key: const Key('login.login'),
                      controller: _login,
                      autofocus: true,
                      textInputAction: TextInputAction.next,
                      style: const TextStyle(fontSize: 20),
                      decoration: InputDecoration(labelText: t('login.login')),
                      onSubmitted: (_) => _pinFocus.requestFocus(),
                    ),
                  ),
                  const SizedBox(height: 6),
                  Row(
                    children: [
                      Icon(Icons.badge_outlined, size: 20, color: cs.onSurfaceVariant),
                      const SizedBox(width: 8),
                      Expanded(
                        child: Text(t('login.badge_hint'), style: TextStyle(fontSize: 15, color: cs.onSurfaceVariant)),
                      ),
                    ],
                  ),
                ],
                const SizedBox(height: 14),
                TextField(
                  key: const Key('login.pin'),
                  controller: _pin,
                  focusNode: _pinFocus,
                  obscureText: true,
                  obscuringCharacter: '●',
                  keyboardType: TextInputType.none, // the keypad below; a hardware keypad types here too
                  textAlign: TextAlign.center,
                  style: const TextStyle(fontSize: 28, letterSpacing: 12),
                  decoration: InputDecoration(labelText: t('login.pin')),
                  onSubmitted: (_) => _submit(),
                ),
                const SizedBox(height: 14),
                GridView.count(
                  crossAxisCount: 3,
                  shrinkWrap: true,
                  physics: const NeverScrollableScrollPhysics(),
                  mainAxisSpacing: 10,
                  crossAxisSpacing: 10,
                  childAspectRatio: 1.9,
                  children: [
                    for (final d in ['1', '2', '3', '4', '5', '6', '7', '8', '9']) key(d),
                    key(t('login.pin_clear'), value: 'clear', muted: true),
                    key('0'),
                    key('', value: 'back', icon: Icons.backspace_outlined, muted: true),
                  ],
                ),
              ],
            ),
          ),
        ],
      ),
      bottomNavigationBar: Material(
        color: cs.surfaceContainerLowest,
        child: SafeArea(
          top: false,
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: FilledButton.icon(
              key: const Key('login.button'),
              onPressed: _busy ? null : _submit,
              icon: _busy
                  ? const SizedBox(width: 24, height: 24, child: CircularProgressIndicator(strokeWidth: 3))
                  : const Icon(Icons.login),
              label: Text(t('login.button').toUpperCase()),
            ),
          ),
        ),
      ),
    );
  }
}
