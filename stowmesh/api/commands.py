"""Zapisujúce príkazy domény cez HTTP: POST /v1/commands/<príkaz>.

Každý príkaz domény (domain.COMMANDS) má vlastný koncový bod a vlastný model požiadavky, odvodený z podpisu
funkcie a typov v PARAMS — popis API (OpenAPI) tak ukazuje presné polia každého príkazu. Telo požiadavky:
    {"step_id": "<UUID>", "client_time": "…", <argumenty príkazu>}
step_id je povinné vždy (B2, Z8): opakovanie s rovnakými údajmi vráti pôvodný výsledok s "replayed": true,
rovnaké step_id s inými údajmi je chyba step_conflict. Neznáme pole = chyba (nič sa potichu neignoruje).

Mapa rola → príkaz je tu; doména navyše sama overuje roly
pri inventúre (Z1, Z5). Výsledok „čaká na preplánovanie“ (Z38) vráti 202 — klient po spracovaní
požiadaviek (process_replan) zopakuje krok s tým istým step_id.
"""
import inspect
import logging
from datetime import date, datetime
from typing import Annotated
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, create_model

from ..core import S
from ..domain import COMMANDS, run
from .auth import Principal, user
from .errors import ApiError

log = logging.getLogger("stowmesh.api")

FLOOR = ("picker", "receiver", "counter", "packer", "supervisor")   # všetci v sklade
ROLES = {
    # doklady z ERP a kancelária
    "upsert_item": ("integration", "office"),
    "add_item_barcodes": ("integration", "office"),
    "create_inbound_order": ("integration", "office"),
    "create_outbound_order": ("integration", "office"),
    "change_outbound_order": ("integration", "office"),
    "cancel_order": ("integration", "office", "supervisor"),
    "ack_receipt_part": ("integration", "office"),
    "reject_receipt_part": ("integration", "office"),
    "resend_receipt_part": ("office", "supervisor"),
    "allocate": ("office", "supervisor"),
    "release": ("office", "supervisor"),
    # príjem a zásoba
    "receive": ("receiver", "supervisor"),
    "correct_receipt": ("receiver", "supervisor"),
    "close_receipt_part": ("receiver", "supervisor"),
    "close_receipt": ("receiver", "supervisor", "office"),
    "upsert_return_reason": ("office", "supervisor"),
    "create_return": ("receiver", "supervisor"),
    "receive_return": ("receiver", "supervisor"),
    "cancel_return": ("receiver", "supervisor"),
    "upsert_issue_reason": ("office", "supervisor"),
    "issue_stock": ("office", "supervisor"),
    "upsert_borrower": ("lender", "office", "supervisor"),
    "lend": ("lender", "office", "supervisor"),
    "return_loan": ("lender", "office", "supervisor"),
    "change_loan": ("lender", "office", "supervisor"),
    "lose_loan": ("office", "supervisor"),
    "upsert_local_item": ("office", "admin"),
    "putaway": ("receiver", "picker", "supervisor"),
    "tag_move": ("receiver", "picker", "supervisor"),
    "print_tags": ("receiver", "packer", "supervisor"),
    "opening": ("admin",),
    # vychystanie a expedícia
    "open_parcel": ("picker", "packer", "supervisor"),
    "pick": ("picker", "supervisor"),
    "move_allocated": ("picker", "supervisor"),
    "collect_stop": ("picker", "supervisor"),
    "sort_item": ("picker", "packer", "supervisor"),
    "drop_cart": ("picker", "supervisor"),
    "merge_order": ("picker", "packer", "supervisor"),
    "pick_short": ("picker", "supervisor"),
    "pick_later": ("picker", "supervisor"),
    "process_replan": ("picker", "counter", "supervisor"),
    "unpick": ("picker", "packer", "supervisor"),
    "close_parcel": ("picker", "packer", "supervisor"),
    "reopen_parcel": ("packer", "supervisor"),
    "cancel_parcel": ("packer", "supervisor"),
    "pack_order": ("packer", "supervisor"),
    "ship_order": ("packer", "supervisor"),
    "ship_shipment": ("packer", "supervisor"),
    # inventúra a signály
    "create_count": ("counter", "supervisor"),
    "count_scan": ("counter", "supervisor"),
    "finish_location": ("counter", "supervisor"),
    "recount_list": ("counter", "supervisor"),
    "answer_check": FLOOR,
    "report_signal": FLOOR,
    "found_here": FLOOR,
    # vlny, jazdy a pravidlá vychystávania (docs/behaviour.md 3.5)
    "set_setting": ("office", "supervisor", "admin"),
    "set_pick_rules": ("office", "supervisor", "admin"),
    "upsert_wave_template": ("office", "supervisor", "admin"),
    "set_carrier_departures": ("office", "supervisor", "admin"),
    "upsert_cart_type": ("office", "supervisor", "admin"),
    "set_work_scope": ("supervisor", "admin"),
    "create_wave": ("office", "supervisor"),
    "release_wave": ("office", "supervisor"),
    "unrelease_wave": ("office", "supervisor"),
    "cancel_wave": ("office", "supervisor"),
    "wave_tick": ("integration", "office", "supervisor", "admin"),
    "take_next_run": ("picker", "supervisor"),
    "start_run": ("picker", "supervisor"),
    "leave_run": ("picker", "supervisor"),
    "assign_run": ("supervisor",),
    # priestorový model (docs/behaviour.md 3.5)
    "upsert_travel_mode": ("supervisor", "admin"),
    "import_space_model": ("supervisor", "admin"),
    "generate_layout": ("supervisor", "admin"),
    "derive_walk_seq": ("supervisor", "admin"),
}

