"""Správy z ERP (inbox, Z28): prijatie, spracovanie cez príkazy domény a výsledok pre ERP.

accept() správu uloží a hneď spracuje. Kľúč (systém ERP, druh dokladu, doklad, verzia) robí opakované doručenie
neškodným: tá istá správa vráti uložený výsledok, rovnaký kľúč s iným obsahom je chyba message_conflict.
Storno je nová verzia toho istého dokladu (R2). Staršia verzia, než aká už bola uplatnená, sa nespracuje (superseded).

Spracovanie beží cez run() s ID kroku odvodeným z id správy — ak proces spadne medzi príkazom a zápisom výsledku,
opakované doručenie príkaz nezopakuje, iba dopíše výsledok. Po uplatnení príjemky alebo výdajky ide do outboxu
order.ack s výsledkom po riadkoch (R3); odmietnutie bez dokladu v sklade vidí ERP v odpovedi a v stave správy.

Druhy správ (doc_kind / action, payload):
  item / upsert            {sku, name, uom?, weight_kg?, volume_l?, tag_tracked?, is_active?, barcodes?}; erp_doc_id = kód v ERP
  inbound_order / upsert   {warehouse_code | warehouse_id, erp_doc_no, kind?, hold_on_receipt?, lines: [{erp_line_id, item_code, qty}]}
  outbound_order / upsert  {warehouse_code | warehouse_id, erp_doc_no, kind?, priority?, customer_ref?, ship_to?,
                            carrier_code?, channel?, due_at?, attrs?, lines: […]} — existujúca = nová verzia
  outbound_order / cancel  {reason?}
  receipt_part / ack|nack  {reason (pri nack)}; erp_doc_id = id časti príjmu (part_id) a verzia = číslo odoslania
                           (send_no) zo správy receipt.progress; odpoveď na staršie odoslanie = superseded (K25)
"""
import json
import logging
import uuid
from datetime import datetime

from .core import NOW, S, Ctx, DomainError, bad_text, emit, insert, lock, normalize_code
from .db import DatabaseError, IntegrityError, is_data_error
from .domain import run

log = logging.getLogger("stowmesh.inbox")

KINDS = {("item", "upsert"), ("inbound_order", "upsert"), ("inbound_order", "cancel"), ("outbound_order", "upsert"),
         ("outbound_order", "cancel"), ("receipt_part", "ack"), ("receipt_part", "nack")}
STEP_NS = uuid.UUID("7d0c3e52-6f53-4a8e-9a43-3f5b8e1c2a10")
MAX_ATTEMPTS = 5                      # failed: koľkokrát process_pending správu skúsi; potom ju rieši kancelária
TRANSIENT = {"concurrent_change"}     # súbeh, nie chyba údajov — správa sa zopakuje (K2)
DOC_ID_MAX, VERSION_MAX = 64, 2147483647   # inbox_message.erp_doc_id VARCHAR(64), erp_version INTEGER
MAX_LINES = 1000


def _canon(payload):
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _load(v):
    return json.loads(v) if isinstance(v, str) else v


def _stored(m):
    out = {"message_id": m.id, "status": m.status, "erp_version": m.erp_version}
    if m.line_results is not None:
        out["result"] = _load(m.line_results)
    return out


