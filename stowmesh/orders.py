"""Doklady z ERP: príjemka a výdajka (R6, Z9, Z11) a nová verzia výdajky (R2, Z28)."""
import json
from decimal import Decimal

from .core import (CONTESTING_REPLAN, D, S, DomainError, cancel_replans, emit, in_list, insert, lock, lock_ids, lock_open,
                   lock_stock, new_status, normalize_code, quantity, set_status, sets, shrink_allocation,
                   change_allocated)
from .outbound import _allocate_lines, _candidates, _order_progress, _settle_line, plan_candidates, plan_ids, refill_short
from .tasks import settle

COMMANDS = ("create_inbound_order", "create_outbound_order", "change_outbound_order")

# nová verzia sa uplatní iba pred koncom vychystávania; potom už ERP dostalo pick.confirmed
VERSION_OPEN = ("new", "allocated", "short", "released", "picking")


def map_item(c, erp_system_id, erp_code):
    """R6: kód z ERP -> artikel; neznámy alebo nejednoznačný kód zastaví iba riadok (Z9)."""
    sql = f"SELECT item_id FROM {S}.erp_item_ref WHERE erp_system_id = %(erp)s AND erp_code = %(code)s"
    p = {"erp": erp_system_id, "code": erp_code}
    ids = c.column(sql, p)
    if not ids:
        # M5: väzbu kódu zakladá upsert_item pod zámkom systému ERP — tu sa počká na rozbehnutý upsert a kód sa
        # prečíta znova; inak by riadok ostal error a jeho premapovanie by už nikto nespustil
        lock(c, "erp_system", erp_system_id, "Systém ERP")
        ids = c.column(sql, p)
    if len(ids) == 1:
        return ids[0], None
    return None, (f"Neznámy kód artikla {erp_code}" if not ids else f"Kód {erp_code} patrí {len(ids)} artiklom")


def _doc_lines(lines, zero=False):
    """Riadky dokladu z ERP: (erp_line_id, kód, množstvo); erp_line_id je v doklade jedinečné (K2)."""
    out, seen = [], set()
    for ln in lines:
        lid, code, qty = ln
        lid = str(lid).strip()
        if not lid or lid in seen:
            raise DomainError("bad_payload", f"Riadok v ERP {lid!r} je prázdny alebo sa v doklade opakuje")
        seen.add(lid)
        out.append((lid, normalize_code(code), quantity(qty, zero=zero)))
    return out


REMAP = {"inbound_order": ("expected", "receiving", "received"), "outbound_order": ("new", "allocated", "short")}


def remap_error_lines(c, ctx, erp_system_id, code):
    """K7: riadky otvorených dokladov s kódom, ktorý sklad nepoznal (error), sa priradia, keď artikel príde;
    ERP dostane order.ack s novým stavom riadkov. Výdajka po rezervácii prejde do short — riadok open dorezervuje
    krok po potvrdení, príjem artikla alebo plánovač (Y1)."""
    item_id, err = map_item(c, erp_system_id, code)
    if err:
        return []
    out = []
    for table, states in REMAP.items():
        lt = table.replace("order", "line")
        p = {"e": erp_system_id, "c": code}
        oids = c.column(f"SELECT DISTINCT o.id FROM {S}.{table} o JOIN {S}.{lt} l ON l.order_id = o.id "
                        "WHERE o.erp_system_id = %(e)s AND l.erp_item_code = %(c)s AND l.status = 'error' "
                        f"AND o.status IN ({in_list('s', states, p)}) ORDER BY o.id", p)
        for oid in oids:
            order = lock(c, table, oid, "Doklad")
            if order.status not in states:
                continue
            ids = c.column(f"SELECT id FROM {S}.{lt} WHERE order_id = %(o)s AND erp_item_code = %(c)s "
                           "AND status = 'error' ORDER BY id", {"o": oid, "c": code})
            for ln in lock_ids(c, lt, ids).values():
                if ln.status == "error":
                    set_status(c, ctx, lt, ln.id, "error", "open", f"artikel {code} z ERP",
                               extra={"item_id": item_id, "error_text": None})
            if table == "outbound_order" and order.status != "new":
                _order_progress(c, ctx, order)
                refill_short(c, ctx, order.warehouse_id, [item_id])    # Y1: riadok open čaká na dorezervovanie
            lines = c.all(f"SELECT id AS line_id, erp_line_id, erp_item_code, status, error_text FROM {S}.{lt} "
                          "WHERE order_id = %(o)s ORDER BY line_no", {"o": oid})
            emit(c, erp_system_id, "order.ack", table, oid, {"erp_doc_id": order.erp_doc_id,
                                                             "erp_version": order.erp_version,
                                                             "lines": [dict(r) for r in lines]})
            out.append({"kind": table, "order_id": oid})
    return out


