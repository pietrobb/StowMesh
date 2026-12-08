import 'package:flutter/material.dart';

import 'api.dart';
import 'scan.dart';
import 'session.dart';
import 'strings.dart';

/// Session and texts for every screen: App.of(context).
class App extends InheritedNotifier<Session> {
  const App({super.key, required Session session, required this.t, required this.scanner, required super.child})
      : super(notifier: session);

  final T t;
  final ScanHub scanner;

  Session get session => notifier!;

  static App of(BuildContext context) => context.dependOnInheritedWidgetOfExactType<App>()!;
}

/// Text of an error for the person on the floor. The server's own message is more exact (it names the place, the
/// quantity …) but it is written in the server language; other languages get the translation of the error code.
String errorText(T t, Object e) {
  if (e is ApiException) {
    if (e.isNetwork) return t('err.network');
    final key = 'err.${e.code}';
    const always = {'bad_login', 'invalid_token', 'internal', 'invalid_request'};   // no useful detail from the server
    final known = t.has(key);
    if (known && (always.contains(e.code) || t.lang != T.serverLanguage || e.message.isEmpty)) return t(key);
    if (e.message.isNotEmpty) return e.message;
    return e.code;
  }
  return '$e';
}

/// Runs a call with the session token; an expired session sends the person back to the login screen.
Future<R> withSession<R>(BuildContext context, Future<R> Function(Session s) call) async {
  final s = App.of(context).session;
  try {
    return await call(s);
  } on ApiException catch (e) {
    if (e.status == 401) await s.sessionExpired();
    rethrow;
  }
}
