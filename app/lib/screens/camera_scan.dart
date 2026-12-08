import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:mobile_scanner/mobile_scanner.dart';

import '../app_scope.dart';
import '../scan.dart';
import '../theme/stow_theme.dart';
import '../widgets/scan_bar.dart';
import '../widgets/stow_ui.dart';
import '../theme/activity.dart';

/// Of the codes in one camera frame, the one nearest the middle of the picture (where the aim mark is).
/// [image] is the size of the analysed picture; unknown size = the first code.
Barcode? nearestToCenter(List<Barcode> codes, Size image) {
  Barcode? best;
  var bestDist = double.infinity;
  final mid = Offset(image.width / 2, image.height / 2);
  for (final b in codes) {
    if ((b.rawValue ?? '').trim().isEmpty) continue;
    if (image.isEmpty || b.corners.isEmpty) return best ?? b;
    final c = b.corners.reduce((a, o) => a + o) / b.corners.length.toDouble();
    final d = (c - mid).distanceSquared;
    if (d < bestDist) {
      bestDist = d;
      best = b;
    }
  }
  return best;
}

/// Camera as a scanner (phones without a built-in scanner, or a broken one). The live picture shows which code
/// is aimed at (the one nearest the middle); the person confirms it with the big button. [want] = what the
/// screen asks for, shown as a coloured pill on top.
class CameraScanScreen extends StatefulWidget {
  const CameraScanScreen({super.key, this.want});

  final ScanBar? want;

  @override
  State<CameraScanScreen> createState() => _CameraScanScreenState();
}

class _CameraScanScreenState extends State<CameraScanScreen> {
  static const _stale = Duration(milliseconds: 700); // code out of sight for this long = nothing aimed at

  final _controller = MobileScannerController(detectionSpeed: DetectionSpeed.normal);
  Barcode? _aimed;
  Size _image = Size.zero;
  DateTime _seen = DateTime.fromMillisecondsSinceEpoch(0);
  Timer? _tick;
  bool _torch = false;

  @override
  void initState() {
    super.initState();
    _tick = Timer.periodic(const Duration(milliseconds: 250), (_) {
      if (_aimed != null && DateTime.now().difference(_seen) > _stale) setState(() => _aimed = null);
    });
  }

  @override
  void dispose() {
    _tick?.cancel();
    _controller.dispose();
    super.dispose();
  }

  void _onDetect(BarcodeCapture capture) {
    final b = nearestToCenter(capture.barcodes, capture.size);
    if (b == null) return;
    _seen = DateTime.now();
    setState(() {
      _aimed = b;
      _image = capture.size;
    });
  }

