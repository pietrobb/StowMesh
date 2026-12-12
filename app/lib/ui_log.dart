import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math';

import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';
import 'package:path_provider/path_provider.dart';

import 'api.dart';
import 'session.dart';

/// The one record of this app run: the API client, the scanner input, error texts and the screens write here.
final uiLog = UiLog();

/// Record of how the app is used: screens, taps, scans, back, messages shown and every server call with its time.
/// It shows where the work gets stuck (long pauses, wrong scans, going back, slow answers) and lets the work be
/// replayed. Events wait in a file on the device and go to the server in batches — right after another server call
/// (the connection is open anyway), at the latest every [period] and when the app goes to the background.
/// The server decides: without its consent (`ui_events` in /v1/auth/me) nothing is sent, and when it says no, the
/// waiting events are deleted and nothing more is recorded. PIN and connect codes are never recorded.
class UiLog with WidgetsBindingObserver {
  UiLog({DateTime Function()? clock, Random? random})
    : _clock = clock ?? DateTime.now,
      run = _hex(random ?? Random.secure(), 16);

  static String _hex(Random r, int n) => [for (var i = 0; i < n; i++) r.nextInt(16).toRadixString(16)].join();

  final DateTime Function() _clock;

  /// This app run; with [_seq] the server writes every event once even when a batch is sent again.
  final String run;
  int _seq = 0;

  /// Session of the logged-in person (null = nobody); the server gives the events to the person by it.
  int? sessionId;

  /// null = the server has not said yet (events are kept, not sent), true = send, false = do not record.
  bool? enabled;

  /// Sends one batch; null = not connected. Set by [Session].
  Future<Map<String, dynamic>?> Function(Map<String, Object?> body)? sender;

  final queue = <Map<String, Object?>>[];
  static const maxQueue = 20000; // a week without network on a busy reader; older events are dropped
  static const batch = 300;
  static const gap = Duration(seconds: 2); // at least this long between two batches
  static const period = Duration(seconds: 60);
  // codes scanned here carry the device token (connect) or the personal card (login)
  static const _secret = {'ConnectScreen', 'LoginScreen'};

  Store? _store;
  File? _file;
  Future<void> _io = Future.value();
  bool _sending = false;
  DateTime _last = DateTime.fromMillisecondsSinceEpoch(0);
  Timer? _soon, _tick;
  String? _screen;
  final _down = <int, (Offset, DateTime, Map<String, Object?>?, int)>{}; // finger -> where, when, what, fingers

  late final observer = UiRouteObserver(this);

  int get _now => _clock().toUtc().millisecondsSinceEpoch;

  /// Loads the consent and the events not yet sent (previous runs). Without a file system (tests) only memory.
  Future<void> open(Store store, {Directory? dir}) async {
    _store = store;
    final flag = await store.read('ui_events');
    if (flag != null) enabled = flag == '1';
    try {
      final d = dir ?? await getApplicationSupportDirectory();
      _file = File('${d.path}/ui_events.jsonl');
      if (enabled == false) {
        if (_file!.existsSync()) await _file!.delete();
        return;
      }
      if (_file!.existsSync()) {
        final old = <Map<String, Object?>>[];
        for (final line in await _file!.readAsLines()) {
          try {
            old.add((jsonDecode(line) as Map).cast<String, Object?>());
          } on Object {
            // a line cut off when the app was killed
          }
        }
        queue.insertAll(0, old);
        _trim();
      }
    } on Object {
      _file = null;
    }
  }

  /// Starts watching the app (back key, background) and the timer; call once after runApp.
  void attach() {
    // after the first frame: then this observer is asked about the back key before the navigator handles it
    WidgetsBinding.instance.addPostFrameCallback((_) => WidgetsBinding.instance.addObserver(this));
    _tick ??= Timer.periodic(period, (_) => flush());
    add('app', {'what': 'start', ...displayProfile()});
  }

  /// The screen of the device as the layout sees it — compare with the profile of test/zebra_layout_test.dart.
  static Map<String, Object?> displayProfile() {
    final p = WidgetsBinding.instance.platformDispatcher;
    final v = p.implicitView ?? (p.views.isEmpty ? null : p.views.first);
    return {
      if (v != null) 'px': '${v.physicalSize.width.round()}x${v.physicalSize.height.round()}',
      if (v != null) 'dpr': v.devicePixelRatio,
      'font': p.textScaleFactor,
    };
  }

