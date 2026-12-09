import 'package:flutter/material.dart';

import '../api.dart';
import '../app_scope.dart';
import '../connect_link.dart';
import '../scan.dart';
import '../theme/stow_theme.dart';
import '../widgets/language_button.dart';
import '../widgets/scan_bar.dart';
import '../widgets/stow_ui.dart';
import 'camera_scan.dart';
import 'scan_test.dart';

/// First start: connect the device to a server — scan the connection QR code or type the server and token.
class ConnectScreen extends StatefulWidget {
  const ConnectScreen({super.key});

  @override
  State<ConnectScreen> createState() => _ConnectScreenState();
}

class _ConnectScreenState extends State<ConnectScreen> with ScanListener {
  final _server = TextEditingController();
  final _token = TextEditingController();
  bool _busy = false;
  String? _error;
  Scan? _other; // last code that was not a connection code: shows the scanner works before any server exists

  @override
  void dispose() {
    _server.dispose();
    _token.dispose();
    super.dispose();
  }

  @override
  void onScan(Scan scan) {
    if (_busy) return;
    final link = ConnectLink.parse(scan.code);
    if (link == null) {
      setState(() {
        _other = scan;
        _error = null;
      });
      return;
    }
    _other = null;
    _server.text = link.server;
    _token.text = link.token;
    // a code with plain http only fills the fields: the person sees the warning and connects with the button
    if (ApiClient.normalizeBaseUrl(link.server).startsWith('http://')) {
      setState(() => _error = null);
      return;
    }
    _connect();
  }

