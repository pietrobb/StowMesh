import 'dart:convert';

import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:stowmesh_scanner/api.dart';
import 'package:stowmesh_scanner/session.dart';

const deviceToken = 'dev-token';

/// Minimal fake of the server: device token, one user (jano / 1234) with the picker role, one order to pick.
/// Commands remember their step id like the real server: the same step again returns the stored answer.
class FakeServer {
  String? session;
  bool loggedOut = false;
  int? idleMinutes; // the server's idle limit sent at login (null = an older server without it)
  String? userLang = 'sk';
  final calls = <String>[];
  final logins = <Map<String, dynamic>>[]; // bodies of POST /v1/auth/login
  bool? uiEvents; // the server records the app use (null = an older server without the record)
  final uiBatches = <Map<String, dynamic>>[];
  final commands = <Map<String, dynamic>>[]; // bodies of POST /v1/commands/*, with 'command'
  final _steps = <String, Map<String, dynamic>>{};
  Map<String, Map<String, dynamic>> get stepResults => _steps; // step id -> the answer the server wrote
  final parcels = <String, Map<String, Object?>>{};
  bool replanFirstPick = false; // first pick waits for a replan (202)
  bool expireFirstPick = false; // the goods at the place of the first pick are expired: replanned to B-05-01
  bool loseNextAnswer = false; // the next command is done, but its answer is lost (Wi-Fi)
  int? proxyNextAnswer; // the next command is done, but the proxy answers with this status (502/504)
  String? loseNextGet; // the next GET whose path starts with this is answered, but the answer is lost (Wi-Fi)
  bool loseNextRequest = false; // the next command is lost on the way: the server never sees it
  (int, String)? failNext; // the next request gets this status and raw body (e.g. 500 with an HTML page)
  final acceptedSteps = <String>{}; // step ids the server wrote
  String? lastRefusal; // message of the last refused command
  Duration latency = Duration.zero; // slow Wi-Fi: every answer comes this late (set after the login)
  Map<String, Object?>? askAfterPick = {'question': 'empty', 'location_id': 101, 'item_id': 40};
  int picks = 0;
  int userId = 5; // the logged-in person: jano (5) or fero (6)

  /// Where each item lies (item id -> location ids). A pick from a place without the item is refused like on the
  /// real server (insufficient_stock); null = every place is accepted.
  Map<int, Set<int>>? itemPlaces;
  int refused = 0; // commands the server refused (4xx)
  final pickedQty = <int, num>{}; // task id -> quantity picked
  List<String> userCommands = ['pick', 'pick_later', 'pick_short', 'putaway', 'tag_move', 'open_parcel', 'close_parcel'];
  bool runWaiting = true; // take_next_run gives run 12 made of [pickRows]
  bool runTaken = false;
  Map<String, String> lastPickQuery = {};

  bool batchRun = false; // run 12 is a batch: collect [pickRows] onto the cart, then sort into parcels
  String? cartCode;
  final onCart = <Map<String, Object?>>[]; // collected rows still to sort

  bool get _runLive => pickRows.isNotEmpty || onCart.isNotEmpty;

  bool mergeRun = false; // run 12 collects a part of an order that is merged at EXPED (107)
  bool cartDropped = false;

  /// Orders waiting at the merge place EXPED with their parts (cart, ready); a merged order leaves the list.
  List<Map<String, Object?>> mergeOrders = [];

  List<Map<String, Object?>> _mergeRows() => [
        for (final o in mergeOrders)
          {...o, 'ready': (o['parts'] as List).every((p) => (p as Map)['ready'] == true)},
      ];

  http.Response _merge(Map<String, dynamic> b) {
    final o = mergeOrders.firstWhere((x) => x['order_id'] == b['order_id']);
    final missing = [for (final p in o['parts'] as List) if ((p as Map)['ready'] != true) p['run_id']];
    if (missing.isNotEmpty) {
      return _json(409, {'error': 'parts_missing', 'message': 'Niektorá časť výdajky ešte nie je na mieste spojenia',
                         'data': {'runs': missing}});
    }
    mergeOrders.remove(o);
    onCart.removeWhere((x) => x['order_id'] == b['order_id']);
    return _json(200, {'order_id': b['order_id'], 'parcel_id': b['parcel_id'], 'order_status': 'picked'});
  }

  Map<String, Object?> _batchJson() {
    final collect = <String, Map<String, Object?>>{};
    for (final r in pickRows) {
      final g = collect.putIfAbsent('${r['location_id']}/${r['item_id']}', () => {
            'location_id': r['location_id'], 'place_code': r['place_code'], 'item_id': r['item_id'], 'sku': r['sku'],
            'item_name': r['item_name'], 'uom': r['uom'], 'qty': '0'});
      g['qty'] = '${num.parse('${g['qty']}') + num.parse('${r['qty_to_pick']}')}';
    }
    return {
      'run_id': 12, 'wave_id': 4, 'method': 'batch', 'status': _runLive ? 'in_progress' : 'done', 'assigned_to': 5,
      'cart_code': cartCode, 'merge_location_id': mergeRun ? 107 : null, 'merge_code': mergeRun ? 'EXPED' : null,
      'cart_dropped_at': cartDropped ? '2026-12-05T10:00:00+00:00' : null, 'planned_m': '20',
      'slots': [], 'stops': [], 'collect': collect.values.toList(),
      'cart': [for (final r in onCart) {...r, 'qty': r['qty_to_pick']}],
    };
  }

  List<Map<String, Object?>> _sortTargets(int itemId) => [
        for (final r in onCart)
          if (r['item_id'] == itemId)
            {'order_id': r['order_id'], 'slot_no': r['slot_no'], 'qty': r['qty_to_pick'],
             'parcels': [for (final p in parcels.values) if (p['outbound_order_id'] == r['order_id']) p['parcel_id']]},
      ];