  void add(String kind, [Map<String, Object?> data = const {}, String? screen]) {
    if (enabled == false) return;
    final e = <String, Object?>{
      'r': run,
      'n': _seq++,
      't': _now,
      if (sessionId != null) 'w': sessionId,
      's': _clip(screen ?? currentScreen(), 60),
      'k': kind,
      'd': _data(data),
    };
    queue.add(e);
    _trim();
    _append(e);
  }

  void _trim() {
    if (queue.length > maxQueue) queue.removeRange(0, queue.length - maxQueue);
  }

  static String? _clip(String? s, int n) => s == null || s.length <= n ? s : '${s.substring(0, n - 1)}…';

  /// Details of one event: long texts cut, the whole under the server limit (2 000 characters).
  static Map<String, Object?> _data(Map<String, Object?> d) {
    final out = {
      for (final e in d.entries)
        if (e.value != null) e.key: e.value is String ? _clip(e.value as String, 400) : e.value,
    };
    if (jsonEncode(out).length > 1800) out.remove('body');
    return jsonEncode(out).length > 1800 ? {'cut': true} : out;
  }

  /// File writes one after another, in the order of the events; a failed write only loses the copy on disk.
  void _write(Future<void> Function(File f) io) {
    final f = _file;
    if (f == null) return;
    _io = _io.then((_) async {
      try {
        await io(f);
      } on Object {
        // full or read-only storage: the events stay in memory
      }
    });
  }

  void _append(Map<String, Object?> e) {
    final line = '${jsonEncode(e)}\n';
    _write((f) => f.writeAsString(line, mode: FileMode.append));
  }

  void _rewrite() {
    final text = queue.map((e) => '${jsonEncode(e)}\n').join();
    _write((f) async {
      if (text.isNotEmpty) {
        await f.writeAsString(text);
      } else if (f.existsSync()) {
        await f.delete();
      }
    });
  }

  /// The server's answer whether to record (from /v1/auth/me or a batch).
  void setEnabled(bool on) {
    if (enabled == on) return;
    enabled = on;
    _store?.write('ui_events', on ? '1' : '0');
    if (!on) {
      queue.clear();
      _rewrite();
    } else {
      nudge();
    }
  }

  /// A server call just went through: send the waiting events now, while the connection is open.
  void nudge() {
    if (enabled != true || queue.isEmpty || _sending || (_soon?.isActive ?? false)) return;
    final wait = gap - _clock().difference(_last);
    _soon = Timer(wait.isNegative ? Duration.zero : wait, flush);
  }

  Future<void> flush() async {
    final send = sender;
    if (_sending || enabled != true || queue.isEmpty || send == null) return;
    _sending = true;
    _last = _clock();
    final part = queue.take(batch).toList();
    try {
      final r = await send({'sent': _now, 'events': part});
      if (r == null) return;
      if (r['enabled'] == false) {
        setEnabled(false);
        return;
      }
      _drop(part);
    } on ApiException catch (e) {
      if (e.status == 404) {
        setEnabled(false); // a server without the record
      } else if (e.status == 400 || e.status == 413 || e.status == 422) {
        _drop(part); // the server will never take this batch: do not block the ones after it
      }
    } finally {
      _sending = false;
    }
    if (queue.isNotEmpty) nudge();
  }

  void _drop(List<Map<String, Object?>> part) {
    final sent = Set<Map<String, Object?>>.identity()..addAll(part);
    queue.removeWhere(sent.contains);
    _rewrite();
  }

  // ---------------------------------------------------------------- what is recorded

  /// A code from any scanner; codes on the connect screen (device token) only by length.
  void scan(String code, String source, String? symbology) {
    final screen = currentScreen();
    final secret = _secret.contains(screen) || code.toLowerCase().startsWith('stowmesh:');
    add('scan', {'code': secret ? '[${code.length}]' : code, 'source': source, 'sym': symbology}, screen);
  }

  /// One server call. The login body only with the login (never the PIN).
  void api(String method, Uri uri, Object? body, int status, int ms, [ApiException? error]) {
    if (uri.path.endsWith('/v1/ui-events')) return;
    Object? sent = body;
    if (uri.path.endsWith('/v1/auth/login') && body is Map) {
      sent = body['badge'] != null ? {'badge': '[${'${body['badge']}'.length}]'} : {'login': body['login']};
    }
    add('api', {
      'm': method,
      'p': uri.path,
      if (uri.query.isNotEmpty) 'q': uri.query,
      'st': status,
      'ms': ms,
      if (error != null) 'err': error.code,
      if (error != null && error.message.isNotEmpty) 'msg': _clip(error.message, 200),
      if (sent is Map && sent.isNotEmpty) 'body': _clip(jsonEncode(sent), 600),
    });
    if (error == null) nudge();
  }

