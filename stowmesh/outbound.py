"""Rezervácia, vychystanie, „Nenašiel som“, „Neskôr“ a preplánovanie (4.4, 4.5; Z17, Z22, Z25, Z31, Z36, Z38)."""
import json
import random
from datetime import timedelta
from decimal import Decimal

from . import route, runs, shipments, waves
from .db import Row
from .core import (CONTESTING_REPLAN, DBNOW, PICKABLE, S, D, DomainError, Retry, Replan, Signal, add_replan, add_stock, change_allocated,
                   effective, emit, expired_lot, find_stock, find_tag, fresh_from, in_list, insert, location, lock, lock_ids, lock_stock, move, new_status, one,
                   open_writeoff, parse_tag, quantity, repoint_allocation, set_status, setting, shrink_allocation, signal, take_stock,
                   update)
from .counting import _new_count_location, ensure_recount
from .signals import suspicion_at
from .tasks import line_task, picked, settle, task_allocation, task_state

COMMANDS = ("allocate", "release", "open_parcel", "pick", "move_allocated", "pick_short", "pick_later", "answer_check",
            "process_replan")

LIVE_LINE = ("open", "allocated", "short")


# ------------------------------------------------------------------ rezervácia

def _candidates(c, wh, items, exclude_eff=(), extra_free=None):
    """Voľná zásoba na rezerváciu: lokácia (aj nálepka cez rodiča) z ktorej sa vychystáva, bez blokovania,
    dávka potvrdená ERP (Z35), lokácia bez otvoreného „Nenašiel som“ (Z22). FEFO (P1): najprv dávka, ktorá skôr
    expiruje (dávky bez dátumu spotreby na koniec), prošlá alebo kratšia ako pick_min_life_days sa vynechá; potom FIFO.
    st.qty > 0 zapne čiastočný index stock_item — bez neho PostgreSQL prechádzal všetky lokácie skladu.
    extra_free {stock_id: množstvo}: rezervácie, ktoré volajúci v tej istej transakcii ešte uvoľní (T2)."""
    if not items:
        return {}
    p = {"wh": wh}
    extra = {sid: q for sid, q in (extra_free or {}).items() if q > 0}
    own = f"OR st.id IN ({in_list('e', sorted(extra), p)})" if extra else ""
    excl = f"AND le.effective_id NOT IN ({in_list('x', sorted(exclude_eff), p)})" if exclude_eff else ""
    fresh = fresh_from(c, setting(c, wh, "pick_min_life_days"))
    rows = c.all(f"""
SELECT st.id, st.item_id, st.qty - st.allocated_qty AS free, lt.fifo_date, st.location_id, lt.best_before
  FROM {S}.stock st
  JOIN {S}.lot lt ON lt.id = st.lot_id
  JOIN {S}.location_effective le ON le.id = st.location_id
 WHERE st.item_id IN ({in_list('i', items, p)}) AND st.warehouse_id = %(wh)s AND st.hold_code IS NULL
   AND st.qty > 0 AND (st.qty > st.allocated_qty {own}) AND le.effective_kind IN ('storage', 'pick') AND le.is_active = 1
   AND (lt.receipt_part_id IS NULL OR lt.erp_confirmed_at IS NOT NULL)
   AND (lt.best_before IS NULL OR lt.best_before >= {fresh})
   AND NOT EXISTS (SELECT 1 FROM {S}.stock_check sc WHERE sc.location_id = le.effective_id
                     AND sc.item_id = st.item_id AND sc.status = 'open' AND sc.reason = 'not_found')
   {excl}
 ORDER BY CASE WHEN lt.best_before IS NULL THEN 1 ELSE 0 END, lt.best_before, lt.fifo_date, le.walk_seq, st.id""", p)
    if extra:
        rows = [Row({**r, "free": r.free + extra.get(r.id, 0)}) for r in rows]
    free = _free_after_writeoff(c, rows)
    out = {}
    for r in rows:
        if free[r.id] > 0:
            out.setdefault(r.item_id, []).append((r.id, free[r.id], r.fifo_date, r.location_id, r.best_before))
    return out


def _free_after_writeoff(c, rows):
    """K14: voľné množstvo {stock_id: free} bez manka, ktoré inventúra priznala a čaká na odpis (count_shortage) —
    to nie je na rezerváciu. rows: id, item_id, location_id, free; odpis lokácie sa odpočíta z jej riadkov po poradí."""
    items = sorted({r.item_id for r in rows})
    pending = {}
    if items:
        p = {}
        pending = {(r.location_id, r.item_id): D(r.q) for r in c.all(
            f"SELECT location_id, item_id, SUM(writeoff_qty) AS q FROM {S}.replan_request WHERE status = 'open' "
            f"AND writeoff_qty > 0 AND item_id IN ({in_list('i', items, p)}) GROUP BY location_id, item_id", p)}
    out = {}
    for r in rows:
        key = (r.location_id, r.item_id)
        x = min(r.free, pending.get(key, 0))
        if x > 0:
            pending[key] -= x
        out[r.id] = r.free - max(x, 0)
    return out


def _near_first(c, wh, cand_free, item_need, order_id, leaving=None):
    """docs/behaviour.md 3.5 (nastavenie pick_alloc = distance): z dávok, ktoré sú najviac pick_alloc_days novšie
    ako najstaršia zostávajúca, sa berie tá najbližšie k zastávkam, ktoré výdajka už má (aj vybraným práve teraz).
    Zastávky bez výberu (artikel, ktorého prvé okno je na jednom mieste) platia od začiatku pre všetky artikle;
    artikle idú od najmenšieho výberu (počet miest v prvom okne), potom podľa id — výsledok nezávisí od toho,
    v akom poradí boli artikle založené. Bez modelu priestoru alebo bez zastávky ostáva FIFO.
    leaving {stock_id: množstvo}: rezervácie, ktoré volajúci v tej istej transakcii uvoľní — nie sú zastávkou (H5)."""
    m = route.model(c, wh)
    if m is None:
        return cand_free
    days = timedelta(days=int(setting(c, wh, "pick_alloc_days")))
    held = {}
    for r in c.all(f"SELECT st.location_id, a.stock_id, a.qty - a.picked_qty - a.short_qty AS rest "
                     f"FROM {S}.allocation a JOIN {S}.stock st ON st.id = a.stock_id "
                     "WHERE a.order_id = %(o)s AND a.status = 'open'", {"o": order_id}) if order_id else ():
        held[r.stock_id] = (r.location_id, held.get(r.stock_id, (None, Decimal(0)))[1] + D(r.rest))
    leaving = leaving or {}                 # J3: mimo leaving je zastávkou každá otvorená rezervácia (ako pred H5)
    near = sorted({loc for sid, (loc, rest) in held.items() if sid not in leaving or rest > leaving[sid]})
    locs = route.locations(c, {r[3] for rows in cand_free.values() for r in rows} | set(near))
    modes = route.modes_of(m, None)
    anchors = [locs[x] for x in sorted(set(near)) if x in locs]

    def dist(loc_id):
        d = [m.cost(a, locs[loc_id], modes) for a in anchors]
        return min((x[0] for x in d if x is not None), default=float("inf"))

    def in_window(r, first):                # expirácia má prednosť pred metrami (P1): iba rovnaký dátum spotreby
        return r[4] == first[4] and r[2] <= first[2] + days

    choice = {}
    for item, rows in cand_free.items():
        places = {r[3] for r in rows if in_window(r, rows[0])}
        choice[item] = len(places)
        if len(places) == 1 and locs[rows[0][3]] not in anchors:
            anchors.append(locs[rows[0][3]])

    out = {}
    for item in sorted(cand_free, key=lambda i: (choice[i], i)):
        rest, got, covered = list(cand_free[item]), [], Decimal(0)
        while rest and covered < item_need[item]:
            window = [r for r in rest if in_window(r, rest[0])]
            best = min(window, key=lambda r: (dist(r[3]), window.index(r))) if anchors else window[0]
            rest.remove(best)
            got.append(best)
            covered += best[1]
            anchors.append(locs[best[3]])
        out[item] = got + rest
    return {i: out[i] for i in sorted(out)}


