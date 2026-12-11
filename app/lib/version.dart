/// Version of the app, the same as `version:` in pubspec.yaml (a test keeps them equal).
const appVersion = '0.1.0+4';

/// Commit the APK was built from: `flutter build apk --dart-define=STOWMESH_COMMIT=<sha>`.
const appCommit = String.fromEnvironment('STOWMESH_COMMIT');

/// Sent with every call, so the server log shows which build a device runs.
const appUserAgent = appCommit == '' ? 'Stowmesh/$appVersion' : 'Stowmesh/$appVersion ($appCommit)';