  void error(String text, [String? code]) => add('error', {'text': text, 'code': code});

  /// A keypad key pressed by hand (recorded as a tap); on the connect and login screens only that a key was pressed.
  void key(String label) {
    final screen = currentScreen();
    add('tap', {'w': 'key', 'label': _secret.contains(screen) ? '•' : label}, screen);
  }

  /// A fault of the app itself (uncaught exception): what, where and the top of the stack, sent at once.
  /// Cut to fit the server's 2000 characters of one event (a longer one would reject the whole batch).
  void crash(Object error, StackTrace? stack, [String? where]) {
    String cut(String s, int n) => s.length <= n ? s : '${s.substring(0, n)}…';
    add('error', {
      'text': cut('CRASH: $error', 400),
      'code': 'crash',
      'where': where == null ? null : cut(where, 200),
      'stack': stack == null ? null : cut('$stack'.split('\n').take(8).join('\n'), 1000),
    });
    nudge();
  }

  void message(String level, String text) => add('msg', {'level': level, 'text': text});

  /// The screen on top: the first widget named …Screen in the top page; a dialog or sheet over it adds ":dialog".
  String? currentScreen() {
    final stack = observer.stack;
    var dialog = false;
    for (final r in stack.reversed) {
      if (r is PopupRoute) {
        dialog = true;
        continue;
      }
      final name = r is ModalRoute ? _screenIn(r.subtreeContext) : null;
      final s = name ?? r.settings.name ?? r.runtimeType.toString();
      return dialog ? '$s:dialog' : s;
    }
    return _screen;
  }

  static String? _screenIn(BuildContext? context) {
    if (context is! Element) return null;
    final todo = <Element>[context];
    for (var i = 0; i < todo.length && i < 400; i++) {
      final name = todo[i].widget.runtimeType.toString();
      if (name.endsWith('Screen')) return name;
      todo[i].visitChildElements(todo.add);
    }
    return null;
  }