def accept(db, ctx, *, erp_system_id, doc_kind, action, erp_doc_id, erp_version, payload):
    """Uloží a spracuje správu z ERP; vráti {message_id, status, result} (status applied/rejected/superseded,
    pri prechodnej chybe failed — rovnaké doručenie ju spracuje znova)."""
    if (doc_kind, action) not in KINDS:
        raise DomainError("bad_kind", f"Neznámy druh správy {doc_kind}/{action}")
    erp_doc_id, v = str(erp_doc_id).strip(), int(erp_version)
    if doc_kind == "item":
        erp_doc_id = normalize_code(erp_doc_id)       # kód artikla sa páruje normalizovaný (orders.map_item)
    if not erp_doc_id or v < 1:
        raise DomainError("bad_kind", "Správa potrebuje erp_doc_id a verziu >= 1")
    if len(erp_doc_id) > DOC_ID_MAX or v > VERSION_MAX:     # obálka mimo stĺpca = trvalá chyba údajov, nie 500 (K2)
        raise DomainError("bad_payload", f"erp_doc_id najviac {DOC_ID_MAX} znakov, verzia najviac {VERSION_MAX}")
    problem = bad_text(erp_doc_id) or bad_text(payload)    # M12, U3: NUL a osamotená polovica páru UTF-16
    if problem:                          # Q6: ten istý kód ako InputGuard a príkazy (s escape aj bez neho)
        raise DomainError("invalid_value", f"Správa: {problem}")
    body = _canon(payload or {})
    key = {"e": erp_system_id, "k": doc_kind, "d": erp_doc_id, "v": v}
    try:
        with db.begin() as c:
            insert(c, "inbox_message", dict(erp_system_id=erp_system_id, doc_kind=doc_kind, action=action,
                                            erp_doc_id=erp_doc_id, erp_version=v, payload=body), returning=False)
    except IntegrityError:
        pass                                    # opakované doručenie (alebo súbežné) — rozhodne uložená správa
    with db.connect() as c:
        m = c.one(f"SELECT * FROM {S}.inbox_message WHERE erp_system_id = %(e)s AND doc_kind = %(k)s "
                  "AND erp_doc_id = %(d)s AND erp_version = %(v)s", key)
    if m is None:
        raise DomainError("not_found", f"Systém ERP {erp_system_id} neexistuje")
    if m.action != action or _canon(_load(m.payload)) != body:
        raise DomainError("message_conflict", f"Správa {doc_kind} {erp_doc_id} v{v} už prišla s iným obsahom")
    if m.status not in ("received", "failed"):
        return {**_stored(m), "replayed": True}
    return _process(db, ctx, m)


def process_pending(db, ctx, limit=100, erp_system_id=None):
    """Dospracuje správy v stave received (pád servera počas spracovania) a failed (prechodná chyba), ktoré ešte
    nevyčerpali MAX_ATTEMPTS pokusov; erp_system_id = iba správy toho systému ERP. Chyba jednej správy nezastaví
    ďalšie (K2)."""
    p, erp = {"n": MAX_ATTEMPTS}, ""
    if erp_system_id is not None:
        p["e"], erp = erp_system_id, "AND erp_system_id = %(e)s "
    with db.connect() as c:
        ids = c.column(f"SELECT id FROM {S}.inbox_message WHERE status IN ('received', 'failed') "
                       f"AND attempts < %(n)s {erp}ORDER BY id", p)[:limit]
    out = []
    for mid in ids:
        try:
            with db.connect() as c:
                m = c.one(f"SELECT * FROM {S}.inbox_message WHERE id = %(id)s AND status IN ('received', 'failed')",
                          {"id": mid})
            if m is not None:
                out.append(_process(db, ctx, m))
        except Exception:  # noqa: BLE001 — výsledok sa nedal zapísať (napr. výpadok DB); správa ostane na neskôr
            log.exception("inbox: správa %s sa nedala spracovať", mid)
    return out


# ------------------------------------------------------------------ spracovanie

