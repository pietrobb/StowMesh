"""Koniec výdajky (docs/behaviour.md 3.6, 3.7): uzavretie a zrušenie balíka, zabalenie s potvrdením do ERP, expedícia,
zrušenie výdajky a vrátenie tovaru z balíka na lokáciu.

Poradie zámkov ako všade (core): výdajka -> riadky -> rezervácie -> zásoba na lokácii -> zásoba v balíku -> balík.
"""
import re
from decimal import Decimal

from . import runs, shipments
from .core import (DBNOW, S, DomainError, Retry, add_stock, emit, find_stock, goods_target, in_list, insert, location,
                   lock, lock_ids, lock_open, lock_stock, move, new_status, one, quantity, set_status, take_stock)
from .orders import release_allocations

COMMANDS = ("close_parcel", "reopen_parcel", "cancel_parcel", "pack_order", "ship_order", "cancel_order", "unpick")

PARCEL_WORK = ("released", "picking", "picked")     # balíky sa menia, kým výdajka nie je odovzdaná do ERP
TRACKING_MAX = 64                                   # parcel.tracking_no


_PARCEL_KEY = re.compile(r"[1-9][0-9]{0,18}")


def tracking_numbers(tracking):
    """tracking = {parcel_id: číslo zásielky} (z JSON aj s kľúčom ako textom). Y2: zlý tvar je invalid_value (422).
    Q4: kľúč je kladné celé číslo bez znamienka, medzier a núl na začiatku (inak by "05" a "5" boli potichu ten istý
    balík a "1_0" balík 10); dva kľúče toho istého balíka sú chyba. Číslo zásielky má iba tlačiteľné znaky v BMP
    (ide do dokladov prepravcu)."""
    if tracking is None:
        return {}
    if not isinstance(tracking, dict):
        raise DomainError("invalid_value", "Čísla zásielok sa posielajú ako {balík: číslo}")
    out = {}
    for k, v in tracking.items():
        if isinstance(k, int) and not isinstance(k, bool) and 0 < k < 10 ** 19:
            pid = k
        elif isinstance(k, str) and _PARCEL_KEY.fullmatch(k):
            pid = int(k)
        else:
            raise DomainError("invalid_value", f"Balík {k!r} nie je kladné celé číslo")
        if pid in out:
            raise DomainError("invalid_value", f"Balík {pid} je v číslach zásielok dvakrát")
        no = v.strip() if isinstance(v, str) else ""
        if not 1 <= len(no) <= TRACKING_MAX:
            raise DomainError("invalid_value", f"Číslo zásielky balíka {pid} má 1–{TRACKING_MAX} znakov")
        if not no.isprintable() or any(ord(ch) > 0xFFFF for ch in no):
            raise DomainError("invalid_value", f"Číslo zásielky balíka {pid} má netlačiteľný znak")
        out[pid] = no
    return out


def _parcel_orders(c, parcel_id, states, what):
    """Výdajky balíka zamknuté podľa id: vlastný balík = jeho výdajka; spoločný balík zásielky (docs/behaviour.md 3.5) =
    výdajky, ktorých tovar v ňom je. Každá musí byť v niektorom zo stavov states."""
    p0 = one(c, f"SELECT outbound_order_id FROM {S}.parcel WHERE id = %(id)s", {"id": parcel_id},
             f"Balík {parcel_id}")
    oids = [p0.outbound_order_id] if p0.outbound_order_id is not None else c.column(
        f"SELECT DISTINCT outbound_order_id FROM {S}.stock WHERE parcel_id = %(p)s AND qty > 0", {"p": parcel_id})
    orders = list(lock_ids(c, "outbound_order", oids).values())
    for order in orders:
        if order.status not in states:
            raise DomainError("bad_state", f"Výdajka {order.erp_doc_no} je {order.status} — {what}")
    return orders


def _units(c, parcel_id):
    return Decimal(c.scalar(f"SELECT COALESCE(SUM(qty), 0) FROM {S}.stock WHERE parcel_id = %(p)s",
                            {"p": parcel_id}))


