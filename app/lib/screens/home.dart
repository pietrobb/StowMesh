import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../session.dart';
import '../theme/activity.dart';
import '../theme/stow_theme.dart';
import '../widgets/language_button.dart';
import '../widgets/stow_ui.dart';
import 'count.dart';
import 'issue.dart';
import 'loans.dart';
import 'merge.dart';
import 'my_run.dart';
import 'pick_list.dart';
import 'putaway.dart';
import 'receive.dart';
import 'returns.dart';
import 'shelf_check.dart';

class _Entry {
  const _Entry(this.label, this.activity, this.icon, this.command, this.open, [this.waiting, this.countKey]);

  final String label;
  final StowActivity activity;
  final IconData icon;
  final String command; // shown only to people allowed to call this command ('' = read only, everybody)
  final WidgetBuilder open;
  final Future<int> Function(Session s)? waiting; // how much work waits (number on the tile)
  final String? countKey; // text of that number, e.g. home.pick → "3 úlohy"
}

Future<int> _rows(Session s, String path, [Map<String, Object?>? query]) async =>
    ((await s.api!.get(path, token: s.token, query: query))['rows'] as List).length;

final _entries = [
  _Entry(
    'menu.run',
    StowActivity.pick,
    Icons.route_outlined,
    'take_next_run',
    (_) => const MyRunScreen(),
    (s) => _rows(s, '/v1/runs', {'status': 'open'}),
    'home.run',
  ),
  _Entry(
    'menu.merge',
    StowActivity.pick,
    Icons.call_merge,
    'merge_order',
    (_) => const MergeScreen(),
    (s) => _rows(s, '/v1/work/merge'),
    'home.merge',
  ),
  _Entry(
    'menu.pick',
    StowActivity.pick,
    Icons.shopping_basket_outlined,
    'pick',
    (_) => const PickListScreen(),
    (s) => _rows(s, '/v1/work/pick'),
    'home.pick',
  ),
  _Entry(
    'menu.putaway',
    StowActivity.putaway,
    Icons.forklift,
    'putaway',
    (_) => const PutawayScreen(),
    (s) => _rows(s, '/v1/work/putaway'),
    'home.putaway',
  ),
  _Entry(
    'menu.count',
    StowActivity.count,
    Icons.checklist,
    'count_scan',
    (_) => const CountListScreen(),
    (s) => _rows(s, '/v1/work/count'),
    'home.count',
  ),
  _Entry(
    'menu.receive',
    StowActivity.receive,
    Icons.local_shipping_outlined,
    'receive',
    (_) => const ReceiveListScreen(),
    (s) => _rows(s, '/v1/inbound-orders', {
      'status': ['expected', 'receiving'],
      'kind': ['purchase', 'transfer_in'],
      'limit': 200,
    }),
    'home.receive',
  ),
  _Entry(
    'menu.returns',
    StowActivity.returns,
    Icons.assignment_return_outlined,
    'receive_return',
    (_) => const ReturnsListScreen(),
    (s) => _rows(s, '/v1/inbound-orders', {
      'kind': 'customer_return',
      'status': ['expected', 'receiving'],
      'limit': 200,
    }),
    'home.returns',
  ),
  _Entry(
    'menu.loans',
    StowActivity.loans,
    Icons.handyman_outlined,
    'lend',
    (_) => const LoansScreen(),
    (s) => _rows(s, '/v1/loans', {'status': 'open', 'limit': 500}),
    'home.loans',
  ),
  _Entry('menu.issue', StowActivity.issue, Icons.outbox_outlined, 'issue_stock', (_) => const IssueScreen()),
  _Entry('menu.shelf', StowActivity.shelf, Icons.document_scanner_outlined, '', (_) => const ShelfCheckScreen()),
];

