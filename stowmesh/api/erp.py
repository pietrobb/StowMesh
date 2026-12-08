"""Výmena správ s ERP cez HTTP: inbox (doklady a potvrdenia z ERP) a outbox (správy pre ERP).

Adaptér ERP volá API služobným účtom s rolou integration, ktorého token je viazaný na jeho systém ERP
(python -m stowmesh.api service … --erp KÓD): vidí a mení iba správy svojho systému. Kancelária a vedúci
smú správy prezerať, dospracovať zaseknutý inbox, vrátiť mŕtvu alebo odmietnutú správu do fronty alebo ju
uzavrieť ako vyriešenú ručne v ERP (resolve).
Logika je v doméne (stowmesh/inbox.py, stowmesh/outbox.py); tu je iba overenie prístupu a tvar požiadaviek.
"""
import json

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from .. import inbox, outbox
from ..core import S
from .auth import Principal, user
from .errors import ApiError
from .reads import MAX_LIMIT, page, row_out

router = APIRouter(prefix="/v1", tags=["ERP"])
WATCH = frozenset(("office", "supervisor"))


def adapter(who: Principal = Depends(user)) -> Principal:
    """Adaptér ERP: rola integration a token viazaný na systém ERP."""
    if "integration" not in who.roles:
        raise ApiError(403, "forbidden", "Výmenu správ s ERP smie iba rola integration")
    if who.erp_system_id is None:
        raise ApiError(403, "erp_binding_required", "Token adaptéra nie je viazaný na systém ERP (service --erp)")
    return who


def watcher(who: Principal = Depends(user)) -> Principal:
    """Prezeranie správ: adaptér (iba svoj systém ERP), kancelária a vedúci (všetky)."""
    if not (who.roles & WATCH or ("integration" in who.roles and who.erp_system_id is not None)):
        raise ApiError(403, "forbidden", "Správy ERP vidí adaptér ERP, kancelária alebo vedúci")
    return who


def _scope(who, erp_system_id):
    """Systém ERP, na ktorý sa dotaz obmedzí: adaptér vždy svoj, kancelária voliteľne."""
    if who.roles & WATCH:
        return erp_system_id
    if erp_system_id is not None and erp_system_id != who.erp_system_id:
        raise ApiError(403, "forbidden", "Adaptér vidí iba správy svojho systému ERP")
    return who.erp_system_id


def _load(v):
    return json.loads(v) if isinstance(v, str) else v


# ------------------------------------------------------------------ inbox

class InboxMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    doc_kind: str = Field(description="item | inbound_order | outbound_order | receipt_part")
    action: str = Field(description="upsert | cancel | ack | nack")
    erp_doc_id: str = Field(min_length=1, max_length=inbox.DOC_ID_MAX)
    erp_version: int = Field(ge=1, le=inbox.VERSION_MAX)
    payload: dict = Field(default_factory=dict)


@router.post("/inbox", summary="Správa z ERP — uloží sa a hneď spracuje (opakované doručenie je neškodné)")
def inbox_post(body: InboxMessage, request: Request, who: Principal = Depends(adapter)):
    return inbox.accept(request.app.state.db, who.ctx(None), erp_system_id=who.erp_system_id,
                        doc_kind=body.doc_kind, action=body.action, erp_doc_id=body.erp_doc_id,
                        erp_version=body.erp_version, payload=body.payload)


INBOX_COLS = """m.id AS message_id, m.erp_system_id, m.doc_kind, m.action, m.erp_doc_id, m.erp_version, m.status,
       m.attempts, m.last_error, m.received_at, m.processed_at, m.line_results"""


def _inbox_row(r, payload=None):
    out = {**row_out(r), "line_results": _load(r.line_results)}
    if payload is not None:
        out["payload"] = _load(payload)
    return out


@router.get("/inbox", summary="Prijaté správy z ERP (stav, druh, doklad)")
def inbox_list(request: Request, who: Principal = Depends(watcher), erp_system_id: int | None = None,
               status: str | None = None, doc_kind: str | None = None, erp_doc_id: str | None = None,
               after_id: int = 0, limit: int = Query(100, ge=1, le=MAX_LIMIT)):
    p, where = {"after": after_id}, ["m.id > %(after)s"]
    for col, val in (("erp_system_id", _scope(who, erp_system_id)), ("status", status), ("doc_kind", doc_kind),
                     ("erp_doc_id", erp_doc_id)):
        if val is not None:
            where.append(f"m.{col} = %({col})s")
            p[col] = val
    with request.app.state.db.connect() as c:
        rows, nxt = page(c, INBOX_COLS, f"FROM {S}.inbox_message m WHERE {' AND '.join(where)}", p,
                         order="m.id", last="message_id", limit=limit)
    return {"rows": [_inbox_row(r) for r in rows], "next_after_id": nxt}


