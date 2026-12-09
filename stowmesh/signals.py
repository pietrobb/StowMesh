"""Odhaľovanie chýb (Z30): signály z bežnej práce, skóre podozrenia s útlmom, druhá strana chyby,
denný zoznam na prepočet. Signál nikdy nemení zásobu; skóre sa neukladá (B8), počíta sa z nemenných signálov."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from .core import (S, DBNOW, SIGNAL_WEIGHT, DomainError, effective, insert, new_status, require_role, setting,
                   one, quantity, signal)
from .counting import COUNT_ROLES, _new_count_location, ensure_recount

COMMANDS = ("report_signal", "found_here", "recount_list")

SHORT_KINDS = ("pick_short", "not_found", "low_qty_mismatch", "other_location_pick", "incomplete_count",
               "later_repeated")
SURPLUS_KINDS = ("found_here", "empty_denied")
_SHORT_SQL = ", ".join(f"'{k}'" for k in SHORT_KINDS + ("count_difference",))
SIDE_WINDOW = timedelta(minutes=30)
SIDE_NEIGHBORS = 2


def _counted_place(c, location_id):
    """M4: signál patrí miestu, ktoré sa dá prepočítať — lokácia výpožičiek nie (kontrolou je prehľad výpožičiek)."""
    loc = effective(c, location_id)
    if loc.effective_kind == "loan":
        raise DomainError("bad_location", "Na lokácii výpožičiek sa signály nehlásia — skontroluj výpožičky")
    return loc


def report_signal(c, ctx, *, location_id, kind, item_id=None, note=None):
    if kind not in SIGNAL_WEIGHT:
        raise DomainError("bad_kind", f"Neznámy druh signálu {kind}")
    loc = _counted_place(c, location_id)
    signal(c, ctx, loc.warehouse_id, loc.effective_id, item_id, kind, note=note)
    return {"location_id": loc.effective_id, "kind": kind}


def found_here(c, ctx, *, location_id, item_id, qty=None):
    """„Našiel som tu“ — tovar na lokácii, kde ho systém neeviduje: signál a prepočet jedného artikla."""
    loc = _counted_place(c, location_id)
    signal(c, ctx, loc.warehouse_id, loc.effective_id, item_id, "found_here",
           note=None if qty is None else f"videl {format(quantity(qty, zero=True).normalize(), 'f')}")
    return {"count_location_id": ensure_recount(c, ctx, loc.warehouse_id, loc.effective_id, item_id)}


def _now_utc(c):
    v = c.scalar("SELECT now()" if c.dialect == "postgresql" else "SELECT SYSDATETIMEOFFSET()")
    return v if v.tzinfo else v.replace(tzinfo=timezone.utc)


def _is_surplus(s):
    return s.kind in SURPLUS_KINDS or (s.kind == "count_difference" and not (s.note or "").startswith("-"))


def _is_short(s):
    return not _is_surplus(s) and (s.kind in SHORT_KINDS or s.kind == "count_difference")


def scores(c, warehouse_id, as_of=None, location_id=None):
    """Skóre podozrenia (lokácia, artikel) = Σ váha × 2^(−vek / polčas) + druhá strana chyby (Z30):
    manko na (L, A) pridá polovicu váhy (a) susedným lokáciám v tej istej zóne (±2 podľa walk_seq) pre artikel A
    — zlé zaskladnenie, (b) artiklom, ktoré ten istý človek bral z L a okolia ±30 min — zámena artikla,
    (c) ostatným lokáciám, kde systém eviduje A (tovar leží inde). Prebytok na (L, A) — „Našiel som tu“, „Nie je
    prázdne“, kladný rozdiel — pridá polovicu váhy ostatným lokáciám, kde systém eviduje A (tam asi chýba).
    Rozdiel inventúry (count_difference) samotnej lokácii nepridá nič — práve bola opravená (spätný test 06);
    jeho druhá strana platí ako pri manku/prebytku.

    Počet SQL príkazov je stály (nezávisí od počtu signálov). S location_id sa počíta iba skóre jednej lokácie
    (priebežná inventúra počas vychystania) a všetky dotazy sú zúžené na ňu; výsledok je zhodný s výrezom
    celoskladového skóre."""
    half = float(setting(c, warehouse_id, "signal_half_life_days"))
    now = as_of or _now_utc(c)
    p = {"w": warehouse_id, "since": now - timedelta(days=half * 6), "now": now, "l": location_id}
    win = ("s.occurred_at - interval '30 minutes'", "s.occurred_at + interval '30 minutes'") \
        if c.dialect == "postgresql" else ("DATEADD(minute, -30, s.occurred_at)", "DATEADD(minute, 30, s.occurred_at)")
    # horná hranica iba pri as_of: hodiny SQL Servera na Linuxe nemusia byť medzi reláciami monotónne, takže
    # „teraz“ prečítané po zápise signálu môže byť o kúsok skôr než jeho occurred_at
    in_window = "s.warehouse_id = %(w)s AND s.occurred_at >= %(since)s" + (
        " AND s.occurred_at <= %(now)s" if as_of is not None else "")
    only_l = location_id is not None
    if only_l:
        here = one(c, f"SELECT zone_id, walk_seq FROM {S}.location WHERE id = %(l)s AND warehouse_id = %(w)s", p,
                   "Lokácia")                                           # U17: neexistujúca = 404, nie 500
        p.update(z=here.zone_id, ws=here.walk_seq)
        # signály, ktoré môžu prispieť lokácii L: na nej, u susedov, prebytok artikla, ktorý L drží,
        # manko, ku ktorému ten istý človek v okne bral z L
        sig_filter = (
            " AND (s.location_id = %(l)s"
            + (" OR (le.zone_id = %(z)s AND le.walk_seq BETWEEN %(ws)s - 2 AND %(ws)s + 2)" if here.walk_seq is not None
               else "")
            + f" OR s.item_id IN (SELECT st.item_id FROM {S}.stock st JOIN {S}.location_effective lx "
              "ON lx.id = st.location_id WHERE lx.effective_id = %(l)s AND st.qty > 0)"
            + f" OR EXISTS (SELECT 1 FROM {S}.stock_movement m JOIN {S}.location_effective lm "
              "ON lm.id = m.from_location_id WHERE m.kind = 'pick' AND m.user_id = s.user_id "
              f"AND lm.effective_id = %(l)s AND m.occurred_at BETWEEN {win[0]} AND {win[1]}))")
    else:
        sig_filter = ""
    sig = c.all(f"SELECT s.id, s.location_id, s.item_id, s.kind, s.weight, s.user_id, s.occurred_at, s.note, "
                "le.zone_id, le.walk_seq "
                f"FROM {S}.stock_signal s JOIN {S}.location_effective le ON le.id = s.location_id "
                f"WHERE {in_window} AND s.item_id IS NOT NULL{sig_filter}", p)
    locs = c.all(f"SELECT id, zone_id, walk_seq FROM {S}.location WHERE warehouse_id = %(w)s AND kind <> 'tag' "
                 "AND walk_seq IS NOT NULL" + (" AND id = %(l)s" if only_l else ""), p)
    by_zone = {}
    for r in locs:
        by_zone.setdefault(r.zone_id, []).append(r)
    # zámena artikla: všetky dvojice (signál manka, čo ten istý človek bral ±30 min) jedným dotazom
    mixups = {}
    for m in c.all(f"SELECT DISTINCT s.id AS sid, m.item_id, lm.effective_id FROM {S}.stock_signal s "
                   f"JOIN {S}.stock_movement m ON m.kind = 'pick' AND m.user_id = s.user_id "
                   f"AND m.occurred_at BETWEEN {win[0]} AND {win[1]} AND m.item_id <> s.item_id "
                   f"JOIN {S}.location_effective lm ON lm.id = m.from_location_id "
                   f"WHERE {in_window} AND s.item_id IS NOT NULL AND s.user_id IS NOT NULL AND s.kind IN ({_SHORT_SQL})"
                   + (" AND lm.effective_id = %(l)s" if only_l else ""), p):
        mixups.setdefault(m.sid, []).append(m)
    # prebytok aj manko: kde všade systém eviduje artikle so signálom
    holders = {}
    for r in c.all(f"SELECT DISTINCT st.item_id, le.effective_id FROM {S}.stock st "
                   f"JOIN {S}.location_effective le ON le.id = st.location_id "
                   "WHERE st.qty > 0 AND le.effective_kind IN ('storage', 'pick') "
                   f"AND st.item_id IN (SELECT s.item_id FROM {S}.stock_signal s WHERE {in_window} "
                   "AND s.item_id IS NOT NULL)"
                   + (" AND le.effective_id = %(l)s" if only_l else ""), p):
        holders.setdefault(r.item_id, []).append(r.effective_id)
    out = {}

    def add(key, w):
        out[key] = out.get(key, 0.0) + w

    for s in sig:
        at = s.occurred_at if s.occurred_at.tzinfo else s.occurred_at.replace(tzinfo=timezone.utc)
        w = float(s.weight) * 2 ** (-max(0.0, (now - at).total_seconds()) / 86400 / half)
        if s.kind != "count_difference":
            # rozdiel inventúry lokáciu práve opravil — sama je teraz najmenej podozrivá (06: po ručnej úprave
            # v spätnom teste mala inventúra rozdiel v 2,5 % prípadov proti 12 % priemeru); podozrenie ide iba na druhú stranu
            add((s.location_id, s.item_id), w)
        if _is_surplus(s):
            # prebytok na L: tovar chýba tam, kde ho systém eviduje (06: 54 % nájdeného tovaru malo manko inde)
            for loc in holders.get(s.item_id, ()):
                if loc != s.location_id:
                    add((loc, s.item_id), w / 2)
            continue
        if not _is_short(s):
            continue
        if s.walk_seq is not None:
            for n in by_zone.get(s.zone_id, []):
                if n.id != s.location_id and abs(n.walk_seq - s.walk_seq) <= SIDE_NEIGHBORS:
                    add((n.id, s.item_id), w / 2)
        for m in mixups.get(s.id, ()):
            add((m.effective_id, m.item_id), w / 2)
        # manko na L: artikel môže ležať na inej svojej lokácii (06: rozdiel v 16 % proti 12 % priemeru — slabé)
        for loc in holders.get(s.item_id, ()):
            if loc != s.location_id:
                add((loc, s.item_id), w / 2)
    if only_l:
        return {k: v for k, v in out.items() if k[0] == location_id}
    return out


def suspicion_at(c, warehouse_id, location_id):
    """Artikel s najvyšším skóre nad prahom na lokácii (priebežná inventúra popri vychystávaní); None, ak nič.
    Stály počet SQL príkazov — beží vo vnútri transakcie vychystania."""
    min_score = float(setting(c, warehouse_id, "recount_min_score"))
    best = [(v, k[1]) for k, v in scores(c, warehouse_id, location_id=location_id).items() if v >= min_score]
    return max(best)[1] if best else None


def recount_list(c, ctx, *, warehouse_id, limit=None):
    """Denný zoznam prepočtov: najvyššie skóre nad prahom (jeden artikel), zvyšok kapacity cyklická inventúra
    podľa pokrytia (najdlhšie nespočítané lokácie celé). Lokácie s otvoreným kolom sa preskočia."""
    require_role(c, ctx, *COUNT_ROLES)
    cap = int(limit if limit is not None else setting(c, warehouse_id, "recount_daily"))
    min_score = float(setting(c, warehouse_id, "recount_min_score"))
    busy = set(c.column(f"SELECT location_id FROM {S}.count_location WHERE status IN ('pending', 'counting') "
                        "AND warehouse_id = %(w)s", {"w": warehouse_id}))
    ranked = sorted(((v, k) for k, v in scores(c, warehouse_id).items() if v >= min_score), reverse=True)
    doc = insert(c, "count_doc", dict(warehouse_id=warehouse_id, kind="recount", created_by=ctx.user_id))
    new_status(c, ctx, "count_doc", doc, "planned")
    picked = []
    for v, (loc_id, item_id) in ranked:
        if len(picked) >= cap:
            break
        if loc_id in busy:
            continue
        loc = c.one(f"SELECT * FROM {S}.location WHERE id = %(id)s", {"id": loc_id})
        if effective(c, loc_id).effective_kind == "loan":     # M4: neinventarizuje sa
            continue
        _new_count_location(c, ctx, doc, warehouse_id, loc, scope="item", item_id=item_id)
        busy.add(loc_id)
        picked.append({"location_id": loc_id, "item_id": item_id, "score": round(v, 3), "scope": "item"})
    if len(picked) < cap:
        for r in c.all(f"SELECT location_id, last_counted_at FROM {S}.location_last_count l "
                       f"JOIN {S}.location x ON x.id = l.location_id "
                       "WHERE x.warehouse_id = %(w)s AND x.kind IN ('storage', 'pick') AND x.is_active = %(t)s "
                       f"AND EXISTS (SELECT 1 FROM {S}.stock s WHERE s.location_id = x.id AND s.qty > 0) "
                       "ORDER BY CASE WHEN last_counted_at IS NULL THEN 0 ELSE 1 END, last_counted_at, location_id",
                       {"w": warehouse_id, "t": True}):
            if len(picked) >= cap:
                break
            if r.location_id in busy:
                continue
            loc = c.one(f"SELECT * FROM {S}.location WHERE id = %(id)s", {"id": r.location_id})
            _new_count_location(c, ctx, doc, warehouse_id, loc)
            busy.add(r.location_id)
            picked.append({"location_id": r.location_id, "item_id": None, "score": None, "scope": "full"})
    return {"count_id": doc, "items": picked}
