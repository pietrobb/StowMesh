"""Práca pre skladníka cez HTTP: čo vychystať, čo zaskladniť z rampy, čo spočítať.

Vychystávanie ide po úlohách (task, Z39): čítačka pracuje s task_id, ktoré prežije preplánovanie aj
výmenu nálepiek; riadok zoznamu = miesto úlohy (jej otvorená rezervácia). Zaskladnenie a inventúra sa skladajú zo
stavu: zásoba na príjmových lokáciách a otvorené kolá inventúry. Poradie: najprv moja rozrobená práca, „Neskôr“
na koniec, potom priorita a termín, nakoniec trasa skladom (walk_seq). Prázdne hodnoty idú vždy na koniec
(na PG aj MSSQL).
"""
from fastapi import APIRouter, Depends, Query, Request

from ..core import S
from .auth import Principal, staff, user
from .errors import ApiError
from .reads import LIMIT, TOP, out, row_out

router = APIRouter(prefix="/v1/work", tags=["práca skladníka"], dependencies=[Depends(staff)])
MAX = 500
COUNT_ROLES = frozenset(("counter", "supervisor"))   # ako príkazy count_scan, finish_location, recount_list


def counter(who: Principal = Depends(user)) -> Principal:
    """Zoznam na prepočet prezrádza podozrivé miesta (signály) — vidí ho iba inventúra a vedúci (K23)."""
    if not who.roles & COUNT_ROLES:
        raise ApiError(403, "forbidden", f"Inventúru vidí iba rola {' alebo '.join(sorted(COUNT_ROLES))}")
    return who


def _last(col):
    """Zoradenie s prázdnymi hodnotami na konci — PG a MSSQL ich inak radia opačne."""
    return f"CASE WHEN {col} IS NULL THEN 1 ELSE 0 END, {col}"


@router.get("/pick", summary="Čo vychystať: miesta otvorených úloh uvoľnených výdajok v poradí trasy")
def pick(request: Request, who: Principal = Depends(user), warehouse_id: int | None = None,
         order_id: int | None = None, run_id: int | None = None, limit: int = Query(200, ge=1, le=MAX)):
    p, where = {"me": who.user_id, "limit": limit}, []
    if warehouse_id is not None:
        where.append("AND a.warehouse_id = %(wh)s")
        p["wh"] = warehouse_id
    if order_id is not None:
        where.append("AND a.order_id = %(o)s")
        p["o"] = order_id
    if run_id is not None:                       # iba zastávky jazdy (časť výdajky v inej zóne má inú jazdu)
        where.append("AND t.pick_run_id = %(r)s")
        p["r"] = run_id
    with request.app.state.db.connect() as c:
        rows = c.all(f"""
SELECT {TOP[c.dialect]} t.id AS task_id, t.status AS task_status, t.assigned_to, t.later_at, t.qty_done AS task_done,
       t.pick_run_id AS run_id, t.stop_seq, t.slot_no,
       a.order_id, o.erp_doc_no, o.status AS order_status, o.priority, o.due_at,
       o.picker_id, a.outbound_line_id AS line_id, a.item_id, i.sku, i.name AS item_name, i.uom,
       s.location_id, l.code AS location_code, l.kind AS location_kind, COALESCE(pl.code, l.code) AS place_code,
       COALESCE(pl.walk_seq, l.walk_seq) AS walk_seq, a.qty - a.picked_qty - a.short_qty AS qty_to_pick
  FROM {S}.allocation a
  JOIN {S}.task t ON t.id = a.task_id
  JOIN {S}.outbound_order o ON o.id = a.order_id
  JOIN {S}.item i ON i.id = a.item_id
  JOIN {S}.stock s ON s.id = a.stock_id
  JOIN {S}.location l ON l.id = s.location_id
  LEFT JOIN {S}.location pl ON pl.id = l.parent_id
 WHERE a.status = 'open' AND o.status IN ('released', 'picking')
   AND (o.picker_id IS NULL OR o.picker_id = %(me)s)
   AND a.qty > a.picked_qty + a.short_qty
   AND NOT EXISTS (SELECT 1 FROM {S}.replan_request r WHERE r.allocation_id = a.id AND r.status = 'open')
   {' '.join(where)}
 ORDER BY CASE WHEN o.picker_id = %(me)s THEN 0 ELSE 1 END, CASE WHEN t.later_at IS NULL THEN 0 ELSE 1 END,
          t.later_at, o.priority DESC, {_last('o.due_at')}, a.order_id, {_last('t.stop_seq')},
          {_last('COALESCE(pl.walk_seq, l.walk_seq)')}, COALESCE(pl.code, l.code), t.id, a.id {LIMIT[c.dialect]}""", p)
    return {"rows": [row_out(r) for r in rows]}