/// [style] made smaller when the longest word of [text] would not fit [width] at the device font size — a long
/// word ("Vychystávanie") would otherwise break in the middle.
TextStyle _fitWords(BuildContext context, String text, TextStyle style, double width) {
  final full = Theme.of(context).textTheme.bodyMedium!.merge(style); // as the Text in the Card will draw it
  var need = 0.0;
  for (final word in text.split(RegExp(r'\s+'))) {
    final painter = TextPainter(
      text: TextSpan(text: word, style: full),
      textDirection: Directionality.of(context),
      textScaler: MediaQuery.textScalerOf(context),
    )..layout();
    if (painter.width > need) need = painter.width;
    painter.dispose();
  }
  return need <= width ? style : style.copyWith(fontSize: style.fontSize! * width / need * 0.98);
}

/// Tiles of the work the logged-in person may do, each with how much of it waits.
class HomeScreen extends StatefulWidget {
  const HomeScreen({super.key});

  @override
  State<HomeScreen> createState() => _HomeScreenState();
}

class _HomeScreenState extends State<HomeScreen> {
  final Map<String, int> _waiting = {};
  bool _loaded = false;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (!_loaded) {
      _loaded = true;
      _refresh();
    }
  }

  /// Commands again (the menu follows a new version without logging out) and the numbers on the tiles.
  Future<void> _refresh() async {
    final s = App.of(context).session;
    await s.refresh();
    if (!mounted || s.stage != Stage.loggedIn) return;
    await Future.wait([
      for (final e in _entries)
        if (e.waiting != null && (e.command.isEmpty || s.can(e.command)))
          e.waiting!(s).then((n) => _waiting[e.label] = n, onError: (_) => _waiting.remove(e.label)),
    ]);
    if (mounted) setState(() {});
  }

  Future<void> _open(_Entry e) async {
    final theme = e.activity.theme(Theme.of(context));
    await Navigator.push(
      context,
      MaterialPageRoute(
        builder: (c) => Theme(data: theme, child: e.open(c)),
      ),
    );
    if (mounted) _refresh();
  }

  @override
  Widget build(BuildContext context) {
    final s = App.of(context).session;
    final entries = [
      for (final e in _entries)
        if (e.command.isEmpty || s.can(e.command)) e,
    ];
    return Scaffold(
      body: RefreshIndicator(
        onRefresh: _refresh,
        child: ListView(
          physics: const AlwaysScrollableScrollPhysics(),
          padding: EdgeInsets.zero,
          children: [
            _header(context),
            if (s.notice != null) _notice(context, s),
            // Two tiles per row, as tall as the longer one needs: a larger font on the device grows the tile
            // instead of cutting its text off (pilot Zebra 11.12.: "Miesto spojenia / nič nečaká").
            for (var i = 0; i < entries.length; i += 2)
              Padding(
                padding: EdgeInsets.fromLTRB(16, i == 0 ? 16 : 12, 16, i + 2 >= entries.length ? 16 : 0),
                child: IntrinsicHeight(
                  child: Row(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      Expanded(child: _tile(context, entries[i])),
                      const SizedBox(width: 12),
                      Expanded(child: i + 1 < entries.length ? _tile(context, entries[i + 1]) : const SizedBox()),
                    ],
                  ),
                ),
              ),
          ],
        ),
      ),
    );
  }

  /// What happened to the step kept from before the logout (review v16 A6); stays until dismissed.
  Widget _notice(BuildContext context, Session s) {
    final t = App.of(context).t;
    final c = context.stowColors;
    final (code, e) = s.notice!;
    final ok = code == 'unsent_ok';
    final fg = ok ? Colors.white : c.onWarnContainer;
    return Material(
      color: ok ? c.doneBlock : c.warnContainer,
      child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 10, 4, 10),
        child: Row(children: [
          Icon(ok ? Icons.check_circle : Icons.warning, size: 30, color: fg),
          const SizedBox(width: 12),
          Expanded(
            child: Text(t('home.$code', {'error': e == null ? '' : errorText(t, e)}),
                key: const Key('home.notice'),
                style: TextStyle(fontSize: 17, fontWeight: FontWeight.w800, color: fg)),
          ),
          IconButton(
            key: const Key('home.notice_close'),
            color: fg,
            icon: const Icon(Icons.close),
            onPressed: () => setState(() => s.notice = null),
          ),
        ]),
      ),
    );
  }

  /// Dark band: who is logged in, how much work waits, log out.
  Widget _header(BuildContext context) {
    final app = App.of(context);
    final t = app.t;
    final s = app.session;
    final total = _waiting.values.fold(0, (a, b) => a + b);
    return BrandHeader(
      over: t('home.hello_short'),
      title: s.user?.displayName ?? '',
      titleKey: const Key('home.name'),
      under: total > 0 ? BrandPill(t('home.waiting', {'n': '$total'}), key: const Key('home.waiting')) : null,
      trailing: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          const LanguageButton(),
          const SizedBox(width: 4),
          IconButton(
            key: const Key('home.logout'),
            tooltip: t('home.logout'),
            style: IconButton.styleFrom(
              foregroundColor: Colors.white,
              side: BorderSide(color: Colors.white.withValues(alpha: 0.5), width: 2),
            ),
            icon: const Icon(Icons.logout),
            onPressed: s.logout,
          ),
        ],
      ),
    );
  }

  Widget _tile(BuildContext context, _Entry e) {
    final t = App.of(context).t;
    final cs = Theme.of(context).colorScheme;
    final a = e.activity;
    final n = _waiting[e.label];
    final idle = n == 0; // nothing waits: light tile, the colour only in the icon
    final fg = idle ? cs.onSurface : Colors.white;
    final sub = e.waiting == null
        ? t('home.anytime')
        : (n == null ? '' : (idle ? t('home.nothing') : t.n(e.countKey!, n)));
    final small = isCompact(context); // a reader: two tiles of 150 dp side by side
    final pad = small ? 10.0 : 16.0;
    // half of the screen less the paddings, the gap and the card margins (4 dp each side)
    final width = (MediaQuery.sizeOf(context).width - 32 - 12) / 2 - 8 - 2 * pad;
    final titleStyle = _fitWords(
      context,
      t(e.label),
      TextStyle(fontSize: small ? 17 : 21, height: 1.15, fontWeight: FontWeight.w800, color: fg),
      width,
    );
    final content = Padding(
      padding: EdgeInsets.all(pad),
      child: ConstrainedBox(
        constraints: BoxConstraints(minHeight: small ? 150 : 190),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Container(
                  width: small ? 46 : 64,
                  height: small ? 46 : 64,
                  decoration: BoxDecoration(
                    color: idle ? a.color.withValues(alpha: 0.12) : Colors.white.withValues(alpha: 0.2),
                    borderRadius: BorderRadius.circular(18),
                  ),
                  child: Icon(e.icon, size: small ? 28 : 40, color: idle ? a.color : Colors.white),
                ),
                const Spacer(),
                if (n != null && n > 0)
                  Badge.count(
                    key: Key('${e.label}.badge'),
                    count: n,
                    maxCount: 999,
                    backgroundColor: Colors.white,
                    textColor: a.color,
                  ),
              ],
            ),
            const Spacer(),
            Text(t(e.label), maxLines: 2, overflow: TextOverflow.ellipsis, style: titleStyle),
            SizedBox(height: small ? 2 : 4),
            Text(
              sub,
              maxLines: 2,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(
                fontSize: small ? 14 : 16,
                fontWeight: FontWeight.w600,
                color: idle ? cs.onSurfaceVariant : Colors.white.withValues(alpha: 0.85),
              ),
            ),
          ],
        ),
      ),
    );
    return Card(
      key: Key(e.label),
      color: idle ? a.container : a.color,
      elevation: idle ? 0 : 3,
      shadowColor: a.color.withValues(alpha: 0.5),
      child: InkWell(
        onTap: () => _open(e),
        splashColor: (idle ? a.color : Colors.white).withValues(alpha: 0.2),
        child: content,
      ),
    );
  }
}