  Map<String, Object?> _runJson() => batchRun ? _batchJson() : {
        'run_id': 12, 'wave_id': 4, 'method': 'cluster', 'status': 'assigned', 'assigned_to': 5, 'zone_code': null,
        'space_code': null, 'cart_code': null, 'planned_m': '42.5', 'tasks_total': 2, 'tasks_done': 2 - pickRows.length,
        'slots': [
          {'slot_no': 1, 'order_id': 3, 'erp_doc_no': 'VY-001', 'order_status': 'picking', 'customer_ref': 'K1',
           'parcels': [for (final p in parcels.values) if (p['outbound_order_id'] == 3) {'parcel_id': p['parcel_id'], 'sscc': p['sscc']}]},
        ],
        'stops': [for (final (i, r) in pickRows.indexed) {...r, 'stop_seq': i + 1, 'slot_no': 1}],
      };

  List<Map<String, Object?>> pickRows = [
    {
      'task_id': 7, 'order_id': 3, 'erp_doc_no': 'VY-001', 'item_id': 40, 'sku': 'BRZ-100',
      'item_name': 'Brzdové platničky', 'uom': 'ks', 'location_id': 101, 'place_code': 'A-01-02',
      'location_code': 'A-01-02', 'qty_to_pick': '2.000', 'later_at': null,
    },
  ];

  static const locations = <String, Map<String, Object?>>{
    'A-01-02': {'location_id': 101, 'kind': 'storage'},
    'B-05-01': {'location_id': 102, 'kind': 'storage'},
    'RAMPA': {'location_id': 103, 'kind': 'receiving'},
    'TG0000000026': {'location_id': 104, 'kind': 'tag', 'tag_item_id': 40,    // tag of BRZ-100 at A-01-02
                     'tag_sku': 'BRZ-100', 'tag_item_name': 'Brzdové platničky', 'tag_uom': 'ks'},
    'TG0000000034': {'location_id': 105, 'kind': 'tag', 'tag_item_id': 41,    // tag with filters on the ramp
                     'tag_sku': 'FIL-200', 'tag_item_name': 'Olejový filter', 'tag_uom': 'ks'},
    'KARANTENA': {'location_id': 106, 'kind': 'quarantine'},
    'EXPED': {'location_id': 107, 'kind': 'staging'},
    'A-01-03': {'location_id': 108, 'kind': 'storage'},   // the shelf next to A-01-02, nothing of the order there
  };

  /// Customer returns: DV-5 announced by the ERP (2 brake pads); new ones get numbers VR70, VR71, …
  List<Map<String, Object?>> returnOrders = [
    {'order_id': 5, 'erp_doc_no': 'DV-5', 'origin': 'erp', 'orig_doc_no': null, 'kind': 'customer_return',
     'status': 'expected', 'line_count': 1, 'qty_expected': '2.000', 'qty_received': '0.000'},
  ];
  Map<int, List<Map<String, Object?>>> returnLines = {
    5: [
      {'line_id': 81, 'line_no': 1, 'item_id': 40, 'sku': 'BRZ-100', 'item_name': 'Brzdové platničky', 'uom': 'ks',
       'qty_expected': '2.000', 'qty_received': '0.000', 'status': 'open', 'return_reason': null,
       'return_condition': null},
    ],
  };
  List<Map<String, Object?>> returnReasons = [
    {'code': 'WRONG_PART', 'name': 'Nesprávny diel'},
    {'code': 'TRANSPORT', 'name': 'Poškodené pri preprave'},
  ];

  Map<String, Object?> _receiveReturn(Map<String, dynamic> b) {
    final lines = returnLines[b['order_id']]!;
    var l = lines.where((x) => x['item_id'] == b['item_id'] && x['return_reason'] == b['reason'] &&
        x['return_condition'] == b['condition']).firstOrNull;
    l ??= lines.where((x) => x['item_id'] == b['item_id'] && x['return_reason'] == null).firstOrNull;
    if (l == null) {
      l = {'line_id': 90 + lines.length, 'line_no': lines.length + 1, 'item_id': b['item_id'],
           'sku': b['item_id'] == 40 ? 'BRZ-100' : 'FIL-200', 'item_name': '', 'uom': 'ks', 'qty_expected': '0.000',
           'qty_received': '0.000', 'status': 'open'};
      lines.add(l);
    }
    l['return_reason'] = b['reason'];
    l['return_condition'] = b['condition'];
    l['qty_received'] = '${num.parse('${l['qty_received']}') + num.parse('${b['qty']}')}';
    final stockId = 900 + receipts.length;
    receipts[stockId] = (l['line_id'] as int, num.parse('${b['qty']}'));
    returnOrders.firstWhere((o) => o['order_id'] == b['order_id'])['status'] = 'receiving';
    return {'stock_id': stockId, 'line_id': l['line_id'], 'qty_received': l['qty_received'],
            'hold': b['condition'] == 'damaged' ? 'DAMAGED' : null};
  }
  static const items = {'8580000000001': 40, 'BRZ-100': 40, '8580000000099': 41};

  /// Issue without a document and loans: reasons, one known borrower, filters lent to him and overdue.
  List<Map<String, Object?>> issueReasons = [
    {'code': 'DAMAGED', 'name': 'Poškodené'},
    {'code': 'SAMPLE', 'name': 'Vzorka'},
  ];
  List<Map<String, Object?>> borrowers = [
    {'borrower_id': 3, 'ident': 'OS-42', 'name': 'Ján Kováč', 'is_active': true, 'open_loans': 1},
  ];
  List<Map<String, Object?>> loans = [
    {'loan_id': 80, 'loan_no': 'VP80', 'status': 'open', 'borrower_id': 3, 'ident': 'OS-42',
     'borrower_name': 'Ján Kováč', 'item_id': 41, 'sku': 'FIL-200', 'uom': 'ks', 'qty': '2.000',
     'outstanding_qty': '2.000', 'due_on': '2026-12-01', 'overdue': true},
  ];