def plan_candidates(c, wh, item_need, exclude_eff=(), order_id=None, extra_free=None, leaving=None):
    """Kandidáti zásoby (bez zámku) v poradí FIFO (alebo podľa vzdialenosti k zastávkam výdajky order_id, ak to
    sklad nastavil) — iba toľko riadkov, koľko podľa prečítaného stavu pokryje potrebu {item_id: qty}.
    Vráti (cand {item_id: [stock_id]}, rest = artikle, pri ktorých ďalšie kandidáty ostali, plánovaná potreba);
    väčšia skutočná potreba pri rezervácii = Retry. extra_free: pozri _candidates; leaving: pozri _near_first."""
    cand_free = _candidates(c, wh, sorted(i for i, q in item_need.items() if q > 0), exclude_eff, extra_free)
    if cand_free and setting(c, wh, "pick_alloc") == "distance":
        cand_free = _near_first(c, wh, cand_free, item_need, order_id, leaving)
    cand, rest = {}, set()
    for item, rows in cand_free.items():
        covered = Decimal(0)
        for sid, f, *_ in rows:
            if covered >= item_need[item]:
                rest.add(item)
                break
            cand.setdefault(item, []).append(sid)
            covered += f
    return cand, rest, dict(item_need)


def plan_ids(plan):
    return [sid for ids in plan[0].values() for sid in ids]


def _allocate_lines(c, ctx, order, lines, plan=None, limit=None):
    """Rezervuje zvyšok riadkov (zamknutých volajúcim). Vráti {line_id: (got, missing)}.
    Bez plan zamkne kandidátov sám (zámky podľa id, D3). Volajúci, ktorý drží aj vlastnú zásobu (preplánovanie),
    si kandidátov naplánuje vopred (plan_candidates) a zamkne ich spolu so svojou zásobou jedným príkazom (R5) —
    druhá dávka zámkov by porušila poradie podľa id a viedla k deadlockom. Ak zamknutá zásoba už nepokryje potrebu
    a ďalšie kandidáty ostali nezamknuté, zopakuje sa transakcia. limit {item_id: qty}: najviac toľko nových
    rezervácií artikla spolu — voľný stav sa číta po zmenách volajúceho v tej istej transakcii (X1)."""
    need = {ln.id: ln.qty_ordered - ln.qty_allocated - ln.qty_picked - ln.qty_short for ln in lines}
    budget = dict(limit or {})
    item_need = {}
    for ln in lines:
        if need[ln.id] > 0:
            item_need[ln.item_id] = item_need.get(ln.item_id, 0) + need[ln.id]
    item_need = {i: min(q, budget.get(i, q)) for i, q in item_need.items()}
    if plan is None:
        cand, rest, _ = plan = plan_candidates(c, order.warehouse_id, item_need, order_id=order.id)
        free = _free_after_writeoff(c, [Row({**r, "free": r.qty - r.allocated_qty})
                                        for r in lock_stock(c, plan_ids(plan)).values()])
    else:
        cand, rest, planned = plan          # zamknuté volajúcim; stav sa mohol odvtedy zmeniť v tej istej transakcii
        rest = rest | {i for i, q in item_need.items() if q > planned.get(i, 0)}
        ids = plan_ids(plan)
        p = {}
        free = _free_after_writeoff(c, c.all(
            f"SELECT id, item_id, location_id, qty - allocated_qty AS free FROM {S}.stock "
            f"WHERE id IN ({in_list('s', ids, p)}) ORDER BY id", p)) if ids else {}
    if any(sum(free.get(sid, 0) for sid in cand.get(item, [])) < item_need.get(item, 0) for item in rest):
        raise Retry()
    out = {}
    for ln in lines:
        got, task_id = Decimal(0), None
        for sid in cand.get(ln.item_id, []):
            take = min(free.get(sid, 0), need[ln.id] - got, budget.get(ln.item_id, need[ln.id]))
            if take <= 0:
                continue
            if ln.item_id in budget:
                budget[ln.item_id] -= take
            task_id = task_id or line_task(c, ctx, order, ln)
            aid = insert(c, "allocation", dict(outbound_line_id=ln.id, order_id=order.id, stock_id=sid,
                                               item_id=ln.item_id, warehouse_id=order.warehouse_id, task_id=task_id,
                                               qty=take, created_by=ctx.user_id))
            new_status(c, ctx, "allocation", aid, "open")
            change_allocated(c, sid, take)
            free[sid] -= take
            got += take
            if got == need[ln.id]:
                break
        if got:
            c.execute(f"UPDATE {S}.outbound_line SET qty_allocated = qty_allocated + %(q)s WHERE id = %(id)s",
                      {"q": got, "id": ln.id})
        out[ln.id] = (got, need[ln.id] - got)
    return out


def _settle_line(c, ctx, order, line_id):
    """Stav riadku z množstiev. Z36: po uvoľnení výdajky sa nekrytý zvyšok zapíše ako nedodaný natrvalo.
    Úloha riadka bez otvorenej rezervácie sa uzavrie."""
    ln = one(c, f"SELECT * FROM {S}.outbound_line WHERE id = %(id)s", {"id": line_id}, "Riadok výdajky")
    if ln.status in ("error", "cancelled"):
        settle(c, ctx, ln.id, f"riadok {ln.status}")
        return ln.status
    need = ln.qty_ordered - ln.qty_allocated - ln.qty_picked - ln.qty_short
    if need > 0 and order.status in ("released", "picking"):
        c.execute(f"UPDATE {S}.outbound_line SET qty_short = qty_short + %(q)s WHERE id = %(id)s",
                  {"q": need, "id": ln.id})
        ln = Row({**ln, "qty_short": ln.qty_short + need})
        need = 0
    if ln.qty_allocated == 0 and need == 0:
        to = "short" if ln.qty_short > 0 else "picked"
    elif need > 0:
        to = "short"
    else:
        to = "allocated"
    set_status(c, ctx, "outbound_line", ln.id, ln.status, to)
    settle(c, ctx, ln.id, f"riadok {to}")
    return to


def _order_progress(c, ctx, order):
    """Stav hlavičky z riadkov. Výdajka vo vychystávaní je hotová, keď nič nie je rezervované ani otvorené
    a žiadna jej rezervácia nečaká na preplánovanie (Z36, recenzent 1). Potom pick.confirmed."""
    p = {"o": order.id}
    if order.status in ("released", "picking"):
        left = c.scalar(f"SELECT COUNT(*) FROM {S}.outbound_line WHERE order_id = %(o)s "
                        "AND (status IN ('open', 'allocated') OR qty_allocated > 0)", p)
        pending = c.scalar(f"SELECT COUNT(*) FROM {S}.replan_request r JOIN {S}.allocation a ON a.id = r.allocation_id "
                           "WHERE a.order_id = %(o)s AND r.status = 'open' AND a.status = 'open'", p)   # K9
        if left or pending:
            return order.status
        if order.status == "released":
            set_status(c, ctx, "outbound_order", order.id, "released", "picking", extra={"picker_id": ctx.user_id})
        set_status(c, ctx, "outbound_order", order.id, "picking", "picked")
        runs.order_moved(c, order)
        done = c.all(f"SELECT erp_line_id, erp_item_code, qty_picked, qty_short, status, error_text "
                     f"FROM {S}.outbound_line WHERE order_id = %(o)s ORDER BY line_no", p)
        emit(c, order.erp_system_id, "pick.confirmed", "outbound_order", order.id,     # bez interného item_id (K25)
             {"erp_doc_id": order.erp_doc_id, "erp_version": order.erp_version,
              "lines": [{"erp_line_id": r.erp_line_id, "erp_item_code": r.erp_item_code,
                         "picked": r.qty_picked, "short": r.qty_short}
                        if r.status != "error" else
                        {"erp_line_id": r.erp_line_id, "erp_item_code": r.erp_item_code, "picked": Decimal(0),
                         "short": Decimal(0), "error": r.error_text} for r in done]},
             stock_effect=[(r.erp_item_code, -r.qty_picked) for r in done if r.status != "error"])
        return "picked"
    if order.status in ("new", "allocated", "short"):
        open_lines = c.scalar(f"SELECT COUNT(*) FROM {S}.outbound_line WHERE order_id = %(o)s "
                              "AND status IN ('open', 'short')", p)
        to = "short" if open_lines else "allocated"
        set_status(c, ctx, "outbound_order", order.id, order.status, to)
        return to
    return order.status


def allocate(c, ctx, *, order_id):
    """Rezervuje zásobu pre všetky živé riadky výdajky. Riadok s chybou (neznámy artikel) sa ignoruje (Z9)."""
    order = lock(c, "outbound_order", order_id, "Výdajka")
    if order.status not in ("new", "short", "allocated"):
        raise DomainError("bad_state", f"Výdajka {order.erp_doc_no} je {order.status}")
    return _allocate_order(c, ctx, order)


