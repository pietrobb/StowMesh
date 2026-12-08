import 'dart:math';

import 'api.dart';
import 'session.dart';

final _rnd = Random.secure();

/// Random UUID (version 4) — the id of one step of work.
String newStepId() {
  final b = List<int>.generate(16, (_) => _rnd.nextInt(256));
  b[6] = (b[6] & 0x0f) | 0x40;
  b[8] = (b[8] & 0x3f) | 0x80;
  final h = b.map((x) => x.toRadixString(16).padLeft(2, '0')).join();
  return '${h.substring(0, 8)}-${h.substring(8, 12)}-${h.substring(12, 16)}-${h.substring(16, 20)}-${h.substring(20)}';
}

/// One command of the warehouse worker. Its id stays the same when the step is sent again (lost answer,
/// Wi-Fi gone, waiting for a replan), so the server writes it at most once.
class WorkStep {
  WorkStep(this.command, this.args)
      : id = newStepId(),
        at = DateTime.now().toUtc();

  final String command;
  final Map<String, Object?> args;
  final String id;
  final DateTime at; // when the person did it, not when it reached the server

  Map<String, Object?> get body => {'step_id': id, 'client_time': at.toIso8601String(), ...args};
}

/// Sends the step. When the server answers "waiting for a replan" (202), it processes the replan requests
/// and sends the same step again.
Future<Map<String, dynamic>> runStep(Session s, WorkStep step, {int maxReplans = 3}) async {
  for (var round = 0;; round++) {
    final r = await s.api!.post('/v1/commands/${step.command}', token: s.token, body: step.body);
    if (r['status'] != 'pending_replan') return r;
    if (round >= maxReplans) {
      throw ApiException(409, 'pending_replan', '${r['message'] ?? ''}', r);
    }
    for (final id in (r['replan_ids'] as List? ?? const [])) {
      await s.api!.post('/v1/commands/process_replan',
          token: s.token, body: WorkStep('process_replan', {'request_id': id}).body);
    }
    // Expired goods are never taken: the order got another lot, the same scan would not go through again.
    if (r['code'] == 'expired') throw ApiException(409, 'expired', '${r['message'] ?? ''}', r);
  }
}
