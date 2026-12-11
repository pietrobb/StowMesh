"""Nálezy A1–A2 (docs/decisions.md; desiata code review publikovaného kódu) — regresné testy. Oba dialekty,
kontrolór po module.

A1: po X3 bola požiadavka na preplánovanie súperom iba pri výdajke s vyšším poradím, dorezervovanie ju však
    spracuje prvú bez ohľadu na poradie (Q1) — neuvoľnená výdajka s vyšším poradím vzala tovar uvoľnenej výdajke
    a tá ostala natrvalo s mankom.
A2: inventúrne manko (count_shortage) nemá rezerváciu, súperom nebolo nikdy — výdajka si nechala tovar a odpis
    potom vzal tovar uvoľnenej výdajke, ktorá ostala s mankom.
"""
from decimal import Decimal

from tests.test_review_v6 import _clean, _item, _loc, _open_allocs, _order, _q, _status
from tests.test_review_v10 import _alloc, _replan
from tests.test_review_v11 import _lines

S = "stowmesh"


def test_A1_lower_ranked_replan_is_rival(world):
    """Uvoľnená A (priorita 50) stratila tovar na L (požiadavka expired). Neuvoľnená C (priorita 90) drží 2 ks
    na M a ERP jej nahradí riadok 1 riadkom 3. Dorezervovanie spracuje požiadavku A pred výdajkami short, preto
    je A súper: M dostane A, C sa dorezervuje tovarom na L, ktorý A pustila (predtým si C nechala M a A ostala
    natrvalo s mankom 2)."""
    w = world
    iid = _item(w, "V15A1")
    L, M = _loc(w, "V15A1-01", 10), _loc(w, "V15A1-02", 20)
    w.received_stock("V15A1", 2, to=L)
    oa, (la,), _ = _order(w, [("1", "V15A1", 2)], priority=50)
    w.received_stock("V15A1", 2, to=M)
    oc, _, _ = _order(w, [("1", "V15A1", 2)], release=False, priority=90)
    rid = _replan(w, L, iid, _alloc(w, la), "expired")
    w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2, lines=[("3", "V15A1", 2)])
    assert _status(w, "replan_request", rid) == "done"
    assert _lines(w, oa)["1"] == ("allocated", 2, 0)
    assert [(x.location_id, x.rest) for x in _open_allocs(w, la)] == [(M, 2)]
    assert _lines(w, oc) == {"1": ("cancelled", 0, 0), "3": ("allocated", 2, 0)}
    assert w.stock(L, iid) == (Decimal(2), Decimal(2)) and w.stock(M, iid) == (Decimal(2), Decimal(2))
    for oid in (oa, oc):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_A2_count_shortage_is_rival(world):
    """Uvoľnená A (priorita 50) má 2 ks na L, inventúra tam napočíta 0 — odpis 2 ks čaká. Neuvoľnená C
    (priorita 90) drží 2 ks na M a ERP jej nahradí riadok 1 riadkom 3. Odpis vezme rezerváciu A, ktorej voľný
    tovar na L nepokryje — manko je súper: M dostane A, C ostane short (predtým si C nechala M, odpis potom zrušil
    rezerváciu A a A ostala natrvalo s mankom 2)."""
    w = world
    iid = _item(w, "V15A2")
    L, M = _loc(w, "V15A2-01", 10), _loc(w, "V15A2-02", 20)
    w.received_stock("V15A2", 2, to=L)
    oa, (la,), _ = _order(w, [("1", "V15A2", 2)], priority=50)
    w.received_stock("V15A2", 2, to=M)
    oc, _, _ = _order(w, [("1", "V15A2", 2)], release=False, priority=90)
    with w.deferred_replans():
        cid = w.do("create_count", warehouse_id=w.wh, location_ids=[L])["count_id"]
        w.do("count_scan", count_id=cid, location_id=L, item_id=iid, qty=0)
        w.do("finish_location", count_id=cid, location_id=L)
    rid = _q(w, f"SELECT id FROM {S}.replan_request WHERE status = 'open' AND reason = 'count_shortage' "
                "AND location_id = %(l)s", l=L)[0].id
    r = w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2, lines=[("3", "V15A2", 2)])
    assert r["status"] == "short", r
    assert _status(w, "replan_request", rid) == "done"
    assert _lines(w, oa)["1"] == ("allocated", 2, 0)
    assert [(x.location_id, x.rest) for x in _open_allocs(w, la)] == [(M, 2)]
    assert _lines(w, oc) == {"1": ("cancelled", 0, 0), "3": ("short", 0, 0)}
    assert w.stock(L, iid) == (Decimal(0), Decimal(0)) and w.stock(M, iid) == (Decimal(2), Decimal(2))
    for oid in (oa, oc):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_A2_count_shortage_covered_by_free_is_no_rival(world):
    """Odpis, ktorý pokryje voľný tovar na jeho lokácii, súperom nie je: na L leží 1 ks voľný a inventúra napočíta
    0 (odpis 1 ks). Neuvoľnená C drží 2 ks na M — nová verzia si ich ponechá v tej istej transakcii (J1)."""
    w = world
    iid = _item(w, "V15A2F")
    L, M = _loc(w, "V15A2F-01", 10), _loc(w, "V15A2F-02", 20)
    w.received_stock("V15A2F", 2, to=M)
    oc, _, _ = _order(w, [("1", "V15A2F", 2)], release=False, priority=90)
    w.received_stock("V15A2F", 1, to=L)
    with w.deferred_replans():
        cid = w.do("create_count", warehouse_id=w.wh, location_ids=[L])["count_id"]
        w.do("count_scan", count_id=cid, location_id=L, item_id=iid, qty=0)
        w.do("finish_location", count_id=cid, location_id=L)
        r = w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2, lines=[("3", "V15A2F", 2)])
    assert r["status"] == "allocated", r
    assert _lines(w, oc) == {"1": ("cancelled", 0, 0), "3": ("allocated", 2, 0)}
    assert w.stock(M, iid) == (Decimal(2), Decimal(2))
    w.do("cancel_order", order_id=oc, reason="koniec testu")
    _clean(w)