def _process(db, ctx, m):
    payload = _load(m.payload)
    step_ctx = Ctx(user_id=ctx.user_id, device_id=ctx.device_id, session_id=ctx.session_id,
                   client_step_id=uuid.uuid5(STEP_NS, f"inbox:{m.id}"), inbox=True)
    with db.connect() as c:
        newer = c.scalar(f"SELECT MAX(erp_version) FROM {S}.inbox_message WHERE erp_system_id = %(e)s "
                         "AND doc_kind = %(k)s AND erp_doc_id = %(d)s AND status = 'applied'",
                         {"e": m.erp_system_id, "k": m.doc_kind, "d": m.erp_doc_id})
    if newer is not None and newer > m.erp_version and m.doc_kind != "receipt_part":
        return _finish(db, m, "superseded", {"current_version": newer})
    try:
        if not isinstance(payload, dict):
            raise DomainError("bad_payload", "Obsah správy musí byť objekt JSON")
        status, result, ack = HANDLERS[m.doc_kind](db, step_ctx, m, payload)
    except DomainError as e:
        if e.code in TRANSIENT:
            return _fail(db, m, e.code, str(e))
        return _finish(db, m, "rejected", {"error": e.code, "message": str(e), **({"data": e.data} if e.data else {})})
    except DatabaseError as e:
        if not is_data_error(e):
            log.warning("inbox: správa %s — chyba databázy: %s", m.id, e)    # M22: text DB iba do logu servera
            return _fail(db, m, "database", "chyba databázy (podrobnosti v logu servera)")
        log.warning("inbox: správa %s porušuje obmedzenie databázy: %s", m.id, e)
        return _finish(db, m, "rejected", {"error": "bad_payload",
                                           "message": "Údaje správy porušujú pravidlá skladu (rozsah, dĺžka, odkaz)"})
    except Exception as e:  # noqa: BLE001 — neznáma chyba: správa sa skúsi znova, ďalšie správy idú ďalej (K2)
        log.exception("inbox: správa %s zlyhala", m.id)
        return _fail(db, m, "internal", "interná chyba (podrobnosti v logu servera)")
    return _finish(db, m, status, result, ack)


def _fail(db, m, code, detail):
    """Prechodná chyba: správa ostane na opakovanie (process_pending alebo nové doručenie), najviac MAX_ATTEMPTS."""
    with db.begin() as c:
        c.execute(f"UPDATE {S}.inbox_message SET status = 'failed', attempts = attempts + 1, last_error = %(e)s "
                  "WHERE id = %(id)s AND status IN ('received', 'failed')", {"e": f"{code}: {detail}"[:2000], "id": m.id})
        n = c.scalar(f"SELECT attempts FROM {S}.inbox_message WHERE id = %(id)s", {"id": m.id})
    return {"message_id": m.id, "status": "failed", "erp_version": m.erp_version, "attempts": n,
            "result": {"error": code, "message": "Správu sa nepodarilo spracovať, skúsi sa znova"}}


def _need(p, key):
    v = p.get(key)
    if v is None or (isinstance(v, str) and not v.strip()):
        raise DomainError("bad_payload", f"V správe chýba {key}")
    return v


def _int(v, what):
    try:
        return int(v)
    except (TypeError, ValueError):
        raise DomainError("bad_payload", f"{what} musí byť celé číslo ({v!r})") from None


def _bool(p, key, default):
    """M18: prísne áno/nie — bool("false") by bolo True."""
    v = p.get(key, default)
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, int) and v in (0, 1):
        return bool(v)
    if isinstance(v, str) and v.strip().lower() in ("true", "false", "1", "0"):
        return v.strip().lower() in ("true", "1")
    raise DomainError("bad_payload", f"{key} musí byť true alebo false ({v!r})")


def _barcodes(v):
    """M18: zoznam textov alebo nič — iný tvar je chyba správy (rejected), nie pokus na opakovanie."""
    if v is None:
        return None
    if not isinstance(v, list) or not all(isinstance(b, (str, int)) and not isinstance(b, bool) for b in v):
        raise DomainError("bad_payload", f"barcodes musí byť zoznam kódov ({v!r})")
    return [str(b) for b in v]


def _finish(db, m, status, result, ack=None):
    """Výsledok správy; pri uplatnenom doklade v tej istej transakcii order.ack po riadkoch."""
    with db.begin() as c:
        cur = lock(c, "inbox_message", m.id, "Správa")      # súbežné doručenia zapíšu výsledok po jednom (K25)
        if cur.status not in ("received", "failed"):        # súbežné doručenie už výsledok zapísalo
            return {**_stored(c.one(f"SELECT * FROM {S}.inbox_message WHERE id = %(id)s", {"id": m.id})),
                    "replayed": True}
        if ack is not None:
            table, order_id = ack
            order = lock(c, table, order_id, "Doklad")
            lines = c.all(f"SELECT id AS line_id, erp_line_id, erp_item_code, status, error_text "
                          f"FROM {S}.{table.replace('order', 'line')} "
                          "WHERE order_id = %(o)s ORDER BY line_no", {"o": order_id})
            result = {**result, "lines": [dict(r) for r in lines]}
            emit(c, order.erp_system_id, "order.ack", table, order_id,
                 {"erp_doc_id": order.erp_doc_id, "erp_version": m.erp_version, "inbox_id": m.id, "lines": result["lines"]})
        c.execute(f"UPDATE {S}.inbox_message SET status = %(s)s, line_results = %(r)s, processed_at = {NOW[c.dialect]} "
                  "WHERE id = %(id)s", {"s": status, "r": _canon(result), "id": m.id})
    return {"message_id": m.id, "status": status, "erp_version": m.erp_version, "result": _load(_canon(result))}


