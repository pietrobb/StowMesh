"""Čítanie stavu cez HTTP (GET /v1/...): zásoba a artikle.

Čítať smie každý prihlásený používateľ (relácia alebo služobný účet), token zariadenia sám nestačí.
Zoznamy sa stránkujú podľa id (after_id + limit): odpoveď nesie next_after_id, kým sú ďalšie riadky.
Množstvá idú ako text ("5.000"), aby sa nestratila presnosť; časy v ISO 8601.
"""
from datetime import date, datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, Query, Request

from ..core import S, barcode_candidates, in_list, raw_scan, scanned_code
from ..db import PG
from .auth import Principal, staff, user
from .errors import ApiError

MAX_LIMIT = 1000
TOP = {PG: "", "mssql": "TOP (%(limit)s)"}
LIMIT = {PG: "LIMIT %(limit)s", "mssql": ""}


def out(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


def row_out(r):
    return {k: out(v) for k, v in r.items()}


def page(c, select, from_where, params, *, order, last, limit):
    """Stránka zoznamu `SELECT {select} {from_where} ORDER BY {order}`; podmienku {order} > after_id má from_where.
    Vráti riadky a next_after_id (hodnota stĺpca `last` posledného riadku, ak je stránka plná)."""
    rows = c.all(f"SELECT {TOP[c.dialect]} {select} {from_where} ORDER BY {order} {LIMIT[c.dialect]}",
                 {**params, "limit": limit})
    return rows, (rows[-1][last] if len(rows) == limit else None)


router = APIRouter(prefix="/v1", tags=["čítanie"], dependencies=[Depends(staff)])

STOCK_SELECT = """s.id AS stock_id, s.warehouse_id, s.item_id, i.sku, i.name AS item_name, i.uom, s.lot_id,
       lt.fifo_date, lt.best_before, lt.received_at,
       CASE WHEN lt.receipt_part_id IS NOT NULL AND lt.erp_confirmed_at IS NULL THEN 1 ELSE 0 END AS erp_pending,
       s.location_id, l.code AS location_code, l.kind AS location_kind,
       COALESCE(p.id, l.id) AS place_id, COALESCE(p.code, l.code) AS place_code,
       s.parcel_id, s.hold_code, s.qty, s.allocated_qty, s.updated_at"""


@router.get("/stock", summary="Zásoba po riadkoch (artikel, lokácia, nálepka, dávka, balík)")
def stock(request: Request, who: Principal = Depends(user),
          warehouse_id: int | None = None, item_id: int | None = None,
          sku: str | None = Query(None, description="Kód artikla (všetci vlastníci)"),
          barcode: str | None = Query(None, description="Čiarový kód artikla"),
          location_id: int | None = Query(None, description="Lokácia vrátane nálepiek v nej"),
          location_code: str | None = Query(None, description="Kód lokácie vrátane nálepiek v nej"),
          tag_code: str | None = Query(None, description="Kód nálepky (TG…)"),
          lot_id: int | None = None, parcel_id: int | None = None,
          held: bool | None = Query(None, description="true = iba blokované, false = iba neblokované"),
          include_empty: bool = Query(False, description="Aj prázdne riadky (qty = 0)"),
          after_id: int = 0, limit: int = Query(100, ge=1, le=MAX_LIMIT)):
    where, p = ["s.id > %(after)s"], {"after": after_id}
    if not include_empty:
        where.append("s.qty > 0")             # literál, nie parameter: zapne filtrovaný index stock_item
    for col, name, val in (("s.warehouse_id", "wh", warehouse_id), ("s.item_id", "item", item_id),
                           ("i.sku", "sku", sku), ("s.lot_id", "lot", lot_id), ("s.parcel_id", "parcel", parcel_id)):
        if val is not None:
            where.append(f"{col} = %({name})s")
            p[name] = val
    if barcode is not None:
        where.append(f"s.item_id IN (SELECT item_id FROM {S}.item_barcode WHERE barcode IN "
                     f"({in_list('bc', barcode_candidates(barcode), p)}))")
    if location_id is not None:
        where.append(f"s.location_id IN (SELECT id FROM {S}.location WHERE id = %(loc)s OR parent_id = %(loc)s)")
        p["loc"] = location_id
    if location_code is not None:
        where.append(f"s.location_id IN (SELECT x.id FROM {S}.location x WHERE x.code = %(lc)s UNION ALL "
                     f"SELECT x.id FROM {S}.location x JOIN {S}.location px ON px.id = x.parent_id "
                     "WHERE px.code = %(lc)s)")
        p["lc"] = scanned_code(location_code)
    if tag_code is not None:
        where.append("l.kind = 'tag' AND l.code = %(tag)s")
        p["tag"] = scanned_code(tag_code)
    if held is not None:
        where.append("s.hold_code IS NOT NULL" if held else "s.hold_code IS NULL")
    sql = f"""FROM {S}.stock s
  JOIN {S}.item i ON i.id = s.item_id
  JOIN {S}.lot lt ON lt.id = s.lot_id
  LEFT JOIN {S}.location l ON l.id = s.location_id
  LEFT JOIN {S}.location p ON p.id = l.parent_id
 WHERE {' AND '.join(where)}"""
    with request.app.state.db.connect() as c:
        rows, nxt = page(c, STOCK_SELECT, sql, p, order="s.id", last="stock_id", limit=limit)
    result = []
    for r in rows:
        free = (r.location_id is not None and r.hold_code is None and not r.erp_pending)
        result.append({**row_out(r), "erp_pending": bool(r.erp_pending),
                       "available": out(r.qty - r.allocated_qty if free else Decimal("0.000"))})
    return {"rows": result, "next_after_id": nxt}


@router.get("/items", summary="Artikel podľa kódu alebo čiarového kódu (presná zhoda)")
def items(request: Request, code: str = Query(..., min_length=1), who: Principal = Depends(user)):
    p = {"c": raw_scan(code)}
    bcs = in_list("bc", barcode_candidates(code), p)
    with request.app.state.db.connect() as c:
        rows = c.all(f"""
SELECT i.id AS item_id, i.owner_id, i.sku, i.name, i.uom, i.tag_tracked, i.is_active
  FROM {S}.item i
 WHERE i.sku = %(c)s OR i.id IN (SELECT item_id FROM {S}.item_barcode WHERE barcode IN ({bcs}))
 ORDER BY i.id""", p)
    return {"rows": [row_out(r) for r in rows]}


@router.get("/locations", summary="Lokácia alebo nálepka podľa kódu (presná zhoda, čítačka po skene miesta)")
def locations(request: Request, code: str = Query(..., min_length=1), warehouse_id: int | None = None,
              who: Principal = Depends(user)):
    p, wh = {"c": scanned_code(code)}, ""
    if warehouse_id is not None:
        wh, p["wh"] = "AND l.warehouse_id = %(wh)s", warehouse_id
    with request.app.state.db.connect() as c:
        rows = c.all(f"""
SELECT l.id AS location_id, l.warehouse_id, l.code, l.kind, l.parent_id, p.code AS parent_code, l.tag_item_id,
       l.walk_seq, l.is_active, ti.sku AS tag_sku, ti.name AS tag_item_name, ti.uom AS tag_uom
  FROM {S}.location l LEFT JOIN {S}.location p ON p.id = l.parent_id LEFT JOIN {S}.item ti ON ti.id = l.tag_item_id
 WHERE l.code = %(c)s {wh}
 ORDER BY l.warehouse_id, l.id""", p)
    return {"rows": [row_out(r) for r in rows]}


@router.get("/items/{item_id}/stock", summary="Súhrn zásoby artikla po skladoch (na sklade, voľné, blokované …)")
def item_stock(item_id: int, request: Request, who: Principal = Depends(user)):
    with request.app.state.db.connect() as c:
        it = c.one(f"SELECT id AS item_id, owner_id, sku, name, uom, tag_tracked, is_active FROM {S}.item "
                   "WHERE id = %(i)s", {"i": item_id})
        if it is None:
            raise ApiError(404, "not_found", f"Artikel {item_id} neexistuje")
        barcodes = c.column(f"SELECT barcode FROM {S}.item_barcode WHERE item_id = %(i)s ORDER BY barcode",
                            {"i": item_id})
        sums = c.all(f"""
SELECT warehouse_id, on_hand, allocated, available, erp_pending, held, oldest_hold, in_parcels
  FROM {S}.item_stock WHERE item_id = %(i)s ORDER BY warehouse_id""", {"i": item_id})
    zero = Decimal("0.000")
    return {**row_out(it), "barcodes": barcodes,
            "warehouses": [row_out({k: (zero if v is None and k != "oldest_hold" else v) for k, v in r.items()})
                           for r in sums]}
