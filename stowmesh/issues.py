"""Výdaj bez dokladu z ERP (Z63, docs/behaviour.md 3.9): tovar zo skladu naozaj odíde — poškodený, vzorka, vlastná
spotreba, strata — a ERP sa o tom dozvie správou stock.issued.

Výdaj je jeden príkaz so všetkými riadkami (lokácia, artikel, počet, voliteľne blokovanie): vydá sa všetko, alebo nič.
Vydáva sa iba voľná zásoba (rezervovanú nie); blokovanú iba výslovne (riadok s hold). Pri viacerých dávkach najprv
najstaršia (dátum spotreby, potom FIFO). Výdaj nie je oprava stavu — tá ostáva inventúrou (Z5, Z6).

Jeden výdaj = jeden vlastník artiklov. Vlastník so systémom ERP dostane správu stock.issued so stock_effect (Z61);
vlastník bez ERP (vybavenie, Z65) nič. Čo z výdaja vznikne v ERP, rozhoduje adaptér; Stowmesh nič nepredpokladá.
"""
from uuid import uuid4

from .core import (S, DomainError, Retry, effective, emit, in_list, insert, lock_stock, move, normalize_code,
                   open_writeoff, quantity, require_role, setting, take_stock, update)

COMMANDS = ("upsert_issue_reason", "issue_stock")
ROLES = ("supervisor", "office")
ISSUABLE = ("storage", "pick", "quarantine", "receiving")   # nie vozík, expedícia (rozpracované vychystanie)
MAX_LINES = 100


def upsert_issue_reason(c, ctx, *, code, name):
    """Dôvod výdaja bez dokladu do číselníka (založí alebo premenuje)."""
    code, name = normalize_code(code), str(name).strip()
    if not 1 <= len(code) <= 20 or not name:
        raise DomainError("bad_reason", "Dôvod výdaja potrebuje kód (1–20 znakov) a názov")
    if c.execute(f"UPDATE {S}.issue_reason SET name = %(n)s WHERE code = %(c)s", {"c": code, "n": name[:200]}):
        return {"code": code, "created": False}
    insert(c, "issue_reason", dict(code=code, name=name[:200]), returning=False)
    return {"code": code, "created": True}


def _lines(c, wh, lines):
    """Riadky výdaja: overené a zlúčené podľa (lokácia, artikel, blokovanie)."""
    if not lines:
        raise DomainError("lines_required", "Výdaj potrebuje aspoň jeden riadok")
    if len(lines) > MAX_LINES:
        raise DomainError("too_many_lines", f"Výdaj má najviac {MAX_LINES} riadkov")
    out = {}
    for ln in lines:
        try:
            loc, item = int(ln["location_id"]), int(ln["item_id"])
        except (KeyError, TypeError, ValueError):
            raise DomainError("bad_line", "Riadok výdaja potrebuje location_id, item_id a qty") from None
        q = quantity(ln.get("qty"))
        hold = normalize_code(ln["hold"]) if ln.get("hold") else None
        eff = effective(c, loc)
        if eff.warehouse_id != wh:
            raise DomainError("wrong_warehouse", f"Lokácia {eff.code} je v inom sklade")
        if eff.effective_kind not in ISSUABLE:
            raise DomainError("bad_location", f"Z lokácie {eff.code} ({eff.effective_kind}) sa nevydáva")
        key = (loc, item, hold)
        out[key] = out.get(key, 0) + q
    return out


