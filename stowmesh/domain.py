"""Doménová vrstva — jediné miesto, cez ktoré sa zapisuje (docs/data-model.md; rozhodnutia Z…: docs/decisions.md).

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
import logging
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from . import (carts, counting, dispatch, issues, items, loans, orders, outbound, receipt, returns, runs, shipments,
               signals, space, stockops, waves)
from .core import S, Ctx, DomainError, Retry, add_replan, bad_text, insert, j, same_replan, signal
from .db import DatabaseError, IntegrityError, is_retryable, is_unique_violation

__all__ = ["run", "Ctx", "DomainError", "COMMANDS", "fingerprint", "_insert"]

MAX_TRIES = 6
log = logging.getLogger("stowmesh.domain")

COMMANDS = {}
for _mod in (items, orders, receipt, returns, issues, loans, stockops, outbound, carts, dispatch, shipments, counting,
             signals, waves, space):
    for _name in _mod.COMMANDS:
        COMMANDS[_name] = getattr(_mod, _name)

INTERNAL = {_name: getattr(_mod, _name) for _mod in (waves, dispatch, outbound)   # časti iných krokov, nie v API
            for _name in _mod.INTERNAL}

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
        except Exception:  # noqa: BLE001 — nečíselný text ostane textom; obrovské číslo (M12) textom čísla
            return v.strip() if isinstance(v, str) else str(v)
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


def _attempt(db, ctx, command, fn, fp, kw, follow):
    with db.begin(snapshot=getattr(fn, "snapshot", False)) as c:
        c.allowed = _allowed(db, c)
        c.new_replans = follow["replans"] = []
        c.refills = follow["refills"] = {}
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
        again = (bool(prev) and prev[0].command == command and prev[0].fingerprint == fp and not prev[0].final
                 and json.loads(prev[0].result or "{}").get("code") == err.code)     # M23: nový dôvod = nové signály
        if not again:
            for s in err.signals:
                signal(c, ctx, s.wh, s.location_id, s.item_id, s.kind, note=s.note)
        ids = []
        for r in err.replans:
            rid = add_replan(c, ctx, r) or same_replan(c, r)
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


def _follow_up(db, ctx, follow, result):
    """Vedľajšie účinky potvrdeného kroku, každý vo vlastnej transakcii (krok sám je už potvrdený; chyba sa iba
    zapíše do logu):
      * M1 — požiadavky na preplánovanie, ktoré v kroku vznikli (cudzie rezervácie pri „Nenašiel som“, presun
        nálepky, manko inventúry), sa spracujú hneď; nepodarené ostanú otvorené a vezme ich plánovač (wave_tick);
      * M7 — dorezervovanie výdajok short po kroku, ktorý pridal použiteľnú zásobu; výsledok ide do "refilled"
        (uložený výsledok kroku pre opakovanie ho nemá — dorezervovanie sa nezopakuje; U1: čo sa nepodarí,
        dorezervuje plánovač)."""
    side = Ctx(user_id=ctx.user_id)
    if not getattr(db, "defer_replans", False):
        for rid in follow["replans"]:
            try:
                run(db, side, "process_replan", request_id=rid)
            except Exception:  # noqa: BLE001 — vedľajší účinok nesmie zhodiť potvrdený krok
                log.exception("process_replan %s po kroku zlyhal — ostáva otvorená pre plánovač", rid)
    refilled = []
    for wh, items in sorted(follow["refills"].items()):
        refilled += refill_items(db, side, wh, items)
    if follow["refills"] and isinstance(result, dict) and "refilled" in result:
        result = {**result, "refilled": refilled}
    return result


def _contesting_replans(db, ctx, wh, items, errors):
    """S1: otvorené požiadavky na preplánovanie artiklov, ktoré o voľný tovar súperia, sa spracujú pred
    dorezervovaním bez ohľadu na vek — inak by stály prúd mladých požiadaviek (plánovač berie až staršie ako 2 min)
    dorezervovanie artikla zastavil. process_replan stav po zámku číta znova, súbeh s krokom, ktorý požiadavku
    vytvoril, je bezpečný. Nespracovaná ostane otvorená (dorezervovanie artikla počká, 12_replan_stale)."""
    from .core import CONTESTING_REPLAN, in_list
    from .outbound import _candidates
    items = sorted(items)
    try:
        rows = []
        with db.connect() as c:
            for k in range(0, len(items), 1000):          # SQL Server: najviac 2 100 parametrov v príkaze
                p = {"w": wh}
                rows += c.all(f"SELECT r.id, r.item_id FROM {S}.replan_request r WHERE r.warehouse_id = %(w)s "
                              f"AND r.item_id IN ({in_list('i', items[k:k + 1000], p)}) AND {CONTESTING_REPLAN}", p)
            # iba artikle s rezervovateľnou zásobou — bez nej dorezervovanie nič nerozdá a požiadavku spracuje
            # ten, kto ju vytvoril (krok po potvrdení, plánovač); predčasné spracovanie by výdajke dalo manko
            asked, free = sorted({r.item_id for r in rows}), set()
            for k in range(0, len(asked), 1000):
                free |= set(_candidates(c, wh, asked[k:k + 1000]))
        rids = [r.id for r in rows if r.item_id in free]
    except Exception as e:  # noqa: BLE001 — výber nezhodí potvrdený krok ani plánovač
        log.exception("dorezervovanie: výber požiadaviek skladu %s zlyhal", wh)
        if errors is not None:
            errors.append({"step": "process_replan", "id": wh, "code": getattr(e, "code", "internal"),
                           "message": str(e)})
        return
    for rid in sorted(rids):
        try:
            run(db, ctx, "process_replan", request_id=rid)
        except Exception as e:  # noqa: BLE001
            if not isinstance(e, DomainError):
                log.exception("process_replan %s pred dorezervovaním zlyhal", rid)
            # T6: v plánovači tú istú požiadavku skúsil už prechod požiadaviek — chyba sa hlási raz
            if errors is not None and not any(x.get("step") == "process_replan" and x.get("id") == rid
                                              for x in errors):
                errors.append({"step": "process_replan", "id": rid, "code": getattr(e, "code", "internal"),
                               "message": str(e)})


def refill_items(db, ctx, wh, items, errors=None):
    """Dorezervovanie výdajok short pre artikle, každá výdajka vo vlastnej transakcii (U1, U8). Chyba jednej výdajky
    ostatné nezastaví — zapíše sa do logu (a do errors); nedorezervované vezme plánovač (wave_tick)."""
    from .outbound import refill_candidates
    items = set(items)
    if not items:
        return []
    if not getattr(db, "defer_replans", False):
        _contesting_replans(db, ctx, wh, items, errors)
    try:
        with db.connect() as c:
            cands = refill_candidates(c, wh, items)
    except Exception as e:  # noqa: BLE001 — Y3: ani výber kandidátov nezhodí potvrdený krok (run by ho opakoval)
        log.exception("dorezervovanie: výber výdajok skladu %s zlyhal", wh)
        if errors is not None:
            errors.append({"step": "refill", "id": wh, "code": getattr(e, "code", "internal"), "message": str(e)})
        return []
    done = []
    for oid, its in cands:
        its = items & its
        if not its:
            continue
        try:
            res = run(db, ctx, "refill_order", order_id=oid, item_ids=sorted(its))
        except Exception as e:  # noqa: BLE001 — vedľajší účinok nesmie zhodiť potvrdený krok ani plánovač
            log.exception("dorezervovanie výdajky %s zlyhalo", oid)
            if errors is not None:
                errors.append({"step": "refill_order", "id": oid, "code": getattr(e, "code", "error"),
                               "message": str(e)})
            continue
        items -= set(res["exhausted"])
        if res["refilled"]:
            done.append(res["refilled"])
    return done


def run(db, ctx, command, **kw):
    """Vykoná príkaz. Pri opakovanom client_step_id s rovnakým odtlačkom vráti uložený výsledok."""
    fn = COMMANDS.get(command) or INTERNAL[command]
    if ctx.device_id is not None and ctx.client_step_id is None:
        raise DomainError("step_required", "Krok zo zariadenia musí niesť ID kroku (Z8)")
    problem = bad_text(kw)           # Y6: aj príliš hlboké vnorenie (odtlačok kroku a JSON v databáze sú rekurzívne)
    if problem:
        raise DomainError("invalid_value", problem)
    if getattr(fn, "outer", False):          # príkaz z viacerých transakcií (plánovač) — každá časť cez run()
        return j(fn(db, ctx, **kw))
    fp = fingerprint(command, kw) if ctx.client_step_id is not None else None
    unique_retried = False
    follow = {"replans": [], "refills": {}}
    for attempt in range(MAX_TRIES):
        try:
            result = _attempt(db, ctx, command, fn, fp, kw, follow)
            return _follow_up(db, ctx, follow, result)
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
