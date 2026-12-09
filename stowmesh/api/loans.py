"""Čítanie výdajov bez dokladu (Z63) a výpožičiek (Z64) cez HTTP: dôvody výdaja, výdaje s riadkami, držitelia,
výpožičky (u koho čo je, po termíne, história podľa držiteľa a artikla).

Pravidlá ako v reads.py. Token adaptéra ERP tieto čítania nesmie — výdaj dostane ako správu stock.issued,
výpožičky a držiteľov nevidí vôbec. Osobné údaje (M13): držiteľov a výpožičky vidí iba požičiavanie, kancelária
a vedúci; ostatným skladovým rolám výdaj neukáže, kto ho urobil a komu išiel.
"""
from datetime import date

from fastapi import APIRouter, Depends, Query, Request

from ..core import S, normalize_code
from .auth import Principal, staff, user
from .errors import ApiError
from .documents import _filters, _not_found
from .reads import MAX_LIMIT, page, row_out

router = APIRouter(prefix="/v1", tags=["čítanie"], dependencies=[Depends(staff)])
PEOPLE_ROLES = frozenset(("lender", "office", "supervisor"))
ISSUE_HIDDEN = ("created_by", "created_by_name", "recipient")


def loan_reader(who: Principal = Depends(user)) -> Principal:
    if not who.roles & PEOPLE_ROLES:
        raise ApiError(403, "forbidden", f"Výpožičky vidí iba rola {' alebo '.join(sorted(PEOPLE_ROLES))}")
    return who


def _issue_out(r, who):
    out = row_out(r)
    if not who.roles & PEOPLE_ROLES:
        for k in ISSUE_HIDDEN:
            out.pop(k, None)
    return out


@router.get("/issue-reasons", summary="Dôvody výdaja bez dokladu")
def issue_reasons(request: Request):
    with request.app.state.db.connect() as c:
        rows = c.all(f"SELECT code, name FROM {S}.issue_reason ORDER BY code")
    return {"rows": [row_out(r) for r in rows]}


# ------------------------------------------------------------------ výdaje

ISSUE = """i.id AS issue_id, i.issue_no, i.warehouse_id, i.reason_code, r.name AS reason_name, i.owner_id,
       i.erp_system_id, i.recipient, i.note, i.loan_id, i.created_by, u.display_name AS created_by_name,
       i.created_at"""
ISSUE_FROM = f"""FROM {S}.stock_issue i JOIN {S}.issue_reason r ON r.code = i.reason_code
  JOIN {S}.app_user u ON u.id = i.created_by"""


@router.get("/issues", summary="Výdaje bez dokladu (filtre: sklad, dôvod, výpožička), najnovšie nakoniec")
def issues(request: Request, who: Principal = Depends(user), warehouse_id: int | None = None,
           reason_code: list[str] = Query([], description="Jeden alebo viac dôvodov"),
           loan_id: int | None = None, after_id: int = 0, limit: int = Query(100, ge=1, le=MAX_LIMIT)):
    p = {"after": after_id}
    where = ["i.id > %(after)s"] + _filters(p, i__warehouse_id=warehouse_id, i__reason_code=reason_code,
                                            i__loan_id=loan_id)
    with request.app.state.db.connect() as c:
        rows, nxt = page(c, ISSUE, f"{ISSUE_FROM} WHERE {' AND '.join(where)}", p,
                         order="i.id", last="issue_id", limit=limit)
    return {"rows": [_issue_out(r, who) for r in rows], "next_after_id": nxt}


@router.get("/issues/{issue_id}", summary="Výdaj s riadkami (lokácia, artikel, dávka, počet, blokovanie)")
def issue(issue_id: int, request: Request, who: Principal = Depends(user)):
    p = {"i": issue_id}
    with request.app.state.db.connect() as c:
        head = c.one(f"SELECT {ISSUE} {ISSUE_FROM} WHERE i.id = %(i)s", p)
        if head is None:
            raise _not_found("Výdaj", issue_id)
        lines = c.all(f"""
SELECT m.id AS movement_id, m.from_location_id AS location_id, l.code AS location_code, m.item_id, it.sku,
       it.name AS item_name, it.uom, m.lot_id, m.from_hold AS hold_code, m.qty
  FROM {S}.stock_movement m JOIN {S}.location l ON l.id = m.from_location_id JOIN {S}.item it ON it.id = m.item_id
 WHERE m.issue_id = %(i)s ORDER BY m.id""", p)
    return {**_issue_out(head, who), "lines": [row_out(r) for r in lines]}


# ------------------------------------------------------------------ držitelia a výpožičky

BORROWER = """b.id AS borrower_id, b.ident, b.name, b.user_id, b.note, b.is_active,
       COALESCE(o.open_loans, 0) AS open_loans, COALESCE(o.overdue_loans, 0) AS overdue_loans"""