def _new_doc(c, table, erp_system_id, erp_doc_id):
    """Ten istý doklad ERP druhýkrát = zrozumiteľná chyba hneď (nie 6 opakovaní a surová chyba unikátnosti).
    Zmena dokladu je nová verzia toho istého riadku (R2) — change_outbound_order."""
    v = c.scalar(f"SELECT erp_version FROM {S}.{table} WHERE erp_system_id = %(e)s AND erp_doc_id = %(d)s",
                 {"e": erp_system_id, "d": erp_doc_id})
    if v is not None:
        raise DomainError("duplicate_doc", f"Doklad {erp_doc_id} už existuje (verzia {v})")


def create_inbound_order(c, ctx, *, warehouse_id, erp_system_id, erp_doc_id, erp_doc_no, lines,
                         kind="purchase", hold_on_receipt=None, erp_version=1):
    """lines: [(erp_line_id, erp_item_code, qty_expected), …]"""
    _new_doc(c, "inbound_order", erp_system_id, erp_doc_id)
    oid = insert(c, "inbound_order", dict(warehouse_id=warehouse_id, erp_system_id=erp_system_id,
                                          erp_doc_id=erp_doc_id, erp_doc_no=erp_doc_no, kind=kind,
                                          hold_on_receipt=hold_on_receipt, erp_version=int(erp_version)))
    new_status(c, ctx, "inbound_order", oid, "expected")
    out = []
    for no, (erp_line_id, code, qty) in enumerate(_doc_lines(lines, zero=True), 1):
        item_id, err = map_item(c, erp_system_id, code)
        status = "error" if err else "open"
        lid = insert(c, "inbound_line", dict(order_id=oid, line_no=no, erp_line_id=erp_line_id, erp_item_code=code,
                                             item_id=item_id, qty_expected=qty, status=status, error_text=err))
        new_status(c, ctx, "inbound_line", lid, status)
        out.append({"line_id": lid, "status": status})
    return {"order_id": oid, "lines": out}


def _outbound_line(c, ctx, order_id, erp_system_id, no, erp_line_id, code, qty):
    item_id, err = map_item(c, erp_system_id, code)
    status = "error" if err else "open"
    lid = insert(c, "outbound_line", dict(order_id=order_id, line_no=no, erp_line_id=erp_line_id,
                                          erp_item_code=code, item_id=item_id, qty_ordered=qty,
                                          status=status, error_text=err))
    new_status(c, ctx, "outbound_line", lid, status)
    return lid, status


def _header(customer_ref=None, ship_to=None, carrier_code=None, channel=None, due_at=None, attrs=None):
    """Polia hlavičky výdajky, ktoré dodá adaptér ERP (docs/behaviour.md 3.5): sklad ich neodhaduje."""
    out = {}
    for name, v, n in (("customer_ref", customer_ref, 100), ("carrier_code", carrier_code, 20), ("channel", channel, 40)):
        if v is not None:
            v = str(v).strip()
            if len(v) > n:
                raise DomainError("bad_payload", f"{name} má najviac {n} znakov")
            out[name] = v or None
    for name, v in (("ship_to", ship_to), ("attrs", attrs)):
        if v is not None:
            if not isinstance(v, dict):
                raise DomainError("bad_payload", f"{name} musí byť objekt")
            out[name] = json.dumps(v, sort_keys=True, ensure_ascii=False)
    if due_at is not None:
        out["due_at"] = due_at
    return out