def _allocate_order(c, ctx, order, item_ids=None):
    """allocate zamknutej výdajky; item_ids = iba riadky týchto artiklov (T3: dorezervovanie neberie artikle,
    o ktoré súperí požiadavka na preplánovanie — tie kontroluje iba pre artikle, ktoré dorezervúva)."""
    lines = list(lock_ids(c, "outbound_line", c.column(
        f"SELECT id FROM {S}.outbound_line WHERE order_id = %(o)s AND status IN ('open', 'short', 'allocated')",
        {"o": order.id})).values())
    if item_ids is not None:
        lines = [ln for ln in lines if ln.item_id in item_ids]
    res = _allocate_lines(c, ctx, order, lines)
    result = []
    for ln in lines:
        got, missing = res[ln.id]
        if got or missing or ln.status == "open":
            _settle_line(c, ctx, order, ln.id)
        result.append({"line_id": ln.id, "allocated": got, "missing": missing})
    to = _order_progress(c, ctx, order)
    return {"order_id": order.id, "status": to, "lines": result}


def refill_short(c, ctx, wh, item_ids):
    """Dorezervovanie (docs/behaviour.md 3.3): nová použiteľná zásoba artiklov (potvrdený príjem, tovar vrátený na lokáciu) sa ponúkne
    výdajkám, ktorým chýbala — neuvoľneným výdajkám v stave short, v poradí priorita, termín, vznik. Každá prejde
    bežným allocate. Artikel, ktorému aj potom niečo chýba, je vyčerpaný a ďalšie výdajky ho už nehľadajú.
    Nedodané po uvoľnení (Z36) je natrvalo, tie sa nedorezervujú.
    M7: v príkaze sa iba zapamätá — run() dorezervuje po potvrdení hlavného kroku, U1: každú výdajku vo vlastnej
    transakcii (refill_order); čo sa nepodarí, dorezervuje plánovač (wave_tick, refill_sweep_items)."""
    pending = getattr(c, "refills", None)
    if pending is not None:
        pending.setdefault(wh, set()).update(item_ids)
        return []
    return refill(c, ctx, warehouse_id=wh, item_ids=item_ids)["refilled"]


def refill_candidates(c, wh, item_ids):
    """Výdajky short, ktorým chýba niektorý z artiklov (riadok short, alebo open po príchode artikla z ERP), v poradí priorita, termín, vznik: [(order_id, {item_id})].
    Q1: artikel s otvorenou požiadavkou na preplánovanie v sklade čaká — uvoľnená výdajka, ktorej rezervácia
    stratila krytie, má prednosť pred dorezervovaním neuvoľnených výdajok. S1: iba požiadavka, ktorá o tovar
    súperí (CONTESTING_REPLAN); refill_items ich pred výberom spracuje bez ohľadu na vek."""
    items = sorted(set(item_ids))
    out = {}
    for k in range(0, len(items), 1000):                 # SQL Server: najviac 2 100 parametrov v príkaze
        p = {"wh": wh}
        for r in c.all(f"SELECT o.id, o.priority, o.due_at, l.item_id FROM {S}.outbound_order o "
                       f"JOIN {S}.outbound_line l ON l.order_id = o.id WHERE o.warehouse_id = %(wh)s "
                       f"AND o.status = 'short' AND l.status IN ('open', 'short') "
                       f"AND l.item_id IN ({in_list('i', items[k:k + 1000], p)}) "
                       f"AND NOT EXISTS (SELECT 1 FROM {S}.replan_request r WHERE r.warehouse_id = o.warehouse_id "
                       f"AND r.item_id = l.item_id AND {CONTESTING_REPLAN})", p):
            out.setdefault((-r.priority, r.due_at is None, r.due_at or 0, r.id), set()).add(r.item_id)
    return [(key[3], its) for key, its in sorted(out.items())]


def refill_order(c, ctx, *, order_id, item_ids):
    """Dorezervovanie jednej výdajky short (U1: vlastná transakcia; U8: zámok výdajky pred zásobou).
    Vráti refilled (výdajka, ak niečo dostala) a exhausted = artikle, ktorým ani potom niečo chýba — ďalšie
    výdajky ich už nehľadajú."""
    order = lock(c, "outbound_order", order_id, "Výdajka")
    if order.status != "short":
        return {"refilled": None, "exhausted": []}   # medzitým ju zrušili alebo rezervovali
    items = set(item_ids)
    res = _allocate_order(c, ctx, order, items)
    by_line = {r["line_id"]: r for r in res["lines"]}
    exhausted = {ln.item_id for ln in c.all(f"SELECT id, item_id FROM {S}.outbound_line WHERE order_id = %(o)s",
                                            {"o": order_id})
                 if ln.item_id in items and by_line.get(ln.id, {}).get("missing", 0) > 0}
    got = any(r["allocated"] for r in res["lines"])
    return {"refilled": {"order_id": order_id, "status": res["status"]} if got else None,
            "exhausted": sorted(exhausted)}


def refill(c, ctx, *, warehouse_id, item_ids):
    """Dorezervovanie v jednej transakcii (volajúci mimo run(), napr. hromadné nástroje). U8: všetky kandidátske
    výdajky sa zamknú podľa id skôr, než sa zamkne prvá zásoba."""
    items = set(item_ids)
    cands = refill_candidates(c, warehouse_id, items) if items else []
    lock_ids(c, "outbound_order", sorted(oid for oid, _ in cands))
    done = []
    for oid, its in cands:
        if not items & its:
            continue
        res = refill_order(c, ctx, order_id=oid, item_ids=sorted(items & its))
        items -= set(res["exhausted"])
        if res["refilled"]:
            done.append(res["refilled"])
    return {"refilled": done}


INTERNAL = ("refill_order",)         # dorezervovanie po kroku a v plánovači (run), nie v API


def release(c, ctx, *, order_id):
    """Uvoľní jednu výdajku = vlna s touto výdajkou (docs/behaviour.md 3.5, ručné uvoľnenie): jazdy podľa pravidiel."""
    from .waves import release_orders
    order = lock(c, "outbound_order", order_id, "Výdajka")
    if order.status != "allocated":
        raise DomainError("bad_state", f"Uvoľniť sa dá iba rezervovaná výdajka (je {order.status})")
    if order.wave_id is not None:
        raise DomainError("bad_state", f"Výdajka {order.erp_doc_no} je vo vlne {order.wave_id} — uvoľni vlnu")
    res = release_orders(c, ctx, order.warehouse_id, [order.id])
    return {"order_id": order.id, "status": "released", "wave_id": res["wave_id"], "runs": res["runs"]}


def open_parcel(c, ctx, *, sscc, order_id=None, shipment_id=None, parcel_type_code=None):
    """Kód balíka sa overí vopred: súbežné založenie toho istého kódu skončí porušením unikátnosti, run() krok
    zopakuje a druhý pokus vráti zrozumiteľnú chybu (nie surovú chybu databázy po 6 pokusoch).
    shipment_id namiesto order_id = spoločný balík zásielky so zlučovaním parcel (docs/behaviour.md 3.5)."""
    sscc = str(sscc).strip()
    if len(sscc) != 18 or not sscc.isascii() or not sscc.isdigit():
        raise DomainError("bad_sscc", f"{sscc} nie je kód balíka (18 číslic)")
    if (order_id is None) == (shipment_id is None):
        raise DomainError("invalid_request", "Balík patrí výdajke alebo zásielke (práve jedno z order_id, shipment_id)")
    if c.scalar(f"SELECT COUNT(*) FROM {S}.parcel WHERE sscc = %(s)s", {"s": sscc}):
        raise DomainError("duplicate_sscc", f"Balík s kódom {sscc} už existuje")
    if shipment_id is not None:
        return shipments.open_parcel(c, ctx, shipment_id, sscc, parcel_type_code)
    order = lock(c, "outbound_order", order_id, "Výdajka")
    if order.status not in ("released", "picking"):
        raise DomainError("bad_state", f"Balík sa zakladá k výdajke vo vychystávaní (je {order.status})")
    pid = insert(c, "parcel", dict(warehouse_id=order.warehouse_id, sscc=sscc, outbound_order_id=order.id,
                                   parcel_type_code=parcel_type_code))
    new_status(c, ctx, "parcel", pid, "open")
    return {"parcel_id": pid}


# ------------------------------------------------------------------ vychystanie

