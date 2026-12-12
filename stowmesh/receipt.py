"""Príjem (4.1): skeny do dávky otvorenej časti, čiastočné príjemky do ERP, potvrdenie, oprava skenu (Z12, Z35)."""
import json

from .core import (S, D, NOW, DomainError, DBNOW, add_stock, effective, emit, find_tag, goods_target, insert, location, lock,
                   locked, move, new_status, one, parse_tag, quantity, require_role, set_status, setting, take_stock, update)

CONDITIONS = ("sellable", "damaged")

COMMANDS = ("receive", "correct_receipt", "close_receipt_part", "ack_receipt_part", "reject_receipt_part",
            "resend_receipt_part", "close_receipt")


def _open_part(c, ctx, order_id):
    """Otvorená časť príjemky (príjemka je zamknutá volajúcim); ak nie je, založí ďalšiu."""
    pid = c.scalar(f"SELECT id FROM {S}.receipt_part WHERE order_id = %(o)s AND status = 'open'", {"o": order_id})
    if pid is None:
        no = c.scalar(f"SELECT COALESCE(MAX(part_no), 0) + 1 FROM {S}.receipt_part WHERE order_id = %(o)s",
                      {"o": order_id})
        pid = insert(c, "receipt_part", dict(order_id=order_id, part_no=no))
        new_status(c, ctx, "receipt_part", pid, "open")
    return pid


def _line_status(line, received):
    if received <= 0:
        return "open"
    return "complete" if line.qty_expected == 0 or received >= line.qty_expected else "partial"


def _lock_order_line(c, inbound_line_id):
    order_id = one(c, f"SELECT order_id FROM {S}.inbound_line WHERE id = %(id)s", {"id": inbound_line_id},
                   f"Riadok príjmu {inbound_line_id}").order_id
    order = lock(c, "inbound_order", order_id, "Príjemka")
    line = lock(c, "inbound_line", inbound_line_id, "Riadok príjmu")
    return order, line


def damaged_hold(c, wh, name, label):
    """Kód blokovania poškodeného tovaru z nastavenia skladu; ak ešte nie je v číselníku, založí sa."""
    code = setting(c, wh, name)
    if not c.scalar(f"SELECT COUNT(*) FROM {S}.hold_code WHERE code = %(c)s", {"c": code}):
        insert(c, "hold_code", dict(code=code, name=label), returning=False)
    return code


def require_quarantine(c, location_id):
    eff = effective(c, location_id)
    if eff.effective_kind != "quarantine":
        raise DomainError("quarantine_required", f"Poškodený tovar patrí do karantény, nie na {eff.code}")


def receive(c, ctx, *, inbound_line_id, qty, location_id, fifo_date=None, best_before=None, tag_code=None,
            condition="sellable"):
    """Sken príjmu na lokáciu (alebo do nálepky na nej). Dávka = riadok × otvorená časť (Z35); kým ERP
    časť nepotvrdí, zásoba sa nerezervuje. Blokovanie iba ak ho príjemka žiada (N21). Poškodený tovar (Z67)
    sa prijme iba do karantény, blokovaný, ako vlastná dávka; ERP sa dozvie počet poškodených."""
    q = quantity(qty)
    if condition not in CONDITIONS:
        raise DomainError("bad_condition", f"Stav tovaru je {' alebo '.join(CONDITIONS)}, nie {condition}")
    order, line = _lock_order_line(c, inbound_line_id)
    if order.kind == "customer_return":
        raise DomainError("return_details_required",
                          f"Vratka {order.erp_doc_no} sa prijíma s dôvodom a stavom tovaru (receive_return)")
    hold, damaged = order.hold_on_receipt, condition == "damaged"
    if damaged:
        hold = damaged_hold(c, order.warehouse_id, "receipt_damaged_hold", "Poškodený tovar pri príjme")
    r = receive_line(c, ctx, order, line, q, location_id, fifo_date=fifo_date, best_before=best_before,
                     tag_code=tag_code, hold=hold, damaged=damaged)
    return {**r, "condition": condition}