def close_parcel(c, ctx, *, parcel_id):
    """Plný balík sa uzavrie (hmotnosť sa počíta z obsahu, B8); prázdny sa neuzatvára, zruší sa.

    Prázdny balík zruší rovno uzavretie: keď sa celý doklad skončí ako „nenašiel som“, skladník na čítačke
    ťuká „Uzavrieť balík“ a rušiť balíky smie iba baliar — bola to slepá ulička (video z pilotu 11. 12. 2026).
    """
    _parcel_orders(c, parcel_id, PARCEL_WORK, "balík sa už nemení")
    p = lock(c, "parcel", parcel_id, "Balík")
    if p.status != "open":
        raise DomainError("bad_state", f"Balík {p.sscc} je {p.status}")
    if _units(c, p.id) == 0:
        _cancel_parcel_row(c, ctx, p, "prázdny pri uzavretí")
        return {"parcel_id": p.id, "status": "cancelled", "units": "0", "weight_kg": "0"}
    set_status(c, ctx, "parcel", p.id, "open", "closed", extra={"closed_at": DBNOW})
    s = c.one(f"SELECT units, weight_kg FROM {S}.parcel_summary WHERE parcel_id = %(p)s", {"p": p.id})
    return {"parcel_id": p.id, "status": "closed", "units": s.units, "weight_kg": s.weight_kg}


def reopen_parcel(c, ctx, *, parcel_id):
    """Omylom uzavretý balík, kým výdajka nie je zabalená."""
    _parcel_orders(c, parcel_id, PARCEL_WORK, "balík sa už nemení")
    p = lock(c, "parcel", parcel_id, "Balík")
    if p.status != "closed":
        raise DomainError("bad_state", f"Balík {p.sscc} je {p.status}")
    set_status(c, ctx, "parcel", p.id, "closed", "open", extra={"closed_at": None})
    return {"parcel_id": p.id, "status": "open"}


def _cancel_parcel_row(c, ctx, p, reason):
    set_status(c, ctx, "parcel", p.id, p.status, "cancelled", reason,
               extra={"cancelled_at": DBNOW, "closed_at": None})


def cancel_parcel(c, ctx, *, parcel_id, reason):
    """Zrušiť sa dá iba prázdny balík (tovar z neho najprv späť: zrušená výdajka -> unpick)."""
    _parcel_orders(c, parcel_id, PARCEL_WORK + ("cancel_pending",), "balík sa už nemení")
    p = lock(c, "parcel", parcel_id, "Balík")
    if p.status not in ("open", "closed"):
        raise DomainError("bad_state", f"Balík {p.sscc} je {p.status}")
    if _units(c, p.id):
        raise DomainError("parcel_not_empty", f"V balíku {p.sscc} je tovar")
    _cancel_parcel_row(c, ctx, p, reason)
    return {"parcel_id": p.id, "status": "cancelled"}


def pack_order(c, ctx, *, order_id):
    """Vychystaná výdajka so všetkými balíkmi uzavretými -> zabalená a v tej istej transakcii odovzdaná do ERP
    (shipment.confirmed po balíkoch a riadkoch, docs/erp-protocol.md 3). Otvorený balík treba uzavrieť alebo zrušiť.
    Spoločný balík zásielky (shared) má v správe iba kusy tejto výdajky; hmotnosť je celého balíka."""
    order = lock(c, "outbound_order", order_id, "Výdajka")
    if order.status != "picked":
        raise DomainError("bad_state", f"Zabaliť sa dá vychystaná výdajka (je {order.status})")
    parcels = shipments.order_parcels(c, order.id)
    still_open = [p.sscc for p in parcels if p.status == "open"]
    if still_open:
        raise DomainError("parcel_open", f"Otvorené balíky: {', '.join(still_open)} — uzavri ich alebo zruš")
    closed = [p for p in parcels if p.status == "closed"]
    content = {}
    for r in c.all(f"SELECT m.to_parcel_id, l.erp_line_id, l.erp_item_code, SUM(m.qty) AS qty "
                   f"FROM {S}.outbound_line l JOIN {S}.stock_movement m ON m.outbound_line_id = l.id "
                   "WHERE l.order_id = %(o)s AND m.kind = 'pick' "
                   "GROUP BY m.to_parcel_id, l.erp_line_id, l.erp_item_code "
                   "ORDER BY m.to_parcel_id, l.erp_line_id", {"o": order.id}):
        content.setdefault(r.to_parcel_id, []).append({"erp_line_id": r.erp_line_id, "erp_item_code": r.erp_item_code,
                                                       "qty": r.qty})       # bez interného item_id (K25)
    set_status(c, ctx, "outbound_order", order.id, "picked", "packed")
    set_status(c, ctx, "outbound_order", order.id, "packed", "confirmed")
    emit(c, order.erp_system_id, "shipment.confirmed", "outbound_order", order.id,
         {"erp_doc_id": order.erp_doc_id, "erp_version": order.erp_version,
          "parcels": [{"sscc": p.sscc, "units": p.units, "weight_kg": p.weight_kg, "lines": content.get(p.parcel_id, []),
                       **({"shared": True} if p.shipment_id is not None else {})}
                      for p in closed]})
    return {"order_id": order.id, "status": "confirmed", "parcels": len(closed)}