def _usable_rows(c, wh, location_id, item_id):
    """Riadky zásoby na naskenovanom mieste, z ktorých sa smie vychystať — rovnaký filter ako _candidates
    (K16: nie z karantény, vratiek ani neaktívnej lokácie; M23: aj pick_min_life_days)."""
    return c.column(f"SELECT st.id FROM {S}.stock st JOIN {S}.lot lt ON lt.id = st.lot_id "
                    f"JOIN {S}.location_effective le ON le.id = st.location_id "
                    "WHERE st.location_id = %(l)s AND st.item_id = %(i)s AND st.hold_code IS NULL AND st.qty > 0 "
                    "AND le.effective_kind IN ('storage', 'pick') AND le.is_active = 1 "
                    "AND (lt.receipt_part_id IS NULL OR lt.erp_confirmed_at IS NOT NULL) "
                    f"AND (lt.best_before IS NULL OR lt.best_before >= "
                    f"{fresh_from(c, setting(c, wh, 'pick_min_life_days'))}) ORDER BY st.id",
                    {"l": location_id, "i": item_id})


def _refuse_expired(c, a, src, eff_id):
    """P1: prošlá dávka sa nevydá — krok sa odmietne a rezervácia sa preplánuje na čerstvú dávku."""
    if expired_lot(c, src.lot_id):
        raise DomainError("expired", "Dávka na tomto mieste je po dátume spotreby — nevydáva sa, rezervácia "
                          "sa preplánuje", replans=[Replan(a.warehouse_id, eff_id, a.item_id, a.id, "expired")],
                          data={"allocation_id": a.id, "lot_id": src.lot_id})


def _scan_target(c, a0, tag_code, location_id):
    """Lokácia, z ktorej skladník naozaj berie (Vrstva 1: sken nálepky / lokácie)."""
    alloc_loc = c.scalar(f"SELECT location_id FROM {S}.stock WHERE id = %(s)s", {"s": a0.stock_id})
    if tag_code:
        code = parse_tag(c, tag_code)
        tag = find_tag(c, code)
        eff = effective(c, alloc_loc).effective_id
        if tag is None:
            raise DomainError("unknown_tag", f"Nálepka {code} nie je v systéme",
                              signals=[Signal(a0.warehouse_id, eff, a0.item_id, "found_here", note=code)])
        if tag.tag_item_id != a0.item_id:
            raise DomainError("wrong_item", f"Nálepka {code} patrí inému artiklu",
                              signals=[Signal(a0.warehouse_id, effective(c, tag.id).effective_id, a0.item_id,
                                              "wrong_item_scan", note=code)])
        if not c.scalar(f"SELECT COALESCE(SUM(qty), 0) FROM {S}.stock WHERE location_id = %(t)s", {"t": tag.id}):
            raise DomainError("empty_tag", f"Nálepka {code} je podľa systému prázdna — prepočet",
                              signals=[Signal(a0.warehouse_id, effective(c, tag.id).effective_id, a0.item_id,
                                              "inactive_tag_scan", note=code)])
        return alloc_loc, tag.id
    return alloc_loc, (location_id if location_id is not None else alloc_loc)


def _require_tag(c, a0, tag_code, eff_scan):
    item = one(c, f"SELECT tag_tracked FROM {S}.item WHERE id = %(i)s", {"i": a0.item_id}, "Artikel")
    if (not tag_code and item.tag_tracked and setting(c, a0.warehouse_id, "tags_enabled") == "1"
            and c.scalar(f"SELECT COUNT(*) FROM {S}.stock s JOIN {S}.location l ON l.id = s.location_id "
                         "WHERE l.parent_id = %(p)s AND s.item_id = %(i)s AND s.qty > 0",
                         {"p": eff_scan.effective_id, "i": a0.item_id})):
        raise DomainError("tag_required", "Artikel je označený nálepkami — naskenuj nálepku")


def _ask(c, src, out):
    """Vrstva 2 (Z30): pri vyprázdnení / malom zostatku lokácie sa čítačka opýta."""
    left = D(c.scalar(f"SELECT COALESCE(SUM(qty), 0) FROM {S}.stock WHERE location_id = %(l)s AND item_id = %(i)s",
                      {"l": src.location_id, "i": src.item_id}))
    if left == 0:
        out["ask"] = {"question": "empty", "location_id": src.location_id, "item_id": src.item_id}
    elif left <= D(setting(c, src.warehouse_id, "low_qty_confirm")):
        out["ask"] = {"question": "remaining", "location_id": src.location_id, "item_id": src.item_id, "qty": left}


def pick(c, ctx, *, task_id, qty, parcel_id, location_id=None, tag_code=None, entry_method="scan"):
    """Sken vychystania úlohy: z rezervovanej zásoby do balíka (05, časť 7). location_id / tag_code = kde
    skladník naozaj berie (bez nich prvé miesto úlohy v poradí trasy). Skladník smie brať aj odinakiaľ:
    tá istá lokácia regálu, iná nálepka -> výmena rezervácií bez zámku cudzej výdajky (Z31);
    iná lokácia s voľným tovarom -> presun vlastnej rezervácie (Z17); inak čaká na preplánovanie (Z38).
    U5: na lokácii, kde má úloha viac rezervácií (dve dávky, výmeny), sa jeden sken rozdelí na ne."""
    q = quantity(qty)
    parts = _split_at_location(c, task_id, q, location_id) if location_id is not None and tag_code is None else []
    if len(parts) < 2:
        return _pick_one(c, ctx, task_id=task_id, q=q, parcel_id=parcel_id, location_id=location_id,
                         tag_code=tag_code, entry_method=entry_method)
    out, ids = None, []
    for i, part in enumerate(parts):     # Y11: signál ručného zadania a prepočet raz za fyzický sken (pri poslednej)
        out = _pick_one(c, ctx, task_id=task_id, q=part, parcel_id=parcel_id, location_id=location_id,
                        tag_code=None, entry_method=entry_method, once=i == len(parts) - 1)
        ids.append(out["allocation_id"])
    return {**out, "allocation_ids": ids}


def _split_at_location(c, task_id, q, location_id):
    """U5: množstvá po rezerváciách úlohy na naskenovanej lokácii, keď ho žiadna sama nepokryje, ale spolu áno
    (inak [] — bežný krok s jednou rezerváciou, prípadne výmena alebo presun)."""
    rest = [r.rest for r in c.all(
        f"SELECT a.qty - a.picked_qty - a.short_qty AS rest FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
        "WHERE a.task_id = %(t)s AND a.status = 'open' AND s.location_id = %(l)s ORDER BY a.id",
        {"t": task_id, "l": location_id})]
    if not rest or max(rest) >= q or sum(rest) < q:
        return []
    parts, left = [], q
    for r in sorted(rest, reverse=True):
        if left <= 0:
            break
        parts.append(min(r, left))
        left -= parts[-1]
    return parts