def create_outbound_order(c, ctx, *, warehouse_id, erp_system_id, erp_doc_id, erp_doc_no, lines, kind="sale",
                          priority=50, erp_version=1, customer_ref=None, ship_to=None, carrier_code=None,
                          channel=None, due_at=None, attrs=None):
    """lines: [(erp_line_id, erp_item_code, qty_ordered), …]. customer_ref, ship_to, carrier_code, channel, due_at
    (čas odoslania) a attrs (ľubovoľné polia z ERP) sú podklad pre pravidlá vychystávania a zlučovanie zásielok."""
    _new_doc(c, "outbound_order", erp_system_id, erp_doc_id)
    oid = insert(c, "outbound_order", dict(warehouse_id=warehouse_id, erp_system_id=erp_system_id,
                                           erp_doc_id=erp_doc_id, erp_doc_no=erp_doc_no, kind=kind,
                                           priority=priority, erp_version=int(erp_version),
                                           **_header(customer_ref, ship_to, carrier_code, channel, due_at, attrs)))
    new_status(c, ctx, "outbound_order", oid, "new")
    out = []
    for no, (erp_line_id, code, qty) in enumerate(_doc_lines(lines), 1):
        lid, status = _outbound_line(c, ctx, oid, erp_system_id, no, erp_line_id, code, qty)
        out.append({"line_id": lid, "status": status})
    return {"order_id": oid, "lines": out}


# ------------------------------------------------------------------ nová verzia výdajky

def release_allocations(c, ctx, allocs, reason, cancel=True):
    """Zruší otvorený zvyšok rezervácií (zamknutých volajúcim spolu s ich zásobou a riadkami); úlohy bez
    otvorenej rezervácie sa uzavrú. Vráti {line_id: uvoľnené}. cancel=False: požiadavky na preplánovanie zruší
    volajúci naraz pre všetky riadky (T4)."""
    freed = {}
    for a in sorted(allocs, key=lambda x: x.id):
        rest = a.qty - a.picked_qty - a.short_qty
        if a.status != "open" or rest <= 0:
            continue
        shrink_allocation(c, ctx, a, rest, reason)
        change_allocated(c, a.stock_id, -rest)
        freed[a.outbound_line_id] = freed.get(a.outbound_line_id, Decimal(0)) + rest
    for line_id, q in sorted(freed.items()):
        c.execute(f"UPDATE {S}.outbound_line SET qty_allocated = qty_allocated - %(q)s WHERE id = %(id)s",
                  {"q": q, "id": line_id})
        settle(c, ctx, line_id, reason)
    if cancel:
        cancel_replans(c, ctx, [a.id for a in allocs], f"Rezervácia uvoľnená ({reason})")
    return freed


def _newest_cuts(allocs, q):
    """Koľko zo ktorej otvorenej rezervácie riadka ubrať, aby sa uvoľnilo q, od najnovšej: [(rezervácia, množstvo)]."""
    out, left = [], q
    for a in sorted(allocs, key=lambda x: -x.id):
        if left <= 0:
            break
        x = min(a.qty - a.picked_qty - a.short_qty, left)
        if x > 0:
            out.append((a, x))
            left -= x
    return out


def _shrink_newest(c, ctx, allocs, q, reason):
    """Zmenší otvorené rezervácie riadka o q, od najnovšej (staršie FIFO rezervácie ostanú). Požiadavky na
    preplánovanie zruší volajúci (T4)."""
    cut = Decimal(0)
    for a, x in _newest_cuts(allocs, q):
        shrink_allocation(c, ctx, a, x, reason)
        change_allocated(c, a.stock_id, -x)
        cut += x
    return cut