def ship_order(c, ctx, *, order_id, tracking=None):
    """Prepravca prevzal balíky: tovar opustí sklad (pohyb ship z každého riadku zásoby v balíku), balíky aj
    výdajka sú odoslané. tracking = {parcel_id: číslo zásielky} (voliteľné). Výdajka zásielky, ktorá odchádza
    celá naraz (handling_unit, parcel), sa odosiela so zásielkou (shipments.ship_shipment)."""
    tracking = tracking_numbers(tracking)
    order = lock(c, "outbound_order", order_id, "Výdajka")
    if order.status != "confirmed":
        raise DomainError("bad_state", f"Odoslať sa dá odovzdaná výdajka (je {order.status})")
    if order.shipment_id is not None and c.scalar(
            f"SELECT merge_level FROM {S}.shipment WHERE id = %(s)s", {"s": order.shipment_id}) in shipments.TOGETHER:
        raise DomainError("ship_with_shipment", f"Výdajka {order.erp_doc_no} odchádza so zásielkou "
                                                f"{order.shipment_id} — odošli celú zásielku",
                          data={"shipment_id": order.shipment_id})
    pids = [p.parcel_id for p in shipments.order_parcels(c, order.id) if p.status == "closed"]
    unknown = set(tracking) - set(pids)
    if unknown:
        raise DomainError("bad_parcel", f"Balíky {sorted(unknown)} nie sú balíky tejto výdajky na odoslanie")
    moved = ship_parcels(c, ctx, pids, tracking)
    set_status(c, ctx, "outbound_order", order.id, "confirmed", "shipped")
    shipments.settle(c, ctx, order.shipment_id)
    return {"order_id": order.id, "status": "shipped", "parcels": len(pids), "units": moved}


def ship_parcels(c, ctx, pids, tracking):
    """Tovar z uzavretých balíkov opustí sklad; balíky sú odoslané. Vráti počet kusov."""
    p = {}
    sids = c.column(f"SELECT id FROM {S}.stock WHERE qty > 0 AND parcel_id IN ({in_list('p', pids, p)})", p) \
        if pids else []
    moved = Decimal(0)
    for st in lock_stock(c, sids).values():
        take_stock(c, st.id, st.qty)
        move(c, ctx, "ship", st.warehouse_id, st.item_id, st.lot_id, st.qty, from_parcel_id=st.parcel_id,
             stock_from_id=st.id)
        moved += st.qty
    for pr in lock_ids(c, "parcel", pids).values():
        extra = {"shipped_at": DBNOW}
        if pr.id in tracking:
            extra["tracking_no"] = tracking[pr.id]
        set_status(c, ctx, "parcel", pr.id, "closed", "shipped", extra=extra)
    return moved


# ------------------------------------------------------------------ zrušenie (R9, B15)