def _owner_erp(c, items, erp_system_id):
    """Vlastník artiklov výdaja a jeho systém ERP (None = vlastník bez ERP)."""
    p = {}
    found = c.all(f"SELECT id, owner_id FROM {S}.item WHERE id IN ({in_list('i', items, p)})", p)
    if len(found) != len(items):
        raise DomainError("not_found", "Artikel výdaja neexistuje")
    owners = {r.owner_id for r in found}
    if len(owners) != 1:
        raise DomainError("mixed_owner", "Artikle rôznych vlastníkov treba vydať samostatnými výdajmi")
    owner = owners.pop()
    systems = c.column(f"SELECT id FROM {S}.erp_system WHERE owner_id = %(o)s ORDER BY id", {"o": owner})
    if erp_system_id is not None:
        if erp_system_id not in systems:
            raise DomainError("wrong_erp_system", f"Systém ERP {erp_system_id} nepatrí vlastníkovi artiklov")
        return owner, erp_system_id
    if len(systems) > 1:
        raise DomainError("erp_system_required", "Vlastník má viac systémov ERP — treba určiť, do ktorého výdaj ide")
    return owner, (systems[0] if systems else None)


def _candidates(c, loc, item, hold):
    """Riadky zásoby, z ktorých sa smie vydať, v poradí výdaja (najstaršia dávka). Dávka z príjmu, ktorý ERP ešte
    nepotvrdil (Z35), sa nevydá — ERP by dostalo výdaj tovaru, ktorý ešte nezaúčtovalo."""
    return c.all(f"""
SELECT st.id FROM {S}.stock st JOIN {S}.lot lt ON lt.id = st.lot_id
 WHERE st.location_id = %(l)s AND st.item_id = %(i)s AND st.parcel_id IS NULL
   AND {'st.hold_code = %(h)s' if hold else 'st.hold_code IS NULL'}
   AND st.qty > st.allocated_qty AND (lt.receipt_part_id IS NULL OR lt.erp_confirmed_at IS NOT NULL)
 ORDER BY CASE WHEN lt.best_before IS NULL THEN 1 ELSE 0 END, lt.best_before, lt.fifo_date, st.id""",
                 {"l": loc, "i": item, "h": hold})


def issue_stock(c, ctx, *, warehouse_id, reason, issue_lines, recipient=None, note=None, erp_system_id=None):
    """Výdaj bez dokladu z ERP. issue_lines = [{location_id, item_id, qty, hold?}] (najviac 100); hold = kód blokovania,
    ak sa vydáva blokovaná zásoba (napr. poškodená z vratky). Vydá všetko, alebo nič."""
    require_role(c, ctx, *ROLES)
    if setting(c, warehouse_id, "issue_unannounced") != "1":
        raise DomainError("issues_disabled", "Výdaj bez dokladu z ERP je v tomto sklade vypnutý")
    reason = _reason(c, reason)
    return issue(c, ctx, warehouse_id, reason, _lines(c, warehouse_id, issue_lines), recipient=recipient, note=note,
                 erp_system_id=erp_system_id)


def _reason(c, reason):
    reason = normalize_code(reason) if reason else ""
    if not reason:
        raise DomainError("reason_required", "Výdaj vyžaduje dôvod")
    if not c.scalar(f"SELECT COUNT(*) FROM {S}.issue_reason WHERE code = %(r)s", {"r": reason}):
        raise DomainError("bad_reason", f"Neznámy dôvod výdaja {reason}")
    return reason


