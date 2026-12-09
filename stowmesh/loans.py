"""Výpožičky (Z64, docs/behaviour.md 3.9): náradie a vybavenie odíde k držiteľovi a má sa vrátiť. Zásoba ostáva naša —
presunie sa na lokáciu druhu loan („u držiteľov“), kto ju má, eviduje výpožička. Na lokácii loan sa nerezervuje,
nevychystáva, nepresúva ani neinventarizuje; do ERP o výpožičkách nejde nič. Strata je výdaj (Z63) z lokácie loan.

Držiteľ = meno (voľný text) a jedinečný identifikátor (osobné číslo, číslo karty, IČO), voliteľne používateľ Stowmeshu.
Jedna výpožička = jeden artikel; dávky si výpožička nepamätá — vracia sa najprv najstaršia dávka z lokácie loan.
Vybavenie mimo ERP (Z65): artikel vlastníka bez systému ERP zakladá kancelária (upsert_local_item).
"""
from datetime import date, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from .core import (S, DBNOW, DomainError, Retry, add_stock, effective, insert, lock, lock_stock, move, new_status,
                   normalize_code, one, open_writeoff, quantity, require_role, set_status, setting, take_stock, update)
from .issues import _text, issue, tag_required
from .returns import _damaged_hold

COMMANDS = ("upsert_borrower", "lend", "return_loan", "lose_loan", "change_loan", "upsert_local_item")
LEND_ROLES = ("lender", "supervisor", "office")
LENDABLE = ("storage", "pick", "receiving", "quarantine")
RETURN_TO = ("storage", "pick", "receiving", "quarantine")


def loan_location(c, wh):
    """Lokácia „u držiteľov“ skladu; bez nej sa v sklade nepožičiava. M23: práve jedna aktívna — inak by
    požičanie zvolilo náhodnú a vrátenie hľadalo vec inde."""
    ids = c.column(f"SELECT id FROM {S}.location WHERE warehouse_id = %(w)s AND kind = 'loan' AND is_active = %(t)s "
                   "ORDER BY id", {"w": wh, "t": True})
    if not ids:
        raise DomainError("loans_disabled", "Sklad nemá lokáciu pre výpožičky (druh loan)")
    if len(ids) > 1:
        raise DomainError("loans_ambiguous", "Sklad má viac aktívnych lokácií výpožičiek — nechaj aktívnu jednu")
    return ids[0]


def _held_at(c, loan):
    """M23: lokácia výpožičiek, na ktorú vec pri požičaní odišla (nie dnešná prvá aktívna)."""
    loc = c.scalar(f"SELECT MIN(to_location_id) FROM {S}.stock_movement WHERE loan_id = %(l)s AND kind = 'lend'",
                   {"l": loan.id})
    return loc if loc is not None else loan_location(c, loan.warehouse_id)


def _due(c, wh, due_on):
    """M23: termín vrátenia je dátum (nie v minulosti dňa skladu); predvolený = dnes skladu + loan_days."""
    tz = c.scalar(f"SELECT time_zone FROM {S}.warehouse WHERE id = %(w)s", {"w": wh})
    today = datetime.now(ZoneInfo(tz)).date() if tz else date.today()
    if due_on is None:
        days = int(setting(c, wh, "loan_days"))
        return today + timedelta(days=days) if days > 0 else None
    try:
        d = due_on if isinstance(due_on, date) else date.fromisoformat(str(due_on).strip())
    except ValueError:
        raise DomainError("bad_date", f"Termín vrátenia {due_on!r} nie je dátum RRRR-MM-DD") from None
    if d < today:
        raise DomainError("bad_date", f"Termín vrátenia {d} je v minulosti")
    return d


# ------------------------------------------------------------------ držiteľ

def _ident(ident):
    v = normalize_code(ident) if ident is not None else ""
    if not 1 <= len(v) <= 64:
        raise DomainError("bad_borrower", "Držiteľ potrebuje identifikátor (1–64 znakov)")
    return v