@router.get("/tasks/{task_id}", summary="Úloha: stav a jej miesta teraz (po preplánovaní sa miesta zmenia, ID nie)")
def task(task_id: int, request: Request, who: Principal = Depends(user)):
    with request.app.state.db.connect() as c:
        t = c.one(f"""
SELECT t.id AS task_id, t.kind, t.status, t.cancel_reason, t.warehouse_id, t.item_id, i.sku, i.name AS item_name,
       i.uom, t.outbound_order_id AS order_id, o.erp_doc_no, t.outbound_line_id AS line_id, t.qty_done,
       t.assigned_to, t.later_at, t.created_at, t.done_at
  FROM {S}.task t
  LEFT JOIN {S}.item i ON i.id = t.item_id
  LEFT JOIN {S}.outbound_order o ON o.id = t.outbound_order_id
 WHERE t.id = %(t)s""", {"t": task_id})
        if t is None:
            raise ApiError(404, "not_found", f"Úloha {task_id} neexistuje")
        places = c.all(f"""
SELECT s.location_id, l.code AS location_code, l.kind AS location_kind, COALESCE(pl.code, l.code) AS place_code,
       COALESCE(pl.walk_seq, l.walk_seq) AS walk_seq, a.qty - a.picked_qty - a.short_qty AS qty_to_pick
  FROM {S}.allocation a
  JOIN {S}.stock s ON s.id = a.stock_id
  JOIN {S}.location l ON l.id = s.location_id
  LEFT JOIN {S}.location pl ON pl.id = l.parent_id
 WHERE a.task_id = %(t)s AND a.status = 'open'
 ORDER BY {_last('COALESCE(pl.walk_seq, l.walk_seq)')}, COALESCE(pl.code, l.code), a.id""", {"t": task_id})
    return {**row_out(t), "places": [row_out(r) for r in places]}


@router.get("/putaway", summary="Čo zaskladniť: zásoba na príjmových lokáciách s návrhom, kde artikel už leží")
def putaway(request: Request, who: Principal = Depends(user), warehouse_id: int | None = None,
            limit: int = Query(200, ge=1, le=MAX)):
    p, wh = {"limit": limit}, ""
    if warehouse_id is not None:
        wh, p["wh"] = "AND s.warehouse_id = %(wh)s", warehouse_id
    with request.app.state.db.connect() as c:
        rows = c.all(f"""
SELECT {TOP[c.dialect]} s.id AS stock_id, s.warehouse_id, s.item_id, i.sku, i.name AS item_name, i.uom, s.lot_id,
       s.location_id, l.code AS location_code, l.kind AS location_kind, COALESCE(pl.code, l.code) AS place_code,
       s.hold_code, s.qty,
       CASE WHEN lt.receipt_part_id IS NOT NULL AND lt.erp_confirmed_at IS NULL THEN 1 ELSE 0 END AS erp_pending,
       lt.received_at
  FROM {S}.stock s
  JOIN {S}.item i ON i.id = s.item_id
  JOIN {S}.lot lt ON lt.id = s.lot_id
  JOIN {S}.location l ON l.id = s.location_id
  LEFT JOIN {S}.location pl ON pl.id = l.parent_id
 WHERE s.qty > 0 AND COALESCE(pl.kind, l.kind) = 'receiving' {wh}
 ORDER BY lt.received_at, s.id {LIMIT[c.dialect]}""", p)
        items = sorted({r.item_id for r in rows})
        places = {}
        if items:
            names = {f"i{k}": v for k, v in enumerate(items)}
            for r in c.all(f"""
SELECT s.item_id, s.warehouse_id, COALESCE(pl.id, l.id) AS location_id, COALESCE(pl.code, l.code) AS location_code,
       SUM(s.qty) AS qty
  FROM {S}.stock s
  JOIN {S}.location l ON l.id = s.location_id
  LEFT JOIN {S}.location pl ON pl.id = l.parent_id
 WHERE s.qty > 0 AND COALESCE(pl.kind, l.kind) IN ('storage', 'pick')
   AND s.item_id IN ({', '.join(f'%({n})s' for n in names)})
 GROUP BY s.item_id, s.warehouse_id, COALESCE(pl.id, l.id), COALESCE(pl.code, l.code)
 ORDER BY s.item_id, SUM(s.qty) DESC, COALESCE(pl.code, l.code)""", names):
                places.setdefault((r.item_id, r.warehouse_id), []).append(
                    {"location_id": r.location_id, "location_code": r.location_code, "qty": str(r.qty)})
    return {"rows": [{**row_out(r), "erp_pending": bool(r.erp_pending),
                      "suggested": places.get((r.item_id, r.warehouse_id), [])[:3]} for r in rows]}