def check_receivable(order, line=None):
    if order.status not in ("expected", "receiving", "received"):
        raise DomainError("bad_state", f"Príjemka {order.erp_doc_no} je {order.status}")
    if line is not None and line.status not in ("open", "partial", "complete"):
        raise DomainError("bad_state", f"Riadok {line.line_no} je {line.status}: {line.error_text or ''}")


def receive_line(c, ctx, order, line, q, location_id, *, fifo_date, tag_code, hold, loc=None, best_before=None,
                 damaged=False):
    """Príjem q na riadok (príjemka aj riadok zamknuté volajúcim) s daným blokovaním."""
    check_receivable(order, line)
    loc = loc or location(c, location_id)
    if loc.kind == "tag":
        raise DomainError("bad_location", f"Lokácia {loc.code} je nálepka — prijíma sa na lokáciu (s nálepkou)")
    goods_target(c, loc, order.warehouse_id)
    target = loc.id
    tag_id = None
    tag = None
    if tag_code:
        code = parse_tag(c, tag_code)
        tag = find_tag(c, code)
    if damaged:     # Z67: karanténa tam, kde tovar naozaj skončí — existujúca nálepka môže ležať na rampe
        require_quarantine(c, tag.id if tag is not None else loc.id)
    if tag_code:
        if tag is None:
            tag_id = insert(c, "location", dict(warehouse_id=order.warehouse_id, code=code, kind="tag",
                                                parent_id=loc.id, parent_kind=loc.kind, tag_item_id=line.item_id))
        else:
            if tag.tag_item_id != line.item_id:
                raise DomainError("wrong_item", f"Nálepka {code} patrí inému artiklu")
            goods_target(c, tag, order.warehouse_id)   # U15: nálepka leží inde ako naskenovaná lokácia
            tag_id = tag.id
        target = tag_id

    set_status(c, ctx, "inbound_order", order.id, order.status, "receiving")
    part_id = _open_part(c, ctx, order.id)
    # dávka = riadok × časť × dátum spotreby (P1) × poškodené (Z67): iný dátum na obale v tej istej dodávke
    # je iná dávka, poškodené kusy tiež
    lot_id = c.scalar(f"SELECT id FROM {S}.lot WHERE inbound_line_id = %(l)s AND receipt_part_id = %(p)s "
                      "AND (best_before = %(bb)s OR (best_before IS NULL AND %(bb)s IS NULL)) AND damaged = %(d)s",
                      {"l": line.id, "p": part_id, "bb": best_before, "d": damaged})
    if lot_id is None:
        vals = dict(item_id=line.item_id, inbound_line_id=line.id, receipt_part_id=part_id, best_before=best_before,
                    damaged=damaged)
        if fifo_date is not None:
            vals["fifo_date"] = fifo_date
        lot_id = insert(c, "lot", vals)
    stock_id = add_stock(c, ctx, order.warehouse_id, line.item_id, lot_id, q, location_id=target, hold=hold)
    received = line.qty_received + q
    update(c, "inbound_line", line.id, {"qty_received": received})
    to = _line_status(line, received)
    set_status(c, ctx, "inbound_line", line.id, line.status, to)
    move(c, ctx, "receipt", order.warehouse_id, line.item_id, lot_id, q, to_location_id=target, to_hold=hold,
         inbound_line_id=line.id, receipt_part_id=part_id, stock_to_id=stock_id)
    return {"stock_id": stock_id, "lot_id": lot_id, "part_id": part_id, "tag_id": tag_id, "qty_received": received,
            "line_status": to, "hold": hold}


