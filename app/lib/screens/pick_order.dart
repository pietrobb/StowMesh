import 'package:flutter/material.dart';

import '../api.dart';
import '../app_scope.dart';
import '../scan.dart';
import '../steps.dart';
import '../widgets/scan_bar.dart';
import '../theme/stow_theme.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';
import 'pick_list.dart';

enum PickStage { parcel, place, item, qty, done }

/// The server refused the place of a pick (goods not there, quarantine, tag needed…): scan the place again.
const _placeRefused = {
  'insufficient_stock', 'not_pickable', 'unknown_tag', 'wrong_item', 'empty_tag', 'tag_required', 'wrong_location',
};

/// Picking one order step by step: parcel label, then for every place in the walk order the place (or its tag),
/// the item and the quantity. Each step goes to the server with its own step id; a step that did not get an
/// answer is sent again with the same id, so it is never written twice.
class PickOrderScreen extends StatefulWidget {
  const PickOrderScreen({super.key, required this.orderId, required this.docNo, this.runId});

  final int orderId;
  final String docNo;
  final int? runId; // only the stops of this run (a part of the order in another zone belongs to another run)

  @override
  State<PickOrderScreen> createState() => _PickOrderScreenState();
}

class _PickOrderScreenState extends State<PickOrderScreen> with ScanListener, WorkSteps {
  List<PickRow>? _rows;
  PickStage _stage = PickStage.parcel;
  int? _parcelId;
  String? _sscc;
  int? _locationId; // scanned place
  String? _tagCode; // scanned tag (instead of a place)
  bool _manual = false; // item confirmed by typing, not scanning
  String? _scannedPlace; // the place scanned (can differ from the task's)
  int _total = 0; // places of the document when the screen opened (for the progress)
  int _parcels = 0; // parcels closed here
  final _qty = TextEditingController();
  bool _qtyTyped = false; // a digit was typed on the keypad (the first one replaces the proposal)