  /// After a page or dialog came or left (or the home page changed): one "screen" event when the name changed.
  void screenChanged(String how) {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      final to = currentScreen();
      if (to == _screen) return;
      add('screen', {'from': _screen, 'to': to, 'how': how}, to);
      _screen = to;
    });
  }

  // ---------------------------------------------------------------- taps

  /// Wraps the whole app: every touch is recorded with the button (type, key, text, off) where the finger landed,
  /// how far it slid ([mv], a tap slides less than 18), how long it was down, and other fingers on the screen at
  /// the time. A touch the screen did not report is not here at all: so the record tells a weak touch screen
  /// (three taps on the video, one here) from a button that was off or slid off (three taps here).
  Widget wrap(Widget child) => Listener(
    behavior: HitTestBehavior.translucent,
    onPointerDown: (e) {
      _down[e.pointer] = (
        e.position,
        _clock(),
        describeAt(e.position, e.viewId),
        _down.length + 1,
      );
    },
    onPointerUp: (e) => _touch(e, false),
    onPointerCancel: (e) => _touch(e, true),
    child: child,
  );

  void _touch(PointerEvent e, bool cancelled) {
    final down = _down.remove(e.pointer);
    if (down == null) return;
    final (at, t0, what, fingers) = down;
    final moved = (e.position - at).distance;
    add('tap', {
      ...?what,
      'x': at.dx.round(),
      'y': at.dy.round(),
      'mv': moved.round(),
      'ms': _clock().difference(t0).inMilliseconds,
      if (fingers > 1) 'fingers': fingers,
      if (cancelled) 'cancel': true,
    });
  }

  static bool _named(Widget w) =>
      w is ButtonStyleButton ||
      w is IconButton ||
      w is FloatingActionButton ||
      w is ListTile ||
      w is CheckboxListTile ||
      w is Checkbox ||
      w is Radio ||
      w is Switch ||
      w is RawChip ||
      w is ChoiceChip ||
      w is FilterChip ||
      w is SegmentedButton ||
      w is TextField ||
      w is DropdownButton ||
      w is PopupMenuButton ||
      w is Tab;

  static final _visible = RegExp(r'[\p{L}\p{N}]', unicode: true);

  static bool _tappable(Widget w) => w is InkWell || w is InkResponse || w is GestureDetector;

  /// What is under the finger: the innermost button-like widget on the hit path, otherwise the innermost tappable.
  static Map<String, Object?>? describeAt(Offset position, int viewId) {
    final root = WidgetsBinding.instance.rootElement;
    if (root == null) return null;
    final result = HitTestResult();
    WidgetsBinding.instance.hitTestInView(result, position, viewId);
    // some render objects pass the hit test on without being in it (FractionalTranslation of a page transition):
    // the path is every hit object with all its render parents
    final hit = <RenderObject>{};
    for (final e in result.path) {
      for (
        var ro = e.target is RenderObject ? e.target as RenderObject : null;
        ro != null && hit.add(ro);
        ro = ro.parent
      ) {}
    }
    Element? named, tappable;
    void visit(Element el) {
      final w = el.widget;
      // the innermost named one (an IconButton in a ListTile), but not a private part of one (_IconButtonM3)
      if (_named(w) && (named == null || !w.runtimeType.toString().startsWith('_'))) named = el;
      if (_tappable(w)) tappable = el;
      el.visitChildElements((c) {
        final ro = c.renderObject;
        if (ro != null && hit.contains(ro)) visit(c);
      });
    }

    visit(root);
    final el = named ?? tappable;
    if (el == null) return null;
    final w = el.widget;
    final key = _key(el);
    final text = w is TextField ? (w.decoration?.labelText ?? w.decoration?.hintText) : _text(el);
    final tip = w is IconButton ? w.tooltip : null;
    return {
      'w': w.runtimeType.toString(),
      'key': ?key,
      if (text != null && text.isNotEmpty) 'label': _clip(text, 80),
      'tip': ?tip,
      if (_off(w)) 'off': true,
    };
  }

  /// A button that takes no tap now (e.g. while a step is on the way).
  static bool _off(Widget w) => switch (w) {
    ButtonStyleButton() => !w.enabled,
    IconButton() => w.onPressed == null,
    FloatingActionButton() => w.onPressed == null,
    ListTile() => !w.enabled,
    _ => false,
  };

  /// The string key of the widget or of one of its two parents (the app keys its buttons, e.g. "ask.yes").
  static String? _key(Element el) {
    String? found;
    if (el.widget.key case ValueKey<String>(:final value)) return value;
    var depth = 0;
    el.visitAncestorElements((a) {
      if (a.widget.key case ValueKey<String>(:final value)) {
        found = value;
        return false;
      }
      return ++depth < 2;
    });
    return found;
  }

  static String? _text(Element el) {
    final parts = <String>[];
    void visit(Element e) {
      if (parts.length >= 4) return;
      final w = e.widget;
      if (w is Text) {
        parts.add(w.data ?? w.textSpan?.toPlainText() ?? '');
        return;
      }
      if (w is RichText) {
        parts.add(w.text.toPlainText());
        return;
      }
      if (w is Icon && w.icon != null) parts.add('icon:${w.icon!.codePoint.toRadixString(16)}');
      e.visitChildElements(visit);
    }

    visit(el);
    return parts.where(_visible.hasMatch).join(' | ');
  }

  // ---------------------------------------------------------------- app state

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.paused || state == AppLifecycleState.resumed) add('app', {'what': state.name});
    if (state == AppLifecycleState.paused) flush();
  }

  @override
  Future<bool> didPopRoute() async {
    add('back'); // the system back key; the navigator then closes the page
    return false;
  }
}

/// Pages and dialogs on the navigator, for the screen name of every event.
class UiRouteObserver extends NavigatorObserver {
  UiRouteObserver(this.log);

  final UiLog log;
  final stack = <Route<dynamic>>[];

  @override
  void didPush(Route<dynamic> route, Route<dynamic>? previousRoute) {
    stack.add(route);
    log.screenChanged('push');
  }

  @override
  void didPop(Route<dynamic> route, Route<dynamic>? previousRoute) {
    stack.remove(route);
    log.screenChanged('pop');
  }

  @override
  void didRemove(Route<dynamic> route, Route<dynamic>? previousRoute) {
    stack.remove(route);
    log.screenChanged('remove');
  }

  @override
  void didReplace({Route<dynamic>? newRoute, Route<dynamic>? oldRoute}) {
    final i = oldRoute == null ? -1 : stack.indexOf(oldRoute);
    if (newRoute != null) i < 0 ? stack.add(newRoute) : stack[i] = newRoute;
    if (i >= 0 && newRoute == null) stack.removeAt(i);
    log.screenChanged('replace');
  }
}
