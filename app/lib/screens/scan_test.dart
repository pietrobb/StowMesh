import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../app_scope.dart';
import '../scan.dart';
import '../strings.dart';
import '../theme/stow_theme.dart';
import '../widgets/scan_bar.dart';
import '../widgets/stow_ui.dart';

/// Plain-text result of a scanner test, oldest scan first, to paste into a message.
/// A connection code carries the device token, so only its start is kept.
String scanReport(T t, String? dataWedge, List<(Scan, DateTime)> newestFirst) {
  String two(int n) => n.toString().padLeft(2, '0');
  final lines = [
    t('scantest.title'),
    ?dataWedge,
    for (final (scan, at) in newestFirst.reversed)
      [
        '${two(at.hour)}:${two(at.minute)}:${two(at.second)}',
        scan.code.startsWith('stowmesh://') ? 'stowmesh://… (${t('scantest.hidden')})' : scan.code,
        '(${scan.code.length})',
        if (scan.type case final type? when type.isNotEmpty) type.replaceFirst(RegExp(r'^LABEL-TYPE-'), ''),
        t('scan.src.${scan.source.name}'),
      ].join('  '),
  ];
  return lines.join('\n');
}

/// Scanner check without a server: every scan is listed with its symbology and the input it came from.
/// Nothing is sent anywhere and nothing is kept after leaving the screen.
class ScanTestScreen extends StatefulWidget {
  const ScanTestScreen({super.key});

  @override
  State<ScanTestScreen> createState() => _ScanTestScreenState();
}

class _ScanTestScreenState extends State<ScanTestScreen> with ScanListener {
  final _scans = <(Scan, DateTime)>[];

  bool _asked = false;

  @override
  void onScan(Scan scan) => setState(() => _scans.insert(0, (scan, DateTime.now())));

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (!_asked) {
      _asked = true;
      App.of(context).scanner.refreshDataWedge();
    }
  }

  @override
  Widget build(BuildContext context) {
    final t = App.of(context).t;
    return _work(
      t,
      ValueListenableBuilder<DataWedgeStatus?>(
        valueListenable: App.of(context).scanner.dataWedge,
        builder: (context, dw, _) => dw == null ? const SizedBox.shrink() : _dataWedgeLine(t, dw),
      ),
    );
  }

  Widget _dataWedgeLine(T t, DataWedgeStatus dw) {
    return Material(
      color: dw.ok ? null : Theme.of(context).colorScheme.errorContainer,
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
        child: Text(
          _dwText(t, dw),
          key: const Key('scantest.datawedge'),
          style: const TextStyle(fontSize: 15),
        ),
      ),
    );
  }

  Future<void> _copy(T t) async {
    final scanner = App.of(context).scanner;
    final messenger = ScaffoldMessenger.of(context);
    final dw = scanner.dataWedge.value;
    await Clipboard.setData(ClipboardData(text: scanReport(t, dw == null ? null : _dwText(t, dw), _scans)));
    messenger.showSnackBar(SnackBar(content: Text(t('scantest.copied'))));
  }

  String _dwText(T t, DataWedgeStatus dw) {
    final profile = switch (dw.profile) {
      'SUCCESS' => t('scantest.dw.ok'),
      null => t('scantest.dw.none'),
      _ => t('scantest.dw.fail', {'codes': dw.codes.isEmpty ? dw.profile : dw.codes.join(', ')}),
    };
    return 'DataWedge ${dw.version ?? '?'}  ·  $profile';
  }

  Widget _work(T t, Widget dataWedge) {
    return WorkScaffold(
      title: t('scantest.title'),
      progress: Text('${_scans.length}',
          key: const Key('scantest.count'), style: const TextStyle(fontFamily: kStowMono, fontSize: 21)),
      scanBar: ScanBar(prompt: t('scantest.scan'), title: t('scantest.scan'), hint: t('scantest.hint')),
      secondary: [
        OutlinedButton.icon(
          key: const Key('scantest.clear'),
          onPressed: _scans.isEmpty ? null : () => setState(_scans.clear),
          icon: const Icon(Icons.delete_outline),
          label: Text(t('scantest.clear')),
        ),
        OutlinedButton.icon(
          key: const Key('scantest.copy'),
          onPressed: _scans.isEmpty ? null : () => _copy(t),
          icon: const Icon(Icons.copy),
          label: Text(t('scantest.copy')),
        ),
      ],
      body: Column(children: [dataWedge, Expanded(child: _list(t))]),
    );
  }

  Widget _list(T t) {
    return _scans.isEmpty
          ? Center(
              child: Padding(
                padding: const EdgeInsets.all(24),
                child: Text(t('scantest.empty'), textAlign: TextAlign.center, style: const TextStyle(fontSize: 18)),
              ),
            )
          : ListView.separated(
              key: const Key('scantest.list'),
              itemCount: _scans.length,
              separatorBuilder: (_, _) => const Divider(height: 1),
              itemBuilder: (context, i) {
                final (scan, at) = _scans[i];
                final type = scan.type?.replaceFirst(RegExp(r'^LABEL-TYPE-'), '');
                final time = '${at.hour.toString().padLeft(2, '0')}:${at.minute.toString().padLeft(2, '0')}:'
                    '${at.second.toString().padLeft(2, '0')}';
                return ListTile(
                  title: Text(scan.code,
                      style: const TextStyle(fontFamily: kStowMono, fontSize: 20, fontWeight: FontWeight.w700)),
                  subtitle: Text(
                    [if (type != null && type.isNotEmpty) type, t('scan.src.${scan.source.name}'), time].join('  ·  '),
                    style: const TextStyle(fontSize: 15),
                  ),
                  trailing: Text('${scan.code.length}', style: const TextStyle(fontFamily: kStowMono, fontSize: 15)),
                );
              },
            );
  }
}
