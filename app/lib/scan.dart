import 'dart:async';

import 'package:flutter/services.dart';
import 'package:flutter/widgets.dart';

import 'ui_log.dart';

/// Where a scanned code came from. The work screens treat all of them the same, only a code typed by hand
/// is reported to the server as manual entry.
enum ScanSource { device, keyboard, camera, manual }

class Scan {
  const Scan(this.code, this.source, [this.type]);

  final String code;
  final ScanSource source;
  final String? type; // symbology from the scanner, if it says

  bool get manual => source == ScanSource.manual;

  @override
  String toString() => 'Scan($code, ${source.name})';
}

/// A key of the device's keypad pressed by hand (not a scanner typing a code): a character, Enter, ESC or
/// backspace. Work screens use them for the quantity, the main button and one step back.
class PadKey {
  const PadKey._(this.kind, [this.char]);
  const PadKey.char(String c) : this._(PadKind.char, c);

  static const enter = PadKey._(PadKind.enter);
  static const escape = PadKey._(PadKind.escape);
  static const backspace = PadKey._(PadKind.backspace);

  final PadKind kind;
  final String? char;

  bool get isDigit => char != null && RegExp(r'^[0-9.,]$').hasMatch(char!);

  @override
  String toString() => char ?? kind.name;
}

enum PadKind { char, enter, escape, backspace }

final _aim = RegExp(r'^\][A-Za-z][0-9A-Za-z]');
final _control = RegExp(r'[\x00-\x1f\x7f]');

/// A scanner may send a symbology identifier (]E0, ]C1, ]d2) and control characters (GS, CR, LF) around the
/// code; the screens and the server compare only the code itself. The server cleans the same way.
String cleanScan(String raw) => raw.replaceAll(_control, '').trim().replaceFirst(_aim, '').trim();

/// One input for every scan: the built-in scanner (DataWedge intent), a scanner acting as a keyboard
/// (bluetooth or keyboard wedge), the camera and a code typed by hand. Screens listen to [scans].
class ScanHub {
  final _c = StreamController<Scan>.broadcast();
  final _k = StreamController<PadKey>.broadcast();
  StreamSubscription<dynamic>? _device;
  KeyboardWedge? _keyboard;

  Stream<Scan> get scans => _c.stream;

  /// Keys pressed by hand while no text field has the focus.
  Stream<PadKey> get keys => _k.stream;

  void key(PadKey k) {
    uiLog.key('$k');
    _k.add(k);
  }

  KeyboardWedge _wedge() => KeyboardWedge((code) => add(Scan(code, ScanSource.keyboard)), onKey: key);

  /// The device has a scanner (built-in, or a keyboard/bluetooth one that has already scanned). Without it the
  /// camera is the scanner and the work screens show a big scan button.
  final hasScanner = ValueNotifier<bool>(false);

  /// What the built-in scanner's DataWedge answered (null = no answer: not a Zebra, or not yet).
  final dataWedge = ValueNotifier<DataWedgeStatus?>(null);

  /// Asks the Android side for the DataWedge answer; without the platform channel (tests) nothing changes.
  Future<void> refreshDataWedge() async {
    try {
      final m = await const MethodChannel('org.stowmesh.scanner/device').invokeMapMethod<String, Object?>('dataWedge');
      if (m != null) dataWedge.value = DataWedgeStatus.fromMap(m);
    } on Object {
      // not Android or no DataWedge
    }
  }

  void add(Scan s) {
    final code = cleanScan(s.code);
    if (code.isEmpty) return;
    if (s.source == ScanSource.device || s.source == ScanSource.keyboard) hasScanner.value = true;
    uiLog.scan(code, s.source.name, s.type);
    _c.add(Scan(code, s.source, s.type));
  }

  /// Built-in scanner and keyboard scanner; call once when the app starts on a device.
  void start() {
    const MethodChannel('org.stowmesh.scanner/device').invokeMethod<bool>('hasScanner').then(
      (v) => hasScanner.value = hasScanner.value || (v ?? false),
      onError: (_) {},
    );
    _keyboard ??= _wedge()..attach();
    _device ??= const EventChannel('org.stowmesh.scanner/scan').receiveBroadcastStream().listen(
      (e) {
        if (e is Map) add(Scan('${e['data']}', ScanSource.device, e['type'] as String?));
      },
      onError: (_) {},
    );
  }