@router.get("/inbox/{message_id}", summary="Jedna prijatá správa s obsahom a výsledkom")
def inbox_get(message_id: int, request: Request, who: Principal = Depends(watcher)):
    with request.app.state.db.connect() as c:
        r = c.one(f"SELECT {INBOX_COLS}, m.payload FROM {S}.inbox_message m WHERE m.id = %(id)s", {"id": message_id})
    if r is None or _scope(who, None) not in (None, r.erp_system_id):
        raise ApiError(404, "not_found", f"Správa {message_id} neexistuje")
    return _inbox_row(r, r.payload)


@router.post("/inbox/process", summary="Dospracuje správy, ktoré ostali prijaté bez výsledku (po páde servera)")
def inbox_process(request: Request, who: Principal = Depends(watcher)):
    """Adaptér dospracuje iba správy svojho systému ERP (K12), kancelária a vedúci všetky."""
    return {"processed": inbox.process_pending(request.app.state.db, who.ctx(None),
                                               erp_system_id=_scope(who, None))}


# ------------------------------------------------------------------ outbox

class Fetch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(50, ge=1, le=500)
    types: list[str] | None = Field(None, max_length=50, description="Iba tieto typy správ (napr. pick.confirmed)")
    lease_s: int = Field(outbox.LEASE, ge=0, le=3600, description="Kým nepotvrdíte, správa sa nevydá znova")


class Lease(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    lease_token: str = Field(min_length=1, max_length=32, description="lease_token správy z fetch")


class Ack(BaseModel):
    model_config = ConfigDict(extra="forbid")
    messages: list[Lease] = Field(min_length=1, max_length=1000)


class Nack(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lease_token: str = Field(min_length=1, max_length=32, description="lease_token správy z fetch")
    error: str = Field(min_length=1, max_length=2000)
    retry: bool = Field(True, description="true = skúsiť neskôr, false = ERP správu odmieta (rejected)")


@router.post("/outbox/fetch", summary="Vyzdvihnutie správ pre ERP (prenájom; potvrdiť cez ack)")
def outbox_fetch(body: Fetch, request: Request, who: Principal = Depends(adapter)):
    r = outbox.fetch(request.app.state.db, who.erp_system_id, limit=body.limit, types=body.types, lease=body.lease_s)
    return {**r, "messages": [row_out(m) | {"payload": m["payload"]} for m in r["messages"]]}


@router.post("/outbox/ack", summary="ERP správy spracovalo")
def outbox_ack(body: Ack, request: Request, who: Principal = Depends(adapter)):
    return outbox.ack(request.app.state.db, who.erp_system_id, [m.model_dump() for m in body.messages])


@router.post("/outbox/{message_id}/nack", summary="ERP správu nespracovalo (skúsiť neskôr alebo odmietnuté)")
def outbox_nack(message_id: int, body: Nack, request: Request, who: Principal = Depends(adapter)):
    return outbox.nack(request.app.state.db, who.erp_system_id, message_id, body.error, lease_token=body.lease_token,
                       retry=body.retry, ctx=who.ctx(None))


@router.post("/outbox/{message_id}/requeue", summary="Mŕtvu alebo odmietnutú správu vráti do fronty")
def outbox_requeue(message_id: int, request: Request, who: Principal = Depends(user)):
    if not who.roles & WATCH:
        raise ApiError(403, "forbidden", "Vrátiť správu do fronty smie kancelária alebo vedúci")
    return outbox.requeue(request.app.state.db, None, message_id)


class Resolve(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str = Field(min_length=1, max_length=500, description="Čo sa v ERP urobilo ručne")


@router.post("/outbox/{message_id}/resolve",
             summary="Odmietnutú alebo mŕtvu správu kancelária vyriešila ručne v ERP — uvoľní ďalšie správy dokladu")
def outbox_resolve(message_id: int, body: Resolve, request: Request, who: Principal = Depends(user)):
    if not who.roles & WATCH:
        raise ApiError(403, "forbidden", "Vyriešiť správu smie kancelária alebo vedúci")
    return outbox.resolve(request.app.state.db, message_id, body.note, user_id=who.user_id)


@router.get("/outbox", summary="Správy pre ERP (stav, typ) — prehľad, nevydáva ich")
def outbox_list(request: Request, who: Principal = Depends(watcher), erp_system_id: int | None = None,
                status: str | None = None, message_type: str | None = None,
                after_id: int = 0, limit: int = Query(100, ge=1, le=MAX_LIMIT)):
    p, where = {"after": after_id}, ["m.id > %(after)s"]
    for col, val in (("erp_system_id", _scope(who, erp_system_id)), ("status", status),
                     ("message_type", message_type)):
        if val is not None:
            where.append(f"m.{col} = %({col})s")
            p[col] = val
    with request.app.state.db.connect() as c:
        rows, nxt = page(c, """m.id AS message_id, m.erp_system_id, m.message_type, m.aggregate_kind, m.aggregate_id,
       m.seq, m.status, m.attempts, m.next_attempt_at, m.last_error, m.created_at, m.payload""",
                         f"FROM {S}.outbox_message m WHERE {' AND '.join(where)}", p,
                         order="m.id", last="message_id", limit=limit)
    return {"rows": [row_out(r) | {"payload": _load(r.payload)} for r in rows], "next_after_id": nxt}