def _pick_one(c, ctx, *, task_id, q, parcel_id, location_id, tag_code, entry_method, once=True):
    task, a0 = task_allocation(c, task_id, qty=q, location_id=location_id, tag_code=tag_code)
    p0, stock_order = shipments.parcel_for(c, parcel_id, a0.order_id)
    if p0.status != "open":
        raise DomainError("bad_parcel", "Balík nie je otvorený balík tejto výdajky")
    alloc_loc, scan_loc = _scan_target(c, a0, tag_code, location_id)
    eff_alloc = effective(c, alloc_loc)
    eff_scan = effective(c, scan_loc)
    _require_tag(c, a0, tag_code, eff_scan)

    swap_rows, others = [], []
    if scan_loc != alloc_loc:
        if eff_scan.effective_kind not in PICKABLE or not eff_scan.is_active:          # K16
            raise DomainError("not_pickable", "Z tohto miesta sa nevychystáva (karanténa, vratky alebo neaktívne "
                              "miesto) — vezmi tovar z miesta v úlohe", data={"location_id": scan_loc})
        swap_rows = _usable_rows(c, a0.warehouse_id, scan_loc, a0.item_id)
        if not swap_rows:
            raise DomainError("insufficient_stock", "Na naskenovanom mieste systém tento artikel neeviduje",
                              signals=[Signal(a0.warehouse_id, eff_scan.effective_id, a0.item_id, "found_here")])
        p = {}
        others = c.column(f"SELECT id FROM {S}.allocation WHERE status = 'open' AND id <> %(own)s "
                          f"AND stock_id IN ({in_list('s', swap_rows, p)}) ORDER BY id", {**p, "own": a0.id})
        if eff_scan.effective_id != eff_alloc.effective_id:
            others_for_swap = []                    # medzi lokáciami regálu iba vlastná rezervácia (Z17)
        else:
            others_for_swap = others

    # zámky: výdajka -> riadok -> rezervácie (podľa id) -> zásoba (podľa id) -> zásoba v balíku -> balík
    order = lock(c, "outbound_order", a0.order_id, "Výdajka")
    if order.status not in ("released", "picking"):
        raise DomainError("bad_state", f"Výdajka {order.erp_doc_no} je {order.status}")
    line = lock(c, "outbound_line", a0.outbound_line_id, "Riadok výdajky")
    allocs = lock_ids(c, "allocation", [a0.id] + (others_for_swap if swap_rows else []))
    a = allocs[a0.id]
    rest = a.qty - a.picked_qty - a.short_qty
    if a.status != "open" and c.scalar(f"SELECT COUNT(*) FROM {S}.allocation WHERE task_id = %(t)s "
                                       "AND status = 'open'", {"t": task.id}):
        raise Retry()                       # súbežná výmena/preplánovanie zmenila rezerváciu — znova od začiatku
    if a.status != "open" or q > rest:
        raise DomainError("over_pick", f"Rezervácia {a.id} ({a.status}) má na vychystanie {rest}, nie {q}")
    stocks = lock_stock(c, [a.stock_id] + swap_rows)

    if swap_rows:
        target = _relocate_for_pick(c, ctx, a, allocs, stocks, swap_rows, q,
                                    same_parent=eff_scan.effective_id == eff_alloc.effective_id)
        if target is None:
            raise DomainError("reserved_by_other", "Tovar na tomto mieste je rezervovaný pre inú výdajku — "
                              "preplánuje sa a krok sa zopakuje",
                              replans=_swap_replans(c, a, others, q, eff_scan.effective_id),
                              signals=[Signal(a.warehouse_id, eff_alloc.effective_id, a.item_id,
                                              "other_location_pick")],
                              data={"task_id": task.id, "allocation_id": a.id})
        if eff_scan.effective_id != eff_alloc.effective_id:
            signal(c, ctx, a.warehouse_id, eff_alloc.effective_id, a.item_id, "other_location_pick")
            ensure_recount(c, ctx, a.warehouse_id, eff_alloc.effective_id, a.item_id)
        a = one(c, f"SELECT * FROM {S}.allocation WHERE id = %(id)s", {"id": target}, "Rezervácia")
    src = stocks.get(a.stock_id) or lock_stock(c, [a.stock_id])[a.stock_id]
    if eff_scan.effective_kind in PICKABLE:             # z regálu; z vozíka už prošlo kontrolou pri zbere
        _refuse_expired(c, a, src, eff_scan.effective_id)

    if order.status == "released":
        set_status(c, ctx, "outbound_order", order.id, "released", "picking", extra={"picker_id": ctx.user_id})
        order = Row({**order, "status": "picking"})
    if c.execute(f"UPDATE {S}.allocation SET picked_qty = picked_qty + %(q)s "
                 "WHERE id = %(id)s AND status = 'open' AND picked_qty + short_qty + %(q)s <= qty",
                 {"q": q, "id": a.id}) != 1:
        raise DomainError("over_pick", f"Rezervácia {a.id} sa medzitým zmenila")
    done_qty = a.picked_qty + q
    if done_qty + a.short_qty == a.qty:
        set_status(c, ctx, "allocation", a.id, "open", "done")
    c.execute(f"UPDATE {S}.outbound_line SET qty_allocated = qty_allocated - %(q)s, qty_picked = qty_picked + %(q)s "
              "WHERE id = %(id)s", {"q": q, "id": line.id})
    picked(c, ctx, task.id, q)
    _settle_line(c, ctx, order, line.id)
    take_stock(c, src.id, q, allocated=True)
    to_id = add_stock(c, ctx, src.warehouse_id, src.item_id, src.lot_id, q, parcel_id=parcel_id, order_id=stock_order)
    if lock(c, "parcel", parcel_id, "Balík").status != "open":
        raise DomainError("bad_parcel", "Balík medzitým uzavreli")
    move(c, ctx, "pick", src.warehouse_id, src.item_id, src.lot_id, q, from_location_id=src.location_id,
         to_parcel_id=parcel_id, allocation_id=a.id, outbound_line_id=line.id, task_id=task.id, stock_from_id=src.id,
         stock_to_id=to_id, entry_method=entry_method)
    if entry_method == "manual" and once:
        signal(c, ctx, src.warehouse_id, eff_scan.effective_id, src.item_id, "manual_entry", note="pick")
    order_status = _order_progress(c, ctx, order)

    out = {**task_state(c, task.id), "allocation_id": a.id, "picked": done_qty, "parcel_stock_id": to_id,
           "order_status": order_status}
    if eff_scan.effective_kind == "cart":         # z vozíka do balíka (4.1): vozík sa nepočíta ani nepotvrdzuje
        return out
    _ask(c, src, out)
    # Z30: priebežná inventúra popri vychystávaní na lokácii, kde skladník stojí
    pct = D(setting(c, src.warehouse_id, "pick_count_pct"))
    # R11: náhoda z ID kroku — rovnaký krok (aj opakovaný) rozhodne rovnako a synth s rovnakým seedom
    # dá rovnaký priebeh; krok bez ID (mimo čítačky) losuje
    roll = ctx.client_step_id.int % 100 if ctx.client_step_id is not None else random.random() * 100
    if once and pct > 0 and roll < pct:
        task = _pick_count(c, ctx, src.warehouse_id, eff_scan.effective_id)
        if task:
            out["count_task"] = task
    return out


def move_allocated(c, ctx, *, task_id, qty, location_id=None, tag_code=None, entry_method="scan"):
    """docs/behaviour.md 3.5: zber na vozík jazdy (batch, spojenie). Rezervovaný tovar ide z regálu na vozík aj
    s rezerváciou — zásoba aj rezervácia sú na novom riadku zásoby na vozíku (vozík je lokácia), úloha je
    in_progress, riadok výdajky sa nemení: qty_picked sa zvýši až krokom pick z vozíka do balíka, takže ERP
    dostáva potvrdenie ako dnes. „Nenašiel som“ na regáli je pick_short ako pri bežnom zbere."""
    q = quantity(qty)
    t = one(c, f"SELECT pick_run_id FROM {S}.task WHERE id = %(t)s AND kind = 'pick'", {"t": task_id},
            f"Úloha {task_id}")
    cart = cart_run(c, ctx, t.pick_run_id, f"Úloha {task_id} nie je v tvojej jazde").cart_location_id
    task, a0 = task_allocation(c, task_id, qty=q, location_id=location_id, tag_code=tag_code, skip_location_id=cart)
    alloc_loc, scan_loc = _scan_target(c, a0, tag_code, location_id)
    if scan_loc != alloc_loc:
        raise DomainError("wrong_location", "Tovar úlohy je rezervovaný na inom mieste",
                          data={"task_id": task.id, "location_id": alloc_loc})
    _require_tag(c, a0, tag_code, effective(c, scan_loc))
    out = to_cart(c, ctx, task.id, a0, q, cart, entry_method)
    if entry_method == "manual":
        signal(c, ctx, a0.warehouse_id, effective(c, scan_loc).effective_id, a0.item_id, "manual_entry",
               note="move_allocated")
    return out


def cart_run(c, ctx, run_id, msg):
    """Jazda skladníka so zberom na vozík: musí byť jeho rozbehnutá jazda a vozík musí byť naskenovaný."""
    run = run_id and c.one(f"SELECT * FROM {S}.pick_run WHERE id = %(r)s", {"r": run_id})
    if not run or run.status not in ("assigned", "in_progress") or run.assigned_to != ctx.user_id:
        raise DomainError("bad_state", msg)
    if run.cart_location_id is None:
        raise DomainError("cart_required", "Zber na vozík: najprv naskenuj vozík")
    if run.cart_dropped_at is not None:
        raise DomainError("bad_state", "Vozík jazdy je už odovzdaný na mieste triedenia/spojenia")
    return run


