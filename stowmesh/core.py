"""Spoločné pomocníky doménovej vrstvy: zápis, zámky, stavy, zásoba, pohyby, správy, nastavenia.

Poradie zámkov v celom systéme (B10, D3), v rámci tabuľky podľa id:
    výdajka -> riadok výdajky -> (úloha riadka) -> rezervácia -> zásoba (jedným príkazom) -> zásoba v balíku -> balík
Úlohu vychystania mení iba držiteľ zámku jej riadka (tasks.py), preto sa samostatne nezamyká.
Lokácia sa nezamyká; výnimka je riadok nálepky pri jej presune (Z31) — ten iný krok nezamyká.
"""
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from uuid import UUID

from .db import MS, PG

S = "stowmesh"
PICKABLE = ("storage", "pick")

NOW = {PG: "now()", MS: "SYSDATETIMEOFFSET()"}
TODAY = {PG: "CURRENT_DATE", MS: "CAST(SYSDATETIME() AS DATE)"}
LOCK_AFTER_TABLE = {PG: "", MS: " WITH (UPDLOCK, ROWLOCK)"}
LOCK_AT_END = {PG: " FOR NO KEY UPDATE", MS: ""}   # K17, Z16: nebije sa s KEY SHARE kontroly FK pri INSERT

DEFAULTS = {          # nastavenia skladu (tabuľka setting), ak ich zákazník neurčil
    "pick_count_pct": "0",          # Z30: percento vychystaní s priebežnou inventúrou na lokácii, kde skladník stojí
    "pick_count_cooldown_days": "90",  # Z30: celá lokácia sa pri vychystávaní ponúkne, ak ju nikto nepočítal toľko dní
    "surplus_pct": "100",           # Z21: prebytok nad toľko % očakávaného sa zapíše blokovaný
    "surplus_qty": "50",            # Z21: … pri očakávanom 0 nad toľko kusov
    "low_qty_confirm": "3",         # Z30: pri zostatku ≤ N sa čítačka opýta „zostalo X?“
    "tags_enabled": "0",            # Z31: nálepky sa v sklade používajú
    "signal_half_life_days": "14",  # Z30: polčas útlmu skóre podozrenia
    "recount_daily": "20",          # Z30: kapacita denného zoznamu prepočtov
    "recount_min_score": "1",       # Z30: prah skóre pre zoznam
    "later_limit": "3",             # Z22: „Neskôr“ od toľkých rôznych ľudí = prepočet
    "live": "0",                    # Z26: po zapnutí prevádzky sa počiatočný stav nedá zapisovať
    "returns_unannounced": "1",     # Z40: skladník smie založiť vratku bez dokladu z ERP
    "return_damaged_hold": "DAMAGED",  # Z40: blokovanie poškodeného tovaru z vratky
    "receipt_damaged_hold": "DAMAGED",  # Z67: blokovanie tovaru poškodeného pri príjme od dodávateľa
    "issue_unannounced": "1",       # Z63: výdaj bez dokladu z ERP (vedúci, kancelária)
    "loan_days": "0",               # Z64: predvolený termín vrátenia výpožičky v dňoch (0 = bez termínu)
    # docs/behaviour.md 3.5: vychystávanie (vlny, jazdy, zlučovanie, trasa)
    "pick_grouping": "none",        # najvyššia úroveň zlučovania zásielok: none, pick, handling_unit, parcel
    "pick_group_key": "customer,ship_to,ship_date",  # čo tvorí zásielku (polia výdajky, attrs.X)
    "pick_release": "manual",       # predvolené uvoľnenie: manual / continuous („Ďalšia práca“ postaví jazdu)
    "pick_assign": "pull",          # pull = skladník si vezme jazdu, push = pridelí vedúci
    "pick_abandon_min": "30",       # nečinná jazda sa po toľkých minútach vráti do zásobníka
    "route_start": "",              # kód lokácie, kde jazda začína (prázdne = prvá zastávka)
    "route_end": "",                # kód lokácie, kde jazda končí (prázdne = posledná zastávka)
    "pick_alloc": "fifo",           # výber zásoby: fifo / distance (bližšie k trase, v tolerancii dní)
    "pick_alloc_days": "0",         # pri distance: o koľko dní novšia dávka smie predbehnúť staršiu
    "pick_min_life_days": "0",      # FEFO: rezervuje sa iba dávka, ktorej do dátumu spotreby ostáva aspoň toľko dní
    "pick_stop_s": "15",            # odhad času na zastávku, kým ho neurčí priestorový model
    "pick_speed_mps": "1.0",        # rýchlosť chôdze pre hrany zadané iba v metroch
    "route_version": "0",           # verzia priestorového modelu (každá zmena dá novú; vyrovnávacia pamäť ciest)
}


