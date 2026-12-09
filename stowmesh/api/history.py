"""Signály manka, skóre podozrenia (podklad zoznamu na prepočet) a história pohybov cez HTTP.

Signály a skóre vidí iba inventúra, vedúci a kancelária (signál nesie aj to, kto ho spôsobil). Samotný zoznam na
prepočet vytvorí príkaz recount_list; jeho lokácie potom ukáže /v1/work/count. História pohybov je od najnovších
(before_id + limit), vždy pre artikel alebo lokáciu — celý sklad naraz sa nečíta; kto pohyb urobil (user_id,
login, device_id) vidia iba tie isté roly ako signály.
"""
from datetime import datetime

from fastapi import APIRouter, Depends, Query, Request

from ..core import S, setting
from ..signals import scores
from .auth import Principal, staff, user
from .errors import ApiError
from .reads import LIMIT, MAX_LIMIT, TOP, page, row_out

router = APIRouter(prefix="/v1", tags=["čítanie"], dependencies=[Depends(staff)])
SIGNAL_ROLES = frozenset(("counter", "supervisor", "office"))


def signal_reader(who: Principal = Depends(user)) -> Principal:
    if not who.roles & SIGNAL_ROLES:
        raise ApiError(403, "forbidden", f"Signály vidí iba rola {' alebo '.join(sorted(SIGNAL_ROLES))}")
    return who


@router.get("/signals", summary="Signály manka a prebytku (najnovšie nakoniec, stránkovanie after_id)")
def signals(request: Request, warehouse_id: int, who: Principal = Depends(signal_reader),
            location_id: int | None = Query(None, description="Lokácia vrátane nálepiek v nej"),
            item_id: int | None = None, since: datetime | None = None,
            after_id: int = 0, limit: int = Query(100, ge=1, le=MAX_LIMIT)):
    p, where = {"after": after_id, "w": warehouse_id}, ["s.id > %(after)s", "s.warehouse_id = %(w)s"]
    if location_id is not None:
        where.append(f"s.location_id IN (SELECT id FROM {S}.location WHERE id = %(l)s OR parent_id = %(l)s)")
        p["l"] = location_id
    if item_id is not None:
        where.append("s.item_id = %(i)s")
        p["i"] = item_id
    if since is not None:
        where.append("s.occurred_at >= %(since)s")
        p["since"] = since
    with request.app.state.db.connect() as c:
        rows, nxt = page(c, """s.id AS signal_id, s.occurred_at, s.kind, s.weight, s.location_id, l.code AS location_code,
       s.item_id, i.sku, s.user_id, u.login, s.device_id, s.count_location_id, s.note""",
                         f"""FROM {S}.stock_signal s
  JOIN {S}.location l ON l.id = s.location_id
  LEFT JOIN {S}.item i ON i.id = s.item_id
  LEFT JOIN {S}.app_user u ON u.id = s.user_id
 WHERE {' AND '.join(where)}""", p, order="s.id", last="signal_id", limit=limit)
    return {"rows": [row_out(r) for r in rows], "next_after_id": nxt}


@router.get("/signals/scores", summary="Skóre podozrenia (lokácia, artikel) — podklad zoznamu na prepočet")
def signal_scores(request: Request, warehouse_id: int, who: Principal = Depends(signal_reader),
                  location_id: int | None = None,
                  min_score: float | None = Query(None, allow_inf_nan=False,      # M12: nan/inf → 422
                                                  description="Predvolene nastavenie recount_min_score"),
                  limit: int = Query(100, ge=1, le=MAX_LIMIT)):
    with request.app.state.db.connect() as c:
        floor = float(setting(c, warehouse_id, "recount_min_score")) if min_score is None else min_score
        ranked = sorted(((v, k) for k, v in scores(c, warehouse_id, location_id=location_id).items() if v >= floor),
                        key=lambda x: (-x[0], x[1]))[:limit]
        locs, items = {k[0] for _, k in ranked}, {k[1] for _, k in ranked if k[1] is not None}
        codes = _codes(c, "location", "code", locs)
        skus = _codes(c, "item", "sku", items)
    return {"min_score": floor,
            "rows": [{"location_id": loc, "location_code": codes.get(loc), "item_id": item, "sku": skus.get(item),
                      "score": round(v, 3)} for v, (loc, item) in ranked]}


def _codes(c, table, col, ids):
    if not ids:
        return {}
    names = {f"x{k}": v for k, v in enumerate(sorted(ids))}
    return {r.id: r[col] for r in c.all(f"SELECT id, {col} FROM {S}.{table} WHERE id IN "
                                        f"({', '.join(f'%({n})s' for n in names)})", names)}


@router.get("/movements", summary="História pohybov artikla alebo lokácie (od najnovších, stránkovanie before_id)")
def movements(request: Request, who: Principal = Depends(user),
              item_id: int | None = None,
              location_id: int | None = Query(None, description="Lokácia vrátane nálepiek v nej (odkiaľ aj kam)"),
              kind: str | None = None, since: datetime | None = None, until: datetime | None = None,
              before_id: int | None = None, limit: int = Query(100, ge=1, le=MAX_LIMIT)):
    if item_id is None and location_id is None:
        raise ApiError(422, "invalid_request", "Zadajte item_id alebo location_id")
    p, where = {"limit": limit}, []
    if item_id is not None:
        where.append("m.item_id = %(i)s")
        p["i"] = item_id
    if location_id is not None:
        inside = f"(SELECT id FROM {S}.location WHERE id = %(l)s OR parent_id = %(l)s)"
        where.append(f"(m.from_location_id IN {inside} OR m.to_location_id IN {inside})")
        p["l"] = location_id
    for cond, name, val in (("m.kind = %(k)s", "k", kind), ("m.occurred_at >= %(since)s", "since", since),
                            ("m.occurred_at < %(until)s", "until", until), ("m.id < %(before)s", "before", before_id)):
        if val is not None:
            where.append(cond)
            p[name] = val
    with request.app.state.db.connect() as c:
        rows = c.all(f"""
SELECT {TOP[c.dialect]} m.id AS movement_id, m.occurred_at, m.warehouse_id, m.kind, m.item_id, i.sku, m.lot_id, m.qty,
       m.from_location_id, lf.code AS from_location_code, m.to_location_id, lt.code AS to_location_code,
       m.from_parcel_id, m.to_parcel_id, m.from_hold, m.to_hold, m.reason_code, m.outbound_line_id,
       m.inbound_line_id, m.receipt_part_id, m.count_id, m.entry_method, m.user_id, u.login, m.device_id
  FROM {S}.stock_movement m
  JOIN {S}.item i ON i.id = m.item_id
  LEFT JOIN {S}.location lf ON lf.id = m.from_location_id
  LEFT JOIN {S}.location lt ON lt.id = m.to_location_id
  LEFT JOIN {S}.app_user u ON u.id = m.user_id
 WHERE {' AND '.join(where)}
 ORDER BY m.id DESC {LIMIT[c.dialect]}""", p)
    hide = () if who.roles & SIGNAL_ROLES else ("user_id", "login", "device_id")   # kto pohyb urobil (K23)
    return {"rows": [{**row_out(r), **dict.fromkeys(hide)} for r in rows],
            "next_before_id": rows[-1].movement_id if len(rows) == limit else None}
