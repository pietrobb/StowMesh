"""Nálezy J1–J3 (docs/decisions.md; ôsma code review publikovaného kódu) — regresné testy. Oba dialekty,
kontrolór po module.

J1: neuvoľnená výdajka po novej verzii potvrdila short s vlastným tovarom voľným a späť ho dostala až
    v dorezervovaní po kroku — v tej medzere ho mohla vziať výdajka s nižšou prioritou alebo výdajka vypadla
    z uvoľňovanej vlny. J2: stav preskočil allocated → short → allocated a výsledok v inboxe ostal short.
J3: _near_first pri leaving None a process_replan podľa zastávok výdajky (testy v test_space.py), dlhé číslo
    v chybovej správe H4.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from stowmesh.api.app import _env_number
from tests.test_review_v6 import _clean, _item, _loc, _order, _q, _status
from tests.test_review_v11 import _lines

S = "stowmesh"


def _history(w, order_id):
    return [r.to_status for r in _q(w, f"SELECT to_status FROM {S}.status_history WHERE entity = 'outbound_order' "
                                       "AND entity_id = %(o)s ORDER BY id", o=order_id)]


# ------------------------------------------------------------------ J1, J2: vlastný tovar bez súpera hneď

def test_J1_unreleased_version_keeps_uncontested_goods(world):
    """Neuvoľnená C (priorita 10) drží X na L; ERP nahradí riadok 1 riadkom 3. Výdajka short s nižšou prioritou
    (5) nie je súper — C si tovar ponechá v tej istej transakcii: verzia vráti allocated, v histórii nie je short
    (predtým short a allocated až po dorezervovaní v ďalšej transakcii)."""
    w = world
    iid = _item(w, "V13J1")
    L = _loc(w, "V13J1-01", 10)
    w.received_stock("V13J1", 2, to=L)
    oc, _, _ = _order(w, [("1", "V13J1", 2)], release=False, priority=10)
    low, _, _ = _order(w, [("1", "V13J1", 2)], release=False, priority=5)
    assert _status(w, "outbound_order", low) == "short"
    r = w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2, lines=[("3", "V13J1", 2)])
    assert r["status"] == "allocated" and r["refilled"] == [], r
    assert _lines(w, oc) == {"1": ("cancelled", 0, 0), "3": ("allocated", 2, 0)}
    assert "short" not in _history(w, oc)
    assert _status(w, "outbound_order", low) == "short"
    assert w.stock(L, iid) == (Decimal(2), Decimal(2))
    for oid in (oc, low):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


@pytest.mark.parametrize("rival", ["earlier", "due", "later"])
def test_J1_equal_priority_rival_ranks_like_refill(world, rival):
    """Výdajka short s rovnakou prioritou je súper, ak by ju dorezervovanie obslúžilo skôr: založená pred C
    (nižšie id), alebo s termínom, keď C termín nemá — vtedy tovar dostane ona a C ostane short (H1). Založená po C
    bez termínu súperom nie je — C si tovar ponechá."""
    w = world
    code = f"V13J1{rival.upper()}"
    _item(w, code)
    L = _loc(w, f"{code}-01", 10)
    head = {"due_at": datetime.now(timezone.utc) + timedelta(hours=4)} if rival == "due" else {}
    doc = w.next_doc("V13R")
    if rival == "earlier":                   # súper má nižšie id, rezervuje sa až po C
        other = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc,
                     erp_doc_no=doc, lines=[("1", code, 2)], priority=20)["order_id"]
    w.received_stock(code, 2, to=L)
    oc, _, _ = _order(w, [("1", code, 2)], release=False, priority=20)
    if rival == "earlier":
        w.do("allocate", order_id=other)
    else:
        other, _, _ = _order(w, [("1", code, 2)], release=False, priority=20, **head)
    assert _status(w, "outbound_order", other) == "short"
    r = w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2, lines=[("3", code, 2)])
    won = rival != "later"
    assert r["status"] == ("short" if won else "allocated"), r
    assert _status(w, "outbound_order", other) == ("allocated" if won else "short")
    assert _lines(w, oc)["3"] == (("short", 0, 0) if won else ("allocated", 2, 0))
    for oid in (oc, other):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_J1_own_replan_is_not_rival(world):
    """Požiadavka na preplánovanie cudzej rezervácie artikla je súper (test_review_v12 H1); otvorená požiadavka
    vlastnej rezervácie C súperom nie je — nový riadok 3 dostane tovar, ktorý C pustila z riadku 1."""
    from tests.test_review_v10 import _alloc, _replan
    w = world
    iid = _item(w, "V13J1O")
    L = _loc(w, "V13J1O-01", 10)
    w.received_stock("V13J1O", 4, to=L)
    oc, (l1, l2), _ = _order(w, [("1", "V13J1O", 2), ("2", "V13J1O", 2)], release=False, priority=10)
    rid = _replan(w, L, iid, _alloc(w, l2), "expired")
    r = w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2,
             lines=[("2", "V13J1O", 2), ("3", "V13J1O", 2)])
    assert r["status"] == "allocated", r
    assert "short" not in _history(w, oc)
    assert _lines(w, oc)["3"] == ("allocated", 2, 0)
    w.do("cancel_order", order_id=oc, reason="koniec testu")
    assert _status(w, "replan_request", rid) in ("cancelled", "done")
    _clean(w)


# ------------------------------------------------------------------ J3: chybová správa H4

def test_J3_long_number_shortened_in_error(monkeypatch):
    tiny = "0." + "0" * 400 + "1"
    monkeypatch.setenv("STOWMESH_TICK_SECONDS", tiny)
    with pytest.raises(ValueError) as e:
        _env_number("STOWMESH_TICK_SECONDS", None, 0, upper=86400, least=1)
    msg = str(e.value)
    assert "príliš malé" in msg and "(403 znakov)" in msg and len(msg) < 120, msg
    monkeypatch.setenv("STOWMESH_TICK_SECONDS", "1e3")
    with pytest.raises(ValueError, match=r"= '1e3': musí byť číslo"):
        _env_number("STOWMESH_TICK_SECONDS", None, 0, upper=86400, least=1)