def _line_cuts(ln, qty):
    """Zmenené množstvo riadka: (o koľko ubrať nedodané, o koľko rezervácie) — zníženie uvoľní najprv nedodané."""
    excess = ln.qty_allocated + ln.qty_picked + ln.qty_short - qty
    short_cut = min(ln.qty_short, max(excess, Decimal(0)))
    return short_cut, max(excess - short_cut, Decimal(0))


def _version_frees(old, wanted, by_line):
    """T2: zásoba, ktorú nová verzia uvoľní {stock_id: množstvo} — rovnaký výpočet ako zrušenie riadka
    (release_allocations) a zníženie (_shrink_newest). Plán rezervácie s ňou počíta ako s voľnou, takže nový alebo
    zvýšený riadok dostane tovar, ktorý výdajka práve pustila (uvoľnená výdajka by inak ostala natrvalo short)."""
    out = {}
    for erp_line_id, ln in old.items():
        if ln.status == "cancelled":
            continue
        allocs = by_line.get(ln.id, [])
        if erp_line_id not in wanted:
            cuts = [(a, a.qty - a.picked_qty - a.short_qty) for a in allocs]
        elif wanted[erp_line_id] != ln.qty_ordered:
            cuts = _newest_cuts(allocs, _line_cuts(ln, wanted[erp_line_id])[1])
        else:
            continue
        for a, x in cuts:
            if x > 0:
                out[a.stock_id] = out.get(a.stock_id, Decimal(0)) + x
    return out


def _version_limits(c, order, frees, alloc_rows, priority, due_at):
    """Koľko si neuvoľnená výdajka smie pri novej verzii nových rezervácií vziať z artikla, ktorý uvoľňuje
    {item_id: qty}; artikel bez súpera limit nemá (J1: tovar si ponechá hneď v tej istej transakcii). Súperi sú
    tí, ktorých dorezervovanie obslúži skôr (H1, A1): každá súperiaca požiadavka na preplánovanie (CONTESTING_REPLAN
    — dorezervovanie ju spracuje prvú bez ohľadu na poradie jej výdajky, Q1) — rezervácia inej výdajky potrebuje
    svoj zvyšok, inventúrne manko (A2) odpis, ktorý voľný tovar jeho lokácie nepokryje; potom výdajka short
    s vyšším poradím (priorita, termín, id; poradie C podľa hlavičky novej verzie) s otvoreným alebo nedodaným
    riadkom artikla. Limit = voľný tovar artikla vrátane uvoľňovaného − potreba súperov (X1: aj tovar, ktorý už na
    riadku zásoby ležal voľný; X2: súperom sa odloží iba to, čo potrebujú)."""
    item_of = {a.stock_id: a.item_id for a in alloc_rows}
    items = sorted({item_of[sid] for sid in frees})
    if not items:
        return {}
    if due_at is None:
        due = "o.due_at IS NOT NULL OR (o.due_at IS NULL AND o.id < %(o)s)"
    else:
        due = "o.due_at < %(d)s OR (o.due_at = %(d)s AND o.id < %(o)s)"
    ahead = f"o.id <> %(o)s AND (o.priority > %(p)s OR (o.priority = %(p)s AND ({due})))"
    need, writeoff = {}, {}
    for k in range(0, len(items), 1000):                 # SQL Server: najviac 2 100 parametrov v príkaze
        p = {"wh": order.warehouse_id, "o": order.id, "p": priority, **({"d": due_at} if due_at is not None else {})}
        cond = f"IN ({in_list('i', items[k:k + 1000], p)})"
        for r in c.all(
                f"SELECT a.item_id, SUM(a.qty - a.picked_qty - a.short_qty) AS q FROM {S}.allocation a "
                f"WHERE a.status = 'open' AND a.item_id {cond} AND a.order_id <> %(o)s "
                f"AND a.id IN (SELECT r.allocation_id FROM {S}.replan_request r WHERE r.warehouse_id = %(wh)s "
                f"AND r.item_id {cond} AND {CONTESTING_REPLAN}) GROUP BY a.item_id", p) + c.all(
                f"SELECT l.item_id, SUM(l.qty_ordered - l.qty_allocated - l.qty_picked - l.qty_short) AS q "
                f"FROM {S}.outbound_order o JOIN {S}.outbound_line l ON l.order_id = o.id "
                "WHERE o.warehouse_id = %(wh)s AND o.status = 'short' "
                f"AND l.status IN ('open', 'short') AND l.item_id {cond} AND {ahead} GROUP BY l.item_id", p):
            if D(r.q) > 0:
                need[r.item_id] = need.get(r.item_id, Decimal(0)) + D(r.q)
        for r in c.all(f"SELECT r.location_id, r.item_id, SUM(r.writeoff_qty) AS q FROM {S}.replan_request r "
                       f"WHERE r.warehouse_id = %(wh)s AND r.item_id {cond} AND r.allocation_id IS NULL "
                       f"AND r.writeoff_qty > 0 AND {CONTESTING_REPLAN} GROUP BY r.location_id, r.item_id", p):
            writeoff[(r.location_id, r.item_id)] = D(r.q)
    if writeoff:                    # A2: odpis berie najprv voľné na lokácii (aj uvoľňované), zvyšok rezervácie
        p = {}
        for st in c.all(f"SELECT id, location_id, item_id, qty - allocated_qty AS free FROM {S}.stock "
                        f"WHERE location_id IN ({in_list('l', sorted({x for x, _ in writeoff}), p)}) "
                        f"AND item_id IN ({in_list('i', sorted({i for _, i in writeoff}), p)})", p):
            key = (st.location_id, st.item_id)
            if key in writeoff:
                writeoff[key] -= D(st.free) + frees.get(st.id, 0)
        for (_, item_id), q in writeoff.items():
            if q > 0:
                need[item_id] = need.get(item_id, Decimal(0)) + q
    if not need:
        return {}
    pool = _candidates(c, order.warehouse_id, sorted(need), extra_free=frees)
    return {i: max(sum((x[1] for x in pool.get(i, [])), Decimal(0)) - q, Decimal(0)) for i, q in need.items()}