  PickRow? get _current => (_rows == null || _rows!.isEmpty) ? null : _rows!.first;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_rows == null && !busy) _load();
  }

  @override
  void dispose() {
    _qty.dispose();
    super.dispose();
  }

  /// Loads the rows; false when it failed ([quiet]: without the red error — the caller says what happened).
  Future<bool> _load({bool quiet = false}) async {
    busy = true; // no setState: also called from didChangeDependencies
    try {
      final r = await withSession(
          context,
          (s) => s.api!.get('/v1/work/pick', token: s.token, query: {
                'order_id': widget.orderId,
                if (widget.runId != null) 'run_id': widget.runId,
              }));
      if (!mounted) return false;
      setState(() {
        _rows = [for (final x in r['rows'] as List) PickRow.fromJson(x as Map<String, dynamic>)];
        _resetPlace();
      });
      return true;
    } catch (e) {
      if (!quiet) fail(e);
      return false;
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  void _resetPlace() {
    _locationId = null;
    _tagCode = null;
    _scannedPlace = null;
    _manual = false;
    if (_current == null) {
      _stage = PickStage.done;
    } else if (_parcelId == null) {
      _stage = PickStage.parcel;
    } else {
      _stage = PickStage.place;
    }
  }

  /// The rows did not load (lost answer when the document opened): only "Retry" makes sense.
  @override
  bool get canReload => _rows == null && !busy;

  @override
  void onScan(Scan scan) {
    if (blocked) return;
    if (_rows == null) {
      fail(t('err.network')); // without the rows a scan cannot be taken: say so, "Retry" loads them
      return;
    }
    final code = scan.code.trim();
    switch (_stage) {
      case PickStage.parcel:
        _scanParcel(code);
      case PickStage.place:
        _scanPlace(code.toUpperCase());
      case PickStage.item:
      case PickStage.qty: // another item or place corrects the step before it
        _scanItem(code, scan.manual);
      case PickStage.done:
        break;
    }
  }

  /// Keypad: digits set the quantity, Enter confirms, ESC goes one step back.
  @override
  void onKey(PadKey key) {
    if (blocked) return;
    switch (key.kind) {
      case PadKind.char when _stage == PickStage.qty && key.isDigit:
        final text = _qtyTyped ? _qty.text : '';
        _qtyTyped = true;
        _qty.text = text + key.char!.replaceAll(',', '.');
      case PadKind.backspace when _stage == PickStage.qty:
        _qtyTyped = true;
        final text = _qty.text;
        _qty.text = text.isEmpty ? '' : text.substring(0, text.length - 1);
      case PadKind.enter when _stage == PickStage.qty:
        _confirm();
      case PadKind.escape when _stage == PickStage.qty && _tagCode == null:
        setState(() => _stage = PickStage.item);
      case PadKind.escape when _stage == PickStage.qty || _stage == PickStage.item:
        setState(_resetPlace);
      default:
        break;
    }
  }

  @override
  Future<void> onRejected(ApiException e) async {
    if (e.code == 'task_closed' || e.code == 'expired' || e.code == 'over_pick') {
      await _load(); // expired: the task got another place; over_pick: the task changed meanwhile
    } else if (_placeRefused.contains(e.code) && _stage == PickStage.qty && mounted) {
      setState(_resetPlace); // the error stays; the picker scans the place again
    } else if (e.code == 'bad_parcel' && mounted) {
      setState(() {
        _parcelId = null;
        _sscc = null;
        _resetPlace();
      });
    }
  }

  Future<void> _scanParcel(String label) async {
    final code = ssccOf(label);
    if (code == null) {
      fail(t('pick.not_sscc', {'code': label}));
      return;
    }
    await guard(() async {
      int parcelId;
      try {
        final p = await withSession(context, (s) => s.api!.get('/v1/parcels/$code', token: s.token));
        if (p['outbound_order_id'] != widget.orderId || p['status'] != 'open') {
          fail(t('pick.parcel_other'));
          return;
        }
        parcelId = p['parcel_id'] as int;
      } on ApiException catch (e) {
        if (e.status != 404) rethrow;
        final r = await run(WorkStep('open_parcel', {'order_id': widget.orderId, 'sscc': code}));
        if (r == null) return;
        parcelId = r['parcel_id'] as int;
      }
      if (!mounted) return;
      _parcelId = parcelId;
      _sscc = code;
      _resetPlace();
      ok();
    });
  }

  Future<void> _scanPlace(String code) async {
    if (tagRe.hasMatch(code)) {
      _atTag(code);
      return;
    }
    await guard(() async {
      final place = await _findPlace(code);
      if (place == null) {
        fail(t('pick.unknown_place', {'code': code}));
        return;
      }
      _atPlace(place);
    });
  }

  Future<Map<String, dynamic>?> _findPlace(String code) async {
    final r = await withSession(context, (s) => s.api!.get('/v1/locations', token: s.token, query: {'code': code}));
    final rows = r['rows'] as List;
    return rows.isEmpty ? null : rows.first as Map<String, dynamic>;
  }

  void _atTag(String code) {
    _tagCode = code;
    _locationId = null;
    _scannedPlace = null;
    _manual = false;
    _toQty(_current!);
    ok();
  }

  /// A place was scanned (in any step of the row): the row continues from the item.
  void _atPlace(Map<String, dynamic> place) {
    final row = _current!;
    final found = place['code'] as String; // the server's code: the scan may differ in case or prefix
    _locationId = place['location_id'] as int;
    _tagCode = null;
    _scannedPlace = found;
    _manual = false;
    _stage = PickStage.item;
    bool at(PickRow x) => found == x.placeCode || found == x.locationCode;
    if (at(row)) {
      ok();
      return;
    }
    final other = _rows!.where(at).firstOrNull; // a place of another row: the picker went there first
    if (other != null) {
      _switchTo(other);
      ok(t('pick.switched', {'sku': other.sku}));
    } else {
      warn(t('pick.other_place'));
    }
  }

  /// The picker takes another row of the document first: it goes to the top, the rest keeps the walk order.
  /// No "later" is sent, so skipping a row is not a sign of a missing piece.
  void _switchTo(PickRow row) {
    _rows!
      ..remove(row)
      ..insert(0, row);
  }

  /// The item — or a place / tag scanned instead (the picker corrects the place before the item).
  Future<void> _scanItem(String code, bool manual) async {
    if (tagRe.hasMatch(code.toUpperCase())) {
      _atTag(code.toUpperCase());
      return;
    }
    await guard(() async {
      final r = await withSession(context, (s) => s.api!.get('/v1/items', token: s.token, query: {'code': code}));
      final ids = {for (final x in r['rows'] as List) (x as Map<String, dynamic>)['item_id']};
      if (ids.isEmpty) {
        final place = await _findPlace(code.toUpperCase());
        if (place != null && mounted) {
          _atPlace(place);
          return;
        }
      }
      var row = _current!;
      String? text;
      if (!ids.contains(row.itemId)) {
        // An item of another row: prefer the row at the scanned place, else the first row with that item
        // (then it is the same item from another place, which the server checks).
        final match = _rows!.where((x) => ids.contains(x.itemId));
        final other = match.where((x) => x.placeCode == _scannedPlace || x.locationCode == _scannedPlace).firstOrNull ??
            match.firstOrNull;
        if (other == null) {
          fail(t('pick.wrong_item', {'code': code}));
          return;
        }
        _switchTo(other);
        row = other;
        text = t('pick.switched', {'sku': other.sku});
      }
      _manual = manual;
      _toQty(row);
      ok(text);
    });
  }

  void _toQty(PickRow row) {
    _qty.text = row.qty;
    _qtyTyped = false;
    _stage = PickStage.qty;
  }

  /// The step is "busy" only while it is on the way; questions to the person come after it.
  Future<void> _send(WorkStep step) async {
    Map<String, dynamic>? r;
    await guard(() async => r = await run(step));
    if (r != null && mounted) await _after(step, r!);
  }

  @override
  Future<void> retry() async {
    final step = pending;
    if (step == null) {
      if (_rows == null && await _load() && mounted) setState(() => error = null);
      return;
    }
    await _send(step);
  }

  Future<void> _confirm() async {
    final row = _current!;
    final q = parseQty(_qty.text);
    if (q == null) {
      fail(t('pick.bad_qty'));
      return;
    }
    final step = WorkStep('pick', {
      'task_id': row.taskId,
      'qty': formatQty(q.toString()),
      'parcel_id': _parcelId,
      if (_tagCode != null) 'tag_code': _tagCode else 'location_id': _locationId,
      'entry_method': _manual ? 'manual' : 'scan',
    });
    await _send(step);
  }

  Future<void> _short() async {
    final row = _current!;
    final yes = await askYesNo(t('pick.short_q', {'sku': row.sku, 'place': row.placeCode}), careful: true);
    if (yes != true || !mounted) return;
    final step = WorkStep('pick_short', {'task_id': row.taskId, 'location_id': row.locationId, 'reason': 'not_found'});
    await _send(step);
  }

  Future<void> _later() async {
    final row = _current!;
    final step = WorkStep('pick_later', {'task_id': row.taskId, 'location_id': row.locationId});
    await _send(step);
  }

  /// What happens after a successful step: questions from the server, then the next place.
  Future<void> _after(WorkStep step, Map<String, dynamic> r) async {
    if (step.command == 'open_parcel') {
      // only after Retry of a lost answer ([_scanParcel] sends it itself): the parcel is open, take it
      setState(() {
        _parcelId = r['parcel_id'] as int;
        _sscc = step.args['sscc'] as String;
        _resetPlace();
      });
      ok();
      return;
    }
    if (step.command == 'close_parcel') {
      // a lost answer sent again by Retry ends here too: the closed parcel never stays the current one (simulator)
      if (r['status'] != 'cancelled') _parcels++; // an empty parcel the server cancels instead of closing
      if (_current == null) {
        Navigator.pop(context);
        return;
      }
      _newParcel();
      ok();
      return;
    }
    final row = _current;
    String? text;
    if (step.command == 'pick' && row != null) {
      text = t('pick.picked', {'qty': step.args['qty'], 'uom': row.uom});
      final ask = r['ask'];
      if (ask is Map<String, dynamic>) await _answer(ask, row);
      if (r['count_task'] != null) text = '$text. ${t('pick.count_task')}';
    }
    if (!mounted || pending != null) return; // the answer to the question got lost: "Retry" stays on screen
    if (row != null) setState(() => _applyLocally(step, row));
    ok(text);
    var loaded = false;
    await guard(() async => loaded = await _load(quiet: true));
    if (!mounted) return;
    if (!loaded) {
      // the step is written, only the list did not come: say so, never offer the same pick again (review v16 A1)
      warn(text == null ? t('pick.list_not_loaded') : '$text. ${t('pick.list_not_loaded')}');
    } else if (text != null && error == null) {
      setState(() => info = text);
    }
  }

  /// The step is written: the list changes here at once (the picked row shrinks or goes, "later" goes last,
  /// "not found" goes), so a lost reload cannot show the same step as still to do — a second Enter after a lost
  /// reload wrote a second piece (review v16 A1).
  void _applyLocally(WorkStep step, PickRow row) {
    final i = _rows!.indexOf(row);
    if (i < 0) return;
    if (step.command == 'pick_later') {
      _rows!
        ..removeAt(i)
        ..add(row);
      _resetPlace();
      return;
    }
    if (step.command != 'pick' && step.command != 'pick_short') return;
    final left = step.command == 'pick_short' ? 0 : (num.tryParse(row.qty) ?? 0) - (num.tryParse('${step.args['qty']}') ?? 0);
    if (left > 0.0005) {
      _rows![i] = PickRow(
        taskId: row.taskId,
        orderId: row.orderId,
        docNo: row.docNo,
        sku: row.sku,
        itemName: row.itemName,
        uom: row.uom,
        placeCode: row.placeCode,
        locationCode: row.locationCode,
        qty: formatQty(left.toStringAsFixed(3)),
        later: row.later,
        itemId: row.itemId,
        locationId: row.locationId,
      );
    } else {
      _rows!.removeAt(i);
    }
    _resetPlace();
  }

  /// Server asks after the pick whether the place is empty / how much is left (wrong answer = signal).
  Future<void> _answer(Map<String, dynamic> ask, PickRow row) async {
    final question = ask['question'] as String;
    final place = _scannedPlace ?? row.placeCode; // the place the goods were taken from
    final text = question == 'empty'
        ? t('ask.empty', {'place': place, 'sku': row.sku})
        : t('ask.remaining', {'place': place, 'qty': formatQty('${ask['qty']}'), 'uom': row.uom, 'sku': row.sku});
    final yes = await askYesNo(text);
    if (yes == null || !mounted) return;
    await guard(() => run(WorkStep('answer_check',
        {'location_id': ask['location_id'], 'item_id': ask['item_id'], 'question': question, 'ok': yes})));
  }

  /// Closes the current parcel: at the end of the document back to the list, otherwise the next parcel.
  /// In the middle of the document it asks first: on a reader the button sits beside "+" and a glove closed the
  /// open parcel by mistake (review v16 A4).
  Future<void> _closeParcel({bool ask = false}) async {
    final id = _parcelId;
    if (id == null) return;
    if (ask &&
        await askYesNo(t('pick.close_parcel_q', {'sscc': _sscc ?? ''}), icon: Icons.inventory, careful: true) !=
            true) {
      return;
    }
    if (!mounted) return;
    await _send(WorkStep('close_parcel', {'parcel_id': id})); // the closing goes on in [_after], also after Retry
  }

  /// A refusal shown in red stays: "+" pressed right after a step must not hide why the step did not go
  /// (simulator, seed 896103); the next parcel scanned clears it.
  void _newParcel() => setState(() {
        _parcelId = null;
        _sscc = null;
        _stage = _current == null ? PickStage.done : PickStage.parcel;
      });

  String _prompt() {
    final row = _current;
    return switch (_stage) {
      PickStage.parcel => t('pick.scan_parcel'),
      PickStage.place => t('pick.scan_place', {'place': row?.placeCode ?? ''}),
      PickStage.item => t('pick.scan_item'),
      PickStage.qty => t('pick.check_qty'),
      PickStage.done => t('pick.done', {'no': widget.docNo}),
    };
  }

  Widget? _scanBar(PickRow? row) => switch (_stage) {
        PickStage.parcel => ScanBar(
            prompt: _prompt(),
            kind: ScanKind.package,
            title: t('pick.parcel_label'),
            hint: t('pick.sscc_hint'),
            keyboardType: TextInputType.number),
        PickStage.place => ScanBar(prompt: _prompt(), kind: ScanKind.location, target: row?.placeCode),
        PickStage.item => ScanBar(prompt: _prompt(), kind: ScanKind.article, target: row?.sku),
        PickStage.qty => ScanBar(
            prompt: _prompt(), kind: ScanKind.count, label: t('scan.l.check'), title: t('pick.and_confirm')),
        PickStage.done => null,
      };

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final row = _current;
    final rows = _rows;
    if (rows != null && rows.length > _total) _total = rows.length;
    final left = rows?.length ?? 0;
    final working = row != null && _stage != PickStage.done;
    return WorkScaffold(
      title: t('pick.title'),
      docNo: widget.docNo,
      busy: busy,
      error: error,
      progress: HeaderProgress(done: _total - left, total: _total, label: t('pick.places_done')),
      strip: Column(mainAxisSize: MainAxisSize.min, children: [
        SegmentBar(done: _total - left, total: _total),
        if (_stage != PickStage.done) _parcelStrip(),
      ]),
      messages: messages(theme),
      scanBar: _scanBar(row),
      body: ListView(
        padding: EdgeInsets.all(isCompact(context) ? 6 : StowSizes.screenPadding),
        children: [
          if (working) _task(row),
          if (_stage == PickStage.done && rows != null) _done(),
        ],
      ),
      secondary: [
        // on a reader's small screen the quantity step keeps the room for the task; ESC / a scan goes back
        if (working && _stage != PickStage.parcel && !(isCompact(context) && _stage == PickStage.qty)) ...[
          OutlinedButton.icon(
            key: const Key('pick.short'),
            onPressed: blocked ? null : _short,
            icon: const Icon(Icons.search_off),
            label: Text(t('pick.short')),
          ),
          OutlinedButton.icon(
            key: const Key('pick.later'),
            onPressed: blocked ? null : _later,
            icon: const Icon(Icons.schedule),
            label: Text(t('pick.later_btn')),
          ),
        ],
      ],
      primary: switch (_stage) {
        PickStage.qty when row != null => FilledButton.icon(
            key: const Key('pick.confirm'),
            onPressed: blocked ? null : _confirm,
            icon: const Icon(Icons.check),
            label: ListenableBuilder(
              listenable: _qty,
              builder: (_, _) => Text(t('pick.confirm_qty', {'qty': _qty.text, 'uom': row.uom}),
                  overflow: TextOverflow.ellipsis),
            ),
          ),
        PickStage.done when rows != null => _parcelId != null
            ? FilledButton.icon(
                key: const Key('pick.close_parcel'),
                onPressed: busy ? null : _closeParcel,
                icon: const Icon(Icons.inventory),
                label: Text(t('pick.close_parcel').toUpperCase()),
              )
            : FilledButton.icon(
                key: const Key('pick.to_list'),
                onPressed: () => Navigator.pop(context),
                icon: const Icon(Icons.list),
                label: Text(t(widget.runId == null ? 'pick.to_list' : 'run.back')),
              ),
        _ => null,
      },
    );
  }

  /// Current parcel, or none yet; New / Close.
  Widget _parcelStrip() {
    final muted = Theme.of(context).colorScheme.onSurfaceVariant;
    final c = context.stowColors;
    if (_sscc == null) {
      return InfoStrip(
        icon: Icons.inventory_2_outlined,
        child: Text(t('pick.no_parcel'),
            key: const Key('pick.parcel'), style: TextStyle(fontSize: 17, fontWeight: FontWeight.w600, color: muted)),
      );
    }
    final small = isCompact(context);
    return InfoStrip(
      icon: Icons.inventory_2,
      iconColor: c.package,
      actionGap: small ? 24 : 16, // a glove beside "+" must not land on "close"
      actions: [
        if (small) // a reader's narrow screen: "+" alone, the end of the label code
          IconButton.outlined(
            key: const Key('pick.new_parcel'),
            tooltip: t('pick.new_btn'),
            onPressed: blocked ? null : _newParcel,
            icon: const Icon(Icons.add),
          )
        else
          OutlinedButton.icon(
            key: const Key('pick.new_parcel'),
            style: stripButton,
            onPressed: blocked ? null : _newParcel,
            icon: const Icon(Icons.add, size: 20),
            label: Text(t('pick.new_btn')),
          ),
        OutlinedButton.icon(
          key: const Key('pick.close_parcel_now'),
          style: stripButton,
          onPressed: blocked ? null : () => _closeParcel(ask: true),
          icon: const Icon(Icons.inventory, size: 20),
          label: Text(t('pick.close_btn')),
        ),
      ],
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, mainAxisSize: MainAxisSize.min, children: [
        FieldLabel(t('pick.l.parcel')),
        Text(small && _sscc!.length > 8 ? '…${_sscc!.substring(_sscc!.length - 8)}' : _sscc!,
            key: const Key('pick.parcel'), overflow: TextOverflow.ellipsis, style: monoStyle(context, small ? 15 : 17)),
      ]),
    );
  }

  Widget _task(PickRow row) {
    final c = context.stowColors;
    final placeDone = _stage == PickStage.item || _stage == PickStage.qty;
    final itemDone = _stage == PickStage.qty;
    final otherPlace = placeDone && _scannedPlace != null && _scannedPlace != row.placeCode &&
        _scannedPlace != row.locationCode;
    final placeMark = !placeDone
        ? (_stage == PickStage.place ? StepMark.current : StepMark.todo)
        : (otherPlace ? StepMark.warn : StepMark.done);
    final itemMark = itemDone ? StepMark.done : (_stage == PickStage.item ? StepMark.current : StepMark.todo);
    final current = switch (_stage) {
      PickStage.parcel => c.package,
      PickStage.place => c.locationText,
      PickStage.item => c.articleText,
      _ => null,
    };
    final steps = StepBar(current: current, steps: [
      (t('pick.l.parcel'), _parcelId == null ? StepMark.current : StepMark.done),
      (t('pick.l.place'), placeMark),
      (t('pick.l.item'), itemMark),
      (t('pick.l.qty'), _stage == PickStage.qty ? StepMark.current : StepMark.todo),
    ]);
    final placeCodes = Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text(row.placeCode, key: const Key('pick.place'), style: context.stowText.locationHero.copyWith(
          fontSize: placeDone ? (isCompact(context) ? 28 : 40) : null, color: c.locationText)),
      if (row.locationCode != row.placeCode) Text(row.locationCode, style: monoStyle(context, 18, c.locationText)),
    ]);
    final itemText = Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text(row.sku, key: const Key('pick.sku'),
          style: monoStyle(context, (_stage == PickStage.item ? 30 : 24) * (isCompact(context) ? 0.8 : 1), c.articleText)),
      Text(row.itemName, style: TextStyle(fontSize: isCompact(context) ? 15 : 18, height: 1.25)),
    ]);
    // a reader's small screen: the scan bar says what to do, so no step bar; smaller codes
    final small = isCompact(context);
    if (_stage == PickStage.qty) {
      final mark = small ? 22.0 : 30.0;
      return TaskCard(children: [
        Row(children: [
          Icon(otherPlace ? Icons.warning : Icons.check_circle, size: mark, color: otherPlace ? c.warn : c.done),
          const SizedBox(width: 10),
          Expanded(child: Text(_tagCode ?? _scannedPlace ?? row.placeCode,
              style: monoStyle(context, small ? 24 : 36, c.locationText))),
        ]),
        SizedBox(height: small ? 4 : 10),
        Row(children: [
          Icon(Icons.check_circle, size: mark, color: c.done),
          const SizedBox(width: 10),
          Expanded(child: Text.rich(key: const Key('pick.sku'), TextSpan(children: [
            TextSpan(text: row.sku, style: monoStyle(context, small ? 18 : 20, c.articleText)),
            TextSpan(text: '  ${row.itemName}'),
          ]), maxLines: small ? 2 : null, overflow: small ? TextOverflow.ellipsis : null,
              style: TextStyle(fontSize: small ? 15 : 18))),
        ]),
        Divider(height: small ? 14 : 28),
        if (!small) ...[
          FieldLabel(t('pick.qty_to_pick'), align: TextAlign.center),
          const SizedBox(height: 8),
        ],
        QtyField(controller: _qty, uom: row.uom, fieldKey: const Key('pick.qty'), small: small),
        if (!small) ...[
          const SizedBox(height: 16),
          steps,
          if (_rows!.length > 1) ...[
            const SizedBox(height: 8),
            Text(t('pick.left', {'n': _rows!.length}), style: Theme.of(context).textTheme.bodySmall),
          ],
        ],
      ]);
    }
    return TaskCard(children: [
      if (placeDone)
        Row(children: [
          Icon(otherPlace ? Icons.warning : Icons.check_circle, size: 30, color: otherPlace ? c.warn : c.done),
          const SizedBox(width: 10),
          Expanded(child: otherPlace
              ? Text.rich(TextSpan(children: [
                  TextSpan(text: _scannedPlace, style: monoStyle(context, small ? 24 : 36, c.locationText)),
                  TextSpan(text: '  ${t('pick.instead', {'place': row.placeCode})}',
                      style: const TextStyle(fontSize: 16, fontWeight: FontWeight.w600)),
                ]))
              : placeCodes),
        ])
      else
        ScanFocus(
          active: _stage == PickStage.place,
          color: c.location,
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            FieldLabel(t('pick.l.place'), color: _stage == PickStage.place ? c.locationText : null),
            placeCodes,
          ]),
        ),
      SizedBox(height: small ? 4 : 10),
      ScanFocus(
        active: _stage == PickStage.item,
        color: c.article,
        child: Row(crossAxisAlignment: CrossAxisAlignment.end, children: [
          Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            FieldLabel(t('pick.l.item'), color: _stage == PickStage.item ? c.articleText : null),
            itemText,
          ])),
          Column(crossAxisAlignment: CrossAxisAlignment.end, children: [
            FieldLabel(t('pick.l.qty')),
            Text.rich(TextSpan(children: [
              TextSpan(text: row.qty, style: context.stowText.countHero),
              TextSpan(text: ' ${row.uom}', style: context.stowText.countUnit),
            ]), key: const Key('pick.qty_to_pick')),
          ]),
        ]),
      ),
      if (!small) ...[
        const SizedBox(height: 14),
        steps,
      ],
      if (_rows!.length > 1) ...[
        SizedBox(height: small ? 4 : 8),
        Text(t('pick.left', {'n': _rows!.length}), style: Theme.of(context).textTheme.bodySmall),
      ],
    ]);
  }

  /// The document is picked: big green confirmation.
  Widget _done() {
    final c = context.stowColors;
    return Card(
      color: c.doneBlock,
      child: Padding(
        padding: const EdgeInsets.all(24),
        child: Column(children: [
          const Icon(Icons.check_circle, size: 96, color: Colors.white),
          const SizedBox(height: 8),
          Text(t('common.done'),
              style: const TextStyle(fontSize: 32, fontWeight: FontWeight.w900, color: Colors.white, letterSpacing: 2)),
          const SizedBox(height: 8),
          Text(t('pick.done', {'no': widget.docNo}),
              textAlign: TextAlign.center,
              style: const TextStyle(fontSize: 22, fontWeight: FontWeight.w700, color: Colors.white)),
          const SizedBox(height: 8),
          Text(t('pick.stats', {'places': _total, 'parcels': _parcels + (_parcelId == null ? 0 : 1)}),
              style: const TextStyle(fontSize: 17, color: Colors.white)),
        ]),
      ),
    );
  }
}