def correct_receipt(c, ctx, *, stock_id, qty, reason):
    """E9: oprava preklepu pri príjme, kým je príjemka otvorená — záporný pohyb, ide do ďalšej časti."""
    q = quantity(qty)
    if not reason:
        raise DomainError("reason_required", "Oprava príjmu vyžaduje dôvod")
    st = one(c, f"SELECT s.*, l.inbound_line_id FROM {S}.stock s JOIN {S}.lot l ON l.id = s.lot_id "
                "WHERE s.id = %(id)s", {"id": stock_id}, f"Zásoba {stock_id}")
    if st.inbound_line_id is None or st.location_id is None:
        raise DomainError("bad_source", "Zásoba nepochádza z príjmu alebo nie je na lokácii")
    order, line = _lock_order_line(c, st.inbound_line_id)
    if order.status not in ("receiving", "received"):
        raise DomainError("bad_state", f"Príjemka {order.erp_doc_no} je {order.status} — oprava už iba inventúrou")
    if q > line.qty_received:
        raise DomainError("bad_qty", f"Riadok má prijatých {line.qty_received}")
    part_id = _open_part(c, ctx, order.id)
    take_stock(c, st.id, q)
    received = line.qty_received - q
    update(c, "inbound_line", line.id, {"qty_received": received})
    set_status(c, ctx, "inbound_line", line.id, line.status, _line_status(line, received))
    move(c, ctx, "unreceive", order.warehouse_id, st.item_id, st.lot_id, q, from_location_id=st.location_id,
         from_hold=st.hold_code, inbound_line_id=line.id, receipt_part_id=part_id, stock_from_id=st.id,
         reason_code=str(reason)[:20])
    return {"part_id": part_id, "qty_received": received}


_SIGNED = "CASE WHEN m.kind = 'receipt' THEN m.qty ELSE -m.qty END"
_DAMAGED = f"SUM(CASE WHEN lt.damaged = %(yes)s THEN {_SIGNED} ELSE 0 END)"


def _part_lines(c, part_id):
    return c.all(f"""
SELECT l.line_no, l.erp_line_id, l.erp_item_code, l.return_reason, l.return_condition,
       SUM({_SIGNED}) AS qty, {_DAMAGED} AS damaged
  FROM {S}.stock_movement m JOIN {S}.inbound_line l ON l.id = m.inbound_line_id JOIN {S}.lot lt ON lt.id = m.lot_id
 WHERE m.receipt_part_id = %(p)s AND m.kind IN ('receipt', 'unreceive')
 GROUP BY l.erp_line_id, l.erp_item_code, l.line_no, l.return_reason, l.return_condition
 ORDER BY l.line_no""", {"p": part_id, "yes": True})


def _damaged_by_line(c, order_id):
    """Z67: poškodené kusy prijaté na riadky príjemky (po opravách skenu)."""
    return {r.id: D(r.damaged) for r in c.all(f"""
SELECT l.id, {_DAMAGED} AS damaged
  FROM {S}.stock_movement m JOIN {S}.inbound_line l ON l.id = m.inbound_line_id JOIN {S}.lot lt ON lt.id = m.lot_id
 WHERE l.order_id = %(o)s AND m.kind IN ('receipt', 'unreceive')
 GROUP BY l.id""", {"o": order_id, "yes": True})}


def _doc_head(order):
    """Hlavička správy o príjme; vratka nesie aj pôvod dokladu (Z40: origin wms = ERP doklad nepozná)."""
    head = {"erp_doc_id": order.erp_doc_id}
    if order.kind == "customer_return":
        head.update(kind=order.kind, origin=order.origin, erp_doc_no=order.erp_doc_no, orig_doc_no=order.orig_doc_no)
    return head


def _line_out(order, r, damaged=0, **values):
    out = {"erp_line_id": r.erp_line_id, **values}
    if damaged:                         # Z67: iba keď na riadku niečo prišlo poškodené
        out["damaged"] = D(damaged)
    if order.kind == "customer_return":
        out.update(line_no=r.line_no, erp_item_code=r.erp_item_code, return_reason=r.return_reason,
                   return_condition=r.return_condition)
    return out


def _key(part_id, send_no):
    return f"receipt_part:{part_id}:{send_no}"


