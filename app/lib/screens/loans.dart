import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../scan.dart';
import '../steps.dart';
import '../theme/activity.dart';
import '../theme/stow_theme.dart';
import '../widgets/scan_bar.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';

/// Tools and equipment lent out: who has what and until when. Scanning a borrower card starts lending to that
/// person, scanning a lent item returns it; "Lend" starts with the card.
class LoansScreen extends StatefulWidget {
  const LoansScreen({super.key});

  @override
  State<LoansScreen> createState() => _LoansScreenState();
}

class _LoansScreenState extends State<LoansScreen> with ScanListener, WorkSteps {
  List<Map<String, dynamic>>? _rows;
  int? _itemFilter; // a scanned item lent to more people: only its loans

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_rows == null && !busy) _load();
  }

  Future<Map<String, dynamic>> _get(String path, [Map<String, Object?> query = const {}]) =>
      withSession(context, (s) => s.api!.get(path, token: s.token, query: query));

  Future<void> _load() async {
    busy = true; // no setState: also called from didChangeDependencies
    try {
      final r = await _get('/v1/loans', {'status': 'open', 'limit': 500});
      if (!mounted) return;
      setState(() => _rows = (r['rows'] as List).cast<Map<String, dynamic>>());
    } catch (e) {
      fail(e);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Future<void> retry() async {}

  @override
  void onScan(Scan scan) {
    if (blocked) return;
    _scan(scan.code.trim());
  }

  /// A borrower card opens lending, a lent item its return; the next screen opens after the lookup (not busy).
  Future<void> _scan(String code) async {
    Map<String, dynamic>? who;
    List<Map<String, dynamic>>? mine;
    await guard(() async {
      final b = await _get('/v1/borrowers', {'ident': code});
      who = (b['rows'] as List).cast<Map<String, dynamic>>().firstOrNull;
      if (who != null) return;
      if (tagRe.hasMatch(code.toUpperCase())) {                // the tag of a lent piece: exactly its loan
        mine = (_rows ?? const <Map<String, dynamic>>[])
            .where((l) => l['from_location_code'] == code.toUpperCase()).toList();
        if (mine!.isEmpty) fail(t('loan.not_lent', {'code': code}));
        return;
      }
      final r = await _get('/v1/items', {'code': code});
      final ids = {for (final i in (r['rows'] as List).cast<Map<String, dynamic>>()) i['item_id']};
      if (ids.isEmpty) return fail(t('loan.unknown', {'code': code}));
      mine = (_rows ?? const <Map<String, dynamic>>[]).where((l) => ids.contains(l['item_id'])).toList();
      if (mine!.isEmpty) fail(t('loan.not_lent', {'code': code}));
    });
    if (!mounted) return;
    if (who != null) return _lend(who);
    final found = mine;
    if (found == null || found.isEmpty) return;
    if (found.length == 1) return _return(found.single);
    setState(() => _itemFilter = found.first['item_id'] as int);
    warn(t('loan.choose'));
  }

  Future<void> _lend([Map<String, dynamic>? borrower]) async {
    setState(() => error = null);
    await Navigator.push(context, stowRoute(context, (_) => LendScreen(borrower: borrower)));
    if (mounted) await guard(_load);
  }

  Future<void> _return(Map<String, dynamic> loan) async {
    setState(() => error = null);
    final message = await Navigator.push<String>(context, stowRoute(context, (_) => LoanReturnScreen(loan: loan)));
    if (!mounted) return;
    _itemFilter = null;
    await guard(_load);
    if (message != null && mounted && error == null) ok(message);
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final rows = [
      for (final l in _rows ?? const <Map<String, dynamic>>[])
        if (_itemFilter == null || l['item_id'] == _itemFilter) l,
    ];
    final can = App.of(context).session.can;
    return WorkScaffold(
      title: t('loan.title'),
      busy: busy,
      error: error,
      actions: [
        IconButton(tooltip: t('common.refresh'), icon: const Icon(Icons.refresh), onPressed: busy ? null : () => guard(_load)),
      ],
      messages: messages(theme),
      scanBar: ScanBar(prompt: t('loan.scan'), kind: ScanKind.article, title: t('loan.scan_title')),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          if (_rows != null && rows.isEmpty) EmptyState(icon: Icons.handyman_outlined, title: t('loan.empty')),
          if (rows.isNotEmpty) ListHeader(t.n('loan.n', rows.length)),
          for (final l in rows) LoanCard(loan: l, onTap: blocked || !can('return_loan') ? null : () => _return(l)),
        ],
      ),
      primary: can('lend')
          ? FilledButton.icon(
              key: const Key('loan.lend'),
              onPressed: blocked ? null : _lend,
              icon: const Icon(Icons.outbox),
              label: Text(t('loan.lend').toUpperCase()),
            )
          : null,
    );
  }
}

