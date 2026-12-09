"""Zásielky (docs/behaviour.md 3.5): výdajky s rovnakým kľúčom pick_group_key pri zlučovaní pick a vyššom.

- pick: výdajky zásielky sa vychystajú spolu (jedna jazda / vlna), balíky aj odoslanie sú po výdajkách;
- handling_unit: balíky zvlášť, ale zásielka odchádza celá naraz (jedna paleta / odvoz, doklad prepravcu);
- parcel: kusy viacerých výdajok v spoločnom balíku zásielky (parcel.shipment_id). Riadok zásoby v ňom nesie
  výdajku (stock.outbound_order_id), aby potvrdenie ERP, vrátenie a storno vedeli, čo komu patrí.

Zásielka vzniká pri uvoľnení vlny (waves.build_runs). Otvorená zásielka s rovnakým kľúčom je najviac jedna;
výdajky ďalších vĺn s tým istým kľúčom sa k nej pridajú. Zásielka je odoslaná, keď sú všetky jej výdajky
odoslané alebo zrušené (aspoň jedna odoslaná), zrušená, keď sú zrušené všetky.

Poradie zámkov: výdajky (podľa id) -> zásielka -> zásoba -> balíky.
"""
import hashlib
import json

from .core import DBNOW, S, DomainError, Retry, insert, lock, lock_ids, locked, new_status, one, set_status

COMMANDS = ("ship_shipment",)

LEVELS = ("pick", "handling_unit", "parcel")
TOGETHER = ("handling_unit", "parcel")          # zásielka odchádza celá naraz


def group_hash(level, key):
    return hashlib.sha256(json.dumps([level, list(key)], ensure_ascii=False).encode("utf-8")).hexdigest()


def assign(c, ctx, wh, level, units):
    """Zásielky pre výdajky uvoľnenej vlny (výdajky sú zamknuté). units = [(kľúč, [order_id], prepravca)];
    level = úroveň zlučovania pravidla (none = výdajka bez zásielky). Vráti {order_id: shipment_id}."""
    out, left = {}, set()
    for key, oids, carrier in units:
        sid = None
        if level != "none":
            gk = group_hash(level, key)
            rows = locked(c, "shipment", "warehouse_id = %(w)s AND group_key = %(k)s AND status = 'open'",
                          {"w": wh, "k": gk})
            if rows:
                sid = rows[0].id
            else:
                sid = insert(c, "shipment", dict(warehouse_id=wh, group_key=gk, merge_level=level,
                                                 carrier_code=carrier))
                new_status(c, ctx, "shipment", sid, "open")
        for o in oids:
            old = c.scalar(f"SELECT shipment_id FROM {S}.outbound_order WHERE id = %(o)s", {"o": o})
            if old != sid:
                c.execute(f"UPDATE {S}.outbound_order SET shipment_id = %(s)s WHERE id = %(o)s", {"s": sid, "o": o})
                if old is not None:
                    left.add(old)
            out[o] = sid
    for old in sorted(left):
        settle(c, ctx, old)
    return out


def settle(c, ctx, shipment_id):
    """Po odoslaní, zrušení výdajky alebo jej presune: zásielka bez živej výdajky sa uzavrie."""
    if shipment_id is None:
        return None
    s = lock(c, "shipment", shipment_id, "Zásielka")
    if s.status != "open":
        return s.status
    states = c.column(f"SELECT status FROM {S}.outbound_order WHERE shipment_id = %(s)s", {"s": s.id})
    if any(x not in ("shipped", "cancelled") for x in states):
        return s.status
    for p in lock_ids(c, "parcel", c.column(f"SELECT id FROM {S}.parcel WHERE shipment_id = %(s)s "
                                            "AND status IN ('open', 'closed')", {"s": s.id})).values():
        if shared_units(c, p.id):
            return s.status                         # v spoločnom balíku ešte je tovar (čaká na vrátenie)
        set_status(c, ctx, "parcel", p.id, p.status, "cancelled", "zásielka bez tovaru",
                   extra={"cancelled_at": DBNOW, "closed_at": None})
    if "shipped" in states:
        set_status(c, ctx, "shipment", s.id, "open", "shipped", extra={"shipped_at": DBNOW})
        return "shipped"
    set_status(c, ctx, "shipment", s.id, "open", "cancelled", "všetky výdajky zásielky sú zrušené")
    return "cancelled"


def shared_units(c, parcel_id, order_id=None):
    p = {"p": parcel_id}
    and_order = ""
    if order_id is not None:
        and_order, p["o"] = " AND outbound_order_id = %(o)s", order_id
    return c.scalar(f"SELECT COALESCE(SUM(qty), 0) FROM {S}.stock WHERE parcel_id = %(p)s{and_order}", p)


def parcel_for(c, parcel_id, order_id):
    """Balík, do ktorého smie ísť tovar výdajky: jej vlastný, alebo spoločný balík jej zásielky.
    Vráti (riadok balíka, výdajka na riadku zásoby) — výdajka je vyplnená iba pri spoločnom balíku."""
    p = one(c, f"SELECT id, status, outbound_order_id, shipment_id FROM {S}.parcel WHERE id = %(p)s",
            {"p": parcel_id}, f"Balík {parcel_id}")
    if p.outbound_order_id is not None:
        if p.outbound_order_id != order_id:
            raise DomainError("bad_parcel", "Balík nie je otvorený balík tejto výdajky")
        return p, None
    sid = c.scalar(f"SELECT shipment_id FROM {S}.outbound_order WHERE id = %(o)s", {"o": order_id})
    if sid != p.shipment_id:
        raise DomainError("bad_parcel", "Balík nie je balík zásielky tejto výdajky")
    return p, order_id