def _finish_cancel(c, ctx, order, reason):
    """Tovar už nie je v žiadnom balíku: balíky, riadky aj výdajka sú zrušené; ERP dostane výsledok storna."""
    for p in lock_ids(c, "parcel", c.column(f"SELECT id FROM {S}.parcel WHERE outbound_order_id = %(o)s "
                                            "AND status IN ('open', 'closed')", {"o": order.id})).values():
        _cancel_parcel_row(c, ctx, p, reason)
    for ln in c.all(f"SELECT id, status FROM {S}.outbound_line WHERE order_id = %(o)s AND status <> 'cancelled' "
                    "ORDER BY id", {"o": order.id}):
        set_status(c, ctx, "outbound_line", ln.id, ln.status, "cancelled", reason)
    set_status(c, ctx, "outbound_order", order.id, order.status, "cancelled", reason)
    returned = None
    if pick_confirmed_sent(c, order.id):
        returned = [(r.erp_item_code, r.qty_picked) for r in c.all(
            f"SELECT erp_item_code, qty_picked FROM {S}.outbound_line WHERE order_id = %(o)s AND qty_picked > 0 "
            "ORDER BY line_no", {"o": order.id})]
    emit(c, order.erp_system_id, "order.cancel.result", "outbound_order", order.id,
         {"erp_doc_id": order.erp_doc_id, "erp_version": order.erp_version, "cancelled": True},
         stock_effect=returned)
    shipments.settle(c, ctx, order.shipment_id)
    return "cancelled"


def pick_confirmed_sent(c, order_id):
    """ERP už dostalo vychystané (pick.confirmed) a zásobu si znížilo; storno mu ju potom vráti."""
    return bool(c.scalar(f"SELECT COUNT(*) FROM {S}.outbox_message WHERE aggregate_kind = 'outbound_order' "
                         "AND aggregate_id = %(o)s AND message_type = 'pick.confirmed'", {"o": order_id}))


def _goods_in_parcels(c, order_id):
    """Tovar výdajky v balíkoch: vo vlastných a jej kusy v spoločných balíkoch zásielky."""
    own = c.scalar(f"SELECT COALESCE(SUM(s.qty), 0) FROM {S}.stock s JOIN {S}.parcel p ON p.id = s.parcel_id "
                   "WHERE p.outbound_order_id = %(o)s AND s.qty > 0", {"o": order_id})
    shared = c.scalar(f"SELECT COALESCE(SUM(qty), 0) FROM {S}.stock WHERE outbound_order_id = %(o)s AND qty > 0",
                      {"o": order_id})
    return Decimal(own) + Decimal(shared)


def cancel_erp_order(c, ctx, *, erp_system_id, erp_doc_id, erp_version, reason, warehouse_id=None):
    """Storno z ERP podľa čísla dokladu (inbox). Keď výdajka v sklade ešte nie je, zapíše sa náhrobok: riadok
    výdajky v stave cancelled bez riadkov a s verziou storna (M6). Unikátny kľúč (ERP, doklad) zoradí súbeh so
    zakladaním staršej verzie — tá potom skončí ako superseded, nikdy ako živá výdajka zrušená v ERP."""
    p = {"e": erp_system_id, "d": erp_doc_id}
    oid = c.scalar(f"SELECT id FROM {S}.outbound_order WHERE erp_system_id = %(e)s AND erp_doc_id = %(d)s", p)
    if oid is not None:
        return {**cancel_order(c, ctx, order_id=oid, reason=reason, erp_version=erp_version), "tombstone": False}
    wh = warehouse_id if warehouse_id is not None else c.scalar(f"SELECT MIN(id) FROM {S}.warehouse")
    oid = insert(c, "outbound_order", dict(warehouse_id=wh, erp_system_id=erp_system_id, erp_doc_id=erp_doc_id,
                                           erp_doc_no=str(erp_doc_id)[:40], erp_version=int(erp_version),
                                           kind="sale"))
    new_status(c, ctx, "outbound_order", oid, "new")
    set_status(c, ctx, "outbound_order", oid, "new", "cancelled", str(reason)[:500])
    emit(c, erp_system_id, "order.cancel.result", "outbound_order", oid,      # U9: ako pri bežnom storne
         {"erp_doc_id": erp_doc_id, "erp_version": int(erp_version), "cancelled": True})
    return {"order_id": oid, "status": "cancelled", "tombstone": True,
            "message": f"Výdajka {erp_doc_id} v sklade nebola; jej staršie verzie sa nespracujú"}