def to_cart(c, ctx, task_id, a0, q, cart, entry_method):
    """Presun q z rezervácie a0 (riadok allocation + location_id zásoby) na vozík; volajúci overil sken."""
    alloc_loc = a0.location_id
    # zámky: výdajka -> riadok -> rezervácia -> zásoba (podľa id)
    order = lock(c, "outbound_order", a0.order_id, "Výdajka")
    if order.status not in ("released", "picking"):
        raise DomainError("bad_state", f"Výdajka {order.erp_doc_no} je {order.status}")
    lock(c, "outbound_line", a0.outbound_line_id, "Riadok výdajky")
    task = one(c, f"SELECT * FROM {S}.task WHERE id = %(t)s", {"t": task_id}, f"Úloha {task_id}")
    lot = c.scalar(f"SELECT lot_id FROM {S}.stock WHERE id = %(s)s", {"s": a0.stock_id})
    tgt = find_stock(c, lot, cart, None, None)
    # na vozíku jedna rezervácia úlohy na riadok zásoby — ďalší kus sa k nej pripočíta (pick z vozíka naraz)
    own = tgt and c.scalar(f"SELECT id FROM {S}.allocation WHERE task_id = %(t)s AND stock_id = %(s)s "
                           "AND status = 'open'", {"t": task.id, "s": tgt})
    allocs = lock_ids(c, "allocation", [a0.id] + ([own] if own else []))
    a = allocs[a0.id]
    if a.status != "open" and c.scalar(f"SELECT COUNT(*) FROM {S}.allocation WHERE task_id = %(t)s "
                                       "AND status = 'open'", {"t": task.id}):
        raise Retry()                       # súbežná zmena rezervácie — znova od začiatku
    rest = a.qty - a.picked_qty - a.short_qty
    if a.status != "open" or q > rest:
        raise DomainError("over_pick", f"Rezervácia {a.id} ({a.status}) má na zber {rest}, nie {q}")
    if own and allocs[own].status != "open":
        raise Retry()
    src = lock_stock(c, [a.stock_id] + ([tgt] if tgt else []))[a.stock_id]
    if src.location_id != alloc_loc:
        raise Retry()                       # zásobu rezervácie medzitým presunuli
    _refuse_expired(c, a, src, effective(c, alloc_loc).effective_id)

    if order.status == "released":
        set_status(c, ctx, "outbound_order", order.id, "released", "picking", extra={"picker_id": ctx.user_id})
    to_id = add_stock(c, ctx, src.warehouse_id, src.item_id, src.lot_id, q, location_id=cart)
    if own:
        shrink_allocation(c, ctx, a, q, "to_cart")
        change_allocated(c, a.stock_id, -q)
        c.execute(f"UPDATE {S}.allocation SET qty = qty + %(q)s WHERE id = %(id)s", {"q": q, "id": own})
        change_allocated(c, to_id, q)
        nid = own
    else:
        nid = repoint_allocation(c, ctx, a, to_id, q, reason="to_cart")
    take_stock(c, src.id, q)
    if task.status in ("open", "assigned"):
        set_status(c, ctx, "task", task.id, task.status, "in_progress", extra={"assigned_to": ctx.user_id})
    runs.task_picked(c, ctx, task)
    move(c, ctx, "move", src.warehouse_id, src.item_id, src.lot_id, q, from_location_id=src.location_id,
         to_location_id=cart, allocation_id=nid, outbound_line_id=a.outbound_line_id, task_id=task.id,
         stock_from_id=src.id, stock_to_id=to_id, entry_method=entry_method)
    out = {**task_state(c, task.id), "allocation_id": nid, "cart_location_id": cart, "cart_stock_id": to_id}
    _ask(c, src, out)
    return out


def _pick_count(c, ctx, wh, loc_id):
    """Podozrivý artikel na lokácii → jeho prepočet. Inak celá lokácia, ak ju nikto nepočítal
    pick_count_cooldown_days: spätný test na histórii skutočného skladu ukázal, že 59 % rozdielov letnej inventúry 2026 bol tovar,
    ktorý tam systém nečakal — ten nájde iba počítanie celej lokácie, nie prepočet vychystávaného artikla."""
    best = suspicion_at(c, wh, loc_id)
    if best is not None:
        cl = ensure_recount(c, ctx, wh, loc_id, best, kind="pick_count", only_if_free=True)
        return cl and {"count_location_id": cl, "location_id": loc_id, "item_id": best, "scope": "item"}
    if c.scalar(f"SELECT COUNT(*) FROM {S}.count_location WHERE location_id = %(l)s AND parent_id IS NULL "
                "AND status IN ('pending', 'counting')", {"l": loc_id}):
        return None
    since = ("now() - make_interval(days => %(d)s)" if c.dialect == "postgresql"
             else "DATEADD(day, -%(d)s, SYSDATETIMEOFFSET())")
    if c.scalar(f"SELECT COUNT(*) FROM {S}.location_last_count WHERE location_id = %(l)s "
                f"AND last_counted_at >= {since}",
                {"l": loc_id, "d": int(setting(c, wh, "pick_count_cooldown_days"))}):
        return None
    doc = insert(c, "count_doc", dict(warehouse_id=wh, kind="pick_count", created_by=ctx.user_id))
    new_status(c, ctx, "count_doc", doc, "planned")
    cl = _new_count_location(c, ctx, doc, wh, location(c, loc_id))
    return {"count_location_id": cl, "location_id": loc_id, "item_id": None, "scope": "full"}


def _swap_replans(c, a, others, q, location_id):
    """K8: cudzie rezervácie na naskenovanom mieste sa preplánujú iba v množstve q, ktoré žiadateľ potrebuje —
    process_replan im ho vymení za rovnaké množstvo z rezervácie žiadateľa (inde v sklade)."""
    p = {}
    rows = c.all(f"SELECT id, qty - picked_qty - short_qty AS rest FROM {S}.allocation "
                 f"WHERE id IN ({in_list('o', others, p)}) AND status = 'open' ORDER BY id", p) if others else []
    out, need = [], q
    for r in rows:
        x = min(need, r.rest)
        if x > 0:
            out.append(Replan(a.warehouse_id, location_id, a.item_id, r.id, "reserved_by_other", qty=x,
                              for_allocation_id=a.id))
            need -= x
    return out


def _relocate_for_pick(c, ctx, a, allocs, stocks, swap_rows, q, *, same_parent):
    """Presunie q z vlastnej rezervácie na naskenované miesto. Vráti id rezervácie, z ktorej sa vychystá,
    alebo None, ak treba preplánovať cudziu rezerváciu (iná lokácia regálu bez voľného tovaru)."""
    usable = {}                                             # M2: čakajúci odpis manka nie je voľný tovar
    for sid in swap_rows:
        st = stocks[sid]
        key = (st.location_id, st.item_id)
        usable[key] = usable.get(key, Decimal(0)) + st.qty - st.allocated_qty
    for key in usable:
        usable[key] -= open_writeoff(c, *key)
    for sid in swap_rows:                                   # voľný tovar: iba vlastná rezervácia
        st = stocks[sid]
        if st.qty - st.allocated_qty >= q and usable[(st.location_id, st.item_id)] >= q:
            return repoint_allocation(c, ctx, a, sid, q)
    if not same_parent:
        return None
    # K26: cudzie rezervácie boli prečítané bez zámku; zásoba je už zamknutá, takže množina sa ďalej nezmení
    p = {}
    now = c.column(f"SELECT id FROM {S}.allocation WHERE status = 'open' AND id <> %(own)s "
                   f"AND stock_id IN ({in_list('s', swap_rows, p)}) ORDER BY id", {**p, "own": a.id})
    if now != sorted(x.id for x in allocs.values() if x.id != a.id and x.status == "open"):
        raise Retry()
    # tá istá lokácia regálu: výmena — cudzej rezervácii sa vymení nálepka, jej skladník nič nepozná (Z31)
    for sid in swap_rows:
        st = stocks[sid]
        if st.qty < q:
            continue
        need_swap = q - (st.qty - st.allocated_qty)
        theirs = [x for x in allocs.values() if x.id != a.id and x.stock_id == sid and x.status == "open"]
        if sum(x.qty - x.picked_qty - x.short_qty for x in theirs) < need_swap:
            continue
        shrink_allocation(c, ctx, a, q, "relocated")
        change_allocated(c, a.stock_id, -q)
        for b in theirs:
            if need_swap <= 0:
                break
            x = min(need_swap, b.qty - b.picked_qty - b.short_qty)
            repoint_allocation(c, ctx, b, a.stock_id, x, reason="swapped")
            need_swap -= x
        nid = insert(c, "allocation", dict(outbound_line_id=a.outbound_line_id, order_id=a.order_id, stock_id=sid,
                                           item_id=a.item_id, warehouse_id=a.warehouse_id, task_id=a.task_id, qty=q,
                                           created_by=ctx.user_id))
        new_status(c, ctx, "allocation", nid, "open")
        change_allocated(c, sid, q)
        return nid
    raise DomainError("insufficient_stock", "Na naskenovanej nálepke nie je toľko kusov")