def _version_problems(order, old, new):
    """Dôvody odmietnutia verzie (Z28 order.version.rejected); prázdny zoznam = verzia sa dá uplatniť."""
    if order.status not in VERSION_OPEN:
        return [f"Výdajka je {order.status} — zmena sa už nedá uplatniť"]
    out = []
    seen = set()
    for erp_line_id, code, qty in new:
        if erp_line_id in seen:
            out.append(f"Riadok {erp_line_id} je v dokladu dvakrát")
        seen.add(erp_line_id)
        ln = old.get(erp_line_id)
        if ln is None:
            continue
        if ln.status == "cancelled":
            out.append(f"Riadok {erp_line_id} bol zrušený — nový riadok potrebuje nové ID")
        elif code != ln.erp_item_code:
            out.append(f"Riadok {erp_line_id}: zmena artikla {ln.erp_item_code} -> {code} — zruš riadok a pošli nový")
        elif qty < ln.qty_picked:
            out.append(f"Riadok {erp_line_id}: {qty} je menej ako vychystané {ln.qty_picked}")
        elif qty > ln.qty_ordered and ln.status == "picked":
            out.append(f"Riadok {erp_line_id} je vychystaný — zvýšenie pošli ako nový riadok")
    for erp_line_id, ln in old.items():
        if erp_line_id not in seen and ln.status != "cancelled" and ln.qty_picked > 0:
            out.append(f"Riadok {erp_line_id}: vychystané {ln.qty_picked}, riadok sa nedá zrušiť")
    return out