def open_parcel(c, ctx, shipment_id, sscc, parcel_type_code):
    """Spoločný balík zásielky so zlučovaním parcel (volá outbound.open_parcel po kontrole kódu)."""
    s = lock(c, "shipment", shipment_id, "Zásielka")
    if s.status != "open" or s.merge_level != "parcel":
        raise DomainError("bad_state", f"Spoločný balík sa zakladá k otvorenej zásielke so zlučovaním parcel "
                                       f"(zásielka {s.id} je {s.status}, {s.merge_level})")
    if not c.scalar(f"SELECT COUNT(*) FROM {S}.outbound_order WHERE shipment_id = %(s)s "
                    "AND status IN ('released', 'picking')", {"s": s.id}):
        raise DomainError("bad_state", "Zásielka nemá výdajku vo vychystávaní")
    pid = insert(c, "parcel", dict(warehouse_id=s.warehouse_id, sscc=sscc, shipment_id=s.id,
                                   parcel_type_code=parcel_type_code))
    new_status(c, ctx, "parcel", pid, "open")
    return {"parcel_id": pid, "shipment_id": s.id}


def order_parcels(c, order_id):
    """Balíky výdajky: vlastné a spoločné balíky zásielky, v ktorých má tovar (units = iba jej kusy)."""
    own = c.all(f"SELECT parcel_id, sscc, status, units, weight_kg, shipment_id FROM {S}.parcel_summary "
                "WHERE outbound_order_id = %(o)s ORDER BY parcel_id", {"o": order_id})
    shared = c.all(f"""
SELECT ps.parcel_id, ps.sscc, ps.status, x.units, ps.weight_kg, ps.shipment_id
  FROM {S}.parcel_summary ps
  JOIN (SELECT parcel_id, SUM(qty) AS units FROM {S}.stock WHERE outbound_order_id = %(o)s AND qty > 0
         GROUP BY parcel_id) x ON x.parcel_id = ps.parcel_id
 ORDER BY ps.parcel_id""", {"o": order_id})
    return list(own) + list(shared)


def ship_shipment(c, ctx, *, shipment_id, tracking=None, carrier_doc_no=None):
    """Zásielka odchádza celá naraz (handling_unit, parcel; pri pick tiež možné): všetky jej výdajky musia byť
    odovzdané do ERP (alebo zrušené). Tovar opustí sklad z vlastných balíkov výdajok aj zo spoločných balíkov
    zásielky; carrier_doc_no = doklad prepravcu, tracking = {parcel_id: číslo zásielky}."""
    from .dispatch import ship_parcels
    tracking = {int(k): str(v) for k, v in (tracking or {}).items()}
    one(c, f"SELECT id FROM {S}.shipment WHERE id = %(s)s", {"s": shipment_id}, f"Zásielka {shipment_id}")
    oids = c.column(f"SELECT id FROM {S}.outbound_order WHERE shipment_id = %(s)s ORDER BY id", {"s": shipment_id})
    orders = lock_ids(c, "outbound_order", oids)
    s = lock(c, "shipment", shipment_id, "Zásielka")
    if c.column(f"SELECT id FROM {S}.outbound_order WHERE shipment_id = %(s)s ORDER BY id", {"s": s.id}) != oids:
        raise Retry()                                   # medzitým pribudla výdajka (uvoľnenie vlny)
    if s.status != "open":
        raise DomainError("bad_state", f"Zásielka {s.id} je {s.status}")
    pending = [o for o in orders.values() if o.status not in ("confirmed", "shipped", "cancelled")]
    if pending:
        raise DomainError("shipment_incomplete", "Niektoré výdajky zásielky ešte nie sú odovzdané do ERP",
                          data={"orders": [{"order_id": o.id, "erp_doc_no": o.erp_doc_no, "status": o.status}
                                           for o in pending]})
    ready = [o for o in orders.values() if o.status == "confirmed"]
    if not ready:
        raise DomainError("bad_state", f"Zásielka {s.id} nemá výdajku na odoslanie")
    shared = c.all(f"SELECT id, sscc, status FROM {S}.parcel WHERE shipment_id = %(s)s "
                   "AND status IN ('open', 'closed') ORDER BY id", {"s": s.id})
    still_open = [p.sscc for p in shared if p.status == "open" and shared_units(c, p.id)]
    if still_open:
        raise DomainError("parcel_open", f"Otvorené spoločné balíky: {', '.join(still_open)} — uzavri ich")
    pids = [p.parcel_id for o in ready for p in order_parcels(c, o.id)
            if p.status == "closed" and p.shipment_id is None]
    pids += [p.id for p in shared if p.status == "closed" and shared_units(c, p.id)]
    unknown = set(tracking) - set(pids)
    if unknown:
        raise DomainError("bad_parcel", f"Balíky {sorted(unknown)} nie sú balíky tejto zásielky na odoslanie")
    empty = [p.id for p in shared if not shared_units(c, p.id)]
    moved = ship_parcels(c, ctx, pids, tracking)
    for o in ready:
        set_status(c, ctx, "outbound_order", o.id, "confirmed", "shipped")
    for p in lock_ids(c, "parcel", empty).values():
        set_status(c, ctx, "parcel", p.id, p.status, "cancelled", "prázdny pri odoslaní zásielky",
                   extra={"cancelled_at": DBNOW, "closed_at": None})
    extra = {"shipped_at": DBNOW}
    if carrier_doc_no:
        extra["carrier_doc_no"] = str(carrier_doc_no)[:64]
    set_status(c, ctx, "shipment", s.id, "open", "shipped", extra=extra)
    return {"shipment_id": s.id, "status": "shipped", "orders": [o.id for o in ready], "parcels": len(pids),
            "units": moved}