/// One loan: item, borrower, how much is still out, until when (red after the date).
class LoanCard extends StatelessWidget {
  const LoanCard({super.key, required this.loan, this.onTap});

  final Map<String, dynamic> loan;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final t = App.of(context).t;
    final c = context.stowColors;
    final muted = Theme.of(context).colorScheme.onSurfaceVariant;
    final due = loan['due_on'] as String?;
    final late = loan['overdue'] == true;
    return ListCard(
      key: Key('loan.${loan['loan_id']}'),
      onTap: onTap,
      leading: Icon(late ? Icons.alarm : Icons.handyman_outlined, size: 30, color: late ? c.error : null),
      trailing: CountOf(value: formatQty('${loan['outstanding_qty']}'), label: '${loan['uom'] ?? ''}'),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('${loan['sku']}', style: monoStyle(context, 20, c.articleText)),
        Text('${loan['borrower_name']} · ${loan['ident']}',
            maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(fontSize: 16, fontWeight: FontWeight.w700)),
        if (due != null)
          Text(late ? t('loan.overdue', {'date': due}) : t('loan.due', {'date': due}),
              style: TextStyle(fontSize: 15, color: late ? c.error : muted, fontWeight: late ? FontWeight.w800 : null)),
      ]),
    );
  }
}

enum LendStage { borrower, place, item, qty }

/// Lending: the borrower card (an unknown ID asks for the name — a new borrower), then place – thing – count and
/// optionally the return date. More things can follow for the same person.
class LendScreen extends StatefulWidget {
  const LendScreen({super.key, this.borrower});

  final Map<String, dynamic>? borrower;

  @override
  State<LendScreen> createState() => _LendScreenState();
}

class _LendScreenState extends State<LendScreen> with ScanListener, WorkSteps {
  late LendStage _stage = widget.borrower == null ? LendStage.borrower : LendStage.place;
  late ({int? id, String ident, String name})? _who = widget.borrower == null
      ? null
      : (id: widget.borrower!['borrower_id'] as int, ident: '${widget.borrower!['ident']}', name: '${widget.borrower!['name']}');
  ({int id, String code})? _place;
  Map<String, dynamic>? _item;
  DateTime? _due;
  final _qty = TextEditingController();
  final _name = TextEditingController();

  @override
  void dispose() {
    _qty.dispose();
    _name.dispose();
    super.dispose();
  }

  Future<Map<String, dynamic>> _get(String path, [Map<String, Object?> query = const {}]) =>
      withSession(context, (s) => s.api!.get(path, token: s.token, query: query));

  @override
  Future<void> retry() async {
    final step = pending;
    if (step != null) await _send(step);
  }

  @override
  void onScan(Scan scan) {
    if (blocked) return;
    final code = scan.code.trim();
    switch (_stage) {
      case LendStage.borrower:
        _scanBorrower(code);
      case LendStage.place:
        guard(() => _scanPlace(code.toUpperCase()));
      case LendStage.item:
      case LendStage.qty:
        guard(() => tagRe.hasMatch(code.toUpperCase()) ? _scanPlace(code.toUpperCase()) : _scanItem(code));
    }
  }

