"""Doménová vrstva — jediné miesto, cez ktoré sa zapisuje (design/05_viac_databaz.md, časti 3 a 7; v4: 02 kap. 8).

run() vykoná príkaz v jednej krátkej transakcii (B1):
  * Z8 — krok z čítačky (client_step_id) nesie odtlačok príkazu a obchodných argumentov; opakovanie s rovnakým
    odtlačkom vráti uložený výsledok, s iným skončí chybou step_conflict;
  * Z38 — výsledok „čaká na preplánovanie“ nie je konečný (final = false): opakovanie s tým istým ID krok vykoná znova;
  * Z14 — porušenie unikátneho kľúča (súbežné založenie riadku), deadlock a chyba serializácie zopakujú celú
    transakciu (spojenie zo zásobníka je po chybe vrátené späť), najviac MAX_TRIES-krát;
  * Z30 — signály a požiadavky na preplánovanie z odmietnutého kroku sa zapíšu samostatnou transakciou.

Príkazy sú v moduloch podľa oblasti (orders, receipt, returns, issues, stockops, outbound, dispatch, counting, signals, waves, space).
SQL je písané priamo (bez ORM); STOWMESH_SQL_LOG=1 vypíše každý odoslaný príkaz.
"""
import hashlib
import json
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from . import (carts, counting, dispatch, issues, items, loans, orders, outbound, receipt, returns, runs, shipments,
               signals, space, stockops, waves)
from .core import S, Ctx, DomainError, Retry, add_replan, insert, j, signal
from .db import DatabaseError, IntegrityError, is_retryable, is_unique_violation

__all__ = ["run", "Ctx", "DomainError", "COMMANDS", "fingerprint", "_insert"]

MAX_TRIES = 6

COMMANDS = {}
for _mod in (items, orders, receipt, returns, issues, loans, stockops, outbound, carts, dispatch, shipments, counting,
             signals, waves, space):
    for _name in _mod.COMMANDS:
        COMMANDS[_name] = getattr(_mod, _name)

_insert = insert      # testy a nástroje zakladajú kmeňové dáta priamo


def _allowed(db, c):
    """Povolené prechody stavov; načítajú sa cez už požičané spojenie c — druhé spojenie zo zásobníka by pri plnom
    zásobníku čakalo na seba navzájom (všetky vlákna držia jedno a čakajú na ďalšie)."""
    if getattr(db, "_allowed", None) is None:
        db._allowed = {(r.entity, r.from_status, r.to_status) for r in c.all(
            f"SELECT entity, from_status, to_status FROM {S}.status_transition")}
    return db._allowed


def _canon(key, v):
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, (int, float, Decimal)) or (isinstance(v, str) and "qty" in key):
        try:
            return str(Decimal(str(v)).quantize(Decimal("0.001")))
        except Exception:  # noqa: BLE001 — nečíselný text ostane textom
            return v.strip()
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, (list, tuple)):
        return [_canon(key, x) for x in v]
    if isinstance(v, dict):
        return {str(k): _canon(str(k), x) for k, x in v.items()}
    if isinstance(v, (date, datetime, UUID)):
        return str(v)
    return str(v)


