"""Záznam ovládania aplikácie: čo človek na čítačke robil (obrazovky, skeny, ťuknutia, späť, chyby, odpovede servera
s trvaním). Podklad na hľadanie miest, kde práca viazne, a na zlepšenie obrazoviek — nie na prácu skladu.

Aplikácia si udalosti zapisuje v zariadení a posiela ich po dávkach (POST /v1/ui-events), keď už aj tak komunikuje
so serverom. Zapisuje sa iba so zapnutým ui_events (STOWMESH_UI_EVENTS=1): o zázname musia ľudia vopred vedieť.
Vypnutý server dávku prijme bez zápisu a odpovie enabled=false — aplikácia potom prestane zapisovať.

Čas: occurred_at = čas zariadenia posunutý o rozdiel hodín zariadenia a servera v okamihu odoslania (clock_skew_ms),
aby sa dal porovnať s pohybmi zásoby. Kto: relácia (work_session) z udalosti, ak patrí tomuto zariadeniu — udalosti
spred odhlásenia sa tak pripíšu tomu, kto ich urobil, aj keď ich odošle až ďalší človek.
"""
import json
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from ..core import S, in_list
from .auth import Principal, principal
from .errors import ApiError

router = APIRouter(prefix="/v1", tags=["auth"])

MAX_EVENTS = 500            # udalostí v jednej dávke
MAX_PAYLOAD = 2000          # znakov JSON jednej udalosti
CHUNK = 100                 # riadkov v jednom INSERT (SQL Server: najviac 2 100 parametrov)
FUTURE_MS = 60_000          # udalosť smie byť najviac o toľko „po“ odoslaní dávky (hodiny zariadenia sa hýbu)
PAST = timedelta(days=30)   # staršie udalosti (zariadenie dlho bez siete) sa už nepýtajú


class UiEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    r: str = Field(pattern=r"^[0-9a-f]{8,32}$", description="Beh aplikácie (náhodné id pri štarte)")
    n: int = Field(ge=0, le=2**31 - 1, description="Poradie udalosti v behu")
    t: int = Field(ge=0, description="Čas na zariadení (ms od 1970, UTC)")
    w: int | None = Field(None, ge=1, description="Relácia prihláseného človeka (session_id), ak bol prihlásený")
    s: str | None = Field(None, max_length=60, description="Obrazovka")
    k: Literal["app", "screen", "back", "tap", "scan", "api", "error", "msg"]
    d: dict = Field(default_factory=dict, description="Podrobnosti udalosti")


class UiEventBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sent: int = Field(ge=0, description="Čas odoslania dávky na zariadení (ms od 1970, UTC)")
    events: list[UiEvent] = Field(max_length=MAX_EVENTS)


def ui_events_enabled(request: Request) -> bool:
    return bool(getattr(request.app.state, "ui_events", False))


def _ms(dt):
    return int(dt.timestamp() * 1000)


@router.post("/ui-events", summary="Dávka záznamu ovládania aplikácie (opakované odoslanie sa zapíše raz)")
def ui_events(body: UiEventBatch, request: Request, who: Principal = Depends(principal)):
    if who.erp_system_id is not None:
        raise ApiError(403, "erp_adapter", "Token adaptéra ERP neposiela záznam ovládania aplikácie")
    if not ui_events_enabled(request):
        return {"accepted": 0, "enabled": False}
    now = datetime.now(timezone.utc)
    skew = _ms(now) - body.sent
    for e in body.events:
        if e.t > body.sent + FUTURE_MS or e.t < body.sent - PAST.total_seconds() * 1000:
            raise ApiError(422, "invalid_request", f"Udalosť {e.r}/{e.n}: čas mimo dávky")
        if len(json.dumps(e.d, ensure_ascii=False)) > MAX_PAYLOAD:
            raise ApiError(422, "invalid_request", f"Udalosť {e.r}/{e.n}: podrobnosti nad {MAX_PAYLOAD} znakov")
    accepted = 0
    with request.app.state.db.begin() as c:
        p = {"d": who.device_id}
        sessions = {e.w for e in body.events if e.w is not None}
        users = {r.id: r.user_id for r in c.all(
            f"SELECT id, user_id FROM {S}.work_session WHERE device_id = %(d)s AND id IN ({in_list('w', sessions, p)})",
            p)} if sessions else {}
        seen = set()
        for run in {e.r for e in body.events}:
            q = {"d": who.device_id, "r": run}
            seen |= {(run, n) for n in c.column(
                f"SELECT seq FROM {S}.ui_event WHERE device_id = %(d)s AND run_id = %(r)s "
                f"AND seq IN ({in_list('n', sorted({e.n for e in body.events if e.r == run}), q)})", q)}
        rows = []
        for e in body.events:
            if (e.r, e.n) in seen:
                continue
            seen.add((e.r, e.n))
            user = users.get(e.w)
            rows.append(dict(device_id=who.device_id, user_id=user, session_id=e.w if user is not None else None,
                             run_id=e.r, seq=e.n, clock_skew_ms=skew, screen=e.s, kind=e.k,
                             occurred_at=datetime.fromtimestamp((e.t + skew) / 1000, timezone.utc),
                             payload=json.dumps(e.d, ensure_ascii=False)))
        cols = list(rows[0]) if rows else []
        for i in range(0, len(rows), CHUNK):
            part, q = rows[i:i + CHUNK], {}
            values = []
            for k, row in enumerate(part):
                for col in cols:
                    q[f"{col}_{k}"] = row[col]
                values.append("(" + ", ".join(f"%({col}_{k})s" for col in cols) + ")")
            c.execute(f"INSERT INTO {S}.ui_event ({', '.join(cols)}) VALUES {', '.join(values)}", q)
            accepted += len(part)
    return {"accepted": accepted, "enabled": True}