def _warehouse(db, payload):
    if payload.get("warehouse_id") is not None:
        return _int(payload["warehouse_id"], "warehouse_id")
    code = str(_need(payload, "warehouse_code")).strip()
    with db.connect() as c:
        wh = c.scalar(f"SELECT id FROM {S}.warehouse WHERE code = %(c)s", {"c": code})
    if wh is None:
        raise DomainError("not_found", f"Sklad {code} neexistuje")
    return wh


def _lines(payload):
    lines = _need(payload, "lines")
    if not isinstance(lines, list):
        raise DomainError("bad_payload", "lines musí byť zoznam riadkov")
    if len(lines) > MAX_LINES:              # M22: ako príkazy cez API; SQL Server berie najviac 2 100 parametrov dotazu
        raise DomainError("bad_payload", f"Doklad má {len(lines)} riadkov, najviac {MAX_LINES}")
    out = []
    for ln in lines:
        if isinstance(ln, dict):
            ln = (ln.get("erp_line_id"), ln.get("item_code"), ln.get("qty"))
        if not isinstance(ln, (list, tuple)) or len(ln) != 3 or any(x is None for x in ln):
            raise DomainError("bad_payload", f"Riadok {ln!r} potrebuje erp_line_id, item_code a qty")
        out.append(tuple(str(x) for x in ln))
    return out


def _head(p):
    """Polia hlavičky výdajky pre pravidlá vychystávania (docs/behaviour.md 3.5): odberateľ, adresa, prepravca, kanál,
    čas odoslania (ISO 8601 s časovou zónou) a attrs — čokoľvek ďalšie, čo sklad v pravidlách potrebuje."""
    out = {k: p[k] for k in ("customer_ref", "ship_to", "carrier_code", "channel", "attrs") if p.get(k) is not None}
    if p.get("due_at") is not None:
        try:
            due = datetime.fromisoformat(str(p["due_at"]))
        except ValueError:
            raise DomainError("bad_payload", f"due_at {p['due_at']!r} nie je čas ISO 8601") from None
        if due.tzinfo is None:
            raise DomainError("bad_payload", "due_at potrebuje časovú zónu (napr. 2026-12-05T15:00:00+01:00)")
        out["due_at"] = due
    return out


def _existing(db, table, m, ctx):
    """Doklad v sklade; None aj vtedy, keď ho založil krok tejto správy a proces spadol pred zápisom výsledku —
    spracovanie potom zopakuje ten istý create_* a run() vráti uložený výsledok (K3)."""
    with db.connect() as c:
        if c.scalar(f"SELECT command FROM {S}.client_command WHERE step_scope = 0 AND client_step_id = %(s)s",
                    {"s": ctx.client_step_id}) == f"create_{table}":
            return None
        return c.one(f"SELECT id, erp_version FROM {S}.{table} WHERE erp_system_id = %(e)s AND erp_doc_id = %(d)s",
                     {"e": m.erp_system_id, "d": m.erp_doc_id})


def _item(db, ctx, m, p):
    r = run(db, ctx, "upsert_item", erp_system_id=m.erp_system_id, erp_code=m.erp_doc_id, sku=_need(p, "sku"),
            name=_need(p, "name"), uom=p.get("uom", "ks"), weight_kg=p.get("weight_kg"), volume_l=p.get("volume_l"),
            tag_tracked=_bool(p, "tag_tracked", False), is_active=_bool(p, "is_active", True),
            barcodes=_barcodes(p.get("barcodes")), fragile=_bool(p, "fragile", None))
    return "applied", r, None


