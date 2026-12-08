"""Vratky od zákazníka (Z40): podľa dokladu z ERP aj bez neho — vratku vtedy založí skladník na čítačke.

Každý vrátený kus má dôvod (číselník return_reason) a stav tovaru (sellable / damaged). Riadok vratky má jeden
dôvod a jeden stav: kus s iným dôvodom alebo v inom stave ide na ďalší riadok toho istého artikla (bez riadku
v ERP, očakávané 0). Poškodený tovar smie iba na lokáciu druhu quarantine a je blokovaný (return_damaged_hold),
takže sa nerezervuje. Vratka bez dokladu sa dá v sklade vypnúť (returns_unannounced = 0).

Do ERP ide výsledok ako každý príjem (receipt.progress, receipt.closed), navyše s pôvodom dokladu, pôvodným
dokladom zákazníka, dôvodom a stavom. Čo z toho v ERP vznikne (dobropis, príjemka, nič), rozhoduje adaptér ERP
podľa toho, čo jeho ERP podporuje — Stowmesh o ERP nič nepredpokladá.
"""
from uuid import uuid4

from .core import (S, DomainError, effective, insert, lock, locked, new_status, normalize_code, quantity, set_status,
                   setting, update)
from .receipt import check_receivable, receive_line

COMMANDS = ("upsert_return_reason", "create_return", "receive_return", "cancel_return")
CONDITIONS = ("sellable", "damaged")


def upsert_return_reason(c, ctx, *, code, name):
    """Dôvod vrátenia do číselníka (založí alebo premenuje)."""
    code, name = normalize_code(code), str(name).strip()
    if not 1 <= len(code) <= 20 or not name:
        raise DomainError("bad_reason", "Dôvod vrátenia potrebuje kód (1–20 znakov) a názov")
    if c.execute(f"UPDATE {S}.return_reason SET name = %(n)s WHERE code = %(c)s", {"c": code, "n": name[:200]}):
        return {"code": code, "created": False}
    insert(c, "return_reason", dict(code=code, name=name[:200]), returning=False)
    return {"code": code, "created": True}


def _only(c, table, what):
    ids = c.column(f"SELECT id FROM {S}.{table} ORDER BY id")
    if len(ids) != 1:
        raise DomainError(f"{table}_required", f"Je viac záznamov {what} — treba určiť, ktorému vratka patrí")
    return ids[0]


def create_return(c, ctx, *, warehouse_id=None, erp_system_id=None, orig_doc_no=None):
    """Vratka bez dokladu z ERP (zákazník priniesol tovar, balík bez ohlásenia). orig_doc_no = pôvodná faktúra
    alebo objednávka, ak ju skladník má. Bez warehouse_id / erp_system_id = jediný sklad / systém ERP."""
    warehouse_id = warehouse_id or _only(c, "warehouse", "skladov")
    erp_system_id = erp_system_id or _only(c, "erp_system", "systémov ERP")
    if setting(c, warehouse_id, "returns_unannounced") != "1":
        raise DomainError("returns_disabled", "Vratky bez dokladu z ERP sú v tomto sklade vypnuté")
    orig = normalize_code(orig_doc_no)[:40] if orig_doc_no and str(orig_doc_no).strip() else None
    tmp = uuid4().hex
    oid = insert(c, "inbound_order", dict(warehouse_id=warehouse_id, erp_system_id=erp_system_id, erp_doc_id=tmp,
                                          erp_doc_no=tmp, kind="customer_return", origin="wms", orig_doc_no=orig))
    no = f"VR{oid}"
    update(c, "inbound_order", oid, {"erp_doc_id": f"WMS-{no}", "erp_doc_no": no})
    new_status(c, ctx, "inbound_order", oid, "expected")
    return {"order_id": oid, "erp_doc_no": no, "orig_doc_no": orig}