  /// Keyboard scanner only (tests: no platform channel).
  void startKeyboard() => _keyboard ??= _wedge()..attach();

  void dispose() {
    _keyboard?.detach();
    _device?.cancel();
    hasScanner.dispose();
    dataWedge.dispose();
    _c.close();
    _k.close();
  }
}

/// DataWedge version and the result of creating the app's scanner profile. A managed device may refuse the
/// profile (codes such as APP_ALREADY_ASSOCIATED); then scans do not reach the app as intents.
class DataWedgeStatus {
  const DataWedgeStatus({this.version, this.profile, this.codes = const []});

  factory DataWedgeStatus.fromMap(Map<String, Object?> m) => DataWedgeStatus(
        version: m['version'] as String?,
        profile: m['profile'] as String?,
        codes: [for (final c in (m['codes'] as List?) ?? const []) '$c'],
      );

  final String? version;
  final String? profile; // SUCCESS, FAILURE or null (no answer)
  final List<String> codes;

  bool get ok => profile == 'SUCCESS';
}

/// Text field that is not meant for codes (e.g. a quantity): a keyboard scanner still reaches the [ScanHub]
/// while it has focus. Keys typed by hand reach the field a moment later (after [KeyboardWedge.typed]).
class ScanThrough extends StatelessWidget {
  const ScanThrough({super.key, required this.controller, required this.child});

  final TextEditingController controller;
  final Widget child;

  @override
  Widget build(BuildContext context) => child;
}

/// Scanner that types the code as keys and ends it with Enter, and the device's own keypad. Keys are held for
/// a moment: a fast run ending with Enter is a scan; keys with a pause after them were typed by hand. Without a
/// focused text field the hand-typed keys (and Enter, ESC, backspace) go to [onKey], so the screen can use
/// them. A field for typing a code (connect, login, code by hand) gets the keys as usual. A [ScanThrough]
/// field gets the hand-typed keys written in.
///
/// Review v16 A5: a digit and Enter pressed almost at once (gloves) are a quantity and a confirm, not a scan —
/// no code is shorter than [minScan]; a scanner whose keys stop for a moment inside the code (busy Android,
/// weak Bluetooth) is still one scan — a run of [minScan]+ keys faster than [scanGap] apart is never typed by
/// hand, it waits up to [hiccup] for the rest, and without an Enter at the end it is a scan too.
class KeyboardWedge {
  KeyboardWedge(this.onCode,
      {this.onKey,
      this.typed = const Duration(milliseconds: 80),
      this.scanGap = const Duration(milliseconds: 30),
      this.hiccup = const Duration(milliseconds: 500)});

  static const minScan = 4;

  final void Function(String code) onCode;
  final void Function(PadKey key)? onKey;
  final Duration typed; // no next key within this time = typed by hand
  final Duration scanGap; // keys of a scanner come closer than this
  final Duration hiccup; // a scanner run may stop this long inside the code
  final _buf = StringBuffer();
  Timer? _flush;
  Timer? _gap;
  bool _gapPassed = false; // no key for [scanGap] since the last one
  bool _fastRun = true; // every key of [_buf] came within [scanGap] of the one before
  bool _holding = false; // a fast run stopped: waiting for the rest of the code
  TextEditingController? _held; // field the held keys belong to (null = the keypad, no field)

  void attach() => HardwareKeyboard.instance.addHandler(_onKey);

  void detach() {
    HardwareKeyboard.instance.removeHandler(_onKey);
    _flush?.cancel();
    _gap?.cancel();
  }

  /// null = no text field, a controller = ScanThrough field, otherwise a field for typing.
  static (bool, TextEditingController?) _focus() {
    final ctx = FocusManager.instance.primaryFocus?.context;
    if (ctx == null || (ctx.widget is! EditableText && ctx.findAncestorWidgetOfExactType<EditableText>() == null)) {
      return (false, null);
    }
    return (true, ctx.findAncestorWidgetOfExactType<ScanThrough>()?.controller);
  }

  void _reset() {
    _flush?.cancel();
    _buf.clear();
    _held = null;
    _fastRun = true;
    _holding = false;
  }

