import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';

import 'api.dart';
import 'steps.dart';
import 'ui_log.dart';

/// Key-value storage for the server address and tokens (secure storage on the device, memory in tests).
abstract class Store {
  Future<String?> read(String key);
  Future<void> write(String key, String? value);
}

class SecureStore implements Store {
  static const _s = FlutterSecureStorage(aOptions: AndroidOptions(encryptedSharedPreferences: true));

  @override
  Future<String?> read(String key) => _s.read(key: key);

  @override
  Future<void> write(String key, String? value) =>
      value == null ? _s.delete(key: key) : _s.write(key: key, value: value);
}

class MemoryStore implements Store {
  final Map<String, String> values = {};

  @override
  Future<String?> read(String key) async => values[key];

  @override
  Future<void> write(String key, String? value) async =>
      value == null ? values.remove(key) : values[key] = value;
}

class User {
  const User(this.id, this.login, this.displayName, this.lang);

  final int id;
  final String login;
  final String displayName;
  final String? lang;

  User withLang(String? l) => User(id, login, displayName, l);

  static User fromJson(Map<String, dynamic> j) =>
      User(j['id'] as int? ?? 0, j['login'] as String, (j['display_name'] as String?) ?? j['login'] as String,
          j['lang'] as String?);
}

enum Stage { starting, disconnected, loggedOut, loggedIn }

/// A step sent without an answer (it waits for "Retry") whose person was logged out meanwhile — by the server, or
/// after the idle limit with the reader in a pocket. It is kept and sent again with the same id when the same
/// person logs in, so the server writes it at most once (review v16 A6).
class UnsentStep {
  const UnsentStep(this.step, this.userId);

  final WorkStep step;
  final int? userId;
}

/// Who is working on this device: the server, the device token and the logged-in person.
class Session extends ChangeNotifier {
  Session(this.store,
      {ApiClient Function(String server)? clientFactory,
      this.idleLimit = const Duration(minutes: 30), // until the server says otherwise
      DateTime Function()? clock})
      : _clientFactory = clientFactory ?? ((s) => ApiClient(s)),
        _clock = clock ?? DateTime.now {
    uiLog.sender = _sendUiEvents;
  }

  /// A batch of the record of the app use: with the session token, before login with the device token.
  Future<Map<String, dynamic>?> _sendUiEvents(Map<String, Object?> body) async {
    final client = api, token = _sessionToken ?? _deviceToken;
    if (client == null || token == null) return null;
    return client.post('/v1/ui-events', token: token, body: body);
  }

  final Store store;
  final ApiClient Function(String server) _clientFactory;

  /// A shared device left alone this long logs the person out (the server ends such a session too). The server
  /// sends its own limit at login; null = no limit.
  Duration? idleLimit;
  final DateTime Function() _clock;
  DateTime? _lastActivity;

  /// The person did something (a step, a screen load).
  void touch() => _lastActivity = _clock();

  Stage stage = Stage.starting;
  ApiClient? api;
  String? _deviceToken;
  String? _sessionToken;
  User? user;
  Set<String> roles = {};
  Set<String> commands = {};

  /// The step on the way or waiting for "Retry" (set by the work screens).
  UnsentStep? unsent;

  /// Why the person was logged out without asking: 'expired' (server) or 'idle'; the login screen says it.
  String? loggedOutWhy;

  /// What happened after the login to the step kept from before the logout: ('unsent_ok' | 'unsent_refused' |
  /// 'unsent_unknown' | 'unsent_other', error); the home screen says it until dismissed.
  (String, ApiException?)? notice;

  /// Language chosen on this device before logging in (null = the language of the device system).
  String? deviceLang;

  /// Language of the app: the person's own (kept on the server, follows them to every device), otherwise the one
  /// chosen on this device; null = the language of the device system.
  String? get lang => user?.lang ?? deviceLang;

  /// Token of the logged-in person; every work call uses it.
  String get token => _sessionToken!;

  /// Changes the language: for the logged-in person on the server, before logging in on this device.
  Future<void> setLang(String? code) async {
    if (stage == Stage.loggedIn && user != null) {
      final r = await api!.put('/v1/auth/me/lang', token: _sessionToken!, body: {'lang': code});
      user = user!.withLang(r['lang'] as String?);
    } else {
      deviceLang = code;
      await store.write('lang', code);
    }
    notifyListeners();
  }

  Future<void> start() async {
    deviceLang = await store.read('lang');
    final server = await store.read('server');
    _deviceToken = await store.read('device_token');
    _sessionToken = await store.read('session_token');
    final idle = int.tryParse(await store.read('idle_minutes') ?? '');
    if (idle != null) idleLimit = idle > 0 ? Duration(minutes: idle) : null;
    if (server == null || _deviceToken == null) {
      _set(Stage.disconnected);
      return;
    }
    api = _clientFactory(server);
    if (_sessionToken == null) {
      _set(Stage.loggedOut);
      return;
    }
    try {
      await _loadMe();
      touch();
      _set(Stage.loggedIn);
    } on ApiException catch (e) {
      if (e.status == 401) await _dropSession();
      _set(Stage.loggedOut); // also without network: who is logged in is unknown, log in again
    }
  }