LEAD_ROLES = frozenset(("supervisor", "office"))


def lead(who: Principal = Depends(user)) -> Principal:
    if not who.roles & LEAD_ROLES:
        raise ApiError(403, "forbidden", f"Prehľad vidí iba rola {' alebo '.join(sorted(LEAD_ROLES))}")
    return who


@router.get("/replans", summary="Požiadavky na preplánovanie pre vedúceho: otvorené (najstaršie prvé) alebo všetky")
def replans(request: Request, who: Principal = Depends(lead), warehouse_id: int | None = None,
            status: str = Query("open", pattern="^(open|done|cancelled|all)$"),
            limit: int = Query(200, ge=1, le=MAX)):
    """M1: požiadavka sa spracuje hneď po kroku, inak ju vezme plánovač (wave_tick); otvorená dlhšie znamená
    problém — vedúci ju tu vidí aj s výdajkou, ktorú drží, a spracuje príkazom process_replan."""
    p, where = {"limit": limit}, []
    if warehouse_id is not None:
        where.append("AND r.warehouse_id = %(wh)s")
        p["wh"] = warehouse_id
    if status != "all":
        where.append("AND r.status = %(st)s")
        p["st"] = status
    with request.app.state.db.connect() as c:
        rows = c.all(f"""
SELECT {TOP[c.dialect]} r.id AS request_id, r.warehouse_id, r.reason, r.status, r.location_id, l.code AS location_code,
       r.item_id, i.sku, i.name AS item_name, r.allocation_id, a.order_id, o.erp_doc_no, r.writeoff_qty, r.qty,
       r.count_id, r.created_at, r.done_at
  FROM {S}.replan_request r
  JOIN {S}.location l ON l.id = r.location_id
  JOIN {S}.item i ON i.id = r.item_id
  LEFT JOIN {S}.allocation a ON a.id = r.allocation_id
  LEFT JOIN {S}.outbound_order o ON o.id = a.order_id
 WHERE 1 = 1 {' '.join(where)}
 ORDER BY r.created_at, r.id {LIMIT[c.dialect]}""", p)
    return {"rows": [row_out(r) for r in rows]}