  /// A key of a code: held until it is clear whether a scanner or a hand typed it.
  void _hold(String ch, TextEditingController? field) {
    if (_buf.isNotEmpty && _gapPassed && !_holding) _fastRun = false;
    _holding = false;
    _buf.write(ch);
    _held = field;
    _gapPassed = false;
    _gap?.cancel();
    _gap = Timer(scanGap, () => _gapPassed = true);
    _flush?.cancel();
    _flush = Timer(typed, _settle);
  }

  /// No key for [typed]: a hand typed the keys, unless they came as fast as a scanner (then the rest may follow).
  void _settle() {
    if (_fastRun && _buf.length >= minScan) {
      _holding = true;
      _flush = Timer(hiccup - typed, _code); // no Enter after a scanner run: the code is complete
      return;
    }
    _type();
  }

  /// The held keys are a scanned code.
  void _code() {
    final code = _buf.toString();
    _reset();
    if (code.isNotEmpty) onCode(code);
  }

  /// Enter after held keys: a scan, unless they are few and the Enter came after a pause no scanner makes (a digit
  /// typed and Enter right after it).
  bool get _isCode => _holding || _buf.length >= minScan || (_fastRun && !_gapPassed);

  /// Writes the held keys into the field at the cursor, or gives them to [onKey] (they were typed by hand).
  void _type() {
    if (_holding) return _code();
    final c = _held;
    final text = _buf.toString();
    _reset();
    if (text.isEmpty) return;
    if (c == null) {
      for (final ch in text.split('')) {
        onKey?.call(PadKey.char(ch));
      }
      return;
    }
    final v = c.value;
    final sel = v.selection.isValid ? v.selection : TextSelection.collapsed(offset: v.text.length);
    c.value = TextEditingValue(
      text: v.text.replaceRange(sel.start, sel.end, text),
      selection: TextSelection.collapsed(offset: sel.start + text.length),
    );
  }

  bool _onKey(KeyEvent e) {
    if (e is KeyUpEvent) return false;
    final (field, through) = _focus();
    if (field && through == null) return false;
    if (through != null) return _onKeyThrough(e, through);
    if (_held != null) _type();
    final key = e.logicalKey;
    final enter = key == LogicalKeyboardKey.enter || key == LogicalKeyboardKey.numpadEnter;
    // a key held down: Enter or ESC counts once (a held Enter must not confirm and then answer the question too)
    if (e is KeyRepeatEvent && key != LogicalKeyboardKey.backspace) return onKey != null;
    if (enter || key == LogicalKeyboardKey.tab) {
      if (_buf.isNotEmpty) {
        if (_isCode || onKey == null) {
          _code();
          return true;
        }
        _type();
      }
      if (!enter || onKey == null) return false;
      onKey!(PadKey.enter);
      return true;
    }
    if (onKey != null && key == LogicalKeyboardKey.escape) {
      _type();
      onKey!(PadKey.escape);
      return true;
    }
    if (onKey != null && key == LogicalKeyboardKey.backspace) {
      _type();
      onKey!(PadKey.backspace);
      return true;
    }
    final ch = e.character;
    if (ch != null && ch.isNotEmpty && ch.codeUnitAt(0) >= 0x20) {
      _hold(ch, null);
      return true;
    }
    return false;
  }

  bool _onKeyThrough(KeyEvent e, TextEditingController field) {
    if (_held != null && _held != field) _type();
    final key = e.logicalKey;
    final enter = key == LogicalKeyboardKey.enter || key == LogicalKeyboardKey.numpadEnter;
    if (enter && _buf.isNotEmpty && !_isCode) _type(); // a digit and Enter right after it
    if (enter && _buf.isEmpty && onKey != null) {
      // Enter typed in a quantity field is the screen's main button, like without the field (review v16 A2);
      // held down it counts once
      if (e is! KeyRepeatEvent) onKey!(PadKey.enter);
      return true;
    }
    if (enter || key == LogicalKeyboardKey.tab) {
      if (_buf.isEmpty) return false;
      _code();
      return true;
    }
    final ch = e.character;
    if (ch == null || ch.isEmpty || ch.codeUnitAt(0) < 0x20) {
      _type(); // e.g. backspace: first the held keys, then the key itself in the field
      return false;
    }
    _hold(ch, field);
    return true;
  }
}