  Future<void> _connect() async {
    final app = App.of(context);
    if (_server.text.trim().isEmpty || _token.text.trim().isEmpty) return;
    setState(() {
      _busy = true;
      _error = null;
      _other = null; // an old "not a connection code" card would sit next to this attempt's error
    });
    try {
      await app.session.connect(_server.text, _token.text);
    } catch (e) {
      if (mounted) setState(() => _error = errorText(app.t, e));
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final app = App.of(context);
    final t = app.t;
    final c = context.stowColors;
    final want = ScanBar(prompt: t('connect.scan'), kind: ScanKind.package, icon: Icons.qr_code_2);
    return Scaffold(
      body: ListView(
        padding: EdgeInsets.zero,
        children: [
          BrandHeader(
            title: t('connect.title'),
            trailing: const LanguageButton(),
            under: Text(
              t('connect.hint'),
              style: TextStyle(fontSize: 17, height: 1.4, color: Colors.white.withValues(alpha: 0.85)),
            ),
          ),
          Padding(
            padding: const EdgeInsets.fromLTRB(20, 20, 20, 20),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                if (_error != null)
                  Card(
                    color: c.errorContainer,
                    child: Padding(
                      padding: const EdgeInsets.all(14),
                      child: Row(
                        children: [
                          Icon(Icons.wifi_off, size: 32, color: c.onErrorContainer),
                          const SizedBox(width: 12),
                          Expanded(
                            child: Text(
                              _error!,
                              style: TextStyle(fontSize: 17, fontWeight: FontWeight.w700, color: c.onErrorContainer),
                            ),
                          ),
                        ],
                      ),
                    ),
                  ),
                if (_error != null) const SizedBox(height: 16),
                if (_other != null) _ReadCard(scan: _other!),
                if (_other != null) const SizedBox(height: 16),
                ValueListenableBuilder<bool>(
                  valueListenable: app.scanner.hasScanner,
                  builder: (context, hasScanner, _) => hasScanner
                      ? OutlinedButton.icon(
                          key: const Key('scan.camera'),
                          onPressed: _busy ? null : () => scanWithCamera(context, want),
                          icon: const Icon(Icons.photo_camera_outlined),
                          label: Text(t('scan.camera')),
                        )
                      : SizedBox(
                          height: 120,
                          child: FilledButton(
                            key: const Key('scan.big'),
                            style: FilledButton.styleFrom(
                              shape: const RoundedRectangleBorder(
                                borderRadius: BorderRadius.all(Radius.circular(StowSizes.radiusCard)),
                              ),
                            ),
                            onPressed: _busy ? null : () => scanWithCamera(context, want),
                            child: Column(
                              mainAxisSize: MainAxisSize.min,
                              children: [
                                const Icon(Icons.qr_code_scanner, size: 48),
                                const SizedBox(height: 8),
                                Text(t('connect.scan_btn')),
                              ],
                            ),
                          ),
                        ),
                ),
                const SizedBox(height: 16),
                Row(
                  children: [
                    Expanded(child: Divider(color: c.disabled)),
                    ConstrainedBox(
                      // a long text wraps instead of pushing the lines off the screen
                      constraints: const BoxConstraints(maxWidth: 240),
                      child: Padding(
                        padding: const EdgeInsets.symmetric(horizontal: 12),
                        child: Text(
                          t('connect.or_manual'),
                          textAlign: TextAlign.center,
                          style: TextStyle(
                            fontSize: 15,
                            fontWeight: FontWeight.w600,
                            color: Theme.of(context).colorScheme.onSurfaceVariant,
                          ),
                        ),
                      ),
                    ),
                    Expanded(child: Divider(color: c.disabled)),
                  ],
                ),
                const SizedBox(height: 16),
                TextField(
                  key: const Key('connect.server'),
                  controller: _server,
                  keyboardType: TextInputType.url,
                  style: const TextStyle(fontFamily: kStowMono, fontSize: 17),
                  decoration: InputDecoration(labelText: t('connect.server'), hintText: 'https://wms.example.com'),
                ),
                // token and PIN travel in plain text over http — say so before connecting
                ValueListenableBuilder<TextEditingValue>(
                  valueListenable: _server,
                  builder: (context, v, _) => v.text.trim().isNotEmpty &&
                          ApiClient.normalizeBaseUrl(v.text).startsWith('http://')
                      ? Padding(
                          padding: const EdgeInsets.only(top: 8),
                          child: Row(
                            key: const Key('connect.insecure'),
                            children: [
                              Icon(Icons.lock_open, color: c.onErrorContainer),
                              const SizedBox(width: 8),
                              Expanded(
                                child: Text(
                                  t('connect.insecure'),
                                  style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: c.onErrorContainer),
                                ),
                              ),
                            ],
                          ),
                        )
                      : const SizedBox.shrink(),
                ),
                const SizedBox(height: 14),
                TextField(
                  key: const Key('connect.token'),
                  controller: _token,
                  style: const TextStyle(fontFamily: kStowMono, fontSize: 17),
                  decoration: InputDecoration(labelText: t('connect.token')),
                  onSubmitted: (_) => _connect(),
                ),
                const SizedBox(height: 16),
                SizedBox(
                  height: 60,
                  child: OutlinedButton.icon(
                    key: const Key('connect.button'),
                    onPressed: _busy ? null : _connect,
                    icon: _busy
                        ? const SizedBox(width: 20, height: 20, child: CircularProgressIndicator(strokeWidth: 2))
                        : const Icon(Icons.link),
                    label: Text(t('connect.button'), style: const TextStyle(fontSize: 19, fontWeight: FontWeight.w700)),
                  ),
                ),
                const SizedBox(height: 24),
                TextButton.icon(
                  key: const Key('connect.scantest'),
                  onPressed: _busy
                      ? null
                      : () => Navigator.push(context, MaterialPageRoute(builder: (_) => const ScanTestScreen())),
                  icon: const Icon(Icons.barcode_reader),
                  label: Text(t('scantest.open'), style: const TextStyle(fontSize: 17)),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

/// A code that is not a connection code: what was read and by which input. On a new device this is the
/// scanner check — the built-in scanner must say "built-in scanner", otherwise its profile is not active.
class _ReadCard extends StatelessWidget {
  const _ReadCard({required this.scan});

  final Scan scan;

  @override
  Widget build(BuildContext context) {
    final t = App.of(context).t;
    final type = scan.type?.replaceFirst(RegExp(r'^LABEL-TYPE-'), '');
    return Card(
      key: const Key('connect.read'),
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(t('connect.bad_link'), style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w700)),
            const SizedBox(height: 6),
            Text(
              t('connect.read', {'source': t('scan.src.${scan.source.name}')}),
              style: const TextStyle(fontSize: 15),
            ),
            Text(
              type == null || type.isEmpty ? scan.code : '${scan.code}  ·  $type',
              style: const TextStyle(fontFamily: kStowMono, fontSize: 17),
            ),
          ],
        ),
      ),
    );
  }
}