def upsert_borrower(c, ctx, *, ident, name=None, user_id=None, note=None, is_active=True):
    """Držiteľ podľa identifikátora: založí (meno povinné, pri používateľovi Stowmeshu sa predvyplní) alebo upraví.
    Deaktivovať sa nedá, kým má otvorené výpožičky."""
    require_role(c, ctx, *LEND_ROLES)
    ident = _ident(ident)
    name = _text(name, 200)
    if user_id is not None and name is None:
        name = c.scalar(f"SELECT display_name FROM {S}.app_user WHERE id = %(u)s", {"u": user_id})
    row = c.one(f"SELECT id FROM {S}.borrower WHERE ident = %(i)s", {"i": ident})
    if row is None:
        if not name:
            raise DomainError("bad_borrower", "Nový držiteľ potrebuje meno")
        bid = insert(c, "borrower", dict(ident=ident, name=name, user_id=user_id, note=_text(note, 500),
                                         is_active=bool(is_active)))
        return {"borrower_id": bid, "ident": ident, "created": True}
    b = lock(c, "borrower", row.id, "Držiteľ")
    if not is_active and c.scalar(f"SELECT COUNT(*) FROM {S}.loan WHERE borrower_id = %(b)s AND status = 'open'",
                                  {"b": b.id}):
        raise DomainError("open_loans", "Držiteľ má nevrátené výpožičky — nedá sa deaktivovať")
    vals = {"is_active": bool(is_active)}
    if name:
        vals["name"] = name
    if user_id is not None:
        vals["user_id"] = user_id
    if note is not None:
        vals["note"] = _text(note, 500)
    update(c, "borrower", b.id, vals)
    return {"borrower_id": b.id, "ident": ident, "created": False}


def _borrower(c, ctx, borrower_id, ident, name):
    if borrower_id is not None:
        b = one(c, f"SELECT * FROM {S}.borrower WHERE id = %(b)s", {"b": borrower_id}, f"Držiteľ {borrower_id}")
    else:
        b = c.one(f"SELECT * FROM {S}.borrower WHERE ident = %(i)s", {"i": _ident(ident)})
        if b is None:                                     # nový držiteľ priamo pri požičaní (meno + ID)
            bid = upsert_borrower(c, ctx, ident=ident, name=name)["borrower_id"]
            b = one(c, f"SELECT * FROM {S}.borrower WHERE id = %(b)s", {"b": bid}, "Držiteľ")
    if not b.is_active:
        raise DomainError("inactive_borrower", f"Držiteľ {b.name} ({b.ident}) nie je aktívny")
    return b


# ------------------------------------------------------------------ zásoba

def _rows(c, loc, item, *, confirmed=True):
    """Voľná neblokovaná zásoba artikla na lokácii v poradí (najstaršia dávka)."""
    extra = "AND (lt.receipt_part_id IS NULL OR lt.erp_confirmed_at IS NOT NULL) " if confirmed else ""
    return c.column(f"""
SELECT st.id FROM {S}.stock st JOIN {S}.lot lt ON lt.id = st.lot_id
 WHERE st.location_id = %(l)s AND st.item_id = %(i)s AND st.parcel_id IS NULL AND st.hold_code IS NULL
   AND st.qty > st.allocated_qty {extra}
 ORDER BY CASE WHEN lt.best_before IS NULL THEN 1 ELSE 0 END, lt.best_before, lt.fifo_date, st.id""",
                    {"l": loc, "i": item})


def _take(c, loc, item, q, *, writeoff=True, confirmed=True):
    """Zamkne zásobu a rozdelí q na riadky: [(riadok zásoby, množstvo)]."""
    ids = _rows(c, loc, item, confirmed=confirmed)
    rows = lock_stock(c, ids)
    if _rows(c, loc, item, confirmed=confirmed) != ids:
        raise Retry()
    have = sum(rows[i].qty - rows[i].allocated_qty for i in ids) - (open_writeoff(c, loc, item) if writeoff else 0)
    if have < q:
        raise DomainError("insufficient_stock", f"Na lokácii je voľných {max(have, 0)}, nie {q}",
                          data={"location_id": loc, "item_id": item, "available": max(have, 0)})
    out, rest = [], q
    for i in ids:
        t = min(rows[i].qty - rows[i].allocated_qty, rest)
        if t > 0:
            out.append((rows[i], t))
            rest -= t
        if rest == 0:
            break
    return out


# ------------------------------------------------------------------ výpožička