  Map<String, Object?> _lend(Map<String, dynamic> b) {
    var who = borrowers.where((x) => x['borrower_id'] == b['borrower_id'] || x['ident'] == b['ident']).firstOrNull;
    if (who == null) {
      who = {'borrower_id': 4 + borrowers.length, 'ident': b['ident'], 'name': b['name'], 'is_active': true};
      borrowers.add(who);
    }
    final id = 81 + loans.length - 1;
    loans.add({'loan_id': id, 'loan_no': 'VP$id', 'status': 'open', 'borrower_id': who['borrower_id'],
               'ident': who['ident'], 'borrower_name': who['name'], 'item_id': b['item_id'],
               'sku': b['item_id'] == 40 ? 'BRZ-100' : 'FIL-200', 'uom': 'ks', 'qty': b['qty'],
               'outstanding_qty': b['qty'], 'due_on': b['due_on'], 'overdue': false,
               'from_location_id': b['location_id'],
               'from_location_code': locations.entries.firstWhere((e) => e.value['location_id'] == b['location_id']).key});
    return {'loan_id': id, 'loan_no': 'VP$id', 'borrower_id': who['borrower_id'], 'ident': who['ident']};
  }

  Map<String, Object?> _returnLoan(Map<String, dynamic> b) {
    final l = loans.firstWhere((x) => x['loan_id'] == b['loan_id']);
    final rest = num.parse('${l['outstanding_qty']}') - num.parse('${b['qty']}');
    l['outstanding_qty'] = '$rest';
    if (rest <= 0) loans.remove(l);
    return {'loan_id': l['loan_id'], 'status': rest <= 0 ? 'closed' : 'open',
            if (b.containsKey('condition')) 'hold': b['condition'] == 'damaged' ? 'DAMAGED' : null};
  }

  static Map<String, Object?> stockRow(int stockId, int itemId, String locCode, String placeCode, String qty,
          {String allocated = '0.000', List<Map<String, Object?>>? suggested}) =>
      {
        'stock_id': stockId, 'item_id': itemId, 'sku': itemId == 40 ? 'BRZ-100' : 'FIL-200',
        'item_name': itemId == 40 ? 'Brzdové platničky' : 'Olejový filter', 'uom': 'ks',
        'location_id': locations[locCode]!['location_id'], 'location_code': locCode,
        'location_kind': locations[locCode]!['kind'], 'place_code': placeCode, 'qty': qty,
        'allocated_qty': allocated, 'hold_code': null, 'erp_pending': false, 'suggested': ?suggested,
      };

  /// Stock in the warehouse: on the ramp 10 brake pads, a tag with 4 filters; at B-05-01 3 brake pads (1 reserved).
  late List<Map<String, Object?>> stock = [
    stockRow(201, 40, 'RAMPA', 'RAMPA', '10.000', suggested: [{'location_id': 101, 'location_code': 'A-01-02', 'qty': '6.000'}]),
    stockRow(202, 41, 'TG0000000034', 'RAMPA', '4.000'),
    stockRow(203, 40, 'B-05-01', 'B-05-01', '3.000', allocated: '1.000'),
  ];

  /// Counting: round 301 at A-01-02 (brake pads loose and in tag TG0000000026), round 302 at B-05-01.
  List<Map<String, Object?>> countRows = [
    {'count_location_id': 301, 'count_id': 9, 'location_id': 101, 'location_code': 'A-01-02', 'scope': 'full',
     'status': 'pending', 'sku': null},
    {'count_location_id': 302, 'count_id': 9, 'location_id': 102, 'location_code': 'B-05-01', 'scope': 'full',
     'status': 'pending', 'sku': null},
  ];
  bool countStarted = false;
  bool moveBetweenEntries = false; // the next "add" finds the item moved since the first entry
  List<Map<String, Object?>> entries = [
    {'item_id': 40, 'sku': 'BRZ-100', 'item_name': 'Brzdové platničky', 'uom': 'ks', 'tag_code': null,
     'entered': false, 'qty_counted': null, 'needs_recount': false},
    {'item_id': 40, 'sku': 'BRZ-100', 'item_name': 'Brzdové platničky', 'uom': 'ks', 'tag_code': 'TG0000000026',
     'entered': false, 'qty_counted': null, 'needs_recount': false},
  ];

  /// Receiving: receipt PR-7 with brake pads (10), filters (5) and a line with an unknown item.
  List<Map<String, Object?>> inboundOrders = [
    {'order_id': 7, 'erp_doc_no': 'PR-7', 'supplier_ref': 'Dodávateľ s.r.o.', 'status': 'expected', 'line_count': 3,
     'qty_expected': '15.000', 'qty_received': '0.000'},
  ];
  List<Map<String, Object?>> inboundLines = [
    {'line_id': 61, 'line_no': 1, 'item_id': 40, 'sku': 'BRZ-100', 'item_name': 'Brzdové platničky', 'uom': 'ks',
     'qty_expected': '10.000', 'qty_received': '0.000', 'status': 'open', 'error_text': null},
    {'line_id': 62, 'line_no': 2, 'item_id': 41, 'sku': 'FIL-200', 'item_name': 'Olejový filter', 'uom': 'ks',
     'qty_expected': '5.000', 'qty_received': '0.000', 'status': 'open', 'error_text': null},
    {'line_id': 63, 'line_no': 3, 'item_id': null, 'sku': null, 'erp_item_code': 'XYZ-1', 'item_name': null,
     'uom': null, 'qty_expected': '1.000', 'qty_received': '0.000', 'status': 'error', 'error_text': 'Neznámy artikel'},
  ];
  final receipts = <int, (int, num)>{}; // stock id -> (line id, qty)
  Map<String, String> lastInboundQuery = {};