def cancel_return(c, ctx, *, order_id):
    """Zrušenie vratky založenej v sklade, na ktorú sa nič neprijalo (omylom otvorená, zákazník odišiel).
    ERP o nej nevie, preto nejde do outboxu nič. Vratku z ERP ruší ERP, prijatú treba uzavrieť."""
    order = lock(c, "inbound_order", order_id, "Vratka")
    if order.kind != "customer_return" or order.origin != "wms":
        raise DomainError("bad_state", f"Doklad {order.erp_doc_no} nie je vratka založená v sklade")
    if order.status != "expected":
        raise DomainError("bad_state", f"Na vratku {order.erp_doc_no} sa už prijímalo — treba ju uzavrieť")
    set_status(c, ctx, "inbound_order", order.id, "expected", "cancelled", reason="nothing_received")
    return {"order_id": order.id, "status": "cancelled"}


def _damaged_hold(c, wh):
    code = setting(c, wh, "return_damaged_hold")
    if not c.scalar(f"SELECT COUNT(*) FROM {S}.hold_code WHERE code = %(c)s", {"c": code}):
        insert(c, "hold_code", dict(code=code, name="Poškodený tovar z vratky"), returning=False)
    return code


def _return_line(c, ctx, order, item_id, reason, condition):
    """Riadok vratky (zamknutý) pre artikel, dôvod a stav: najprv rovnaký, potom riadok z ERP ešte bez dôvodu
    a stavu, inak nový riadok bez riadku v ERP."""
    rows = locked(c, "inbound_line", "order_id = %(o)s AND item_id = %(i)s AND status IN ('open', 'partial', 'complete')",
                  {"o": order.id, "i": item_id}, "line_no")
    same = [ln for ln in rows if ln.return_reason == reason and ln.return_condition == condition]
    if same:
        return same[0]
    free = [ln for ln in rows if ln.return_reason in (None, reason) and ln.return_condition in (None, condition)]
    if free:
        update(c, "inbound_line", free[0].id, {"return_reason": reason, "return_condition": condition})
        return free[0]
    code = c.scalar(f"SELECT MIN(erp_code) FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s AND item_id = %(i)s",
                    {"e": order.erp_system_id, "i": item_id})
    if code is None:
        raise DomainError("not_found", f"Artikel {item_id} nemá kód v systéme ERP vratky")
    no = c.scalar(f"SELECT COALESCE(MAX(line_no), 0) + 1 FROM {S}.inbound_line WHERE order_id = %(o)s",
                  {"o": order.id})
    lid = insert(c, "inbound_line", dict(order_id=order.id, line_no=no, erp_item_code=code, item_id=item_id,
                                         qty_expected=0, return_reason=reason, return_condition=condition))
    new_status(c, ctx, "inbound_line", lid, "open")
    return lock(c, "inbound_line", lid, "Riadok vratky")


def receive_return(c, ctx, *, order_id, item_id, qty, location_id, reason, condition, fifo_date=None,
                   best_before=None, tag_code=None):
    """Sken vráteného tovaru: artikel, počet, dôvod a stav. Predajný ide na zvolené miesto, poškodený iba do
    karantény a blokovaný. Platí pre vratku z ERP aj založenú v sklade."""
    q = quantity(qty)
    if condition not in CONDITIONS:
        raise DomainError("bad_condition", f"Stav tovaru je {' alebo '.join(CONDITIONS)}, nie {condition}")
    reason = normalize_code(reason) if reason else ""
    if not reason:
        raise DomainError("reason_required", "Vratka vyžaduje dôvod vrátenia")
    if not c.scalar(f"SELECT COUNT(*) FROM {S}.return_reason WHERE code = %(r)s", {"r": reason}):
        raise DomainError("bad_reason", f"Neznámy dôvod vrátenia {reason}")
    order = lock(c, "inbound_order", order_id, "Vratka")
    if order.kind != "customer_return":
        raise DomainError("bad_state", f"Doklad {order.erp_doc_no} nie je vratka od zákazníka")
    check_receivable(order)
    eff = effective(c, location_id)
    if condition == "damaged":
        if eff.effective_kind != "quarantine":
            raise DomainError("quarantine_required", f"Poškodený tovar patrí do karantény, nie na {eff.code}")
        hold = _damaged_hold(c, order.warehouse_id)
    else:
        hold = order.hold_on_receipt
    line = _return_line(c, ctx, order, item_id, reason, condition)
    r = receive_line(c, ctx, order, line, q, location_id, fifo_date=fifo_date, best_before=best_before, tag_code=tag_code,
                     hold=hold)
    return {**r, "line_id": line.id, "reason": reason, "condition": condition}