  Future<void> _scanBorrower(String code) async {
    List<Map<String, dynamic>>? rows;
    await guard(() async => rows = ((await _get('/v1/borrowers', {'ident': code}))['rows'] as List).cast());
    if (rows == null || !mounted) return; // the error is shown
    final b = rows!.firstOrNull;
    if (b != null) {
      setState(() {
        _who = (id: b['borrower_id'] as int, ident: '${b['ident']}', name: '${b['name']}');
        _stage = LendStage.place;
      });
      return ok();
    }
    final name = await _askName(code.toUpperCase());
    if (name == null || !mounted) return;
    setState(() {
      _who = (id: null, ident: code.toUpperCase(), name: name);
      _stage = LendStage.place;
    });
    ok();
  }

  /// Unknown ID: a new borrower with a name, saved with the first loan.
  Future<String?> _askName(String ident) async {
    _name.clear();
    final yes = await showModalBottomSheet<bool>(
      context: context,
      isScrollControlled: true,
      builder: (ctx) => Padding(
        padding: EdgeInsets.fromLTRB(20, 0, 20, 20 + MediaQuery.viewInsetsOf(ctx).bottom),
        child: SafeArea(
          top: false,
          child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            Row(children: [
              const Icon(Icons.person_add, size: 32),
              const SizedBox(width: 10),
              Text(t('loan.new_borrower'), style: Theme.of(ctx).textTheme.headlineSmall),
            ]),
            const SizedBox(height: 6),
            Text(t('loan.ident', {'ident': ident}), style: monoStyle(ctx, 20)),
            const SizedBox(height: 12),
            TextField(
              key: const Key('loan.name'),
              controller: _name,
              autofocus: true,
              textCapitalization: TextCapitalization.words,
              decoration: InputDecoration(labelText: t('loan.name')),
              onSubmitted: (_) => Navigator.pop(ctx, true),
            ),
            const SizedBox(height: StowSizes.gapPrimary),
            Row(children: [
              Expanded(child: OutlinedButton(onPressed: () => Navigator.pop(ctx, false), child: Text(t('put.cancel')))),
              const SizedBox(width: StowSizes.gapSecondary),
              Expanded(
                flex: 2,
                child: FilledButton(
                  key: const Key('loan.continue'),
                  onPressed: () => Navigator.pop(ctx, true),
                  child: Text(t('loan.continue').toUpperCase()),
                ),
              ),
            ]),
          ]),
        ),
      ),
    );
    if (yes != true) return null;
    final name = _name.text.trim();
    if (name.isEmpty) {
      fail(t('loan.need_name'));
      return null;
    }
    return name;
  }

  Future<void> _scanPlace(String code) async {
    final r = await _get('/v1/locations', {'code': code});
    final loc = (r['rows'] as List).cast<Map<String, dynamic>>().firstOrNull;
    if (loc == null) return fail(t('pick.unknown_place', {'code': code}));
    final tag = loc['kind'] == 'tag';
    if (tag) suggestQty(_qty, '1');
    setState(() {
      _place = (id: loc['location_id'] as int, code: code);
      // a tag names the exact piece: its item is known, only the count is left
      _item = tag
          ? {'item_id': loc['tag_item_id'], 'sku': loc['tag_sku'], 'name': loc['tag_item_name'], 'uom': loc['tag_uom']}
          : null;
      _stage = tag ? LendStage.qty : LendStage.item;
    });
    ok();
  }

  Future<void> _scanItem(String code) async {
    final r = await _get('/v1/items', {'code': code});
    final item = (r['rows'] as List).cast<Map<String, dynamic>>().firstOrNull;
    if (item == null) return fail(t('ret.unknown_item', {'code': code}));
    suggestQty(_qty, '1');
    setState(() {
      _item = item;
      _stage = LendStage.qty;
    });
    ok();
  }

  /// Keypad: the quantity and Enter = lend (review v16 A2).
  @override
  void onKey(PadKey key) {
    if (!blocked && _stage == LendStage.qty && _item != null) qtyKey(key, _qty, _confirm);
  }

  Future<void> _confirm() async {
    final q = parseQty(_qty.text);
    if (q == null) return fail(t('pick.bad_qty'));
    final who = _who!;
    await _send(WorkStep('lend', {
      'location_id': _place!.id,
      'item_id': _item!['item_id'],
      'qty': formatQty(q.toString()),
      if (who.id != null) 'borrower_id': who.id else ...{'ident': who.ident, 'name': who.name},
      if (_due != null) 'due_on': isoDate(_due!),
    }));
  }

  Future<void> _send(WorkStep step) async {
    Map<String, dynamic>? r;
    await guard(() async => r = await run(step));
    if (r == null || !mounted) return;
    final item = _item!;
    final who = _who!;
    setState(() {
      _who = (id: r!['borrower_id'] as int, ident: who.ident, name: who.name);
      _item = null;
      // more things for the same person, usually from the same place; a lent tag is empty now
      _stage = tagRe.hasMatch(_place!.code) ? LendStage.place : LendStage.item;
    });
    ok(t('loan.lent', {
      'qty': step.args['qty'], 'uom': item['uom'] ?? '', 'sku': item['sku'], 'name': who.name, 'no': r!['loan_no'],
    }));
  }

  ScanBar _scanBar() => switch (_stage) {
        LendStage.borrower =>
          ScanBar(prompt: t('loan.scan_borrower'), kind: ScanKind.article, title: t('loan.scan_borrower_title')),
        LendStage.place => ScanBar(prompt: t('loan.scan_place'), kind: ScanKind.location),
        LendStage.item => ScanBar(prompt: t('loan.scan_item'), kind: ScanKind.article),
        LendStage.qty => ScanBar(prompt: t('iss.qty'), kind: ScanKind.count, label: t('scan.l.count'), title: t('iss.qty')),
      };

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final c = context.stowColors;
    final who = _who;
    final item = _item;
    return WorkScaffold(
      title: t('loan.lend_title'),
      docNo: who?.name,
      busy: busy,
      error: error,
      messages: messages(theme),
      strip: who != null
          ? InfoStrip(
              icon: Icons.badge_outlined,
              iconColor: c.articleText,
              actions: [
                if (_place != null && _stage != LendStage.place)
                  OutlinedButton(
                    key: const Key('loan.other_place'),
                    style: stripButton,
                    onPressed: blocked ? null : () => setState(() => _stage = LendStage.place),
                    child: Text(t('iss.other_place')),
                  ),
              ],
              child: Text(
                [t('loan.ident', {'ident': who.ident}), if (_place != null) _place!.code].join('\n'),
                key: const Key('loan.who'),
                style: const TextStyle(fontSize: 15, height: 1.35, fontWeight: FontWeight.w600),
              ),
            )
          : null,
      scanBar: _scanBar(),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          if (item != null && _stage == LendStage.qty)
            TaskCard(padding: const EdgeInsets.all(14), children: [
              Text('${item['sku']}', key: const Key('loan.sku'), style: monoStyle(context, 22, c.articleText)),
              Text('${item['name'] ?? ''}', style: const TextStyle(fontSize: 16)),
              const SizedBox(height: 10),
              QtyField(controller: _qty, uom: '${item['uom'] ?? ''}', fieldKey: const Key('loan.qty'), small: true),
              const SizedBox(height: 8),
              Align(
                alignment: Alignment.centerLeft,
                child: TextButton.icon(
                  key: const Key('loan.due'),
                  icon: const Icon(Icons.event),
                  onPressed: blocked
                      ? null
                      : () async {
                          final now = DateTime.now();
                          final d = await showDatePicker(
                              context: context, initialDate: _due ?? now, firstDate: now, lastDate: DateTime(now.year + 5));
                          if (d != null && mounted) setState(() => _due = d);
                        },
                  label: Text(_due == null ? t('loan.due_btn') : t('loan.due_set', {'date': isoDate(_due!)})),
                ),
              ),
            ]),
        ],
      ),
      secondary: [
        if (who != null && _stage != LendStage.qty)
          OutlinedButton.icon(
            key: const Key('loan.done'),
            onPressed: blocked ? null : () => Navigator.pop(context),
            icon: const Icon(Icons.check),
            label: Text(t('loan.done')),
          ),
      ],
      primary: _stage == LendStage.qty
          ? FilledButton.icon(
              key: const Key('loan.confirm'),
              onPressed: blocked ? null : _confirm,
              icon: const Icon(Icons.outbox),
              label: Text(t('loan.lend').toUpperCase()),
            )
          : null,
    );
  }
}