  @override
  Widget build(BuildContext context) {
    final t = App.of(context).t;
    final c = context.stowColors;
    final code = _aimed?.rawValue?.trim();
    final want = widget.want;
    final wantText = want?.target ?? (want?.title?.isNotEmpty == true ? want!.title : null);
    return Scaffold(
      backgroundColor: Colors.black,
      extendBodyBehindAppBar: true,
      appBar: AppBar(
        backgroundColor: Colors.transparent,
        foregroundColor: Colors.white,
        iconTheme: const IconThemeData(color: Colors.white, size: 28),
        centerTitle: true,
        title: want == null
            ? Text(t('scan.camera'), style: const TextStyle(color: Colors.white))
            : Container(
                padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
                decoration: BoxDecoration(color: c.scanFill(want.kind), borderRadius: BorderRadius.circular(24)),
                child: Row(mainAxisSize: MainAxisSize.min, children: [
                  Icon(want.icon ?? scanIcon(want.kind), size: 22, color: c.onScanFill(want.kind)),
                  const SizedBox(width: 8),
                  Flexible(
                    child: Text(wantText ?? want.prompt,
                        overflow: TextOverflow.ellipsis,
                        style: want.target != null
                            ? monoStyle(context, 17, c.onScanFill(want.kind))
                            : TextStyle(fontSize: 15, fontWeight: FontWeight.w800, color: c.onScanFill(want.kind))),
                  ),
                ]),
              ),
        actions: [
          Padding(
            padding: const EdgeInsets.only(right: 8),
            child: IconButton(
              tooltip: t('scan.torch'),
              style: IconButton.styleFrom(
                backgroundColor: _torch ? c.quarantine : Colors.black38,
                foregroundColor: _torch ? c.onQuarantine : Colors.white,
              ),
              icon: Icon(_torch ? Icons.flashlight_on : Icons.flashlight_on_outlined),
              onPressed: () {
                _controller.toggleTorch();
                setState(() => _torch = !_torch);
              },
            ),
          ),
        ],
      ),
      body: Stack(fit: StackFit.expand, children: [
        MobileScanner(controller: _controller, onDetect: _onDetect),
        IgnorePointer(child: CustomPaint(painter: _AimPainter(_aimed?.corners ?? const [], _image))),
      ]),
      bottomNavigationBar: Container(
        decoration: const BoxDecoration(
          color: Color(0xFF0B0F0D),
          borderRadius: BorderRadius.vertical(top: Radius.circular(24)),
        ),
        child: SafeArea(
          top: false,
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
              Row(mainAxisAlignment: MainAxisAlignment.center, children: [
                if (code != null) ...[
                  const Icon(Icons.check_circle, size: 26, color: Color(0xFF2BD96B)),
                  const SizedBox(width: 8),
                  Text(t('scan.under_cross'), style: const TextStyle(fontSize: 18, color: Colors.white)),
                  const SizedBox(width: 8),
                ],
                Flexible(
                  child: Text(
                    code ?? t('scan.aim'),
                    key: const Key('scan.camera.code'),
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: code == null
                        ? const TextStyle(fontSize: 18, color: Colors.white)
                        : monoStyle(context, 22, Colors.white),
                  ),
                ),
              ]),
              const SizedBox(height: 14),
              FilledButton.icon(
                key: const Key('scan.camera.take'),
                style: FilledButton.styleFrom(
                  backgroundColor: const Color(0xFFF2F5F1),
                  foregroundColor: const Color(0xFF0B0F0D),
                  disabledBackgroundColor: Colors.white24,
                  disabledForegroundColor: Colors.white54,
                ),
                onPressed: code == null ? null : () => Navigator.pop(context, code),
                icon: const Icon(Icons.check),
                label: Text(t('scan.take').toUpperCase()),
              ),
            ]),
          ),
        ),
      ),
    );
  }
}

/// Aim mark in the middle of the picture and the outline of the aimed code. The preview fills the screen
/// (BoxFit.cover), so the picture is scaled to cover it and cut equally on both sides.
class _AimPainter extends CustomPainter {
  _AimPainter(this.corners, this.image);

  final List<Offset> corners;
  final Size image;

  @override
  void paint(Canvas canvas, Size size) {
    final mid = size.center(Offset.zero);
    final mark = Paint()
      ..color = Colors.white
      ..strokeWidth = 3
      ..style = PaintingStyle.stroke;
    canvas.drawLine(mid - const Offset(24, 0), mid + const Offset(24, 0), mark);
    canvas.drawLine(mid - const Offset(0, 24), mid + const Offset(0, 24), mark);
    if (corners.length < 3 || image.isEmpty) return;
    final s = math.max(size.width / image.width, size.height / image.height);
    final dx = (size.width - image.width * s) / 2, dy = (size.height - image.height * s) / 2;
    final path = Path()..addPolygon([for (final c in corners) Offset(c.dx * s + dx, c.dy * s + dy)], true);
    canvas.drawPath(
        path,
        Paint()
          ..color = Colors.greenAccent
          ..strokeWidth = 4
          ..style = PaintingStyle.stroke);
  }

  @override
  bool shouldRepaint(_AimPainter old) => old.corners != corners || old.image != image;
}

/// Opens the camera; the confirmed code goes to the scan input like any other scan.
Future<void> scanWithCamera(BuildContext context, [ScanBar? want]) async {
  final scanner = App.of(context).scanner;
  final code =
      await Navigator.push<String>(context, stowRoute(context, (_) => CameraScanScreen(want: want)));
  if (code != null) scanner.add(Scan(code, ScanSource.camera));
}