# množstvo a miera: konečné, najviac 3 desatinné miesta ako stĺpce NUMERIC(…, 3) (K1); rozsah a znamienko
# overí doména (core.quantity), tá istá kontrola platí pre inbox a skripty
QTY = Annotated[Decimal, Field(allow_inf_nan=False, max_digits=15, decimal_places=3)]
INT = Annotated[int, Field(ge=-2**63, le=2**63 - 1)]      # M12: celé číslo v rozsahu BIGINT (inak 500)
DOC_LINE = tuple[str, str, QTY]              # (riadok v ERP, kód artikla v ERP, množstvo)


class IssueLine(BaseModel):
    """Riadok výdaja bez dokladu (Z63); hold = kód blokovania, ak sa vydáva blokovaná zásoba."""
    model_config = ConfigDict(extra="forbid")
    location_id: INT
    item_id: INT
    qty: QTY
    hold: str | None = None


# zoznamy s hornou hranicou (K24): veľkosť požiadavky aj počet parametrov SQL (SQL Server najviac 2 100)
MAX_LIST = 1000


def _list(t, n=MAX_LIST):
    return Annotated[t, Field(max_length=n)]


PARAMS = {
    "count_id": INT, "count_location_id": INT, "device_id": INT, "erp_system_id": INT,
    "inbound_line_id": INT, "item_id": INT, "location_id": INT, "migration_id": INT, "order_id": INT,
    "parcel_id": INT, "part_id": INT, "request_id": INT, "stock_id": INT, "task_id": INT,
    "to_location_id": INT, "warehouse_id": INT, "shipment_id": INT, "carrier_doc_no": str,
    "count": INT, "limit": INT, "priority": INT, "erp_version": INT,
    "send_no": INT,
    "qty": QTY, "from_qty": QTY, "seen_qty": QTY,
    "erp_doc_id": str, "erp_doc_no": str, "tag_code": str, "sscc": str, "parcel_type_code": str, "reason": str,
    "note": str, "kind": str, "mode": str, "scope": str, "question": str, "entry_method": str,
    # Q4: kľúč ostáva text — tvar kľúča aj hodnoty overí doména (dispatch.tracking_numbers), aby "05" a "5"
    # neboli potichu ten istý balík; S4: aj dĺžku hodnoty (jeden kód invalid_value pre príliš dlhé číslo)
    "tracking": Annotated[dict[str, str], Field(max_length=MAX_LIST)],
    "hold_on_receipt": str, "erp_code": str, "sku": str, "name": str, "uom": str,
    "code": str, "condition": str, "orig_doc_no": str,
    "weight_kg": QTY, "volume_l": QTY,
    "ok": bool, "confirm_discrepancies": bool, "tag_tracked": bool, "is_active": bool, "fragile": bool,
    "fifo_date": date, "best_before": date,
    "lines": _list(list[DOC_LINE]),
    "issue_lines": _list(list[IssueLine], 100), "recipient": str,
    "loan_id": INT, "borrower_id": INT, "owner_id": INT, "ident": str, "due_on": date,
    "barcodes": _list(list[str]),
    "location_ids": _list(list[INT]),
    # vlny a priestor (docs/behaviour.md 3.5)
    "wave_id": INT, "run_id": INT, "user_id": INT, "slots": INT, "min_orders": INT, "max_wait_min": INT,
    "lead_min": INT,
    "value": str, "release_mode": str, "times": str, "days": str, "carrier_code": str, "template_code": str,
    "travel_mode": str, "cart_code": str,
    "max_volume_l": QTY, "max_weight_kg": QTY,
    "release": bool,
    "valid_from": datetime, "due_at": datetime,
    "customer_ref": str, "channel": str,
    "ship_to": dict, "attrs": dict,
    "rules": _list(list[dict]),
    "order_ids": _list(list[INT]),
    "zone_codes": _list(list[str]), "space_codes": _list(list[str]),
    "speed_mps": Annotated[Decimal, Field(allow_inf_nan=False)], "model": dict, "csv": dict[str, str],
    "template": dict, "parent_code": str, "start_code": str,
    "step": INT,
}

# U13: parametre iba pre skúšky v procese (čas plánovača) — cez HTTP by budúci čas vrátil rozrobené jazdy
# a vystrelil šablóny predčasne
LOCAL_ONLY = {"now"}