def _part_message(c, part):
    """Zamknutá správa receipt.progress aktuálneho odoslania časti (poradie zámkov: príjemka, časť, správa)."""
    mid = c.scalar(f"SELECT id FROM {S}.outbox_message WHERE idempotency_key = %(k)s",
                   {"k": _key(part.id, part.send_no)})
    return None if mid is None else lock(c, "outbox_message", mid, "Správa")


def _reject_message(c, part, reason):
    """Odmietnutá časť = odmietnutá správa, ktorá blokuje ďalšie správy príjemky aj receipt.closed (O2, K5, K18)."""
    m = _part_message(c, part)
    if m is not None and m.status != "rejected":
        update(c, "outbox_message", m.id, {"status": "rejected", "last_error": str(reason)[:2000], "lease_token": None})


def _emit_part(c, order, part_id, send_no, **extra):
    """receipt.progress: zásoba v ERP sa zvýši o prijaté (oprava skenu je záporná). Správa patrí príjemke, nie časti,
    takže receipt.closed nepredbehne poslednú časť (K18). send_no = číslo odoslania: ERP ním potvrdí časť (verzia
    správy receipt_part/ack|nack) a podľa kľúča receipt_part:<id>:<send_no> rozpozná opakovanie (K6, K25)."""
    lines = _part_lines(c, part_id)
    emit(c, order.erp_system_id, "receipt.progress", "inbound_order", order.id,
         {**_doc_head(order), "part_id": part_id, "send_no": send_no, **extra,
          "lines": [_line_out(order, r, r.damaged, erp_item_code=r.erp_item_code, qty=D(r.qty)) for r in lines]},
         stock_effect=[(r.erp_item_code, r.qty) for r in lines],
         idempotency_key=_key(part_id, send_no))


def _queue_part(c, ctx, order, part_id):
    set_status(c, ctx, "receipt_part", part_id, "open", "queued", extra={"queued_at": DBNOW})
    _emit_part(c, order, part_id, 1)


def close_receipt_part(c, ctx, *, order_id):
    """Z35: v nastavenom intervale — všetko prijaté od predchádzajúcej časti ide do ERP ako jedna správa."""
    order = lock(c, "inbound_order", order_id, "Príjemka")
    rows = locked(c, "receipt_part", "order_id = %(o)s AND status = 'open'", {"o": order.id})
    if not rows:
        return {"order_id": order.id, "part_id": None}
    _queue_part(c, ctx, order, rows[0].id)
    return {"order_id": order.id, "part_id": rows[0].id}


def _lock_part(c, part_id):
    order_id = one(c, f"SELECT order_id FROM {S}.receipt_part WHERE id = %(id)s", {"id": part_id},
                   f"Časť príjmu {part_id}").order_id
    order = lock(c, "inbound_order", order_id, "Príjemka")
    return order, lock(c, "receipt_part", part_id, "Časť príjmu")


def _stale(part, send_no):
    """Odpoveď ERP na staršie odoslanie časti (K25) sa neuplatní; na odoslanie, ktoré ešte nebolo, je chyba."""
    if send_no is None:
        return False
    if int(send_no) > part.send_no:
        raise DomainError("bad_payload", f"Časť príjmu {part.id} bola odoslaná {part.send_no}×, nie {send_no}×")
    return int(send_no) < part.send_no