class DomainError(Exception):
    """Odmietnutie kroku. signals/replans sa zapíšu samostatnou transakciou po vrátení kroku (Z30, Z38)."""

    def __init__(self, code, message, *, signals=None, replans=None, data=None):
        super().__init__(message)
        self.code = code
        self.signals = signals or []
        self.replans = replans or []
        self.data = data or {}


class Retry(Exception):
    """Údaje prečítané pred zamknutím sa medzitým zmenili — run() zopakuje celú transakciu (Z14, Z25)."""


@dataclass(frozen=True)
class Ctx:
    """Kto a odkiaľ — zapisuje sa do pohybov a histórie."""
    user_id: int
    device_id: int | None = None
    session_id: int | None = None
    client_step_id: UUID | None = None
    client_time: datetime | None = None
    inbox: bool = False          # Z57: krok správy z ERP — vlastný priestor krokov, nie priestor zariadenia

    @property
    def step_scope(self):
        return 0 if self.inbox else self.device_id


class _DbNow:
    """Hodnota stĺpca = aktuálny čas databázy (NOW[dialekt]), nie parameter."""


DBNOW = _DbNow()


def D(x):
    return x if isinstance(x, Decimal) else Decimal(str(x))


def j(v):
    """Výsledok príkazu ako JSON-kompatibilná hodnota (ukladá sa do client_command)."""
    if isinstance(v, Decimal):
        return format(v.normalize(), "f")
    if isinstance(v, dict):
        return {k: j(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [j(x) for x in v]
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, UUID):
        return str(v)
    return v


# ------------------------------------------------------------------ SQL pomocníci

def _value(c, name, v, params):
    if v is DBNOW:
        return NOW[c.dialect]
    params[name] = v
    return f"%({name})s"


def insert(c, table, values, *, returning=True):
    """INSERT; returning=True vráti nové id (PG RETURNING, SQL Server OUTPUT).
    Tabuľky s triggerom (stock_movement, status_history) iba returning=False."""
    params = {}
    cols = ", ".join(values)
    vals = ", ".join(_value(c, k, v, params) for k, v in values.items())
    if not returning:
        c.execute(f"INSERT INTO {S}.{table} ({cols}) VALUES ({vals})", params)
        return None
    if c.dialect == PG:
        return c.scalar(f"INSERT INTO {S}.{table} ({cols}) VALUES ({vals}) RETURNING id", params)
    return c.scalar(f"INSERT INTO {S}.{table} ({cols}) OUTPUT INSERTED.id VALUES ({vals})", params)


def sets(c, values, params):
    return ", ".join(f"{k} = {_value(c, k, v, params)}" for k, v in values.items())


def update(c, table, row_id, values):
    p = {"row_id": row_id}
    return c.execute(f"UPDATE {S}.{table} SET {sets(c, values, p)} WHERE id = %(row_id)s", p)


def in_list(prefix, values, params):
    names = []
    for i, v in enumerate(values):
        params[f"{prefix}{i}"] = v
        names.append(f"%({prefix}{i})s")
    return ", ".join(names)


def one(c, sql, params, what):
    row = c.one(sql, params)
    if row is None:
        raise DomainError("not_found", f"{what} neexistuje")
    return row


def locked(c, table, where, params, order_by=""):
    """SELECT * so zámkom na zápis (PG FOR UPDATE, SQL Server UPDLOCK+ROWLOCK)."""
    return c.all(f"SELECT * FROM {S}.{table}{LOCK_AFTER_TABLE[c.dialect]} WHERE {where}"
                 f"{' ORDER BY ' + order_by if order_by else ''}{LOCK_AT_END[c.dialect]}", params)


def lock(c, table, row_id, what):
    rows = locked(c, table, "id = %(id)s", {"id": row_id})
    if not rows:
        raise DomainError("not_found", f"{what} {row_id} neexistuje")
    return rows[0]


def lock_ids(c, table, ids):
    """Zamkne riadky v poradí id (D3). SQL Server neručí poradie zámkov pri IN … ORDER BY (Z16, L1),
    preto tam po jednom v slučke podľa id; PostgreSQL jedným príkazom."""
    ids = sorted(set(ids))
    if not ids:
        return {}
    if c.dialect == MS:
        out = {}
        for i in ids:
            rows = locked(c, table, "id = %(id)s", {"id": i})
            if rows:
                out[i] = rows[0]
        return out
    p = {}
    return {r.id: r for r in locked(c, table, f"id IN ({in_list('k', ids, p)})", p, "id")}


def lock_stock(c, ids):
    return lock_ids(c, "stock", ids)


def lock_open(c, table, where, params):
    """Otvorené riadky podľa podmienky so zámkom: prečítaj bez zámku → zamkni podľa id → over množinu (K10, K14).
    Keď súbežná transakcia medzitým riadok uzavrela alebo pridala nový, Retry — inak by sa zabudol."""
    sql = f"SELECT id FROM {S}.{table} WHERE status = 'open' AND {where}"
    rows = [r for r in lock_ids(c, table, c.column(sql, params)).values() if r.status == "open"]
    if sorted(c.column(sql, params)) != [r.id for r in rows]:
        raise Retry()
    return rows


# ------------------------------------------------------------------ stavy

def _history(c, ctx, entity, entity_id, frm, to, reason=None, sub_id=None):
    insert(c, "status_history", dict(
        entity=entity, entity_id=entity_id, sub_id=sub_id, from_status=frm, to_status=to, user_id=ctx.user_id,
        device_id=ctx.device_id, session_id=ctx.session_id, reason=reason), returning=False)


def check_transition(c, entity, frm, to, reason):
    if (entity, frm or "*", to) not in c.allowed:
        raise DomainError("bad_transition", f"Nepovolený prechod {entity}: {frm or '*'} -> {to}")
    if to in ("cancelled", "rejected") and not reason:
        raise DomainError("reason_required", f"Prechod {entity} do {to} vyžaduje dôvod")


def new_status(c, ctx, entity, row_id, status):
    check_transition(c, entity, None, status, None)
    _history(c, ctx, entity, row_id, None, status)


def set_status(c, ctx, entity, row_id, frm, to, reason=None, extra=None):
    """Prechod stavu: overí povolenie, zapíše stav (relatívne so strážou) a históriu. entity = tabuľka."""
    if frm == to:
        if extra:
            update(c, entity, row_id, extra)
        return
    check_transition(c, entity, frm, to, reason)
    vals = {"status": to, **(extra or {})}
    if to in ("cancelled", "rejected"):
        vals["cancel_reason"] = reason
    p = {"row_id": row_id, "from_status": frm}
    n = c.execute(f"UPDATE {S}.{entity} SET {sets(c, vals, p)} WHERE id = %(row_id)s AND status = %(from_status)s", p)
    if n != 1:
        raise DomainError("concurrent_change", f"{entity} {row_id} zmenil stav medzitým")
    _history(c, ctx, entity, row_id, frm, to, reason)


# ------------------------------------------------------------------ zásoba a pohyby

def move(c, ctx, kind, wh, item_id, lot_id, q, **refs):
    insert(c, "stock_movement", dict(
        kind=kind, warehouse_id=wh, item_id=item_id, lot_id=lot_id, qty=q, user_id=ctx.user_id,
        device_id=ctx.device_id, session_id=ctx.session_id, client_step_id=ctx.client_step_id,
        client_time=ctx.client_time, **refs), returning=False)


def stock_where(lot_id, location_id, parcel_id, hold, order_id=None):
    parts, p = ["lot_id = %(k_lot)s"], {"k_lot": lot_id}
    for col, v in (("location_id", location_id), ("parcel_id", parcel_id), ("hold_code", hold),
                   ("outbound_order_id", order_id)):
        if v is None:
            parts.append(f"{col} IS NULL")
        else:
            parts.append(f"{col} = %(k_{col})s")
            p[f"k_{col}"] = v
    return " AND ".join(parts), p


def find_stock(c, lot_id, location_id, parcel_id, hold):
    where, p = stock_where(lot_id, location_id, parcel_id, hold)
    return c.scalar(f"SELECT id FROM {S}.stock WHERE {where}", p)


def add_stock(c, ctx, wh, item_id, lot_id, q, *, location_id=None, parcel_id=None, hold=None, order_id=None):
    """Pripočíta k riadku zásoby (založí ho). Z33: move_seq sa zvýši pri každej zmene qty.
    order_id = výdajka kusa v spoločnom balíku zásielky (docs/behaviour.md 3.5)."""
    where, p = stock_where(lot_id, location_id, parcel_id, hold, order_id)
    rows = locked(c, "stock", where, p)
    if (rows[0].qty if rows else 0) + q > QTY_MAX:      # K1: CHECK riadku zásoby a pohybu, nie chyba databázy
        raise DomainError("bad_qty", f"Riadok zásoby by mal viac ako {QTY_MAX}")
    if rows:
        c.execute(f"UPDATE {S}.stock SET qty = qty + %(q)s, move_seq = move_seq + 1, version = version + 1, "
                  f"updated_at = {NOW[c.dialect]} WHERE id = %(id)s", {"q": q, "id": rows[0].id})
        return rows[0].id
    tag_item = None
    if location_id is not None:
        loc = c.one(f"SELECT kind, tag_item_id FROM {S}.location WHERE id = %(id)s", {"id": location_id})
        if loc.kind == "tag":
            if loc.tag_item_id != item_id:
                raise DomainError("wrong_item", "Nálepka patrí inému artiklu")
            tag_item = item_id
    vals = dict(warehouse_id=wh, item_id=item_id, lot_id=lot_id, location_id=location_id, parcel_id=parcel_id,
                outbound_order_id=order_id, tag_item_id=tag_item, hold_code=hold, qty=q)
    if hold is not None:
        vals.update(held_at=DBNOW, held_by=ctx.user_id)
    return insert(c, "stock", vals)


def take_stock(c, stock_id, q, *, allocated=False):
    """Uberie zo zásoby; allocated=True aj z rezervovaného jedným príkazom (CHECK platí pred aj po)."""
    if allocated:
        sql = (f"UPDATE {S}.stock SET qty = qty - %(q)s, allocated_qty = allocated_qty - %(q)s, "
               f"move_seq = move_seq + 1, version = version + 1, updated_at = {NOW[c.dialect]} "
               "WHERE id = %(id)s AND allocated_qty >= %(q)s")
    else:
        sql = (f"UPDATE {S}.stock SET qty = qty - %(q)s, move_seq = move_seq + 1, version = version + 1, "
               f"updated_at = {NOW[c.dialect]} WHERE id = %(id)s AND qty - allocated_qty >= %(q)s")
    if c.execute(sql, {"q": q, "id": stock_id}) != 1:
        raise DomainError("insufficient_stock", f"Zásoba {stock_id} nemá voľných {q}")


def change_allocated(c, stock_id, delta):
    c.execute(f"UPDATE {S}.stock SET allocated_qty = allocated_qty + %(d)s, version = version + 1, "
              f"updated_at = {NOW[c.dialect]} WHERE id = %(id)s", {"d": delta, "id": stock_id})


def emit(c, erp_system_id, message_type, aggregate_kind, aggregate_id, payload, stock_effect=None,
         idempotency_key=None):
    """Správa pre ERP v tej istej transakcii (B9); seq v rámci dokladu (doklad zamknutý volajúcim).
    stock_effect = [(kód artikla v ERP, ±množstvo)]: ako správa zmení zásobu v ERP. Nástroj mimo WMS, ktorý
    porovnáva zásobu s ERP (Z61), z neho spočíta tovar na ceste (správy, ktoré ERP ešte nepotvrdilo) — každý druh
    správy, ktorý mení zásobu, ho musí uviesť.
    idempotency_key = kľúč, podľa ktorého ERP rozpozná opakovanie (K6); bez neho je kľúčom id správy."""
    if stock_effect is not None:
        eff = {}
        for code, q in stock_effect:
            eff[code] = eff.get(code, Decimal(0)) + D(q)
        payload = {**payload, "stock_effect": [{"erp_item_code": k, "qty": v} for k, v in sorted(eff.items()) if v]}
    p = {"erp": erp_system_id, "kind": aggregate_kind, "agg": aggregate_id}
    seq = c.scalar(f"SELECT COALESCE(MAX(seq), 0) + 1 FROM {S}.outbox_message "
                   "WHERE erp_system_id = %(erp)s AND aggregate_kind = %(kind)s AND aggregate_id = %(agg)s", p)
    insert(c, "outbox_message", dict(erp_system_id=erp_system_id, message_type=message_type,
                                     aggregate_kind=aggregate_kind, aggregate_id=aggregate_id, seq=seq,
                                     payload=json.dumps(j(payload)), idempotency_key=idempotency_key),
           returning=False)


QTY_STEP = Decimal("0.001")          # všetky množstvá a miery sú NUMERIC(…, 3)
QTY_MAX = Decimal(1000000)           # CHECK stĺpcov množstva zásoby a dokladov
MEASURE_MAX = Decimal("9999999.999")  # NUMERIC(10, 3): hmotnosť a objem
SUM_MAX = Decimal("999999999999.999")  # NUMERIC(15, 3): počet na lokácii (Z7)


def quantity(x, *, zero=False, signed=False, maximum=QTY_MAX, what="Množstvo"):
    """Jediná kontrola množstva na vstupe (K1): konečné číslo s najviac 3 desatinnými miestami v rozsahu stĺpca.
    Viac desatinných miest by databáza zaokrúhlila inak na zdroji a inak na cieli (tovar z ničoho)."""
    try:
        q = x if isinstance(x, Decimal) else Decimal(str(x).strip())
    except (InvalidOperation, ValueError, TypeError):
        raise DomainError("bad_qty", f"{what} nie je číslo ({x!r})") from None
    if isinstance(x, bool) or not q.is_finite():
        raise DomainError("bad_qty", f"{what} nie je číslo ({x!r})")
    if abs(q) > maximum:
        raise DomainError("bad_qty", f"{what} je mimo rozsahu (najviac {maximum})")
    if q != q.quantize(QTY_STEP):
        raise DomainError("bad_qty", f"{what} má najviac 3 desatinné miesta ({q})")
    if (q < 0 and not signed) or (q == 0 and not zero):
        raise DomainError("bad_qty", f"{what} musí byť {'nezáporné' if zero else 'kladné'} ({q})")
    return q.quantize(QTY_STEP)


def has_role(c, user_id, *roles):
    p = {"u": user_id}
    return c.scalar(f"SELECT COUNT(*) FROM {S}.user_role WHERE user_id = %(u)s AND role IN ({in_list('r', roles, p)})",
                    p) > 0


def require_role(c, ctx, *roles):
    if not has_role(c, ctx.user_id, *roles):
        raise DomainError("forbidden", f"Krok vyžaduje rolu {' alebo '.join(roles)}")


def location(c, location_id):
    return one(c, f"SELECT * FROM {S}.location WHERE id = %(id)s", {"id": location_id}, f"Lokácia {location_id}")


def effective(c, location_id):
    """E2: druh, zóna a trasa lokácie; pre nálepku jej rodiča."""
    return one(c, f"SELECT * FROM {S}.location_effective WHERE id = %(id)s", {"id": location_id},
               f"Lokácia {location_id}")


def goods_target(c, loc, wh):
    """M3: smie sem tovar bežným pohybom (príjem, zaskladnenie, presun, vrátenie z balíka, počiatočný stav)?
    Aktívna lokácia toho istého skladu; nie lokácia výpožičiek (tam iba požičanie) ani vozík (tam iba zber jazdy),
    ani nálepka na nich. Vráti efektívnu lokáciu (pre nálepku jej rodiča; U15: aj rodič musí byť aktívny)."""
    if not loc.is_active or loc.warehouse_id != wh:
        raise DomainError("bad_location", f"Lokácia {loc.code} nie je aktívna lokácia tohto skladu")
    eff = effective(c, loc.id)
    if not eff.is_active:
        raise DomainError("bad_location", f"Nálepka {loc.code} je na neaktívnej lokácii")
    if eff.effective_kind == "loan":
        raise DomainError("bad_location", f"{loc.code} je lokácia výpožičiek — tovar na ňu ide iba požičaním")
    if eff.effective_kind == "cart":
        raise DomainError("bad_location", f"{loc.code} je vozík — tovar naň ide iba zberom jazdy")
    return eff


def setting(c, wh, name):
    ov = getattr(c, "setting_overrides", None)          # simulácia (picksim): nastavenia ako vstup, bez zápisu
    if ov and (wh, name) in ov:
        return ov[(wh, name)]
    v = c.scalar(f"SELECT value FROM {S}.setting WHERE warehouse_id = %(w)s AND name = %(n)s", {"w": wh, "n": name})
    return v if v is not None else DEFAULTS[name]


MAX_DEPTH = 64           # Y6: vnorenie JSON (rekurzívne spracovanie by pri ~1 000 úrovniach spadlo — 500)


def bad_text(v, max_depth=MAX_DEPTH):
    """M12/U3: text, ktorý databáza neuloží — znak NUL (PostgreSQL) alebo osamotená polovica páru UTF-16 (napr. emoji
    skrátené podľa dĺžky v UTF-16; do UTF-8 sa nezakóduje). Prejde aj kľúče a vnorené hodnoty (bez rekurzie);
    Y6: vnorenie nad max_depth je tiež chyba. Vráti popis chyby alebo None."""
    stack = [(v, 0)]
    while stack:
        x, depth = stack.pop()
        if isinstance(x, str):
            if "\x00" in x:
                return "Text obsahuje znak NUL"
            try:
                x.encode("utf-8")
            except UnicodeEncodeError:
                return "Text obsahuje neplatný znak (osamotená polovica páru UTF-16)"
        elif isinstance(x, (dict, list, tuple)):
            if depth >= max_depth:
                return f"Údaje sú vnorené hlbšie ako {MAX_DEPTH} úrovní"
            items = [y for kv in x.items() for y in kv] if isinstance(x, dict) else x
            stack.extend((y, depth + 1) for y in reversed(items))
    return None


def normalize_code(code):
    """Z11: kód z ERP/čítačky — orezať, NFC, veľké písmená iba pre ASCII."""
    import unicodedata
    s = unicodedata.normalize("NFC", str(code).strip())
    return "".join(ch.upper() if ch.isascii() else ch for ch in s)


_AIM = re.compile(r"^\][A-Za-z][0-9A-Za-z]")             # identifikátor symbológie, napr. ]E0, ]C1, ]d2
_GS1_GTIN = re.compile(r"^(?:\(01\)|01)(\d{14})")


def raw_scan(code):
    """Text zo skenera bez identifikátora symbológie a riadiacich znakov (GS, CR, LF); veľkosť písmen ostáva."""
    return _AIM.sub("", "".join(ch for ch in str(code).strip() if ch >= " ")).strip()


def scanned_code(code):
    """Kód lokácie alebo nálepky zo skenera: raw_scan, potom normalize_code."""
    return normalize_code(raw_scan(code))


def barcode_candidates(code):
    """Tvary, pod ktorými môže byť naskenovaný čiarový kód artikla uložený.

    GS1 s AI 01 → GTIN-14; GTIN sa porovnáva aj bez vodiacich núl (EAN-8, UPC-A, EAN-13, GTIN-14 sú to isté číslo)."""
    s = raw_scan(code)
    out = [s]
    m = _GS1_GTIN.match(s)
    digits = m.group(1) if m and len(s) >= 16 else s
    if digits.isdigit() and len(digits) in (8, 12, 13, 14):
        g = digits.zfill(14)
        for n in (14, 13, 12, 8):
            if not g[:14 - n].strip("0"):
                out.append(g[14 - n:])
    return list(dict.fromkeys(out))


# ------------------------------------------------------------------ nálepky (Z31)

def tag_check_digit(n9):
    """Kontrolná číslica (Luhn) k 9-miestnemu poradovému číslu."""
    total = 0
    for i, ch in enumerate(reversed(n9)):
        d = int(ch)
        if i % 2 == 0:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return str((10 - total % 10) % 10)


def tag_code(n):
    n9 = f"{n:09d}"
    return "TG" + n9 + tag_check_digit(n9)


def parse_tag(c, code):
    """Overí tvar, kontrolnú číslicu a že kód bol vytlačený (Z31). Vráti poradové číslo."""
    code = normalize_code(code)
    if len(code) != 12 or not code.startswith("TG") or not code[2:].isdigit():
        raise DomainError("bad_tag", f"{code} nie je kód nálepky")
    if tag_check_digit(code[2:11]) != code[11]:
        raise DomainError("bad_tag", f"Nálepka {code} má zlú kontrolnú číslicu")
    n = int(code[2:11])
    if not c.scalar(f"SELECT COUNT(*) FROM {S}.tag_print WHERE first_no <= %(n)s AND last_no >= %(n)s", {"n": n}):
        raise DomainError("tag_not_printed", f"Nálepka {code} nebola vytlačená týmto systémom")
    return code


def find_tag(c, code):
    return c.one(f"SELECT * FROM {S}.location WHERE code = %(c)s AND kind = 'tag'", {"c": code})


# ------------------------------------------------------------------ rezervácie

def repoint_allocation(c, ctx, a, new_stock_id, q, reason="relocated"):
    """Presunie q z otvoreného zvyšku rezervácie a na iný riadok zásoby: stará sa zmenší alebo uzavrie,
    vznikne nová (allocation.stock_id sa nikdy nemení). Riadok výdajky sa nemení. Volajúci drží zámky
    rezervácie aj oboch riadkov zásoby. Vráti id novej rezervácie."""
    rest = a.qty - a.picked_qty - a.short_qty
    if q > rest or q <= 0:
        raise DomainError("over_pick", f"Rezervácia {a.id} má otvorených {rest}, nie {q}")
    shrink_allocation(c, ctx, a, q, reason)
    change_allocated(c, a.stock_id, -q)
    nid = insert(c, "allocation", dict(outbound_line_id=a.outbound_line_id, order_id=a.order_id, stock_id=new_stock_id,
                                       item_id=a.item_id, warehouse_id=a.warehouse_id, task_id=a.task_id, qty=q,
                                       created_by=ctx.user_id))
    new_status(c, ctx, "allocation", nid, "open")
    change_allocated(c, new_stock_id, q)
    return nid


def shrink_allocation(c, ctx, a, q, reason):
    """Zmenší otvorený zvyšok rezervácie o q (bez zmeny zásoby a riadku): celá nevychystaná = cancelled,
    inak qty = vychystané + skrátené -> done, alebo len menšia qty."""
    done = a.picked_qty + a.short_qty
    if a.qty - q == done:
        if done == 0:
            set_status(c, ctx, "allocation", a.id, "open", "cancelled", reason)
        else:
            set_status(c, ctx, "allocation", a.id, "open", "done", extra={"qty": done})
    else:
        if c.execute(f"UPDATE {S}.allocation SET qty = qty - %(q)s WHERE id = %(id)s AND status = 'open' "
                     "AND qty - %(q)s >= picked_qty + short_qty", {"q": q, "id": a.id}) != 1:
            raise DomainError("concurrent_change", f"Rezervácia {a.id} sa medzitým zmenila")


# ------------------------------------------------------------------ signály (Z30)

SIGNAL_WEIGHT = {
    "pick_short": 3, "not_found": 3, "later_repeated": 2, "empty_denied": 3, "low_qty_mismatch": 2,
    "found_here": 3, "inactive_tag_scan": 2, "wrong_item_scan": 2, "other_location_pick": 2, "manual_entry": 1,
    "count_difference": 2, "incomplete_count": 1, "side_effect": 1,
}


def signal(c, ctx, wh, location_id, item_id, kind, note=None, weight=None, count_location_id=None):
    insert(c, "stock_signal", dict(warehouse_id=wh, location_id=location_id, item_id=item_id, kind=kind,
                                   weight=D(weight if weight is not None else SIGNAL_WEIGHT[kind]),
                                   user_id=ctx.user_id, device_id=ctx.device_id, count_location_id=count_location_id,
                                   client_step_id=ctx.client_step_id, note=note), returning=False)


@dataclass
class Signal:
    """Signál, ktorý sa zapíše aj vtedy, keď sa krok odmietne (samostatnou transakciou)."""
    wh: int
    location_id: int
    item_id: int | None
    kind: str
    note: str | None = None


@dataclass
class Replan:
    wh: int
    location_id: int
    item_id: int
    allocation_id: int | None
    reason: str
    writeoff_qty: Decimal = field(default=Decimal(0))
    count_id: int | None = None
    qty: Decimal | None = None                  # reserved_by_other: koľko žiadateľ potrebuje (K8)
    for_allocation_id: int | None = None        # reserved_by_other: rezervácia žiadateľa, s ktorou sa vymení


def same_replan(c, r):
    """Otvorená požiadavka rovnakého druhu pre tú istú rezerváciu: výmena (K8) iba s tým istým žiadateľom (M19),
    ostatné bez žiadateľa. Vráti jej id alebo None."""
    if r.allocation_id is None:
        return None
    p = {"a": r.allocation_id}
    if r.for_allocation_id is None:
        mine = "for_allocation_id IS NULL"
    else:
        mine, p["f"] = "for_allocation_id = %(f)s", r.for_allocation_id
    return c.scalar(f"SELECT MIN(id) FROM {S}.replan_request WHERE allocation_id = %(a)s AND status = 'open' "
                    f"AND {mine}", p)


def add_replan(c, ctx, r):
    """Požiadavka na preplánovanie (Z25); rovnaká otvorená pre tú istú rezerváciu sa nezdvojí."""
    if same_replan(c, r):
        return None
    rid = insert(c, "replan_request", dict(warehouse_id=r.wh, location_id=r.location_id, item_id=r.item_id,
                                           allocation_id=r.allocation_id, writeoff_qty=r.writeoff_qty, reason=r.reason,
                                           count_id=r.count_id, qty=r.qty, for_allocation_id=r.for_allocation_id,
                                           created_by=ctx.user_id))
    new_status(c, ctx, "replan_request", rid, "open")
    created = getattr(c, "new_replans", None)
    if created is not None:                     # run() ich po potvrdení kroku spracuje samostatne (M1)
        created.append(rid)
    return rid


# S1: požiadavka, ktorá o voľný tovar súperí s dorezervovaním (jej rezervácia ešte čaká na náhradu, alebo odpis
# inventúry); výmena so žiadateľom (reserved_by_other) voľný tovar nepotrebuje. Alias r = replan_request.
CONTESTING_REPLAN = (f"r.status = 'open' AND r.reason <> 'reserved_by_other' AND (r.allocation_id IS NULL OR EXISTS ("
                     f"SELECT 1 FROM {S}.allocation ra WHERE ra.id = r.allocation_id AND ra.status = 'open'))")


def cancel_replans(c, ctx, alloc_ids, reason):
    """S3: otvorené požiadavky na preplánovanie rezervácií, ktoré už nie sú otvorené (uvoľnené stornom alebo novou
    verziou), sa zrušia — inak by blokovali dorezervovanie artikla a kontrolór by hlásil 12_replan_closed_allocation.
    Volajúci drží zámky rezervácií; požiadavka sa zamyká až po nich (poradie ako v process_replan)."""
    ids = sorted(set(alloc_ids))
    if not ids:
        return []
    p = {}
    lst = in_list("a", ids, p)
    rows = c.column(f"SELECT r.id FROM {S}.replan_request r WHERE r.status = 'open' "
                    f"AND (r.allocation_id IN ({lst}) OR r.for_allocation_id IN ({lst})) "
                    f"AND (EXISTS (SELECT 1 FROM {S}.allocation a WHERE a.id = r.allocation_id AND a.status <> 'open') "
                    f"OR EXISTS (SELECT 1 FROM {S}.allocation a WHERE a.id = r.for_allocation_id AND a.status <> 'open'))",
                    p)
    out = []
    for req in lock_ids(c, "replan_request", rows).values():
        if req.status == "open":
            set_status(c, ctx, "replan_request", req.id, "open", "cancelled", reason, extra={"done_at": DBNOW})
            out.append(req.id)
    return out


def fresh_from(c, life_days=0):
    """SQL výraz pre P1 (FEFO): najskorší dátum spotreby dávky, ktorá ešte smie ísť von = dnes + life_days
    podľa hodín databázy. Dávka s best_before menším je prošlá (pri life_days 0) alebo príliš krátka."""
    d = int(life_days)
    return f"{TODAY[c.dialect]} + {d}" if c.dialect == PG else f"DATEADD(day, {d}, {TODAY[c.dialect]})"


def expired_lot(c, lot_id):
    """Dávka je po dátume spotreby (nevydá sa)."""
    return bool(c.scalar(f"SELECT COUNT(*) FROM {S}.lot WHERE id = %(l)s AND best_before < {fresh_from(c)}",
                         {"l": lot_id}))


def open_writeoff(c, location_id, item_id):
    """E4: manko priznané inventúrou, ktoré ešte čaká na preplánovanie (neuplatnené v zásobe)."""
    return D(c.scalar(f"SELECT COALESCE(SUM(writeoff_qty), 0) FROM {S}.replan_request "
                      "WHERE location_id = %(l)s AND item_id = %(i)s AND status = 'open'",
                      {"l": location_id, "i": item_id}))


def snapshot(c, location_id, item_id):
    """Z3, Z33, E4: (zostatok − čakajúci odpis, verzia obsahu) pre (lokácia/nálepka, artikel)."""
    r = c.one(f"SELECT COALESCE(SUM(qty), 0) AS q, COALESCE(SUM(move_seq), 0) AS v FROM {S}.stock "
              "WHERE location_id = %(l)s AND item_id = %(i)s", {"l": location_id, "i": item_id})
    return D(r.q) - open_writeoff(c, location_id, item_id), int(r.v)