  Map<String, Object?> _line(int id) => inboundLines.firstWhere((l) => l['line_id'] == id);

  void _addReceived(int lineId, num q) {
    final l = _line(lineId);
    final total = num.parse('${l['qty_received']}') + q;
    l['qty_received'] = '$total';
    l['status'] = total <= 0 ? 'open' : (total >= num.parse('${l['qty_expected']}') ? 'complete' : 'partial');
  }

  http.Response _closeReceipt(Map<String, dynamic> b) {
    final order = inboundOrders.where((o) => o['order_id'] == b['order_id']).firstOrNull;
    if (order == null || order['status'] != 'receiving') {   // receipt.py: only a receipt being received is closed
      return _refuse('bad_state', 'Príjemka ${order?['erp_doc_no'] ?? 'PR-7'} je ${order?['status'] ?? 'closed'}');
    }
    final diff = [
      for (final l in inboundLines)
        if (l['status'] != 'error' && num.parse('${l['qty_received']}') != num.parse('${l['qty_expected']}'))
          {'line_no': l['line_no'], 'expected': l['qty_expected'], 'received': l['qty_received']}
    ];
    if (diff.isNotEmpty && b['confirm_discrepancies'] != true) {
      return _json(409, {'error': 'discrepancies', 'message': 'Príjemka má rozdiely', 'data': {'lines': diff}});
    }
    inboundOrders.remove(order);
    closedInbound.add({...order, 'status': 'closed'});
    return _json(200, {'order_id': b['order_id'], 'status': 'closed', 'discrepancies': diff.length});
  }

  Object _countScan(Map<String, dynamic> b) {
    if (!countRows.any((r) => r['location_id'] == b['location_id'] && r['count_id'] == b['count_id'])) {
      return _refuse('not_found', 'Lokácia ${b['location_id']} nemá v inventúre ${b['count_id']} otvorené kolo');
    }
    final tag = b['tag_code'] as String?;
    var itemId = b['item_id'] as int?;
    if (tag != null) {
      final loc = locations[tag];
      if (loc == null || loc['kind'] != 'tag') {
        return _refuse('unknown_tag', 'Nálepka $tag nie je v systéme — tovar spočítaj bez nálepky');
      }
      if (itemId != null && itemId != loc['tag_item_id']) return _refuse('wrong_item', 'Nálepka $tag patrí inému artiklu');
      itemId = loc['tag_item_id'] as int;
    } else if (itemId == null) {
      return _refuse('item_required', 'Chýba artikel');
    }
    countStarted = true;
    var e = entries.where((x) => x['tag_code'] == tag && (tag != null || x['item_id'] == itemId)).firstOrNull;
    if (e == null) {
      e = {'item_id': itemId, 'sku': itemId == 40 ? 'BRZ-100' : 'FIL-200', 'item_name': '', 'uom': 'ks',
           'tag_code': tag, 'entered': false, 'qty_counted': null, 'needs_recount': false};
      entries.add(e);
    }
    final now = num.parse('${e['qty_counted'] ?? 0}');
    if (b['from_qty'] != null && num.parse('${b['from_qty']}') != now) {
      return _refuse('count_conflict', 'Medzitým zadal niekto iný', {'qty_counted': e['qty_counted']});
    }
    final q = num.parse('${b['qty']}');
    final first = e['entered'] != true || b['mode'] == 'recount';
    final total = b['mode'] == 'add' && !first ? now + q : q;
    if (total > qtyMax) return _refuse('bad_qty', 'Počet $total je o viac ako $qtyMax nad stavom — skontroluj zadanie');
    e['qty_counted'] = '$total';
    e['entered'] = true;
    e['needs_recount'] = first ? false : (moveBetweenEntries || e['needs_recount'] == true);
    moveBetweenEntries = false;
    return {'entry_id': 1, 'count_location_id': 301, 'qty_counted': e['qty_counted'], 'needs_recount': e['needs_recount']};
  }

  int recountRounds = 0; // rounds made for places finished not fully counted

  /// counting.py Z4: a place finished not fully counted gets a new round (a new count) and is counted again from the
  /// start; the entries of the place are those of the new round.
  void _recountRound(Map<String, Object?> round) {
    recountRounds++;
    countRows.add({...round, 'count_location_id': 400 + recountRounds, 'count_id': 20 + recountRounds,
                   'status': 'pending'});
    countStarted = false;
    for (final e in entries) {
      e..['entered'] = false..['qty_counted'] = null..['needs_recount'] = false;
    }
  }

  /// core.py QTY_MAX: no row of stock and no count holds more.
  static const qtyMax = 1000000;

  /// A refused command, counted in [refused].
  http.Response _refuse(String code, String message, [Object? data]) {
    refused++;
    return _json(409, {'error': code, 'message': message, 'data': ?data});
  }

  /// Receipts closed on this server (they still answer GET, like the real one).
  final closedInbound = <Map<String, Object?>>[];

  /// New tags made by receiving into them (code -> item), like receipt.py creates the tag location.
  final receivedTags = <String, int>{};

  /// Stock rows taken back by an undo (correct_receipt): nothing is left in them.
  final undoneReceipts = <int>{};