  /// Connects the device: checks that the server answers and the device token is valid.
  Future<void> connect(String server, String deviceToken) async {
    final client = _clientFactory(server);
    final me = await client.get('/v1/auth/me', token: deviceToken.trim());
    if (me['user_id'] != null) {
      throw ApiException(403, 'device_token_required', 'This is not a device token');
    }
    api = client;
    _deviceToken = deviceToken.trim();
    await store.write('server', client.baseUrl);
    await store.write('device_token', _deviceToken);
    await _dropSession();
    _set(Stage.loggedOut);
  }

  Future<void> disconnect() async {
    final t = _sessionToken, client = api;
    await _dropSession();
    // end the session on the server too, but do not wait for it: without network the device would hang for the
    // whole timeout (the session then expires on the server by itself)
    if (t != null && client != null) unawaited(_endOnServer(client, t));
    await store.write('server', null);
    await store.write('device_token', null);
    _deviceToken = null;
    api = null;
    _set(Stage.disconnected);
  }

  /// Login with the typed login, or with the scanned personal card ([badge]) instead of it.
  Future<void> login(String login, String pin, {String? badge}) async {
    final who = badge != null ? {'badge': badge} : {'login': login.trim()};
    final r = await api!.post('/v1/auth/login', token: _deviceToken!, body: {...who, 'pin': pin});
    _sessionToken = r['token'] as String;
    await store.write('session_token', _sessionToken);
    final idle = r['idle_minutes'];
    if (idle is int) {
      idleLimit = idle > 0 ? Duration(minutes: idle) : null;
      await store.write('idle_minutes', '$idle');
    }
    await _loadMe();
    touch();
    loggedOutWhy = null;
    await _sendUnsent();
    _set(Stage.loggedIn);
  }

  /// The step kept from before the logout: again with its id for the same person, never under another name.
  Future<void> _sendUnsent() async {
    final u = unsent;
    unsent = null;
    if (u == null) return;
    if (u.userId != user?.id) {
      notice = ('unsent_other', null);
      return;
    }
    try {
      await runStep(this, u.step);
      notice = ('unsent_ok', null);
    } on ApiException catch (e) {
      notice = e.isUnanswered ? ('unsent_unknown', null) : ('unsent_refused', e);
    }
  }

  /// Logout by the person ([why] null), or after the idle limit ('idle': an unsent step is kept).
  Future<void> logout({String? why}) async {
    final t = _sessionToken, client = api;
    loggedOutWhy = why;
    if (why == null) unsent = null;
    notice = null;
    await _dropSession();
    _set(Stage.loggedOut);
    if (t != null && client != null) await _endOnServer(client, t);
  }

  static Future<void> _endOnServer(ApiClient client, String token) async {
    try {
      await client.post('/v1/auth/logout', token: token);
    } on ApiException {
      // the session expires on the server anyway
    }
  }

  /// Call from screens when the server says the session is no longer valid (401).
  Future<void> sessionExpired() async {
    loggedOutWhy = 'expired';
    notice = null;
    await _dropSession();
    _set(Stage.loggedOut);
  }

  bool can(String command) => commands.contains(command);

  /// Loads again who is logged in and which commands they may call — the menu follows a new app or server
  /// version without logging out. Without network nothing changes; an expired session goes to the login.
  Future<void> refresh() async {
    if (stage != Stage.loggedIn || _sessionToken == null) return;
    final last = _lastActivity, limit = idleLimit;
    if (last != null && limit != null && _clock().difference(last) > limit) {
      await logout(why: 'idle'); // back on a shared device after a long pause: the next person must log in
      return;
    }
    final before = commands;
    try {
      await _loadMe();
    } on ApiException catch (e) {
      if (e.status == 401) await sessionExpired();
      return;
    }
    if (before.length != commands.length || !before.containsAll(commands)) notifyListeners();
  }

  Future<void> _loadMe() async {
    final me = await api!.get('/v1/auth/me', token: _sessionToken!);
    user = User.fromJson({...(me['user'] as Map<String, dynamic>), 'id': me['user_id']});
    roles = {for (final r in me['roles'] as List) r as String};
    commands = {for (final c in me['commands'] as List) c as String};
    uiLog.sessionId = me['session_id'] as int?;
    if (me['ui_events'] is bool) uiLog.setEnabled(me['ui_events'] as bool); // the server decides about the record
  }

  Future<void> _dropSession() async {
    _sessionToken = null;
    user = null;
    roles = {};
    commands = {};
    uiLog.sessionId = null;
    await store.write('session_token', null);
  }

  void _set(Stage s) {
    stage = s;
    notifyListeners();
  }
}