BORROWER_FROM = f"""FROM {S}.borrower b
  LEFT JOIN (SELECT borrower_id, COUNT(*) AS open_loans,
                    SUM(CASE WHEN due_on < %(today)s THEN 1 ELSE 0 END) AS overdue_loans
               FROM {S}.loan WHERE status = 'open' GROUP BY borrower_id) o ON o.borrower_id = b.id"""


@router.get("/borrowers", summary="Držitelia výpožičiek (aj podľa identifikátora) s počtom nevrátených")
def borrowers(request: Request, _: Principal = Depends(loan_reader), ident: str | None = Query(None, description="Identifikátor (sken karty)"),
              active: bool | None = None, user_id: int | None = None,
              after_id: int = 0, limit: int = Query(100, ge=1, le=MAX_LIMIT)):
    p = {"after": after_id, "today": date.today()}
    where = ["b.id > %(after)s"] + _filters(p, b__ident=normalize_code(ident) if ident is not None else None,
                                            b__user_id=user_id)
    if active is not None:
        where.append("b.is_active = %(active)s")
        p["active"] = active
    with request.app.state.db.connect() as c:
        rows, nxt = page(c, BORROWER, f"{BORROWER_FROM} WHERE {' AND '.join(where)}", p,
                         order="b.id", last="borrower_id", limit=limit)
    return {"rows": [row_out(r) for r in rows], "next_after_id": nxt}


LOAN = """n.id AS loan_id, n.loan_no, n.warehouse_id, n.status, n.borrower_id, b.ident, b.name AS borrower_name,
       n.item_id, it.sku, it.name AS item_name, it.uom, n.qty, n.returned_qty, n.lost_qty,
       n.qty - n.returned_qty - n.lost_qty AS outstanding_qty, n.from_location_id, l.code AS from_location_code,
       n.due_on, CASE WHEN n.status = 'open' AND n.due_on < %(today)s THEN 1 ELSE 0 END AS overdue, n.note,
       n.created_by, u.display_name AS created_by_name, n.created_at, n.closed_at"""
LOAN_FROM = f"""FROM {S}.loan n JOIN {S}.borrower b ON b.id = n.borrower_id JOIN {S}.item it ON it.id = n.item_id
  JOIN {S}.location l ON l.id = n.from_location_id JOIN {S}.app_user u ON u.id = n.created_by"""


def _loan_out(r):
    return {**row_out(r), "overdue": bool(r.overdue)}


@router.get("/loans", summary="Výpožičky (filtre: stav, po termíne, držiteľ, artikel, sklad)")
def loans(request: Request, _: Principal = Depends(loan_reader), warehouse_id: int | None = None,
          status: list[str] = Query([], description="open, closed"),
          overdue: bool = Query(False, description="Iba otvorené po termíne vrátenia"),
          borrower_id: int | None = None, ident: str | None = Query(None, description="Identifikátor držiteľa"),
          item_id: int | None = None, after_id: int = 0, limit: int = Query(100, ge=1, le=MAX_LIMIT)):
    p = {"after": after_id, "today": date.today()}
    where = ["n.id > %(after)s"] + _filters(p, n__warehouse_id=warehouse_id, n__status=status,
                                            n__borrower_id=borrower_id, n__item_id=item_id,
                                            b__ident=normalize_code(ident) if ident is not None else None)
    if overdue:
        where.append("n.status = 'open' AND n.due_on < %(today)s")
    with request.app.state.db.connect() as c:
        rows, nxt = page(c, LOAN, f"{LOAN_FROM} WHERE {' AND '.join(where)}", p,
                         order="n.id", last="loan_id", limit=limit)
    return {"rows": [_loan_out(r) for r in rows], "next_after_id": nxt}


@router.get("/loans/{loan_id}", summary="Výpožička s pohybmi (požičanie, vrátenia, strata)")
def loan(loan_id: int, request: Request, _: Principal = Depends(loan_reader)):
    p = {"n": loan_id, "today": date.today()}
    with request.app.state.db.connect() as c:
        head = c.one(f"SELECT {LOAN} {LOAN_FROM} WHERE n.id = %(n)s", p)
        if head is None:
            raise _not_found("Výpožička", loan_id)
        moves = c.all(f"""
SELECT m.id AS movement_id, m.occurred_at, m.kind, m.qty, m.lot_id, m.from_location_id, m.to_location_id,
       m.to_hold AS hold_code, m.issue_id, m.user_id, u.display_name AS user_name
  FROM {S}.stock_movement m JOIN {S}.app_user u ON u.id = m.user_id
 WHERE m.loan_id = %(n)s ORDER BY m.id""", p)
    return {**_loan_out(head), "movements": [row_out(r) for r in moves]}