  /// Like receipt.py receive: a closed receipt or a line in error takes nothing, goods go to a place (not into a
  /// tag as the place), a tag holds one item. Null = the receipt may be written.
  http.Response? _receiveRefusal(Map<String, dynamic> b) {
    final l = _line(b['inbound_line_id'] as int);
    final order = inboundOrders.where((o) => o['order_id'] == 7).firstOrNull;
    if (order == null) return _refuse('bad_state', 'Príjemka PR-7 je closed');
    if (!const ['open', 'partial', 'complete'].contains(l['status'])) {
      return _refuse('bad_state', 'Riadok ${l['line_no']} je ${l['status']}: ${l['error_text'] ?? ''}');
    }
    if (num.parse('${b['qty']}') <= 0) return _refuse('bad_qty', 'Počet musí byť väčší ako 0');
    if (num.parse('${b['qty']}') > qtyMax) return _refuse('bad_qty', 'Riadok zásoby by mal viac ako $qtyMax');
    final place = locations.entries.where((e) => e.value['location_id'] == b['location_id']).firstOrNull;
    if (place == null) return _refuse('not_found', 'Lokácia ${b['location_id']} neexistuje');
    if (place.value['kind'] == 'tag') {
      return _refuse('bad_location', 'Lokácia ${place.key} je nálepka — prijíma sa na lokáciu (s nálepkou)');
    }
    final tag = b['tag_code'] as String?;
    if (tag != null) {
      final holds = locations[tag]?['tag_item_id'] as int? ?? receivedTags[tag];
      if (holds != null && holds != l['item_id']) return _refuse('wrong_item', 'Nálepka $tag patrí inému artiklu');
    }
    return null;
  }

  /// Like receipt.py correct_receipt: only while the receipt is open, at most what the line has received and what
  /// is left in that stock row. Null = the undo may be written.
  http.Response? _undoRefusal(Map<String, dynamic> b) {
    final r = receipts[b['stock_id']];
    if (r == null) return _refuse('not_found', 'Zásoba ${b['stock_id']} neexistuje');
    if (!inboundLines.any((l) => l['line_id'] == r.$1)) return null; // a customer return: as before
    if (!inboundOrders.any((o) => o['order_id'] == 7 && o['status'] == 'receiving')) {
      return _refuse('bad_state', 'Príjemka PR-7 je closed — oprava už iba inventúrou');
    }
    final q = num.parse('${b['qty']}');
    if (q > num.parse('${_line(r.$1)['qty_received']}')) {
      return _refuse('bad_qty', 'Riadok má prijatých ${_line(r.$1)['qty_received']}');
    }
    if (undoneReceipts.contains(b['stock_id']) || q > r.$2) {
      return _refuse('insufficient_stock', 'Zásoba ${b['stock_id']} nemá voľných $q');
    }
    return null;
  }

  List<Map<String, Object?>> _stockAt(Map<String, String> q) => [
        for (final s in stock)
          if ((num.parse('${s['qty']}') > 0) &&
              (q['tag_code'] == null || s['location_code'] == q['tag_code']) &&
              (q['location_code'] == null || s['place_code'] == q['location_code']))
            s
      ];

  http.Response _json(int status, Object body) =>
      http.Response.bytes(utf8.encode(jsonEncode(body)), status, headers: {'content-type': 'application/json'});

  Future<http.Response> handle(http.Request r) async {
    final lose = loseNextGet != null && r.method == 'GET' && r.url.path.startsWith(loseNextGet!);
    final res = await _handle(r);
    if (lose) {
      loseNextGet = null;
      throw http.ClientException('connection reset');
    }
    if (res.statusCode >= 400 && res.statusCode < 500 && r.url.path.startsWith('/v1/commands/')) {
      final b = res.headers['content-type'] == 'application/json' ? jsonDecode(res.body) : null;
      lastRefusal = b is Map ? '${b['message']}' : res.body;
    }
    return res;
  }