def _inbound(db, ctx, m, p):
    old = _existing(db, "inbound_order", m, ctx)
    if m.action == "cancel":
        raise DomainError("unsupported", "Storno príjemky z ERP zatiaľ sklad nepodporuje — vyrieši kancelária")
    if old is not None:
        if old.erp_version > m.erp_version:
            return "superseded", {"order_id": old.id, "current_version": old.erp_version}, None
        raise DomainError("unsupported", f"Zmena príjemky {m.erp_doc_id} (verzia {m.erp_version}) sklad nepodporuje")
    r = run(db, ctx, "create_inbound_order", warehouse_id=_warehouse(db, p), erp_system_id=m.erp_system_id,
            erp_doc_id=m.erp_doc_id, erp_doc_no=_need(p, "erp_doc_no"), lines=_lines(p), kind=p.get("kind", "purchase"),
            hold_on_receipt=p.get("hold_on_receipt"), erp_version=m.erp_version)
    return "applied", r, ("inbound_order", r["order_id"])


def _outbound(db, ctx, m, p):
    old = _existing(db, "outbound_order", m, ctx)
    if m.action == "cancel":
        # storno predbehlo doklad: náhrobok je riadok výdajky (M6) — staršia verzia potom skončí ako superseded
        wh = _warehouse(db, p) if p.get("warehouse_id") is not None or p.get("warehouse_code") else None
        r = run(db, ctx, "cancel_erp_order", erp_system_id=m.erp_system_id, erp_doc_id=m.erp_doc_id,
                erp_version=m.erp_version, reason=p.get("reason") or "storno z ERP", warehouse_id=wh)
        return ("superseded" if r.get("stale") else "applied"), r, None
    if old is None:
        try:
            r = run(db, ctx, "create_outbound_order", warehouse_id=_warehouse(db, p), erp_system_id=m.erp_system_id,
                    erp_doc_id=m.erp_doc_id, erp_doc_no=_need(p, "erp_doc_no"), lines=_lines(p),
                    kind=p.get("kind", "sale"), priority=_int(p.get("priority", 50), "priority"),
                    erp_version=m.erp_version, **_head(p))
            return "applied", r, ("outbound_order", r["order_id"])
        except DomainError as e:      # súbežná iná verzia doklad práve založila — táto je jeho zmena (K25)
            if e.code not in ("duplicate_doc", "duplicate") or (old := _existing(db, "outbound_order", m, ctx)) is None:
                raise
    r = run(db, ctx, "change_outbound_order", order_id=old.id, erp_version=m.erp_version, lines=_lines(p),
            priority=None if p.get("priority") is None else _int(p["priority"], "priority"), **_head(p))
    if r["status"] == "stale":
        return "superseded", r, None
    if r["status"] == "rejected":            # doména už poslala order.version.rejected s dôvodmi
        return "rejected", {"error": "version_rejected", **r}, None
    return "applied", r, (None if r["status"] == "already" else ("outbound_order", old.id))


def _owned(db, sql, m, what):
    doc = _int(m.erp_doc_id, "erp_doc_id")
    with db.connect() as c:
        if c.scalar(sql, {"id": doc, "e": m.erp_system_id}) is None:
            raise DomainError("not_found", f"{what} {m.erp_doc_id} pre tento systém ERP neexistuje")
    return doc


def _receipt_part(db, ctx, m, p):
    part = _owned(db, f"SELECT rp.id FROM {S}.receipt_part rp JOIN {S}.inbound_order o ON o.id = rp.order_id "
                      "WHERE rp.id = %(id)s AND o.erp_system_id = %(e)s", m, "Časť príjmu")
    if m.action == "ack":
        r = run(db, ctx, "ack_receipt_part", part_id=part, send_no=m.erp_version)
    else:
        r = run(db, ctx, "reject_receipt_part", part_id=part, reason=p.get("reason") or "odmietnuté v ERP",
                send_no=m.erp_version)
    return ("superseded" if r.get("stale") else "applied"), r, None


HANDLERS = {"item": _item, "inbound_order": _inbound, "outbound_order": _outbound, "receipt_part": _receipt_part}