/// Returning one loan: how many, in what condition, and where it goes back (damaged only to a quarantine place,
/// blocked there). "Lost" (only with the right) writes the count off as an issue with a reason; nothing is scanned.
class LoanReturnScreen extends StatefulWidget {
  const LoanReturnScreen({super.key, required this.loan});

  final Map<String, dynamic> loan;

  @override
  State<LoanReturnScreen> createState() => _LoanReturnScreenState();
}

class _LoanReturnScreenState extends State<LoanReturnScreen> with ScanListener, WorkSteps {
  late final _qty = TextEditingController(text: formatQty('${widget.loan['outstanding_qty']}'));
  String _condition = 'sellable';
  List<Map<String, dynamic>>? _reasons; // issue reasons, loaded when "lost" is chosen
  String? _reason;

  @override
  void dispose() {
    _qty.dispose();
    super.dispose();
  }

  @override
  Future<void> retry() async {
    final step = pending;
    if (step != null) await _send(step);
  }

  @override
  void onScan(Scan scan) {
    if (blocked || _condition == 'lost') return;
    guard(() => _scanPlace(scan.code.trim().toUpperCase()));
  }

  /// Keypad: the quantity returned; Enter confirms "lost" (a return is confirmed by scanning the place).
  @override
  void onKey(PadKey key) {
    if (!blocked) qtyKey(key, _qty, _condition == 'lost' ? _lose : () async {});
  }