  Future<http.Response> _handle(http.Request r) async {
    calls.add('${r.method} ${r.url.path}');
    if (latency > Duration.zero) await Future<void>.delayed(latency);
    final fail = failNext;
    if (fail != null) {
      failNext = null;
      return http.Response(fail.$2, fail.$1);
    }
    if (loseNextRequest && r.url.path.startsWith('/v1/commands/')) {
      loseNextRequest = false;
      throw http.ClientException('connection reset');
    }
    final token = (r.headers['Authorization'] ?? '').replaceFirst('Bearer ', '');
    final isDevice = token == deviceToken;
    final isSession = session != null && token == session;
    if (!isDevice && !isSession) return _json(401, {'error': 'invalid_token', 'message': 'Neplatný token'});
    final path = r.url.path;
    if (path.startsWith('/v1/commands/')) return _command(path.substring('/v1/commands/'.length), r);
    if (path.startsWith('/v1/work/count/')) {
      final id = int.parse(path.substring('/v1/work/count/'.length));
      return _json(200, {'count_location_id': id, 'status': countStarted ? 'counting' : 'pending', 'entries': entries});
    }
    if (path == '/v1/inbound-orders') {
      lastInboundQuery = {
        for (final e in r.url.queryParametersAll.entries) e.key: e.value.join(','),
      };
      final returns = lastInboundQuery['kind'] == 'customer_return';
      return _json(200, {'rows': returns ? returnOrders : inboundOrders, 'next_after_id': null});
    }
    if (path.startsWith('/v1/inbound-orders/')) {
      final id = int.parse(path.substring('/v1/inbound-orders/'.length));
      final ret = returnOrders.where((o) => o['order_id'] == id).firstOrNull;
      if (ret != null) return _json(200, {...ret, 'lines': returnLines[id], 'parts': []});
      final order = [...inboundOrders, ...closedInbound].firstWhere((o) => o['order_id'] == id);
      return _json(200, {...order, 'lines': inboundLines, 'parts': []});
    }
    if (path == '/v1/return-reasons') return _json(200, {'rows': returnReasons});
    if (path == '/v1/issue-reasons') return _json(200, {'rows': issueReasons});
    if (path == '/v1/borrowers') {
      final ident = r.url.queryParameters['ident']?.toUpperCase();
      return _json(200, {'rows': [for (final b in borrowers) if (ident == null || b['ident'] == ident) b]});
    }
    if (path == '/v1/loans') return _json(200, {'rows': loans, 'next_after_id': null});
    if (path.startsWith('/v1/parcels/')) {
      final p = parcels[path.substring('/v1/parcels/'.length)];
      return p == null ? _json(404, {'error': 'not_found', 'message': 'Balík neexistuje'}) : _json(200, p);
    }
    switch (path) {
      case '/v1/auth/me':
        return isDevice
            ? _json(200, {'device_id': 1, 'user_id': null, 'roles': [], 'commands': []})
            : _json(200, {
                'device_id': 1, 'user_id': userId, 'session_id': 9, 'roles': ['picker'],
                'commands': userCommands,
                'user': userId == 5
                    ? {'login': 'jano', 'display_name': 'Ján', 'lang': userLang}
                    : {'login': 'fero', 'display_name': 'Fero', 'lang': userLang},
                'ui_events': ?uiEvents,
              });
      case '/v1/ui-events':
        final b = jsonDecode(r.body) as Map<String, dynamic>;
        uiBatches.add(b);
        return _json(200, {'accepted': (b['events'] as List).length, 'enabled': uiEvents ?? false});
      case '/v1/auth/me/lang':
        if (!isSession) return _json(403, {'error': 'session_required', 'message': 'Iba prihlásený človek'});
        userLang = (jsonDecode(r.body) as Map<String, dynamic>)['lang'] as String?;
        return _json(200, {'lang': userLang});
      case '/v1/auth/login':
        final b = jsonDecode(r.body) as Map<String, dynamic>;
        logins.add(b);
        if ((b['login'] != 'jano' && b['login'] != 'fero' && b['badge'] != 'CARD-JANO') || b['pin'] != '1234') {
          return _json(401, {'error': 'bad_login', 'message': 'Nesprávne meno alebo PIN'});
        }
        session = 'sess-${calls.length}';
        userId = b['login'] == 'fero' ? 6 : 5;
        return _json(200, {
          'token': session, 'session_id': 9, 'roles': ['picker'], 'user': {'id': userId},
          if (idleMinutes != null) 'idle_minutes': idleMinutes,
        });
      case '/v1/auth/logout':
        session = null;
        loggedOut = true;
        return _json(200, {'ended': true});
      case '/v1/work/pick':
        lastPickQuery = r.url.queryParameters;
        return _json(200, {'rows': pickRows});
      case '/v1/work/run':
        return _json(200, {'run': runTaken && _runLive && !cartDropped ? _runJson() : null});
      case '/v1/work/merge':
        final at = r.url.queryParameters['location_id'];
        return _json(200, {'rows': at == null || at == '107' ? _mergeRows() : []});
      case '/v1/runs/12':
        return _json(200, _runJson());
      case '/v1/runs/12/sort':
        return _json(200, {'targets': _sortTargets(int.parse(r.url.queryParameters['item_id']!))});
      case '/v1/runs':
        return _json(200, {
          'rows': [if (runWaiting && !runTaken && pickRows.isNotEmpty) {'run_id': 12, 'status': 'open'}],
        });
      case '/v1/locations':
        final loc = locations[r.url.queryParameters['code']];
        return _json(200, {
          'rows': [if (loc != null) {...loc, 'code': r.url.queryParameters['code']}],
        });
      case '/v1/work/putaway':
        return _json(200, {'rows': [for (final s in _stockAt({})) if (s['place_code'] == 'RAMPA') s]});
      case '/v1/stock':
        return _json(200, {'rows': _stockAt(r.url.queryParameters), 'next_after_id': null});
      case '/v1/items':
        final id = items[r.url.queryParameters['code']];
        return _json(200, {
          'rows': [
            if (id != null)
              {'item_id': id, 'sku': id == 40 ? 'BRZ-100' : 'FIL-200', 'name': id == 40 ? 'Brzdové platničky' : 'Olejový filter', 'uom': 'ks'}
          ]
        });
      case '/v1/work/count':
        return _json(200, {'rows': countRows});
    }
    return _json(404, {'error': 'not_found', 'message': path});
  }