INTERNAL = ("cancel_erp_order",)      # volá ho inbox, nie API


def cancel_order(c, ctx, *, order_id, reason, erp_version=None):
    """Zrušenie výdajky (z ERP alebo z kancelárie): rezervácie sa uvoľnia hneď (R9). Kým nič nie je v balíku,
    výdajka je zrušená hneď; inak čaká (cancel_pending), kým sa tovar z balíkov nevráti na lokáciu (unpick).
    Odovzdanú alebo odoslanú výdajku zrušiť nejde — ERP dostane order.cancel.result s dôvodom."""
    if not reason or not str(reason).strip():
        raise DomainError("reason_required", "Zrušenie výdajky vyžaduje dôvod")
    order = lock(c, "outbound_order", order_id, "Výdajka")
    if erp_version is not None and int(erp_version) < order.erp_version:
        return {"order_id": order.id, "status": order.status, "stale": True}
    if order.status in ("cancelled", "cancel_pending"):
        return {"order_id": order.id, "status": order.status, "already": True}
    if order.status in ("confirmed", "shipped"):
        emit(c, order.erp_system_id, "order.cancel.result", "outbound_order", order.id,
             {"erp_doc_id": order.erp_doc_id, "erp_version": order.erp_version, "cancelled": False,
              "reason": f"Výdajka je {'odoslaná' if order.status == 'shipped' else 'odovzdaná do ERP'}"})
        return {"order_id": order.id, "status": order.status, "cancelled": False}
    lock_ids(c, "outbound_line", c.column(f"SELECT id FROM {S}.outbound_line WHERE order_id = %(o)s",
                                          {"o": order.id}))
    allocs = lock_open(c, "allocation", "order_id = %(o)s", {"o": order.id})   # K10: výmena nálepiek medzitým
    lock_stock(c, [a.stock_id for a in allocs])
    freed = release_allocations(c, ctx, allocs, "order_cancelled")
    if erp_version is not None:
        c.execute(f"UPDATE {S}.outbound_order SET erp_version = %(v)s WHERE id = %(id)s",
                  {"v": int(erp_version), "id": order.id})
        order = lock(c, "outbound_order", order.id, "Výdajka")
    if order.status in ("picking", "picked", "packed"):
        set_status(c, ctx, "outbound_order", order.id, order.status, "cancel_pending", extra={"cancel_reason": reason})
        order = lock(c, "outbound_order", order.id, "Výdajka")
    left = _goods_in_parcels(c, order.id)
    status = _finish_cancel(c, ctx, order, reason) if left == 0 else order.status
    runs.order_moved(c, order)
    # Q3: uvoľnený tovar sa hneď ponúkne výdajkám short v poradí priority (inak by ho do ticku plánovača vzal
    # ktokoľvek — nová verzia, ručné allocate)
    from .outbound import refill_short
    items = sorted({a.item_id for a in allocs if a.outbound_line_id in freed})
    refilled = refill_short(c, ctx, order.warehouse_id, items) if items else []
    return {"order_id": order.id, "status": status, "released": sum(freed.values(), Decimal(0)),
            "in_parcels": left, "refilled": refilled}