@router.get("/count", summary="Čo spočítať: otvorené kolá inventúry po lokáciách v poradí trasy")
def count(request: Request, who: Principal = Depends(counter), warehouse_id: int | None = None,
          count_id: int | None = None, limit: int = Query(200, ge=1, le=MAX)):
    p, where = {"me": who.user_id, "limit": limit}, []
    if warehouse_id is not None:
        where.append("AND cl.warehouse_id = %(wh)s")
        p["wh"] = warehouse_id
    if count_id is not None:
        where.append("AND cl.count_id = %(cid)s")
        p["cid"] = count_id
    with request.app.state.db.connect() as c:
        rows = c.all(f"""
SELECT {TOP[c.dialect]} cl.id AS count_location_id, cl.count_id, d.kind AS count_kind, d.planned_for, cl.warehouse_id,
       cl.location_id, l.code AS location_code, l.walk_seq, cl.scope, cl.item_id, i.sku, i.name AS item_name,
       cl.status, cl.started_at, cl.counted_by
  FROM {S}.count_location cl
  JOIN {S}.count_doc d ON d.id = cl.count_id
  JOIN {S}.location l ON l.id = cl.location_id
  LEFT JOIN {S}.item i ON i.id = cl.item_id
 WHERE cl.parent_id IS NULL AND cl.status IN ('pending', 'counting') AND d.status IN ('planned', 'counting')
   {' '.join(where)}
 ORDER BY CASE WHEN cl.status = 'counting' AND cl.counted_by = %(me)s THEN 0 ELSE 1 END, {_last('d.planned_for')},
          {_last('l.walk_seq')}, l.code, cl.id {LIMIT[c.dialect]}""", p)
    return {"rows": [row_out(r) for r in rows]}


@router.get("/count/{count_location_id}",
            summary="Kolo inventúry na lokácii: evidované artikle a nálepky a čo už skladník zadal (naslepo, bez stavu)")
def count_round(count_location_id: int, request: Request, who: Principal = Depends(counter)):
    """Z4/Z19: pred ukončením čítačka ukáže evidované, ešte nezadané artikle — bez množstva, aby sa zadala aj nula.
    Kým kolo nezačalo (prvý sken), evidované = to, čo na lokácii a v jej nálepkách leží teraz."""
    with request.app.state.db.connect() as c:
        cl = c.one(f"""
SELECT cl.id AS count_location_id, cl.count_id, cl.parent_id, cl.location_id, l.code AS location_code, cl.status,
       cl.scope, cl.item_id
  FROM {S}.count_location cl JOIN {S}.location l ON l.id = cl.location_id
 WHERE cl.id = %(cl)s""", {"cl": count_location_id})
        if cl is None or cl.parent_id is not None:
            raise ApiError(404, "not_found", f"Kolo inventúry {count_location_id} neexistuje")
        p = {"cl": cl.count_location_id, "loc": cl.location_id}
        scope = ""
        if cl.scope == "item":
            scope, p["i"] = "AND s.item_id = %(i)s", cl.item_id
        if cl.status == "pending":
            rows = c.all(f"""
SELECT DISTINCT s.item_id, i.sku, i.name AS item_name, i.uom,
       CASE WHEN l.id = %(loc)s THEN NULL ELSE l.code END AS tag_code, 0 AS entries, 0 AS qty_counted,
       0 AS needs_recount
  FROM {S}.stock s JOIN {S}.location l ON l.id = s.location_id JOIN {S}.item i ON i.id = s.item_id
 WHERE s.qty > 0 AND (l.id = %(loc)s OR (l.parent_id = %(loc)s AND l.kind = 'tag')) {scope}""", p)
        else:
            rows = c.all(f"""
SELECT e.item_id, i.sku, i.name AS item_name, i.uom,
       CASE WHEN x.parent_id IS NULL THEN NULL ELSE l.code END AS tag_code, e.entries, e.qty_counted, e.needs_recount
  FROM {S}.count_entry e
  JOIN {S}.count_location x ON x.id = e.count_location_id
  JOIN {S}.location l ON l.id = x.location_id
  JOIN {S}.item i ON i.id = e.item_id
 WHERE x.id = %(cl)s OR (x.parent_id = %(cl)s AND x.status <> 'cancelled')""", p)
    entries = sorted(({"item_id": r.item_id, "sku": r.sku, "item_name": r.item_name, "uom": r.uom,
                       "tag_code": r.tag_code, "entered": r.entries > 0,
                       "qty_counted": out(r.qty_counted) if r.entries > 0 else None,
                       "needs_recount": bool(r.needs_recount)} for r in rows),
                     key=lambda e: (e["tag_code"] is not None, e["tag_code"] or "", e["sku"]))
    return {**row_out(cl), "entries": entries}