  Future<http.Response> _command(String name, http.Request r) async {
    final b = jsonDecode(r.body) as Map<String, dynamic>;
    final step = b['step_id'] as String;
    commands.add({'command': name, ...b});
    final done = _steps[step];
    if (done != null) {
      // like the real server: the same step id with other data is an error, not the stored answer
      final first = commands.firstWhere((c) => c['step_id'] == step);
      String body(Map<String, dynamic> c) => jsonEncode({...c}..remove('client_time'));
      if (body(first) != body({'command': name, ...b})) {
        refused++;
        return _json(409, {'error': 'step_conflict', 'message': 'Krok $step už bol použitý s inými údajmi'});
      }
      return _json(200, {...done, 'replayed': true});
    }
    Map<String, dynamic> result;
    switch (name) {
      case 'take_next_run':
        if ((runTaken || runWaiting) && pickRows.isNotEmpty) {
          result = {'run_id': 12, 'taken': !runTaken, 'method': 'cluster', 'tasks_left': pickRows.length};
          runTaken = true;
        } else {
          result = {'run_id': null, 'reason': 'empty'};
        }
      case 'start_run':
        cartCode = b['cart_code'] as String?;
        result = {'run_id': b['run_id'], 'status': 'in_progress', 'cart_code': cartCode};
      case 'collect_stop':
        final rows = [
          for (final x in pickRows) if (x['item_id'] == b['item_id'] && x['location_id'] == b['location_id']) x
        ];
        pickRows.removeWhere(rows.contains);
        onCart.addAll(rows);
        result = {'run_id': b['run_id'], 'item_id': b['item_id'], 'qty': b['qty']};
      case 'sort_item':
        final p = parcels.values.firstWhere((x) => x['parcel_id'] == b['parcel_id']);
        final row = onCart.where((x) => x['item_id'] == b['item_id'] && x['order_id'] == p['outbound_order_id']).firstOrNull;
        if (row == null) {
          return _json(409, {'error': 'wrong_parcel', 'message': 'Tento artikel do tohto balíka nepatrí',
                             'data': {'targets': _sortTargets(b['item_id'] as int)}});
        }
        onCart.remove(row);
        result = {'run_id': b['run_id'], 'order_id': row['order_id'], 'slot_no': row['slot_no'], 'qty': b['qty']};
      case 'drop_cart':
        if (b['location_id'] != 107) {
          return _json(409, {'error': 'wrong_location', 'message': 'Vozík patrí na iné miesto',
                             'data': {'location_id': 107}});
        }
        cartDropped = true;
        for (final o in mergeOrders) {
          for (final p in o['parts'] as List) {
            if ((p as Map)['cart_code'] == cartCode) p['ready'] = true;
          }
        }
        result = {'run_id': b['run_id'], 'location_id': 107};
      case 'merge_order':
        final resp = _merge(b);
        if (resp.statusCode != 200) return resp;
        result = jsonDecode(resp.body) as Map<String, dynamic>;
      case 'leave_run':
        runTaken = false;
        result = {'run_id': b['run_id'], 'status': 'open'};
      case 'open_parcel':
        final id = 50 + parcels.length;
        parcels[b['sscc'] as String] = {
          'parcel_id': id, 'sscc': b['sscc'], 'outbound_order_id': b['order_id'], 'status': 'open',
        };
        result = {'parcel_id': id};
      case 'pick':
        final task = pickRows.where((x) => x['task_id'] == b['task_id']).firstOrNull;
        if (task == null) {
          refused++;
          return _json(409, {'error': 'task_closed', 'message': 'Úloha je už uzavretá'});
        }
        final tag = b['tag_code'] as String?;
        if (tag != null) {
          final t = locations[tag];
          if (t == null) {
            refused++;
            return _json(409, {'error': 'unknown_tag', 'message': 'Nálepka $tag nie je v systéme'});
          }
          if (t['tag_item_id'] != task['item_id']) {
            refused++;
            return _json(409, {'error': 'wrong_item', 'message': 'Nálepka $tag patrí inému artiklu'});
          }
        }
        final parcelId = b['parcel_id'];
        if (parcelId != null &&
            !parcels.values.any((p) => p['parcel_id'] == parcelId && p['status'] == 'open' &&
                p['outbound_order_id'] == task['order_id'])) {
          refused++;
          return _json(409, {'error': 'bad_parcel', 'message': 'Balík nie je otvorený balík tejto výdajky'});
        }
        final at = b['location_id'];
        if (itemPlaces != null && at != null && !(itemPlaces![task['item_id']]?.contains(at) ?? false)) {
          refused++;
          return _json(409, {'error': 'insufficient_stock',
                             'message': 'Na naskenovanom mieste systém tento artikel neeviduje'});
        }
        if (replanFirstPick) {
          replanFirstPick = false;
          return _json(202, {'status': 'pending_replan', 'code': 'reserved_by_other', 'replan_ids': [77]});
        }
        if (expireFirstPick) {
          expireFirstPick = false;
          pickRows[0] = {...pickRows[0], 'location_id': 102, 'place_code': 'B-05-01', 'location_code': 'B-05-01'};
          return _json(202, {'status': 'pending_replan', 'code': 'expired', 'replan_ids': [78],
                             'message': 'Dávka na tomto mieste je po dátume spotreby'});
        }
        final rest = num.parse('${task['qty_to_pick']}');
        final q = num.parse('${b['qty']}');
        if (itemPlaces != null && q > rest) {
          refused++;
          return _json(409, {'error': 'over_pick', 'message': 'Úloha má na vychystanie $rest, nie $q'});
        }
        picks++;
        pickedQty[task['task_id'] as int] = (pickedQty[task['task_id']] ?? 0) + q;
        if (itemPlaces != null && q < rest) {
          task['qty_to_pick'] = '${rest - q}';                   // a part: the rest stays to pick
        } else {
          pickRows.removeWhere((x) => x['task_id'] == b['task_id']);
        }
        result = {'task_id': b['task_id'], 'task_status': 'done', 'ask': ?askAfterPick};
      case 'pick_short' || 'pick_later' when !pickRows.any((x) => x['task_id'] == b['task_id']):
        refused++;
        return _json(409, {'error': 'task_closed', 'message': 'Úloha je už uzavretá'});
      case 'pick_short':
        pickRows.removeWhere((x) => x['task_id'] == b['task_id']);
        result = {'task_id': b['task_id'], 'short': '2.000'};
      case 'pick_later':
        final i = pickRows.indexWhere((x) => x['task_id'] == b['task_id']);
        pickRows.add(pickRows.removeAt(i));
        result = {'task_id': b['task_id'], 'later_by': 1};
      case 'close_parcel':
        final p = parcels.values.where((x) => x['parcel_id'] == b['parcel_id']).firstOrNull;
        if (p == null || p['status'] != 'open') {
          refused++;
          return _json(409, {'error': 'bad_parcel', 'message': 'Balík nie je otvorený balík tejto výdajky'});
        }
        p['status'] = 'closed';
        result = {'parcel_id': b['parcel_id'], 'status': 'closed'};
      case 'putaway':
        final s = stock.firstWhere((x) => x['stock_id'] == b['stock_id']);
        final left = num.parse('${s['qty']}') - num.parse('${b['qty']}');
        if (left < 0) return _json(409, {'error': 'insufficient_stock', 'message': 'Na lokácii je málo'});
        s['qty'] = '$left';
        result = {'from_stock_id': s['stock_id'], 'to_location_id': b['to_location_id'], 'qty': b['qty']};
      case 'receive':
        final no = _receiveRefusal(b);
        if (no != null) return no;
        final tag = b['tag_code'] as String?;
        if (tag != null && locations[tag] == null) receivedTags[tag] = _line(b['inbound_line_id'] as int)['item_id'] as int;
        inboundOrders.firstWhere((o) => o['order_id'] == 7)['status'] = 'receiving';
        final q = num.parse('${b['qty']}');
        final stockId = 900 + receipts.length;
        receipts[stockId] = (b['inbound_line_id'] as int, q);
        _addReceived(b['inbound_line_id'] as int, q);
        final l = _line(b['inbound_line_id'] as int);
        result = {'stock_id': stockId, 'qty_received': l['qty_received'], 'line_status': l['status']};
      case 'correct_receipt':
        final no = _undoRefusal(b);
        if (no != null) return no;
        undoneReceipts.add(b['stock_id'] as int);
        final (lineId, q) = receipts[b['stock_id']]!;
        _addReceived(lineId, -q);
        result = {'qty_received': _line(lineId)['qty_received']};
      case 'create_return':
        final id = 70 + returnOrders.length - 1;
        returnOrders.add({'order_id': id, 'erp_doc_no': 'VR$id', 'origin': 'wms', 'orig_doc_no': b['orig_doc_no'],
                          'kind': 'customer_return', 'status': 'expected', 'line_count': 0, 'qty_expected': '0',
                          'qty_received': '0'});
        returnLines[id] = [];
        result = {'order_id': id, 'erp_doc_no': 'VR$id', 'orig_doc_no': b['orig_doc_no']};
      case 'receive_return':
        if (b['condition'] == 'damaged' && b['location_id'] != 106) {
          return _json(409, {'error': 'quarantine_required', 'message': 'Poškodený tovar patrí do karantény'});
        }
        result = _receiveReturn(b);
      case 'issue_stock' when (b['issue_lines'] as List).any((l) => l['location_id'] == 101 && l['item_id'] == 40):
        return _json(409, {'error': 'tag_required', 'message': 'Artikel je tu na nálepke — naskenuj nálepku (TG0000000026)'});
      case 'issue_stock':
        result = {'issue_id': 31, 'issue_no': 'VY31', 'erp_system_id': 1, 'lines': b['issue_lines']};
      case 'lend':
        result = _lend(b);
      case 'return_loan':
        if (b['condition'] == 'damaged' && b['location_id'] != 106) {
          return _json(409, {'error': 'quarantine_required', 'message': 'Poškodená vec patrí do karantény'});
        }
        result = _returnLoan(b);
      case 'lose_loan':
        result = {..._returnLoan(b), 'issue_id': 32, 'issue_no': 'VY32'};
      case 'cancel_return':
        returnOrders.removeWhere((o) => o['order_id'] == b['order_id']);
        result = {'order_id': b['order_id'], 'status': 'cancelled'};
      case 'close_receipt' when returnOrders.any((o) => o['order_id'] == b['order_id']):
        returnOrders.removeWhere((o) => o['order_id'] == b['order_id']);
        result = {'order_id': b['order_id'], 'status': 'closed', 'discrepancies': 0};
      case 'close_receipt':
        final resp = _closeReceipt(b);
        if (resp.statusCode != 200) return resp;
        result = jsonDecode(resp.body) as Map<String, dynamic>;
      case 'count_scan':
        final res = _countScan(b);
        if (res is http.Response) return res;
        result = res as Map<String, dynamic>;
      case 'finish_location':
        if (!countRows.any((r) => r['location_id'] == b['location_id'] && r['count_id'] == b['count_id'])) {
          return _refuse('not_found', 'Lokácia ${b['location_id']} nemá v inventúre ${b['count_id']} otvorené kolo');
        }
        final todo = entries.where((e) => e['entered'] != true || e['needs_recount'] == true).length;
        final round = countRows.firstWhere((r) => r['location_id'] == b['location_id'] && r['count_id'] == b['count_id']);
        countRows.remove(round);
        if (todo > 0) _recountRound(round);
        result = {'count_id': b['count_id'], 'status': todo > 0 ? 'incomplete' : 'done', 'changes': []};
      case 'tag_move':
        for (final s in stock.where((x) => x['location_code'] == b['tag_code'])) {
          s['place_code'] = 'A-01-02';
        }
        result = {'moved': true, 'to': b['to_location_id']};
      default:
        result = {'ok': true};
    }
    _steps[step] = result;
    acceptedSteps.add(step);
    if (loseNextAnswer) {
      loseNextAnswer = false;
      throw http.ClientException('connection reset');
    }
    final proxy = proxyNextAnswer;
    if (proxy != null) {
      proxyNextAnswer = null;
      return http.Response('<html>Gateway error</html>', proxy); // the reverse proxy gave up, the step is written
    }
    return _json(200, result);
  }

  Iterable<Map<String, dynamic>> sent(String command) => commands.where((c) => c['command'] == command);
}

Session newSession(FakeServer server, [MemoryStore? store]) =>
    Session(store ?? MemoryStore(), clientFactory: (s) => ApiClient(s, client: MockClient(server.handle)));