def ack_receipt_part(c, ctx, *, part_id, send_no=None):
    """receipt.progress.ack z ERP: dávky časti sa dajú rezervovať — presne potvrdené kusy, kdekoľvek ležia.
    Opakované potvrdenie nič nezmení. Odmietnutú časť potvrdí kancelária, keď príjem zaúčtovala v ERP ručne (O2):
    jej odmietnutá správa sa uzavrie ako resolved a uvoľní ďalšie správy príjemky."""
    order, part = _lock_part(c, part_id)
    if _stale(part, send_no):
        return {"part_id": part.id, "status": part.status, "stale": True, "send_no": part.send_no}
    # M8: odmietnutá aj mŕtva správa časti sa uzavrie ako resolved — inak by navždy blokovala receipt.closed
    # a jedinou cestou by bolo requeue, teda druhé zaúčtovanie v ERP
    m = _part_message(c, part) if part.status in ("queued", "rejected", "confirmed") else None
    if m is not None and m.status in ("rejected", "dead"):
        update(c, "outbox_message", m.id, {"status": "resolved", "resolved_by": ctx.user_id, "lease_token": None,
                                           "resolved_note": f"Časť príjmu potvrdená (správa bola {m.status})"})
    if part.status == "confirmed":
        return {"part_id": part.id, "status": "confirmed", "already": True}
    set_status(c, ctx, "receipt_part", part.id, part.status, "confirmed", extra={"confirmed_at": DBNOW})
    n = c.execute(f"UPDATE {S}.lot SET erp_confirmed_at = {NOW[c.dialect]} "
                  "WHERE receipt_part_id = %(p)s AND erp_confirmed_at IS NULL", {"p": part.id})
    from .outbound import refill_short
    items = c.column(f"SELECT DISTINCT item_id FROM {S}.lot WHERE receipt_part_id = %(p)s", {"p": part.id})
    refilled = refill_short(c, ctx, order.warehouse_id, items)
    return {"part_id": part.id, "status": "confirmed", "lots": n, "refilled": refilled}


def reject_receipt_part(c, ctx, *, part_id, reason, send_no=None):
    """Odmietnutie časti (K6): s send_no = odpoveď ERP na aktuálne odoslanie, ktoré ERP dostalo; bez send_no iba
    stiahnutie správy, ktorú ERP ešte nedostalo. Inak by resend poslal do ERP ten istý príjem druhýkrát."""
    order, part = _lock_part(c, part_id)
    if _stale(part, send_no):
        return {"part_id": part.id, "status": part.status, "stale": True, "send_no": part.send_no}
    m = _part_message(c, part) if part.status == "queued" else None
    if m is not None:
        seen = m.handed_at is not None or m.status in ("sent", "acked", "dead")
        if send_no is None and seen:
            raise DomainError("bad_state", f"Časť príjmu {part.id} už ERP dostalo — odmietnuť ju môže iba odpoveď "
                                           f"ERP na odoslanie {part.send_no}")
        if send_no is not None and not seen:
            raise DomainError("bad_state", f"Odoslanie {send_no} časti príjmu {part.id} ERP ešte nedostalo")
    set_status(c, ctx, "receipt_part", part.id, part.status, "rejected", reason)
    _reject_message(c, part, reason)
    return {"part_id": part.id, "status": "rejected"}


def nack_part_message(c, ctx, erp_system_id, message_id, error, lease_token, check_lease):
    """Outbox nack bez opakovania na receipt.progress = odmietnutie časti (jeden kanál s inboxom receipt_part/nack)."""
    head = one(c, f"SELECT aggregate_id, payload FROM {S}.outbox_message WHERE id = %(id)s AND erp_system_id = %(e)s",
               {"id": int(message_id), "e": erp_system_id}, f"Správa {message_id}")
    lock(c, "inbound_order", head.aggregate_id, "Príjemka")
    payload = head.payload if isinstance(head.payload, dict) else json.loads(head.payload)
    part = lock(c, "receipt_part", payload["part_id"], "Časť príjmu")
    m = lock(c, "outbox_message", int(message_id), "Správa")
    check_lease(m, lease_token)
    if m.idempotency_key == _key(part.id, part.send_no) and part.status != "rejected":
        reject_receipt_part(c, ctx, part_id=part.id, reason=error, send_no=part.send_no)
    else:
        update(c, "outbox_message", m.id, {"status": "rejected", "last_error": str(error)[:2000], "lease_token": None})
    return {"id": m.id, "status": "rejected", "retry_in_s": None, "part_id": part.id}