  Future<void> _chooseLost() async {
    setState(() => _condition = 'lost');
    if (_reasons != null) return;
    await guard(() async {
      final r = await withSession(context, (s) => s.api!.get('/v1/issue-reasons', token: s.token));
      if (mounted) setState(() => _reasons = (r['rows'] as List).cast<Map<String, dynamic>>());
    });
  }

  Future<void> _lose() async {
    final q = parseQty(_qty.text);
    if (q == null) return fail(t('pick.bad_qty'));
    final reason = _reason;
    if (reason == null) return fail(t('iss.pick_reason'));
    final l = widget.loan;
    final name = '${_reasons?.where((r) => r['code'] == reason).firstOrNull?['name'] ?? reason}';
    final yes = await askYesNo(t('loan.lose_q', {
      'qty': formatQty(q.toString()), 'uom': l['uom'] ?? '', 'sku': l['sku'], 'reason': name,
    }));
    if (yes != true || !mounted) return;
    await _send(WorkStep('lose_loan', {'loan_id': l['loan_id'], 'qty': formatQty(q.toString()), 'reason': reason}));
  }

  Future<void> _scanPlace(String code) async {
    if (parseQty(_qty.text) == null) return fail(t('pick.bad_qty'));
    final r = await withSession(context, (s) => s.api!.get('/v1/locations', token: s.token, query: {'code': code}));
    final loc = (r['rows'] as List).cast<Map<String, dynamic>>().firstOrNull;
    if (loc == null) return fail(t('pick.unknown_place', {'code': code}));
    final tag = loc['kind'] == 'tag'; // back into its tag; where the tag lies, the server checks
    if (tag && loc['tag_item_id'] != widget.loan['item_id']) return fail(t('loan.wrong_tag', {'code': code}));
    if (_condition == 'damaged' && !tag && loc['kind'] != 'quarantine') {
      return fail(t('ret.need_quarantine', {'code': code}));
    }
    await _send(WorkStep('return_loan', {
      'loan_id': widget.loan['loan_id'],
      'qty': formatQty(parseQty(_qty.text)!.toString()),
      'location_id': loc['location_id'],
      'condition': _condition,
    }), code);
  }