def issue(c, ctx, warehouse_id, reason, want, *, recipient=None, note=None, erp_system_id=None, loan_id=None):
    """Jadro výdaja: want = {(lokácia, artikel, blokovanie): množstvo}; lokácie overuje volajúci.
    loan_id = strata požičanej veci (Z64): výdaj z lokácie loan."""
    reason = _reason(c, reason)
    reason_name = c.scalar(f"SELECT name FROM {S}.issue_reason WHERE code = %(r)s", {"r": reason})
    owner, erp = _owner_erp(c, sorted({i for _, i, _ in want}), erp_system_id)
    codes = {}
    if erp is not None:
        for item in sorted({i for _, i, _ in want}):
            codes[item] = c.scalar(f"SELECT MIN(erp_code) FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s "
                                   "AND item_id = %(i)s", {"e": erp, "i": item})
            if codes[item] is None:
                raise DomainError("not_found", f"Artikel {item} nemá kód v systéme ERP výdaja")

    cand = {k: [r.id for r in _candidates(c, *k)] for k in want}
    rows = lock_stock(c, [i for ids in cand.values() for i in ids])        # D3: všetky naraz, podľa id
    if any([r.id for r in _candidates(c, *k)] != ids for k, ids in cand.items()):
        raise Retry()                                                       # zásoba sa medzitým zmenila
    takes = []
    for (loc, item, hold), q in want.items():
        free = [(sid, rows[sid].qty - rows[sid].allocated_qty) for sid in cand[(loc, item, hold)]]
        have = sum(f for _, f in free) - (open_writeoff(c, loc, item) if hold is None else 0)
        if have < q:
            if hold is None:
                tag_required(c, loc, item)
            allocated = c.scalar(f"SELECT COALESCE(SUM(allocated_qty), 0) FROM {S}.stock WHERE location_id = %(l)s "
                                 "AND item_id = %(i)s", {"l": loc, "i": item})
            raise DomainError("insufficient_stock", f"Na lokácii {loc} je voľných {max(have, 0)}, nie {q}",
                              data={"location_id": loc, "item_id": item, "available": max(have, 0),
                                    "allocated": allocated})
        rest = q
        for sid, f in free:
            t = min(f, rest)
            if t > 0:
                takes.append((sid, loc, item, hold, t))
                rest -= t
            if rest == 0:
                break

    iid = insert(c, "stock_issue", dict(warehouse_id=warehouse_id, issue_no=uuid4().hex, reason_code=reason,
                                        owner_id=owner, erp_system_id=erp, recipient=_text(recipient, 200),
                                        note=_text(note, 500), created_by=ctx.user_id,
                                        **({"loan_id": loan_id} if loan_id else {})))
    no = f"VY{iid}"
    update(c, "stock_issue", iid, {"issue_no": no})
    for sid, loc, item, hold, t in takes:
        take_stock(c, sid, t)
        move(c, ctx, "issue", warehouse_id, item, rows[sid].lot_id, t, stock_from_id=sid, from_location_id=loc,
             from_hold=hold, reason_code=reason, issue_id=iid, **({"loan_id": loan_id} if loan_id else {}))
    out = [{"location_id": loc, "item_id": item, "hold": hold, "qty": q} for (loc, item, hold), q in want.items()]
    if erp is not None:
        per = {}
        for (_, item, _), q in want.items():
            per[codes[item]] = per.get(codes[item], 0) + q
        wh_code = c.scalar(f"SELECT code FROM {S}.warehouse WHERE id = %(w)s", {"w": warehouse_id})
        emit(c, erp, "stock.issued", "stock_issue", iid,         # bez interného item_id a mena skladníka (K25)
             {"erp_doc_no": no, "warehouse": wh_code, "reason": {"code": reason, "name": reason_name},
              "recipient": _text(recipient, 200), "note": _text(note, 500),
              "lines": [{"erp_item_code": k, "qty": v} for k, v in sorted(per.items())]},
             stock_effect=[(k, -v) for k, v in per.items()])
    return {"issue_id": iid, "issue_no": no, "erp_system_id": erp, "lines": out}


def tag_required(c, loc, item, data=None):
    """Ak voľná zásoba artikla leží v nálepkách pod naskenovaným regálom, kus určí iba sken nálepky (Z30, Z31)."""
    tags = c.column(f"""
SELECT DISTINCT t.code FROM {S}.location t JOIN {S}.stock st ON st.location_id = t.id
 WHERE t.parent_id = %(l)s AND t.kind = 'tag' AND st.item_id = %(i)s AND st.qty > st.allocated_qty
 ORDER BY t.code""", {"l": loc, "i": item})
    if tags:
        raise DomainError("tag_required", f"Artikel je tu na nálepke — naskenuj nálepku ({', '.join(tags)})",
                          data={**(data or {}), "location_id": loc, "item_id": item, "tags": tags})


def _text(v, n):
    return (str(v).strip()[:n] or None) if v is not None else None