def resend_receipt_part(c, ctx, *, part_id):
    """Opätovné odoslanie odmietnutej časti s tým istým ID časti (E9). Iba z rejected a iba kancelária/vedúci (K6):
    časť vo fronte ERP ešte nevidelo, ďalšia správa by príjem zaúčtovala znova."""
    require_role(c, ctx, "office", "supervisor")
    order, part = _lock_part(c, part_id)
    if part.status != "rejected":
        raise DomainError("bad_state", f"Časť príjmu {part.id} je {part.status} — znova sa posiela iba odmietnutá")
    m = _part_message(c, part)
    send_no = part.send_no + 1
    set_status(c, ctx, "receipt_part", part.id, part.status, "queued", extra={"send_no": send_no})
    if m is None:
        _emit_part(c, order, part.id, send_no, resent=True)
    else:       # tá istá správa (to isté seq) ide znova — receipt.closed ju nepredbehne (K18, O2)
        payload = m.payload if isinstance(m.payload, dict) else json.loads(m.payload)
        update(c, "outbox_message", m.id, {"status": "pending", "attempts": 0, "last_error": None, "lease_token": None,
                                           "handed_at": None, "next_attempt_at": DBNOW, "idempotency_key": _key(part.id, send_no),
                                           "payload": json.dumps({**payload, "send_no": send_no, "resent": True})})
    return {"part_id": part.id, "status": "queued", "send_no": send_no}


def close_receipt(c, ctx, *, order_id, confirm_discrepancies=False):
    """Uzavretie príjemky: pošle poslednú časť a receipt.closed s rozdielmi; rozdiely treba potvrdiť."""
    order = lock(c, "inbound_order", order_id, "Príjemka")
    if order.status not in ("receiving", "received"):
        raise DomainError("bad_state", f"Príjemka {order.erp_doc_no} je {order.status}")
    lines = c.all(f"SELECT * FROM {S}.inbound_line WHERE order_id = %(o)s ORDER BY line_no", {"o": order.id})
    diff = _discrepancies(order, lines)
    if diff and not confirm_discrepancies:
        raise DomainError("discrepancies", f"Príjemka má {len(diff)} riadkov s rozdielom — treba potvrdiť",
                          data={"lines": [{"line_no": ln.line_no, "expected": ln.qty_expected,
                                           "received": ln.qty_received} for ln in diff]})
    rows = locked(c, "receipt_part", "order_id = %(o)s AND status = 'open'", {"o": order.id})
    if rows:
        _queue_part(c, ctx, order, rows[0].id)
    set_status(c, ctx, "inbound_order", order.id, order.status, "received")
    set_status(c, ctx, "inbound_order", order.id, "received", "closed",
               extra={"discrepancies_confirmed_by": ctx.user_id, "discrepancies_confirmed_at": DBNOW}
               if diff else None)
    damaged = _damaged_by_line(c, order.id)
    emit(c, order.erp_system_id, "receipt.closed", "inbound_order", order.id,
         {**_doc_head(order),
          "lines": [_line_out(order, ln, damaged.get(ln.id, 0), expected=ln.qty_expected, received=ln.qty_received,
                              status=ln.status, error=ln.error_text) for ln in lines]})
    return {"order_id": order.id, "status": "closed", "discrepancies": len(diff)}


def _discrepancies(order, lines):
    """Riadky s rozdielom proti dokladu. Vratka (Z40): kus v inom stave alebo s iným dôvodom je samostatný
    riadok, preto sa porovnáva súčet za artikel; vratka založená v sklade nemá s čím porovnať."""
    live = [ln for ln in lines if ln.status not in ("error", "cancelled")]
    if order.kind != "customer_return":
        return [ln for ln in live if ln.qty_received != ln.qty_expected]
    if order.origin == "wms":
        return []
    by_item = {}
    for ln in live:
        e, r = by_item.get(ln.item_id, (0, 0))
        by_item[ln.item_id] = (e + ln.qty_expected, r + ln.qty_received)
    bad = {i for i, (e, r) in by_item.items() if e != r}
    return [ln for ln in live if ln.item_id in bad]