def lend(c, ctx, *, location_id, item_id, qty, borrower_id=None, ident=None, name=None, due_on=None, note=None):
    """Požičanie: držiteľ (id, alebo identifikátor; neznámy identifikátor s menom = nový držiteľ), odkiaľ (lokácia
    alebo nálepka), artikel, počet, termín vrátenia (predvolene dnes + loan_days; 0 = bez termínu). Iba voľná
    neblokovaná zásoba; presunie sa na lokáciu loan."""
    require_role(c, ctx, *LEND_ROLES)
    q = quantity(qty)
    eff = effective(c, location_id)
    if eff.effective_kind not in LENDABLE:
        raise DomainError("bad_location", f"Z lokácie {eff.code} ({eff.effective_kind}) sa nepožičiava")
    wh = eff.warehouse_id
    to = loan_location(c, wh)
    b = lock(c, "borrower", _borrower(c, ctx, borrower_id, ident, name).id, "Držiteľ")    # M23: proti deaktivácii
    if not b.is_active:
        raise DomainError("inactive_borrower", f"Držiteľ {b.name} ({b.ident}) nie je aktívny")
    due_on = _due(c, wh, due_on)
    try:
        takes = _take(c, location_id, item_id, q)
    except DomainError as e:
        if e.code == "insufficient_stock":                # kus s nálepkou určí iba sken nálepky (docs/behaviour.md 3.9)
            tag_required(c, location_id, item_id, e.data)
        raise
    lid = insert(c, "loan", dict(warehouse_id=wh, loan_no=uuid4().hex, borrower_id=b.id, item_id=item_id, qty=q,
                                 from_location_id=location_id, due_on=due_on, note=_text(note, 500), status="open",
                                 created_by=ctx.user_id))
    no = f"VP{lid}"
    update(c, "loan", lid, {"loan_no": no})
    new_status(c, ctx, "loan", lid, "open")
    for st, t in takes:
        to_id = add_stock(c, ctx, wh, item_id, st.lot_id, t, location_id=to)
        take_stock(c, st.id, t)
        move(c, ctx, "lend", wh, item_id, st.lot_id, t, stock_from_id=st.id, stock_to_id=to_id,
             from_location_id=location_id, to_location_id=to, loan_id=lid)
    return {"loan_id": lid, "loan_no": no, "borrower_id": b.id, "ident": b.ident, "due_on": due_on, "qty": q}


def _open_loan(c, loan_id):
    loan = lock(c, "loan", loan_id, "Výpožička")
    if loan.status != "open":
        raise DomainError("bad_state", f"Výpožička {loan.loan_no} je uzavretá")
    return loan


def _settle(c, ctx, loan, returned=0, lost=0):
    vals = {"returned_qty": loan.returned_qty + returned, "lost_qty": loan.lost_qty + lost}
    if vals["returned_qty"] + vals["lost_qty"] == loan.qty:
        set_status(c, ctx, "loan", loan.id, "open", "closed", extra={**vals, "closed_at": DBNOW})
        return "closed"
    update(c, "loan", loan.id, vals)
    return "open"


def _outstanding(loan, q):
    rest = loan.qty - loan.returned_qty - loan.lost_qty
    if q > rest:
        raise DomainError("over_return", f"Výpožička {loan.loan_no} má nevrátených {rest}, nie {q}")


def return_loan(c, ctx, *, loan_id, qty, location_id, condition="sellable", note=None):
    """Vrátenie (aj po častiach, aj iným človekom): kam a v akom stave. Poškodené iba do karantény a blokované
    (return_damaged_hold, ako pri vratke Z40)."""
    require_role(c, ctx, *LEND_ROLES)
    q = quantity(qty)
    if condition not in ("sellable", "damaged"):
        raise DomainError("bad_condition", f"Stav je sellable alebo damaged, nie {condition}")
    loan = _open_loan(c, loan_id)
    _outstanding(loan, q)
    eff = effective(c, location_id)
    if eff.warehouse_id != loan.warehouse_id or not eff.is_active:
        raise DomainError("bad_location", f"Lokácia {eff.code} nie je aktívna v sklade výpožičky")
    if condition == "damaged":
        if eff.effective_kind != "quarantine":
            raise DomainError("quarantine_required", f"Poškodená vec patrí do karantény, nie na {eff.code}")
        hold = _damaged_hold(c, loan.warehouse_id)
    else:
        if eff.effective_kind not in RETURN_TO:
            raise DomainError("bad_location", f"Na lokáciu {eff.code} ({eff.effective_kind}) sa nevracia")
        hold = None
    src = _held_at(c, loan)
    for st, t in _take(c, src, loan.item_id, q, writeoff=False, confirmed=False):
        to_id = add_stock(c, ctx, loan.warehouse_id, loan.item_id, st.lot_id, t, location_id=location_id, hold=hold)
        take_stock(c, st.id, t)
        move(c, ctx, "lend_return", loan.warehouse_id, loan.item_id, st.lot_id, t, stock_from_id=st.id,
             stock_to_id=to_id, from_location_id=src, to_location_id=location_id, to_hold=hold, loan_id=loan.id)
    status = _settle(c, ctx, loan, returned=q)
    refilled = []
    if hold is None and eff.effective_kind in ("storage", "pick"):     # P4: vrátený tovar sa dá rezervovať
        from .outbound import refill_short
        refilled = refill_short(c, ctx, loan.warehouse_id, [loan.item_id])
    return {"loan_id": loan.id, "status": status, "hold": hold, "refilled": refilled}


