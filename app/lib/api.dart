import 'dart:convert';

import 'package:http/http.dart' as http;

import 'ui_log.dart';
import 'version.dart';

/// Error from the server ({"error": code, "message": text}) or from the network (status 0).
class ApiException implements Exception {
  ApiException(this.status, this.code, this.message, [this.data]);

  final int status;
  final String code;
  final String message;
  final Object? data;

  bool get isNetwork => status == 0;

  /// No answer from the server itself (network, a proxy's 502/503/504, or a 5xx page that is not an answer of
  /// the API — the server may have died after writing, review v16 A9): the step may already be written, so it is
  /// sent again with the same id, never as a new step.
  bool get isUnanswered =>
      isNetwork || status == 502 || status == 503 || status == 504 || (status >= 500 && code.startsWith('http_'));

  @override
  String toString() => 'ApiException($status $code: $message)';
}

/// Thin client of the Stowmesh HTTP API (/v1). Every call carries one bearer token:
/// the device token (only for login) or the session token.
class ApiClient {
  ApiClient(String baseUrl, {http.Client? client, this.timeout = const Duration(seconds: 15)})
      : baseUrl = normalizeBaseUrl(baseUrl),
        _http = client ?? http.Client();

  final String baseUrl;
  final Duration timeout;
  final http.Client _http;

  static String normalizeBaseUrl(String url) {
    var u = url.trim();
    if (!u.contains('://')) u = 'https://$u'; // plain http only when written out (the app warns about it)
    while (u.endsWith('/')) {
      u = u.substring(0, u.length - 1);
    }
    return u;
  }

  /// Plain http in any letter case (`HTTP://` too): the scheme of a parsed URI is lower case.
  static bool isPlainHttp(String url) => Uri.tryParse(normalizeBaseUrl(url))?.scheme == 'http';

  Uri uri(String path, [Map<String, Object?>? query]) {
    final q = <String, Object>{ // a list = the parameter repeated (?status=a&status=b)
      for (final e in (query ?? const {}).entries)
        if (e.value is List) e.key: [for (final v in e.value as List) '$v'] else if (e.value != null) e.key: '${e.value}',
    };
    return Uri.parse('$baseUrl$path').replace(queryParameters: q.isEmpty ? null : q);
  }

  Future<Map<String, dynamic>> get(String path, {required String token, Map<String, Object?>? query}) {
    final u = uri(path, query);
    return _send('GET', u, null, () => _http.get(u, headers: _headers(token)));
  }

  Future<Map<String, dynamic>> post(String path, {required String token, Map<String, Object?>? body}) {
    final u = uri(path);
    return _send('POST', u, body, () => _http.post(u, headers: _headers(token), body: jsonEncode(body ?? const {})));
  }

  Future<Map<String, dynamic>> put(String path, {required String token, Map<String, Object?>? body}) {
    final u = uri(path);
    return _send('PUT', u, body, () => _http.put(u, headers: _headers(token), body: jsonEncode(body ?? const {})));
  }

  Map<String, String> _headers(String token) => {
        'Authorization': 'Bearer $token',
        'Content-Type': 'application/json',
        'Accept': 'application/json',
        'User-Agent': appUserAgent,
      };

  /// Every call goes to the record of the app use ([uiLog]) with its time and result.
  Future<Map<String, dynamic>> _send(String method, Uri u, Object? body, Future<http.Response> Function() call) async {
    final watch = Stopwatch()..start();
    try {
      final (status, r) = await _call(call);
      uiLog.api(method, u, body, status, watch.elapsedMilliseconds);
      return r;
    } on ApiException catch (e) {
      uiLog.api(method, u, body, e.status, watch.elapsedMilliseconds, e);
      rethrow;
    }
  }

  Future<(int, Map<String, dynamic>)> _call(Future<http.Response> Function() call) async {
    final http.Response r;
    try {
      r = await call().timeout(timeout);
    } catch (e) {
      // the platform forbids plain http (Android without cleartext permission): nothing was sent, not a network fault
      if ('$e'.contains('Insecure HTTP is not allowed')) throw ApiException(0, 'insecure_http', '$e');
      throw ApiException(0, 'network', '$e');
    }
    Object? body;
    try {
      body = r.body.isEmpty ? null : jsonDecode(utf8.decode(r.bodyBytes));
    } on FormatException {
      body = null;
    }
    if (r.statusCode >= 200 && r.statusCode < 300 && body is Map<String, dynamic>) {
      return (r.statusCode, body);
    }
    if (body is Map<String, dynamic> && body['error'] is String) {
      throw ApiException(r.statusCode, body['error'] as String, '${body['message'] ?? ''}',
          body['data'] ?? body['fields']);
    }
    throw ApiException(r.statusCode, 'http_${r.statusCode}', 'HTTP ${r.statusCode}');
  }

  void close() => _http.close();
}
