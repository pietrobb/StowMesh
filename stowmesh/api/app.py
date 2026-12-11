"""Aplikácia FastAPI: zloženie routerov, chyby, log požiadaviek.

Koncové body sú synchrónne (def): FastAPI ich spúšťa vo vláknach a každý si na krátku transakciu požičia spojenie
zo zásobníka Database. Keď sú všetky spojenia obsadené dlhšie ako pool_timeout, klient dostane 503 (errors.py).
Popis API: /docs (skúšanie požiadaviek) a /openapi.json — iba s docs=True (serve --docs).
"""
import logging
import math
import numbers
import os
import re
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request

from ..scheduler import Scheduler
from . import auth, commands, documents, erp, errors, history, loans, reads, waves, work
from . import ui_events as ui_log

log = logging.getLogger("stowmesh.api")
_PLAIN = re.compile(r"[0-9]+(?:\.[0-9]+)?")


def _env_number(name, value, default, kind=float, upper=None, least=0, zero=True):
    """Hodnota parametra, inak premennej prostredia (Y10: aj pri inom spúšťači ASGI než serve), inak default.
    Nekonečno, záporná hodnota, nad upper alebo (Q7) kladná pod least, prípadne 0 pri zero=False = chyba pri štarte,
    nie tiché zlyhanie neskôr. S4: správa menuje zdroj (premenná alebo parameter), slovensky aj pri nečíselnej
    hodnote; celé číslo smie mať tvar 30.0. T5: text iba ASCII číslice s nepovinnou desatinnou časťou (nie 1e3,
    1_000, medzery, znamienko ani iné číslice — 1e-400 by sa potichu zmenil na 0), parameter iba číslo (nie bool)."""
    label = name[len("STOWMESH_"):].lower() if value is not None else name
    raw = os.environ.get(name, default) if value is None else value
    shown = raw if len(str(raw)) <= 40 else f"{str(raw)[:16]}…{str(raw)[-8:]} ({len(str(raw))} znakov)"   # J3
    if isinstance(raw, bool) or not (isinstance(raw, numbers.Real) or (isinstance(raw, str) and _PLAIN.fullmatch(raw))):
        raise ValueError(f"{label} = {shown!r}: musí byť číslo (napr. 30 alebo 0.5)")
    try:
        value = float(raw)
    except OverflowError:
        raise ValueError(f"{label} = {shown}: číslo je príliš veľké") from None
    # H4: 0.<400 núl>1 alebo Fraction(1, 10**400) sa vo float zmení na 0 — potichu by vypli limit alebo plánovač
    if value == 0 and (re.search(r"[1-9]", raw) if isinstance(raw, str) else raw != 0):
        raise ValueError(f"{label} = {shown}: číslo je príliš malé")
    if kind is int and math.isfinite(value):
        if not value.is_integer():
            raise ValueError(f"{label} = {shown}: musí byť celé číslo")
        value = int(value)
    if (not math.isfinite(value) or value < 0 or (upper is not None and value > upper)
            or (value == 0 and not zero) or 0 < value < least):
        allowed = f"{'0 alebo ' if zero and least else ''}{least or 0:.4g} až {upper}"
        raise ValueError(f"{label} = {shown}: povolené je {allowed}")
    return value


def create_app(db, *, session_hours=None, idle_minutes=None, docs=False, tick_seconds=None, ui_events=None):
    """docs=True: /docs, /redoc a /openapi.json (M22: predvolene vypnuté — server býva dostupný zvonka).
    idle_minutes > 0: relácia bez požiadavky dlhšie vyprší (M15: zdieľaná čítačka); session_hours = najdlhšia relácia.
    tick_seconds > 0: plánovač (wave_tick pre každý sklad) beží v procese API s týmto intervalom; bez neho vypnutý —
    s varovaním v logu. Parameter None = premenná prostredia STOWMESH_SESSION_HOURS (24), STOWMESH_IDLE_MINUTES
    (30), STOWMESH_TICK_SECONDS (0) (U14, Y10: aj pri inom spúšťači ASGI než serve).
    ui_events = 1: server zapisuje záznam ovládania aplikácie (ui_events.py); None = STOWMESH_UI_EVENTS (0)."""
    off = {} if docs else dict(docs_url=None, redoc_url=None, openapi_url=None)
    # Q7: relácia aspoň 1 min (kratšia by vypršala hneď po prihlásení), plánovač 0 (vypnutý) alebo aspoň 1 s
    session_hours = _env_number("STOWMESH_SESSION_HOURS", session_hours, 24, upper=24 * 366, least=1 / 60, zero=False)
    idle_minutes = _env_number("STOWMESH_IDLE_MINUTES", idle_minutes, 30, kind=int, upper=60 * 24 * 366)
    tick_source = "STOWMESH_TICK_SECONDS" if tick_seconds is None else "tick_seconds"     # H4: varovanie menuje zdroj
    tick_seconds = _env_number("STOWMESH_TICK_SECONDS", tick_seconds, 0, upper=86400, least=1)
    ui_events = _env_number("STOWMESH_UI_EVENTS", None if ui_events is None else int(ui_events), 0, kind=int, upper=1)

    @asynccontextmanager
    async def lifespan(app):
        sch = Scheduler(db, tick_seconds) if tick_seconds > 0 else None
        if sch:
            sch.start()
        else:
            log.warning(f"plánovač v procese API nebeží ({tick_source} = 0): opustené jazdy, vlny šablón, "
                        "preplánovanie a dorezervovanie musí spúšťať niečo iné (wave_tick pre každý sklad)")
        try:
            yield
        finally:
            if sch:
                sch.stop()

    app = FastAPI(title="Stowmesh API", version="0.1", lifespan=lifespan,
                  description="Skladový systém Stowmesh: príkazy skladu, prihlásenie zariadení a ľudí.", **off)
    app.state.db = db
    app.state.session_hours = session_hours
    app.state.idle_minutes = idle_minutes
    app.state.ui_events = ui_events == 1
    errors.install(app)
    app.add_middleware(errors.InputGuard)
    app.include_router(auth.router)
    app.include_router(commands.router)
    app.include_router(reads.router)
    app.include_router(documents.router)
    app.include_router(loans.router)
    app.include_router(work.router)
    app.include_router(waves.router)
    app.include_router(history.router)
    app.include_router(erp.router)
    app.include_router(ui_log.router)

    @app.middleware("http")
    async def access_log(request: Request, call_next):
        t0 = time.perf_counter()
        response = await call_next(request)
        who = getattr(request.state, "who", None)
        log.info("%s %s %s %.0fms token=%s device=%s user=%s", request.method, request.url.path,
                 response.status_code, (time.perf_counter() - t0) * 1000,
                 getattr(request.state, "token_prefix", "-"), who.device_id if who else "-",
                 who.user_id if who and who.user_id else "-")
        return response

    @app.get("/v1/health", tags=["auth"], summary="Beží server a databáza?")
    def health():
        with db.connect() as c:
            c.scalar("SELECT 1")
        return {"status": "ok"}

    return app