def _version_need(c, order, old, new):
    """Potreba rezervácie po uplatnení novej verzie {item_id: qty} — kandidátov treba zamknúť spolu so zásobou
    starých rezervácií jedným príkazom (R5). Zmenený riadok: nové množstvo − rezervované − vychystané − nedodané
    (zníženie uvoľní práve toľko, aby potreba bola 0); nový riadok so známym artiklom: celé množstvo."""
    out = {}
    for erp_line_id, code, qty in new:
        ln = old.get(erp_line_id)
        if ln is not None:
            if ln.status in ("cancelled", "error") or qty == ln.qty_ordered:
                continue
            item_id, q = ln.item_id, qty - ln.qty_allocated - ln.qty_picked - ln.qty_short
        else:
            item_id, err = map_item(c, order.erp_system_id, code)
            if err:
                continue
            q = qty
        if q > 0:
            out[item_id] = out.get(item_id, 0) + q
    return out


def change_outbound_order(c, ctx, *, order_id, erp_version, lines, priority=None, customer_ref=None, ship_to=None,
                          carrier_code=None, channel=None, due_at=None, attrs=None):
    """Nová verzia výdajky z ERP (R2): lines = celý nový doklad [(erp_line_id, erp_item_code, qty), …].
    Riadky sa párujú podľa erp_line_id: chýbajúci sa zruší, nový pribudne, zmenené množstvo sa prerezervuje
    (zníženie uvoľní najprv nedodané, potom najnovšie rezervácie). Uplatní sa celá alebo nič: zníženie pod
    vychystané, zmena artikla na riadku alebo výdajka po vychystaní -> order.version.rejected, nič sa nezmení.
    Staršia alebo tá istá verzia (opakované doručenie) nič nezmení."""
    v = int(erp_version)
    erp = c.scalar(f"SELECT erp_system_id FROM {S}.outbound_order WHERE id = %(o)s", {"o": order_id})
    codes = sorted({code for _, code, _ in _doc_lines(lines)})
    if erp is not None and codes:
        p = {"e": erp}
        known = set(c.column(f"SELECT erp_code FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s "
                             f"AND erp_code IN ({in_list('c', codes, p)})", p))
        if set(codes) - known:
            # U7: map_item zamkne systém ERP pri neznámom kóde, upsert_item ho drží a premapovanie chce výdajku —
            # poradie zámkov je preto systém ERP pred výdajkou
            lock(c, "erp_system", erp, "Systém ERP")
    order = lock(c, "outbound_order", order_id, "Výdajka")
    if v <= order.erp_version:
        return {"order_id": order.id, "status": "stale" if v < order.erp_version else "already",
                "erp_version": order.erp_version}
    new = _doc_lines(lines)
    old = {ln.erp_line_id: ln for ln in lock_ids(c, "outbound_line", c.column(
        f"SELECT id FROM {S}.outbound_line WHERE order_id = %(o)s", {"o": order.id})).values()}
    problems = _version_problems(order, old, new)
    if problems:
        emit(c, order.erp_system_id, "order.version.rejected", "outbound_order", order.id,
             {"erp_doc_id": order.erp_doc_id, "erp_version": v, "current_version": order.erp_version,
              "reasons": problems})
        return {"order_id": order.id, "status": "rejected", "erp_version": order.erp_version, "reasons": problems}

    reason = f"verzia {v}"
    live = {k: ln for k, ln in old.items() if ln.status not in ("cancelled", "error")}
    p = {}
    alloc_rows = lock_open(c, "allocation", f"outbound_line_id IN ({in_list('l', [ln.id for ln in live.values()], p)})",
                           p) if live else []                       # K10: výmena nálepiek medzitým
    by_line = {}
    for a in alloc_rows:
        by_line.setdefault(a.outbound_line_id, []).append(a)
    wanted = {lid: qty for lid, _, qty in new}
    plan, limit = None, {}
    if order.status != "new":
        frees = _version_frees(old, wanted, by_line)
        # H1: vlastný uvoľňovaný tovar si uvoľnená výdajka ponechá; neuvoľnená pri artikloch bez súpera tiež (J1),
        # inak súperom s vyšším poradím nechá voľné toľko, koľko potrebujú (Q1, S5, X1–X3). H5: uvoľňované
        # rezervácie nie sú zastávkou pri rezervácii podľa vzdialenosti
        if order.status not in ("released", "picking"):
            limit = _version_limits(c, order, frees, alloc_rows, order.priority if priority is None else priority,
                                    order.due_at if due_at is None else due_at)
        need = {i: min(q, limit.get(i, q)) for i, q in _version_need(c, order, old, new).items()}
        plan = plan_candidates(c, order.warehouse_id, need, order_id=order.id, extra_free=frees, leaving=frees)
    lock_stock(c, [a.stock_id for a in alloc_rows] + (plan_ids(plan) if plan else []))

    touched, changed, removed, added = [], 0, 0, 0
    freed_items = set()
    for erp_line_id, ln in sorted(old.items(), key=lambda kv: kv[1].id):
        if ln.status == "cancelled":
            continue
        if erp_line_id not in wanted:
            if release_allocations(c, ctx, by_line.get(ln.id, []), reason, cancel=False):
                freed_items.add(ln.item_id)
            set_status(c, ctx, "outbound_line", ln.id, ln.status, "cancelled", reason)
            removed += 1
            continue
        qty = wanted[erp_line_id]
        if qty == ln.qty_ordered:
            continue
        short_cut, cut = _line_cuts(ln, qty)
        alloc_cut = _shrink_newest(c, ctx, by_line.get(ln.id, []), cut, reason) if cut > 0 else Decimal(0)
        if alloc_cut > 0:
            freed_items.add(ln.item_id)
        c.execute(f"UPDATE {S}.outbound_line SET qty_ordered = %(q)s, qty_short = qty_short - %(s)s, "
                  "qty_allocated = qty_allocated - %(a)s WHERE id = %(id)s",
                  {"q": qty, "s": short_cut, "a": alloc_cut, "id": ln.id})
        changed += 1
        if ln.status != "error":
            touched.append(ln.id)
    # T4: požiadavky uvoľnených rezervácií naraz, zámky v poradí id (po riadkoch sa dve verzie zamykali krížom)
    cancel_replans(c, ctx, [a.id for a in alloc_rows], f"Rezervácia uvoľnená ({reason})")
    no = max((ln.line_no for ln in old.values()), default=0)
    for erp_line_id, code, qty in new:
        if erp_line_id in old:
            continue
        no += 1
        lid, status = _outbound_line(c, ctx, order.id, order.erp_system_id, no, erp_line_id, code, qty)
        added += 1
        if status == "open":
            touched.append(lid)
    head = {"erp_version": v, **({"priority": priority} if priority is not None else {}),
            **_header(customer_ref, ship_to, carrier_code, channel, due_at, attrs)}
    hp = {"id": order.id}
    c.execute(f"UPDATE {S}.outbound_order SET {sets(c, head, hp)} WHERE id = %(id)s", hp)

    if order.status != "new":                   # rezervovaná výdajka sa prerezervuje hneď; nová čaká na allocate
        lines_now = list(lock_ids(c, "outbound_line", touched).values())
        _allocate_lines(c, ctx, order, [ln for ln in lines_now if ln.status != "cancelled"], plan=plan, limit=limit)
        for ln in lines_now:
            _settle_line(c, ctx, order, ln.id)
        status = _order_progress(c, ctx, lock(c, "outbound_order", order.id, "Výdajka"))
    else:
        status = "new"
    # S5: uvoľnený tovar sa ponúkne výdajkám short v poradí priority ako po storne (Q3)
    refilled = refill_short(c, ctx, order.warehouse_id, sorted(freed_items)) if freed_items else []
    return {"order_id": order.id, "status": status, "erp_version": v, "changed": changed, "added": added,
            "removed": removed, "refilled": refilled}
