import 'dart:ui';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_localizations/flutter_localizations.dart';

import 'app_scope.dart';
import 'scan.dart';
import 'screens/connect.dart';
import 'screens/home.dart';
import 'screens/login.dart';
import 'session.dart';
import 'strings.dart';
import 'theme/stow_theme.dart';
import 'ui_log.dart';

/// Enter and space of the keypad belong to the work screen (its main button, see ScanListener.onKey), never to
/// whatever button happens to have the focus: a held Enter once sent "Later" 60 times in 40 s (pilot 11.12.2026).
final padShortcuts = <ShortcutActivator, Intent>{
  ...WidgetsApp.defaultShortcuts,
  const SingleActivator(LogicalKeyboardKey.enter): const DoNothingAndStopPropagationIntent(),
  const SingleActivator(LogicalKeyboardKey.numpadEnter): const DoNothingAndStopPropagationIntent(),
  const SingleActivator(LogicalKeyboardKey.space): const DoNothingAndStopPropagationIntent(),
};

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  final store = SecureStore();
  await uiLog.open(store);
  // faults of the app go to the record of the app use (our own server, nothing to third parties)
  final shown = FlutterError.onError;
  FlutterError.onError = (d) {
    uiLog.crash(d.exception, d.stack, d.context?.toDescription());
    shown?.call(d);
  };
  PlatformDispatcher.instance.onError = (e, s) {
    uiLog.crash(e, s, 'async');
    return false;
  };
  final session = Session(store);
  final scanner = ScanHub();
  runApp(StowmeshApp(session: session, scanner: scanner));
  uiLog.attach();
  scanner.start();
  session.start();
}

class StowmeshApp extends StatefulWidget {
  const StowmeshApp({super.key, required this.session, required this.scanner});

  final Session session;
  final ScanHub scanner;

  @override
  State<StowmeshApp> createState() => _StowmeshAppState();
}

class _StowmeshAppState extends State<StowmeshApp> with WidgetsBindingObserver {
  final _nav = GlobalKey<NavigatorState>();
  late Stage _stage; // set in initState: a lazy first read in _stageChanged would already see the new stage

  Session get session => widget.session;

  @override
  void initState() {
    super.initState();
    _stage = session.stage;
    // upright only: a reader tilted in the hand turned the quantity step sideways, where it does not fit (review v16 A8)
    SystemChrome.setPreferredOrientations([DeviceOrientation.portraitUp]);
    session.addListener(_stageChanged);
    WidgetsBinding.instance.addObserver(this);
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    session.removeListener(_stageChanged);
    super.dispose();
  }

  /// Back in the app: what the person may do could have changed on the server (new version, new role).
  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) session.refresh();
  }

  /// Logout, expired session or disconnect: close all open screens.
  void _stageChanged() {
    if (session.stage != _stage) {
      _stage = session.stage;
      _nav.currentState?.popUntil((r) => r.isFirst);
      uiLog.screenChanged('stage'); // the home page itself changed (connect, login, menu)
    }
  }

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: session,
      builder: (context, _) {
        final lang = session.lang ?? WidgetsBinding.instance.platformDispatcher.locale.languageCode;
        final t = T(lang);
        return App(
          session: session,
          t: t,
          scanner: widget.scanner,
          child: MaterialApp(
            navigatorKey: _nav,
            navigatorObservers: [uiLog.observer],
            shortcuts: padShortcuts,
            title: 'Stowmesh',
            debugShowCheckedModeBanner: false,
            locale: Locale(t.lang), // dialogs, date picker, text direction in the same language as the app
            supportedLocales: [for (final c in T.codes) Locale(c)],
            localizationsDelegates: GlobalMaterialLocalizations.delegates,
            theme: StowTheme.light(),
            darkTheme: StowTheme.dark(),
            themeMode: ThemeMode.light, // the light theme has the highest contrast under warehouse lamps
            // Zebra: smaller big type, and the device font size counts at most ×1.15 (Android "Large") — the work
            // texts are big already; at "Largest" the item would drop off the pick screen.
            builder: (context, child) => uiLog.wrap(
              MediaQuery.sizeOf(context).width < 380
                  ? MediaQuery.withClampedTextScaling(
                      maxScaleFactor: 1.15,
                      child: Theme(data: StowTheme.compact(Theme.of(context)), child: child!),
                    )
                  : child!,
            ),
            home: switch (session.stage) {
              Stage.starting => const Scaffold(body: Center(child: CircularProgressIndicator())),
              Stage.disconnected => const ConnectScreen(),
              Stage.loggedOut => const LoginScreen(),
              Stage.loggedIn => const HomeScreen(),
            },
          ),
        );
      },
    );
  }
}
