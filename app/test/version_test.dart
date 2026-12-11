import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:stowmesh_scanner/api.dart';
import 'package:stowmesh_scanner/version.dart';

void main() {
  test('appVersion is the version in pubspec.yaml', () {
    final line = File('pubspec.yaml').readAsLinesSync().firstWhere((l) => l.startsWith('version:'));
    expect(appVersion, line.substring('version:'.length).trim());
  });

  test('every call says which app version sends it', () async {
    String? agent;
    final api = ApiClient('https://example.test', client: MockClient((r) async {
      agent = r.headers['User-Agent'];
      return http.Response('{}', 200, headers: {'content-type': 'application/json'});
    }));
    await api.get('/v1/auth/me', token: 't');
    expect(agent, 'Stowmesh/$appVersion');
  });
}