def fingerprint(command, kw):
    """Z8 (N9): SHA-256 kanonického JSON z názvu príkazu a obchodných argumentov (množstvá na 3 desatinné miesta)."""
    body = json.dumps({"command": command, "args": {k: _canon(k, v) for k, v in kw.items()}},
                      sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(body.encode()).hexdigest()


STEP_KEY = "step_scope = %(sc)s AND client_step_id = %(s)s"   # Z57 (K11): krok patrí zariadeniu alebo inboxu


def _attempt(db, ctx, command, fn, fp, kw):
    with db.begin(snapshot=getattr(fn, "snapshot", False)) as c:
        c.allowed = _allowed(db, c)
        runs.reset(c)
        step = ctx.client_step_id
        if step is not None:
            if ctx.device_id is None:
                raise DomainError("device_required", "Krok z čítačky musí niesť zariadenie")
            from .core import locked
            key = {"s": step, "sc": ctx.step_scope}
            rows = locked(c, "client_command", STEP_KEY, key)
            if rows:
                row = rows[0]
                rejected = not row.final and json.loads(row.result).get("status") == "rejected"
                if (row.command != command or row.fingerprint != fp) and not rejected:   # odmietnutý krok smie
                    raise DomainError("step_conflict", f"Krok {step} už bol použitý s inými údajmi ({row.command})")
                if rejected:                                                 # prísť znova s opravenými údajmi
                    c.execute(f"UPDATE {S}.client_command SET command = %(c)s, fingerprint = %(fp)s "
                              f"WHERE {STEP_KEY}", {"c": command, "fp": fp, **key})
                if row.final:
                    return {**json.loads(row.result), "replayed": True}
            else:
                insert(c, "client_command", dict(step_scope=ctx.step_scope, client_step_id=step,
                                                 device_id=ctx.device_id, session_id=ctx.session_id, command=command,
                                                 fingerprint=fp, final=True, client_time=ctx.client_time,
                                                 result="{}"), returning=False)
        result = j(fn(c, ctx, **kw))
        runs.flush(c, ctx)
        if step is not None:
            c.execute(f"UPDATE {S}.client_command SET result = %(r)s, final = %(f)s WHERE {STEP_KEY}",
                      {"r": json.dumps(result), "f": True, **key})
        return result


def _after_reject(db, ctx, command, fp, err):
    """Zápis signálov a preplánovania odmietnutého kroku (krok sám sa vrátil). Z38: pri preplánovaní
    uloží výsledok pending_replan s final = false, aby ho opakovanie s tým istým ID vykonalo.
    K26: odmietnutý krok sa zapíše (final = false, status rejected) — jeho opakovanie s tým istým ID a údajmi
    signály nezapíše znova a vráti tie isté otvorené požiadavky na preplánovanie."""
    from .core import locked
    step = ctx.client_step_id
    with db.begin() as c:
        c.allowed = _allowed(db, c)
        key = {"s": step, "sc": ctx.step_scope}
        prev = locked(c, "client_command", STEP_KEY, key) if step is not None else []
        again = bool(prev) and prev[0].command == command and prev[0].fingerprint == fp and not prev[0].final
        if not again:
            for s in err.signals:
                signal(c, ctx, s.wh, s.location_id, s.item_id, s.kind, note=s.note)
        ids = []
        for r in err.replans:
            rid = add_replan(c, ctx, r) or (r.allocation_id is not None and c.scalar(
                f"SELECT MIN(id) FROM {S}.replan_request WHERE allocation_id = %(a)s AND status = 'open'",
                {"a": r.allocation_id}))
            if rid:
                ids.append(rid)
        result = j({"status": "pending_replan", "code": err.code, "message": str(err), "replan_ids": ids,
                    **err.data}) if err.replans else None
        if step is not None:
            stored = json.dumps(result if result is not None else {"status": "rejected", "code": err.code})
            if not prev:
                insert(c, "client_command", dict(step_scope=ctx.step_scope, client_step_id=step,
                                                 device_id=ctx.device_id, session_id=ctx.session_id, command=command,
                                                 fingerprint=fp, final=False, client_time=ctx.client_time,
                                                 result=stored), returning=False)
            elif not prev[0].final:
                c.execute(f"UPDATE {S}.client_command SET command = %(c)s, fingerprint = %(fp)s, result = %(r)s "
                          f"WHERE {STEP_KEY}", {"c": command, "fp": fp, "r": stored, **key})
        return result


def run(db, ctx, command, **kw):
    """Vykoná príkaz. Pri opakovanom client_step_id s rovnakým odtlačkom vráti uložený výsledok."""
    fn = COMMANDS[command]
    if ctx.device_id is not None and ctx.client_step_id is None:
        raise DomainError("step_required", "Krok zo zariadenia musí niesť ID kroku (Z8)")
    fp = fingerprint(command, kw) if ctx.client_step_id is not None else None
    unique_retried = False
    for attempt in range(MAX_TRIES):
        try:
            return _attempt(db, ctx, command, fn, fp, kw)
        except DomainError as e:
            if e.signals or e.replans:
                res = _after_reject(db, ctx, command, fp, e)
                if res is not None:
                    return res
            raise
        except Retry:
            if attempt + 1 < MAX_TRIES:
                continue
            raise DomainError("concurrent_change", "Údaje sa opakovane menili počas kroku") from None
        except (IntegrityError, DatabaseError) as e:
            unique = is_unique_violation(e)
            if attempt + 1 < MAX_TRIES and is_retryable(e) and not (unique and unique_retried):
                unique_retried = unique_retried or unique      # súbežné založenie: druhý pokus už riadok vidí
                continue
            if unique:                                         # aj po opakovaní = duplicitné údaje, nie súbeh (K2)
                raise DomainError("duplicate", "Záznam s rovnakým kľúčom už existuje") from e
            raise