def lose_loan(c, ctx, *, loan_id, qty, reason, note=None, erp_system_id=None):
    """Držiteľ vec stratil alebo zničil: výdaj (Z63) z lokácie loan s odkazom na výpožičku; pri artikli z ERP ide
    stock.issued, pri vybavení mimo ERP nič. Nastavenie issue_unannounced strate nebráni.
    erp_system_id: vlastník s viacerými systémami ERP (M23) — do ktorého strata ide."""
    require_role(c, ctx, "supervisor", "office")
    q = quantity(qty)
    loan = _open_loan(c, loan_id)
    _outstanding(loan, q)
    who = c.one(f"SELECT name, ident FROM {S}.borrower WHERE id = %(b)s", {"b": loan.borrower_id})
    src = _held_at(c, loan)
    r = issue(c, ctx, loan.warehouse_id, reason, {(src, loan.item_id, None): q}, recipient=f"{who.name} ({who.ident})",
              note=note, loan_id=loan.id, erp_system_id=erp_system_id)
    return {**r, "loan_id": loan.id, "status": _settle(c, ctx, loan, lost=q)}


def change_loan(c, ctx, *, loan_id, due_on=None, note=None):
    """Zmena termínu vrátenia alebo poznámky. Držiteľa ani artikel nemení (to je vrátenie a nová výpožička)."""
    require_role(c, ctx, *LEND_ROLES)
    loan = _open_loan(c, loan_id)
    vals = {}
    if due_on is not None:
        vals["due_on"] = _due(c, loan.warehouse_id, due_on)
    if note is not None:
        vals["note"] = _text(note, 500)
    if vals:
        update(c, "loan", loan.id, vals)
    return {"loan_id": loan.id, **vals}


# ------------------------------------------------------------------ vybavenie mimo ERP (Z65)

def upsert_local_item(c, ctx, *, owner_id, sku, name, uom="ks", tag_tracked=False, is_active=True, barcodes=None):
    """Artikel vlastníka bez systému ERP (vybavenie, náradie). Artikle vlastníka s ERP prichádzajú iba z ERP."""
    require_role(c, ctx, "office", "admin")
    one(c, f"SELECT id FROM {S}.owner WHERE id = %(o)s", {"o": owner_id}, f"Vlastník {owner_id}")
    if c.scalar(f"SELECT COUNT(*) FROM {S}.erp_system WHERE owner_id = %(o)s", {"o": owner_id}):
        raise DomainError("erp_owner", "Vlastník má systém ERP — jeho artikle prichádzajú z ERP")
    sku, name = str(sku).strip(), str(name).strip()
    if not 1 <= len(sku) <= 40 or not name:
        raise DomainError("item_required", "Artikel potrebuje SKU (1–40 znakov) a názov")
    vals = dict(sku=sku, name=name[:200], uom=str(uom).strip()[:10] or "ks", tag_tracked=bool(tag_tracked),
                is_active=bool(is_active))
    item_id = c.scalar(f"SELECT id FROM {S}.item WHERE owner_id = %(o)s AND sku = %(s)s", {"o": owner_id, "s": sku})
    created = item_id is None
    if created:
        item_id = insert(c, "item", dict(owner_id=owner_id, **vals))
    else:
        lock(c, "item", item_id, "Artikel")
        update(c, "item", item_id, {**vals, "updated_at": DBNOW})
    if barcodes is not None:
        from .items import set_barcodes
        set_barcodes(c, item_id, barcodes)
    return {"item_id": item_id, "created": created}
