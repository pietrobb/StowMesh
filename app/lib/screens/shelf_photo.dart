import 'dart:io';

import 'package:flutter/material.dart';
import 'package:image_picker/image_picker.dart';
import 'package:mobile_scanner/mobile_scanner.dart';

import '../app_scope.dart';
import '../theme/stow_theme.dart';

/// Takes a photo (camera, or [gallery]); null = cancelled.
typedef TakePhoto = Future<String?> Function({required bool gallery});

/// Reads every code in the photo at [path]; returns them with the photo's size (for drawing the frames).
typedef ReadPhoto = Future<(List<Barcode>, Size)> Function(String path);

/// Tests replace the camera and the decoder.
TakePhoto takePhoto = _takePhoto;
ReadPhoto readPhoto = _readPhoto;

Future<String?> _takePhoto({required bool gallery}) async {
  // full resolution on purpose: live preview frames are too coarse for small labels across a whole shelf
  final f = await ImagePicker().pickImage(
    source: gallery ? ImageSource.gallery : ImageSource.camera,
    requestFullMetadata: false,
  );
  return f?.path;
}

Future<(List<Barcode>, Size)> _readPhoto(String path) async {
  final controller = MobileScannerController(autoStart: false);
  try {
    final capture = await controller.analyzeImage(path, formats: const [BarcodeFormat.all]);
    final image = await decodeImageFromList(await File(path).readAsBytes());
    final size = Size(image.width.toDouble(), image.height.toDouble());
    image.dispose();
    return (capture?.barcodes ?? const <Barcode>[], size);
  } finally {
    controller.dispose();
  }
}

/// Whole shelf from ONE photo at the camera's full resolution: every code in it is read at once and framed on
/// the photo, so the worker sees which labels were read and which were not. "Use" returns the codes.
class ShelfPhotoScreen extends StatefulWidget {
  const ShelfPhotoScreen({super.key});

  @override
  State<ShelfPhotoScreen> createState() => _ShelfPhotoScreenState();
}

class _ShelfPhotoScreenState extends State<ShelfPhotoScreen> {
  String? _path;
  List<Barcode> _codes = const [];
  Size _size = Size.zero;
  bool _reading = false;
  String? _error;

  Set<String> get _values => {
        for (final b in _codes)
          if ((b.rawValue ?? '').trim().isNotEmpty) b.rawValue!.trim(),
      };

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => _shoot(gallery: false));
  }

  Future<void> _shoot({required bool gallery}) async {
    final path = await takePhoto(gallery: gallery);
    if (!mounted) return;
    if (path == null) {
      if (_path == null) Navigator.pop(context);
      return;
    }
    setState(() {
      _path = path;
      _codes = const [];
      _reading = true;
      _error = null;
    });
    try {
      final (codes, size) = await readPhoto(path);
      if (!mounted) return;
      setState(() {
        _codes = codes;
        _size = size;
      });
    } catch (e) {
      if (mounted) setState(() => _error = '$e');
    } finally {
      if (mounted) setState(() => _reading = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final t = App.of(context).t;
    final theme = Theme.of(context);
    final n = _values.length;
    return Scaffold(
      appBar: AppBar(
        title: Text(t('shelf.camera')),
        actions: [
          if (_path != null && !_reading)
            Padding(
              padding: const EdgeInsets.only(right: 16),
              child: Column(mainAxisAlignment: MainAxisAlignment.center, crossAxisAlignment: CrossAxisAlignment.end, children: [
                Text('$n', style: TextStyle(fontSize: 24, fontWeight: FontWeight.w900, color: context.stowColors.done)),
                Text(t('shelf.read'), style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: theme.colorScheme.onSurfaceVariant)),
              ]),
            ),
        ],
        bottom: PreferredSize(
          preferredSize: const Size.fromHeight(StowSizes.progressBar),
          child: _reading ? const LinearProgressIndicator() : const SizedBox(height: StowSizes.progressBar),
        ),
      ),
      body: Column(
        children: [
          Expanded(
            child: ColoredBox(
              color: Colors.black,
              child: _path == null || _size.isEmpty
                  ? const SizedBox.expand()
                  : FittedBox(
                      child: SizedBox(
                        width: _size.width,
                        height: _size.height,
                        child: Stack(fit: StackFit.expand, children: [
                          Image.file(File(_path!), fit: BoxFit.fill, errorBuilder: (_, _, _) => const SizedBox()),
                          CustomPaint(painter: _Frames(_codes, _size)),
                        ]),
                      ),
                    ),
            ),
          ),
          if (!_reading && (_error != null || _path != null))
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 12, 16, 12),
              child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Icon(_error == null ? Icons.center_focus_weak : Icons.error, color: _error == null ? null : theme.colorScheme.error),
                const SizedBox(width: 10),
                Expanded(
                  child: Text(
                    _error ?? '${t('shelf.codes', {'n': n})}\n${t('shelf.photo_hint')}',
                    key: const Key('shelf.photo_status'),
                    style: _error == null
                        ? const TextStyle(fontSize: 16, height: 1.4)
                        : TextStyle(fontSize: 16, color: theme.colorScheme.error),
                  ),
                ),
              ]),
            ),
        ],
      ),
      bottomNavigationBar: Material(
        color: theme.colorScheme.surfaceContainerLowest,
        child: SafeArea(
          top: false,
          child: Padding(
            padding: const EdgeInsets.fromLTRB(16, 12, 16, 16),
            child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
              Row(children: [
                Expanded(
                  child: OutlinedButton.icon(
                    key: const Key('shelf.retake'),
                    icon: const Icon(Icons.photo_camera_outlined),
                    onPressed: _reading ? null : () => _shoot(gallery: false),
                    label: Text(t('shelf.photo_retake')),
                  ),
                ),
                const SizedBox(width: StowSizes.gapSecondary),
                Expanded(
                  child: OutlinedButton.icon(
                    key: const Key('shelf.gallery'),
                    icon: const Icon(Icons.photo_library_outlined),
                    onPressed: _reading ? null : () => _shoot(gallery: true),
                    label: Text(t('shelf.gallery_short')),
                  ),
                ),
              ]),
              const SizedBox(height: StowSizes.gapPrimary),
              FilledButton.icon(
                key: const Key('shelf.use'),
                onPressed: _reading || n == 0 ? null : () => Navigator.pop(context, _values),
                icon: const Icon(Icons.check),
                label: Text(t('shelf.photo_use', {'n': n}).toUpperCase()),
              ),
            ]),
          ),
        ),
      ),
    );
  }
}

/// Green frame around every code read; drawn in photo pixels (the whole stack is scaled by FittedBox).
class _Frames extends CustomPainter {
  _Frames(this.codes, this.image);

  final List<Barcode> codes;
  final Size image;

  @override
  void paint(Canvas canvas, Size size) {
    final paint = Paint()
      ..color = Colors.greenAccent
      ..style = PaintingStyle.stroke
      ..strokeWidth = image.shortestSide / 120;
    for (final b in codes) {
      if (b.corners.length < 3) continue;
      canvas.drawPath(Path()..addPolygon(b.corners, true), paint);
    }
  }

  @override
  bool shouldRepaint(_Frames old) => old.codes != codes || old.image != image;
}