AREA = {"items": "kmeňové dáta", "orders": "ERP doklady", "receipt": "príjem", "returns": "vratky", "issues": "výdaj bez dokladu", "loans": "výpožičky", "stockops": "zásoba", "outbound": "vychystanie", "carts": "vychystanie",
        "dispatch": "expedícia", "shipments": "expedícia", "counting": "inventúra", "signals": "signály",
        "waves": "vlny a jazdy", "space": "priestor a trasa"}


def allowed_commands(roles):
    return sorted(name for name, r in ROLES.items() if roles & set(r))


# systém ERP cieľového dokladu: adaptér ERP smie meniť iba doklady svojho systému
ERP_TARGET = {
    "change_outbound_order": f"SELECT erp_system_id FROM {S}.outbound_order WHERE id = %(order_id)s",
    "cancel_order": f"SELECT erp_system_id FROM {S}.outbound_order WHERE id = %(order_id)s",
    "ack_receipt_part": f"SELECT o.erp_system_id FROM {S}.receipt_part rp JOIN {S}.inbound_order o "
                        "ON o.id = rp.order_id WHERE rp.id = %(part_id)s",
    "reject_receipt_part": f"SELECT o.erp_system_id FROM {S}.receipt_part rp JOIN {S}.inbound_order o "
                           "ON o.id = rp.order_id WHERE rp.id = %(part_id)s",
}


def check_erp_scope(db, who, name, roles, kw):
    """Token viazaný na systém ERP smie iba doklady toho systému; kto príkaz smie iba ako integration,
    musí mať token viazaný (inak by adaptér jedného ERP menil doklady iného)."""
    if who.erp_system_id is None and (who.roles & roles) != {"integration"}:
        return
    target, looked_up = kw.get("erp_system_id"), False
    if target is None and name in ERP_TARGET:
        with db.connect() as c:
            target, looked_up = c.scalar(ERP_TARGET[name], kw), True
    if target is None:
        if looked_up:                            # U17: neexistujúci doklad (alebo bez ERP) rovnako ako cudzí
            raise ApiError(404, "not_found", "Doklad neexistuje")
        return                                   # príkaz bez systému ERP
    if who.erp_system_id is None:
        raise ApiError(403, "erp_binding_required", "Token adaptéra nie je viazaný na systém ERP (service --erp)")
    if target != who.erp_system_id:
        log.warning("zamietnuté: %s cudzí systém ERP %s (token %s)", name, target, who.erp_system_id)
        if looked_up:                            # M22: cudzí doklad ako neexistujúci (rovnako ako čítanie)
            raise ApiError(404, "not_found", "Doklad neexistuje")
        raise ApiError(403, "forbidden", "Adaptér smie iba doklady svojho systému ERP")


# povinné cez HTTP, hoci doména má predvolenú hodnotu: „Nenašiel som“ platí pre miesto, kde skladník stojí —
# bez location_id by sa uplatnilo na prvé miesto úlohy, ktoré mohol ešte nevidieť (M21, zvyšok K15)
REQUIRED = {"pick_short": {"location_id"}}


def request_model(name, fn):
    fields = {"step_id": (UUID, ...), "client_time": (datetime | None, None)}
    for p in list(inspect.signature(fn).parameters.values())[2:]:
        if p.name in LOCAL_ONLY:
            continue
        typ = PARAMS[p.name]
        if p.default is inspect.Parameter.empty or p.name in REQUIRED.get(name, ()):
            fields[p.name] = (typ, ...)
        else:
            fields[p.name] = (typ | None if p.default is None else typ, p.default)
    camel = "".join(x.capitalize() for x in name.split("_"))
    return create_model(f"{camel}Request", __config__=ConfigDict(extra="forbid"), **fields)


def _endpoint(name, model, roles):
    def handler(body: model, request: Request, who: Principal = Depends(user)):
        if not who.roles & roles:
            log.warning("zamietnuté: %s používateľ=%s roly=%s", name, who.user_id, sorted(who.roles))
            raise ApiError(403, "forbidden", f"Príkaz {name} vyžaduje rolu {' alebo '.join(sorted(roles))}")
        kw = body.model_dump(exclude={"step_id", "client_time"})
        check_erp_scope(request.app.state.db, who, name, roles, kw)
        result = run(request.app.state.db, who.ctx(body.step_id, body.client_time), name, **kw)
        status = 202 if isinstance(result, dict) and result.get("status") == "pending_replan" else 200
        return JSONResponse(result, status_code=status)
    handler.__name__ = name
    return handler


router = APIRouter(prefix="/v1/commands")
for _name, _fn in sorted(COMMANDS.items()):
    _roles = frozenset(ROLES[_name])
    _doc = inspect.getdoc(_fn) or ""
    router.add_api_route(
        f"/{_name}", _endpoint(_name, request_model(_name, _fn), _roles), methods=["POST"], name=_name,
        tags=[AREA[_fn.__module__.rsplit(".", 1)[-1]]], summary=_name,
        description=f"{_doc}\n\nRoly: {', '.join(sorted(_roles))}".strip())