def pick_short(c, ctx, *, task_id, location_id=None, reason="not_found"):
    """„Nenašiel som“ (Z22) / skrátenie na mieste úlohy (location_id, bez neho prvé miesto v poradí trasy):
    nič sa neodpisuje, (lokácia, artikel) sa prestane rezervovať, vznikne prepočet; cudzie rezervácie tam sa
    preplánujú; zvyšok riadka sa skúsi inde v tej istej úlohe, inak nedodaný (Z36)."""
    if reason not in ("not_found", "short"):
        raise DomainError("bad_reason", "Dôvod je not_found alebo short")
    task, a0 = task_allocation(c, task_id, location_id=location_id, exact=True)
    order = lock(c, "outbound_order", a0.order_id, "Výdajka")
    if order.status not in ("released", "picking"):
        raise DomainError("bad_state", f"Výdajka {order.erp_doc_no} je {order.status}")
    if order.status == "released":
        set_status(c, ctx, "outbound_order", order.id, "released", "picking", extra={"picker_id": ctx.user_id})
        order = Row({**order, "status": "picking"})
    line = lock(c, "outbound_line", a0.outbound_line_id, "Riadok výdajky")
    a = lock(c, "allocation", a0.id, "Rezervácia")
    rest = a.qty - a.picked_qty - a.short_qty
    if a.status != "open" and c.scalar(f"SELECT COUNT(*) FROM {S}.allocation WHERE task_id = %(t)s "
                                       "AND status = 'open'", {"t": task.id}):
        raise Retry()                       # rezerváciu úlohy medzitým preplánovali — znova od začiatku
    if a.status != "open" or rest <= 0:
        raise DomainError("bad_state", f"Úloha {task.id} nemá čo skrátiť")
    eff = a0.effective_id
    plan = plan_candidates(c, order.warehouse_id,
                           {a.item_id: line.qty_ordered - line.qty_allocated - line.qty_picked - line.qty_short + rest},
                           exclude_eff={eff}, order_id=order.id)
    st = lock_stock(c, [a.stock_id] + plan_ids(plan))[a.stock_id]
    if a.stock_id != a0.stock_id or effective(c, st.location_id).effective_id != eff:
        raise Retry()                       # zásobu rezervácie medzitým presunuli — kandidáti sú z iného miesta
    shrink_allocation(c, ctx, a, rest, reason)
    change_allocated(c, st.id, -rest)
    c.execute(f"UPDATE {S}.outbound_line SET qty_allocated = qty_allocated - %(q)s WHERE id = %(id)s",
              {"q": rest, "id": line.id})
    if not c.scalar(f"SELECT COUNT(*) FROM {S}.stock_check WHERE location_id = %(l)s AND item_id = %(i)s "
                    "AND reason = 'not_found' AND status = 'open'", {"l": eff, "i": a.item_id}):
        insert(c, "stock_check", dict(warehouse_id=a.warehouse_id, location_id=eff, item_id=a.item_id,
                                      reason="not_found", opened_by=ctx.user_id))
    signal(c, ctx, a.warehouse_id, eff, a.item_id, "not_found" if reason == "not_found" else "pick_short")
    cl = ensure_recount(c, ctx, a.warehouse_id, eff, a.item_id)
    replans = []
    for b in c.all(f"SELECT a.id FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
                   f"JOIN {S}.location_effective le ON le.id = s.location_id "
                   "WHERE le.effective_id = %(l)s AND a.item_id = %(i)s AND a.status = 'open' ORDER BY a.id",
                   {"l": eff, "i": a.item_id}):
        rid = add_replan(c, ctx, Replan(a.warehouse_id, eff, a.item_id, b.id, "not_found"))
        if rid:
            replans.append(rid)
    line = lock(c, "outbound_line", line.id, "Riadok výdajky")
    got, missing = _allocate_lines(c, ctx, order, [line], plan=plan)[line.id]
    line_status = _settle_line(c, ctx, order, line.id)
    order_status = _order_progress(c, ctx, order)
    if task.pick_run_id is not None and got:
        waves.resequence_run(c, task.pick_run_id, eff)          # zvyšok sa vezme inde — trasa od tohto miesta
    return {**task_state(c, task.id), "allocation_id": a.id, "released": rest, "reallocated": got,
            "short": missing, "line_status": line_status, "order_status": order_status, "count_location_id": cl,
            "replans": replans}


def _payload(v):
    return v if isinstance(v, dict) else json.loads(v)       # PG jsonb príde ako dict, MSSQL ako text


def pick_later(c, ctx, *, task_id, location_id=None):
    """„Neskôr“ na mieste úlohy: úloha ide na koniec zoznamu (later_at) bez príznaku; od N rôznych ľudí za 24 h
    = signál a prepočet (Z22)."""
    task, a = task_allocation(c, task_id, location_id=location_id, exact=True)
    eff = a.effective_id
    update(c, "task", task.id, {"later_at": DBNOW})
    if task.pick_run_id is not None:
        waves.resequence_run(c, task.pick_run_id, eff)
    insert(c, "event_log", dict(event_type="pick_later", user_id=ctx.user_id, device_id=ctx.device_id,
                                session_id=ctx.session_id,
                                payload=json.dumps({"location_id": eff, "item_id": a.item_id, "allocation_id": a.id})),
           returning=False)
    since = c.scalar("SELECT now() - interval '24 hours'" if c.dialect == "postgresql"
                     else "SELECT DATEADD(hour, -24, SYSDATETIMEOFFSET())")
    users = len({r.user_id for r in c.all(f"SELECT user_id, payload FROM {S}.event_log WHERE event_type = 'pick_later' "
                                          "AND occurred_at >= %(since)s", {"since": since})
                 if _payload(r.payload).get("location_id") == eff
                 and _payload(r.payload).get("item_id") == a.item_id})
    flagged = users >= int(setting(c, a.warehouse_id, "later_limit"))
    cl = None
    if flagged:
        signal(c, ctx, a.warehouse_id, eff, a.item_id, "later_repeated", note=f"{users} ľudí")
        cl = ensure_recount(c, ctx, a.warehouse_id, eff, a.item_id)
    return {"task_id": task.id, "allocation_id": a.id, "later_by": users, "recount": cl}


def answer_check(c, ctx, *, location_id, item_id, question, ok, seen_qty=None):
    """Odpoveď skladníka na „je teraz prázdne?“ / „zostalo X?“ — nesúhlas je signál (Z30), stav sa nemení."""
    loc = effective(c, location_id)
    if ok:
        return {"signal": None}
    kind = "empty_denied" if question == "empty" else "low_qty_mismatch"
    note = None if seen_qty is None else f"videl {format(quantity(seen_qty, zero=True, what='seen_qty').normalize(), 'f')}"
    signal(c, ctx, loc.warehouse_id, loc.effective_id, item_id, kind, note=note)
    cl = ensure_recount(c, ctx, loc.warehouse_id, loc.effective_id, item_id)
    return {"signal": kind, "count_location_id": cl}


# ------------------------------------------------------------------ preplánovanie (Z25)