def unpick(c, ctx, *, parcel_id, item_id, qty, location_id, order_id=None, entry_method="scan"):
    """Vrátenie tovaru zrušenej výdajky z balíka na lokáciu (docs/erp-protocol.md 5). Keď sú balíky výdajky prázdne,
    výdajka je zrušená. Vychystané množstvo na riadku ostáva ako história (vrátenie = pohyb unpick).
    Zo spoločného balíka zásielky sa vracajú iba kusy zrušenej výdajky (order_id, ak ich je v balíku viac)."""
    q = quantity(qty)
    p0 = one(c, f"SELECT outbound_order_id FROM {S}.parcel WHERE id = %(p)s", {"p": parcel_id}, f"Balík {parcel_id}")
    stock_order = None
    if p0.outbound_order_id is None:
        if order_id is None:
            cands = c.column(f"SELECT DISTINCT s.outbound_order_id FROM {S}.stock s "
                             f"JOIN {S}.outbound_order o ON o.id = s.outbound_order_id "
                             "WHERE s.parcel_id = %(p)s AND s.item_id = %(i)s AND s.qty > 0 "
                             "AND o.status = 'cancel_pending'", {"p": parcel_id, "i": item_id})
            if len(cands) != 1:
                raise DomainError("order_required", "V spoločnom balíku treba určiť zrušenú výdajku",
                                  data={"orders": cands})
            order_id = cands[0]
        stock_order = order_id
    elif order_id is not None and order_id != p0.outbound_order_id:
        raise DomainError("bad_parcel", "Balík nie je balík tejto výdajky")
    order = lock(c, "outbound_order", stock_order or p0.outbound_order_id, "Výdajka")
    if order.status != "cancel_pending":
        raise DomainError("bad_state", f"Výdajka {order.erp_doc_no} je {order.status} — vracia sa iba tovar "
                                       "zrušenej výdajky")
    loc = location(c, location_id)
    goods_target(c, loc, order.warehouse_id)
    if loc.kind == "tag" and c.scalar(f"SELECT tag_item_id FROM {S}.location WHERE id = %(l)s",
                                      {"l": loc.id}) != item_id:
        raise DomainError("wrong_item", f"Nálepka {loc.code} patrí inému artiklu")
    line_id = c.scalar(f"SELECT MIN(id) FROM {S}.outbound_line WHERE order_id = %(o)s AND item_id = %(i)s "
                       "AND qty_picked > 0", {"o": order.id, "i": item_id})
    p = {"p": parcel_id, "i": item_id}
    if stock_order is None:
        and_order = "outbound_order_id IS NULL"
    else:
        and_order, p["o"] = "outbound_order_id = %(o)s", stock_order
    rows = c.all(f"SELECT id, lot_id, qty FROM {S}.stock WHERE parcel_id = %(p)s AND item_id = %(i)s AND qty > 0 "
                 f"AND {and_order} ORDER BY id", p)
    if line_id is None or sum((r.qty for r in rows), Decimal(0)) < q:
        raise DomainError("insufficient_stock", f"V balíku nie je {q} ks tohto artikla")
    lock(c, "outbound_line", line_id, "Riadok výdajky")
    plan, left = [], q
    for r in rows:
        x = min(r.qty, left)
        if x > 0:
            plan.append((r, x))
            left -= x
    # K26: zásoba v balíku aj na lokácii jedným zámkom podľa id (D3); balík prečítaný bez zámku sa overí
    existing = [sid for r, _ in plan if (sid := find_stock(c, r.lot_id, loc.id, None, None))]
    locked_rows = lock_stock(c, [r.id for r, _ in plan] + existing)
    if any(r.id not in locked_rows or locked_rows[r.id].qty - locked_rows[r.id].allocated_qty < x for r, x in plan):
        raise Retry()                       # balík sa medzitým zmenil — znova od začiatku
    targets = {}
    for r, x in plan:
        targets[r.id] = add_stock(c, ctx, order.warehouse_id, item_id, r.lot_id, x, location_id=loc.id)
    for r, x in plan:
        take_stock(c, r.id, x)
    if lock(c, "parcel", parcel_id, "Balík").status not in ("open", "closed"):
        raise DomainError("bad_parcel", "Balík nie je otvorený ani uzavretý")
    for r, x in plan:
        move(c, ctx, "unpick", order.warehouse_id, item_id, r.lot_id, x, from_parcel_id=parcel_id,
             to_location_id=loc.id, outbound_line_id=line_id, stock_from_id=r.id, stock_to_id=targets[r.id],
             entry_method=entry_method)
    remaining = _goods_in_parcels(c, order.id)
    status = _finish_cancel(c, ctx, order, order.cancel_reason) if remaining == 0 else order.status
    from .outbound import refill_short
    refilled = refill_short(c, ctx, order.warehouse_id, [item_id])
    return {"parcel_id": parcel_id, "returned": q, "in_parcels": remaining, "order_status": status,
            "refilled": refilled}