  Future<void> _send(WorkStep step, [String? place]) async {
    final r = await run(step);
    if (r == null || !mounted) return;
    final l = widget.loan;
    final args = {'qty': step.args['qty'], 'uom': l['uom'] ?? '', 'sku': l['sku']};
    Navigator.pop(
        context,
        step.command == 'lose_loan'
            ? t('loan.lost_done', {...args, 'no': r['issue_no']})
            : t('loan.returned', {...args, 'place': place ?? ''}));
  }

  Widget _condButton(String cond, IconData icon) {
    final pick = cond == 'lost' ? _chooseLost : () => setState(() => _condition = cond);
    return Expanded(
        child: SizedBox(
          height: 60,
          child: _condition == cond
              ? FilledButton.icon(
                  key: Key('loan.cond.$cond'),
                  onPressed: blocked ? null : pick,
                  icon: Icon(icon),
                  label: Text(t('loan.cond.$cond').toUpperCase()),
                )
              : OutlinedButton.icon(
                  key: Key('loan.cond.$cond'),
                  onPressed: blocked ? null : pick,
                  icon: Icon(icon),
                  label: Text(t('loan.cond.$cond')),
                ),
        ),
      );
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final l = widget.loan;
    final damaged = _condition == 'damaged';
    final lost = _condition == 'lost';
    final reasons = _reasons;
    final canLose = App.of(context).session.can('lose_loan');
    return WorkScaffold(
      title: t('loan.return_title'),
      docNo: '${l['loan_no']}',
      busy: busy,
      error: error,
      messages: messages(theme),
      scanBar: lost
          ? null
          : ScanBar(
              prompt: damaged
                  ? t('ret.scan_quarantine')
                  : tagRe.hasMatch('${l['from_location_code']}')
                      ? t('loan.scan_back_tag', {'code': l['from_location_code']})
                      : t('loan.scan_back'),
              kind: ScanKind.location),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          LoanCard(loan: l),
          TaskCard(padding: const EdgeInsets.all(14), children: [
            Text(t('loan.outstanding', {'qty': formatQty('${l['outstanding_qty']}'), 'uom': l['uom'] ?? ''}),
                style: const TextStyle(fontSize: 16)),
            const SizedBox(height: 10),
            QtyField(controller: _qty, uom: '${l['uom'] ?? ''}', fieldKey: const Key('loan.return_qty'), small: true),
            const SizedBox(height: 14),
            FieldLabel(t('ret.condition')),
            const SizedBox(height: 6),
            Row(children: [
              _condButton('sellable', Icons.check_circle_outline),
              const SizedBox(width: 10),
              _condButton('damaged', Icons.heart_broken_outlined),
            ]),
            if (canLose) ...[
              const SizedBox(height: 10),
              Row(children: [_condButton('lost', Icons.search_off)]),
            ],
            if (lost && reasons != null && reasons.isEmpty) ...[
              const SizedBox(height: 14),
              Text(t('iss.no_reasons'), style: TextStyle(fontSize: 16, color: context.stowColors.error)),
            ],
            if (lost && reasons != null && reasons.isNotEmpty) ...[
              const SizedBox(height: 14),
              FieldLabel(t('iss.reason')),
              const SizedBox(height: 6),
              Wrap(spacing: 8, runSpacing: 8, children: [
                for (final r in reasons)
                  ChoiceChip(
                    key: Key('loan.reason.${r['code']}'),
                    label: Text('${r['name']}', style: const TextStyle(fontSize: 16)),
                    selected: _reason == r['code'],
                    onSelected: blocked ? null : (_) => setState(() => _reason = r['code'] as String),
                  ),
              ]),
            ],
          ]),
        ],
      ),
      primary: lost
          ? FilledButton.icon(
              key: const Key('loan.lose'),
              onPressed: blocked ? null : _lose,
              icon: const Icon(Icons.remove_circle_outline),
              label: Text(t('loan.lose').toUpperCase()),
            )
          : null,
    );
  }
}