def process_replan(c, ctx, *, request_id):
    """Samostatná transakcia v globálnom poradí zámkov: výdajky -> riadky -> rezervácie -> zásoba.
    count_shortage: odpíše čakajúce manko (najprv voľné, potom zruší rezervácie); ostatné: presunie rezerváciu inde."""
    r0 = one(c, f"SELECT * FROM {S}.replan_request WHERE id = %(id)s", {"id": request_id}, "Požiadavka")
    if r0.status != "open":
        return {"request_id": r0.id, "status": r0.status}
    if r0.for_allocation_id is not None:
        return _process_swap(c, ctx, r0)
    if r0.reason == "count_shortage":
        alloc_rows = c.all(f"SELECT a.id, a.order_id, a.outbound_line_id FROM {S}.allocation a "
                           f"JOIN {S}.stock s ON s.id = a.stock_id WHERE s.location_id = %(l)s AND a.item_id = %(i)s "
                           "AND a.status = 'open' ORDER BY a.id", {"l": r0.location_id, "i": r0.item_id})
    else:
        alloc_rows = c.all(f"SELECT id, order_id, outbound_line_id FROM {S}.allocation WHERE id = %(a)s "
                           "AND status = 'open'", {"a": r0.allocation_id})
    own = [] if r0.allocation_id is None else c.column(      # K9: výdajka rezervácie aj keď už nie je otvorená
        f"SELECT order_id FROM {S}.allocation WHERE id = %(a)s", {"a": r0.allocation_id})
    orders = lock_ids(c, "outbound_order", [x.order_id for x in alloc_rows] + own)
    lines = lock_ids(c, "outbound_line", [x.outbound_line_id for x in alloc_rows])
    allocs = [x for x in lock_ids(c, "allocation", [x.id for x in alloc_rows]).values() if x.status == "open"]
    req = lock(c, "replan_request", r0.id, "Požiadavka")    # S3: po rezerváciách (storno ju ruší v tomto poradí)
    if req.status != "open":
        return {"request_id": req.id, "status": req.status}
    stock_ids = c.column(f"SELECT id FROM {S}.stock WHERE location_id = %(l)s AND item_id = %(i)s",
                         {"l": req.location_id, "i": req.item_id}) if req.reason == "count_shortage" else []
    # expired: čerstvá dávka na tom istom mieste je v poriadku, prošlú vylúči už _candidates
    exclude = set() if req.reason in ("count_shortage", "expired") else {effective(c, req.location_id).effective_id}
    plan_need = {}                          # horný odhad: riadok môže prísť o celý zvyšok svojich rezervácií
    for a in allocs:
        plan_need[a.item_id] = plan_need.get(a.item_id, 0) + a.qty - a.picked_qty - a.short_qty
    for ln in {a.outbound_line_id: lines[a.outbound_line_id] for a in allocs}.values():
        plan_need[ln.item_id] = plan_need.get(ln.item_id, 0) + max(
            ln.qty_ordered - ln.qty_allocated - ln.qty_picked - ln.qty_short, Decimal(0))
    # J3: presun jednej rezervácie hľadá náhradu podľa zastávok jej výdajky (rezervácia podľa vzdialenosti) —
    # presúvaná rezervácia zastávkou nie je; manko inventúry zasiahne viac výdajok, ostáva FIFO
    one_order = req.reason != "count_shortage" and len({a.order_id for a in allocs}) == 1
    plan = plan_candidates(c, req.warehouse_id, plan_need, exclude,
                           order_id=allocs[0].order_id if one_order else None,
                           leaving={a.stock_id: a.qty - a.picked_qty - a.short_qty for a in allocs})
    stocks = lock_stock(c, stock_ids + [x.stock_id for x in allocs] + plan_ids(plan))
    if req.reason == "count_shortage" and sorted(c.column(     # K14: množina rezervácií sa po zámkoch nesmie zmeniť
            f"SELECT a.id FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id WHERE s.location_id = %(l)s "
            "AND a.item_id = %(i)s AND a.status = 'open'", {"l": req.location_id, "i": req.item_id})) != \
            sorted(a.id for a in allocs):
        raise Retry()
    touched = {}
    written = Decimal(0)
    if req.reason == "count_shortage":
        need = req.writeoff_qty
        for st in sorted((s for s in stocks.values() if s.location_id == req.location_id), key=lambda s: -s.id):
            x = min(st.qty - st.allocated_qty, need)
            if x > 0:
                take_stock(c, st.id, x)
                move(c, ctx, "count", st.warehouse_id, st.item_id, st.lot_id, x, from_location_id=st.location_id,
                     from_hold=st.hold_code, count_id=req.count_id, stock_from_id=st.id)
                need -= x
                written += x
        for a in sorted(allocs, key=lambda x: -x.id):
            if need <= 0:
                break
            x = min(a.qty - a.picked_qty - a.short_qty, need)
            shrink_allocation(c, ctx, a, x, "lost")
            st = stocks[a.stock_id]
            take_stock(c, st.id, x, allocated=True)
            move(c, ctx, "count", st.warehouse_id, st.item_id, st.lot_id, x, from_location_id=st.location_id,
                 from_hold=st.hold_code, count_id=req.count_id, stock_from_id=st.id)
            c.execute(f"UPDATE {S}.outbound_line SET qty_allocated = qty_allocated - %(q)s WHERE id = %(id)s",
                      {"q": x, "id": a.outbound_line_id})
            touched[a.outbound_line_id] = a.order_id
            need -= x
            written += x
    else:
        for a in allocs:
            x = a.qty - a.picked_qty - a.short_qty
            shrink_allocation(c, ctx, a, x, "relocated")
            change_allocated(c, a.stock_id, -x)
            c.execute(f"UPDATE {S}.outbound_line SET qty_allocated = qty_allocated - %(q)s WHERE id = %(id)s",
                      {"q": x, "id": a.outbound_line_id})
            touched[a.outbound_line_id] = a.order_id
    set_status(c, ctx, "replan_request", req.id, "open", "done", extra={"done_at": DBNOW})
    result_lines = []
    for line_id, order_id in sorted(touched.items()):
        order = orders[order_id]
        ln = lock(c, "outbound_line", line_id, "Riadok výdajky")
        got, missing = _allocate_lines(c, ctx, order, [ln], plan=plan)[line_id]
        result_lines.append({"line_id": line_id, "reallocated": got, "short": missing,
                             "line_status": _settle_line(c, ctx, order, line_id)})
    for order in orders.values():
        _order_progress(c, ctx, lock(c, "outbound_order", order.id, "Výdajka"))
    return {"request_id": req.id, "status": "done", "written_off": written, "lines": result_lines}


def _process_swap(c, ctx, r0):
    """reserved_by_other (K8): cudzia rezervácia A na naskenovanom mieste si vymení r0.qty so žiadateľom B —
    A dostane B-ho tovar inde, B tovar tu; riadky výdajok ani zásoba sa nemenia, nikto nie je nedodaný.
    Keď výmena už nie je možná (A alebo B medzitým vychystali alebo zrušili), požiadavka zanikne."""
    ids = [r0.allocation_id, r0.for_allocation_id]
    rows = c.all(f"SELECT id, order_id, outbound_line_id, stock_id FROM {S}.allocation WHERE id IN (%(a)s, %(b)s)",
                 {"a": ids[0], "b": ids[1]})
    # M19: rezervácia, ku ktorej sa vymenené množstvo pripočíta (druhá výmena toho istého žiadateľa na tom istom
    # mieste) — inak by mal žiadateľ dve rezervácie po kuse a krok s celým množstvom by skončil over_pick
    p = {}
    merge = c.column(f"SELECT id FROM {S}.allocation WHERE status = 'open' "
                     f"AND outbound_line_id IN ({in_list('l', [x.outbound_line_id for x in rows], p)}) "
                     f"AND stock_id IN ({in_list('s', [x.stock_id for x in rows], p)}) "
                     f"AND id NOT IN ({in_list('x', ids, p)})", p) if len(rows) == 2 else []
    orders = lock_ids(c, "outbound_order", [x.order_id for x in rows])
    lock_ids(c, "outbound_line", [x.outbound_line_id for x in rows])
    allocs = lock_ids(c, "allocation", ids + merge)
    req = lock(c, "replan_request", r0.id, "Požiadavka")    # S3: po rezerváciách (storno ju ruší v tomto poradí)
    if req.status != "open":
        return {"request_id": req.id, "status": req.status}
    a, b = allocs.get(ids[0]), allocs.get(ids[1])
    swapped = Decimal(0)
    if a is not None and b is not None and a.status == b.status == "open" and a.stock_id != b.stock_id \
            and orders[b.order_id].status in ("released", "picking"):
        x = min(req.qty, a.qty - a.picked_qty - a.short_qty, b.qty - b.picked_qty - b.short_qty)
        if x > 0:
            lock_stock(c, [a.stock_id, b.stock_id])
            for old in (a, b):                      # súčty rezervovaného na riadkoch zásoby sa nemenia
                shrink_allocation(c, ctx, old, x, "swapped")
            for old, new_stock in ((a, b.stock_id), (b, a.stock_id)):
                same = [m for m in allocs.values() if m.id not in ids and m.status == "open"
                        and m.outbound_line_id == old.outbound_line_id and m.stock_id == new_stock
                        and m.task_id == old.task_id]
                if same:
                    c.execute(f"UPDATE {S}.allocation SET qty = qty + %(q)s WHERE id = %(id)s",
                              {"q": x, "id": same[0].id})
                    continue
                nid = insert(c, "allocation", dict(outbound_line_id=old.outbound_line_id, order_id=old.order_id,
                                                   stock_id=new_stock, item_id=old.item_id,
                                                   warehouse_id=old.warehouse_id, task_id=old.task_id, qty=x,
                                                   created_by=ctx.user_id))
                new_status(c, ctx, "allocation", nid, "open")
            swapped = x
    set_status(c, ctx, "replan_request", req.id, "open", "done", extra={"done_at": DBNOW})
    for order in orders.values():                   # K9: výdajka sa posunie, aj keď požiadavka zanikla
        _order_progress(c, ctx, lock(c, "outbound_order", order.id, "Výdajka"))
    return {"request_id": req.id, "status": "done", "swapped": swapped, "lines": []}
