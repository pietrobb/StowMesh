"""Nálezy X1–X3 (docs/decisions.md; deviata code review publikovaného kódu) — regresné testy. Oba dialekty,
kontrolór po module.

X1: plán novej verzie neuvoľnenej výdajky vynechal uvoľňovaný tovar artikla so súperom, ale rezervácia čítala
    voľný stav až po uvoľnení — riadok zásoby, na ktorom už ležal voľný tovar, bol kandidátom a výdajka si vzala
    späť všetko (H1 obídené, súper ostal natrvalo s mankom).
X2: súperovi sa prenechal celý uvoľňovaný tovar artikla, aj keď mu chýbal 1 ks — zvyšok bol voľný pre hocikoho.
X3: súperom bola každá požiadavka na preplánovanie, aj požiadavka výdajky s nižším poradím.
"""
from decimal import Decimal

from tests.test_review_v6 import _clean, _item, _loc, _open_allocs, _order, _status
from tests.test_review_v10 import _alloc, _replan
from tests.test_review_v11 import _lines
from tests.test_review_v13 import _history


def test_X1_free_goods_on_row_do_not_bypass_rival(world):
    """Uvoľnená A (priorita 50) stratila tovar na L (požiadavka expired). Neuvoľnená C (priorita 5) drží 2 ks na M,
    kde leží ešte 1 ks voľný; ERP jej nahradí riadok 1 riadkom 3. C smie vziať 3 − 2 = 1 ks: A dostane 2 ks na M
    bez manka, C sa dorezervuje tovarom na L, ktorý A pustila (predtým si C na M vzala späť obidva kusy, A dostala
    1 ks a ostala natrvalo s mankom 1)."""
    w = world
    iid = _item(w, "V14X1")
    L, M = _loc(w, "V14X1-01", 10), _loc(w, "V14X1-02", 20)
    w.received_stock("V14X1", 2, to=L)
    oa, (la,), _ = _order(w, [("1", "V14X1", 2)], priority=50)
    w.received_stock("V14X1", 3, to=M)
    oc, _, _ = _order(w, [("1", "V14X1", 2)], release=False, priority=5)
    assert w.stock(M, iid) == (Decimal(3), Decimal(2))
    _replan(w, L, iid, _alloc(w, la), "expired")
    w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2, lines=[("3", "V14X1", 2)])
    assert _lines(w, oa)["1"] == ("allocated", 2, 0)
    assert {x.location_id for x in _open_allocs(w, la)} == {M} and sum(x.rest for x in _open_allocs(w, la)) == 2
    assert _lines(w, oc) == {"1": ("cancelled", 0, 0), "3": ("allocated", 2, 0)}
    assert w.stock(M, iid) == (Decimal(3), Decimal(3)) and w.stock(L, iid) == (Decimal(2), Decimal(1))
    for oid in (oa, oc):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_X2_rival_gets_only_what_it_needs(world, monkeypatch):
    """Neuvoľnená C (priorita 10) drží 10 ks; výdajke short s prioritou 90 chýba 1 ks. Nová verzia C (riadok 1 →
    riadok 3) si v tej istej transakcii ponechá 9 ks a voľný nechá iba 1 ks pre súpera (predtým pustila všetkých
    10 a do dorezervovania po kroku si ich mohol vziať ktokoľvek). Dorezervovanie po kroku je tu vypnuté."""
    import stowmesh.domain
    w = world
    iid = _item(w, "V14X2")
    L = _loc(w, "V14X2-01", 10)
    w.received_stock("V14X2", 10, to=L)
    oc, _, _ = _order(w, [("1", "V14X2", 10)], release=False, priority=10)
    high, _, _ = _order(w, [("1", "V14X2", 1)], release=False, priority=90)
    assert _status(w, "outbound_order", high) == "short"
    with monkeypatch.context() as m:
        m.setattr(stowmesh.domain, "refill_items", lambda *a, **k: [])
        r = w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2, lines=[("3", "V14X2", 10)])
    assert r["status"] == "short", r
    assert _lines(w, oc) == {"1": ("cancelled", 0, 0), "3": ("short", 9, 0)}
    assert w.stock(L, iid) == (Decimal(10), Decimal(9))
    assert w.do("allocate", order_id=high)["status"] == "allocated"
    for oid in (oc, high):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_X3_lower_ranked_replan_is_not_rival(world):
    """Uvoľnená A (priorita 1) stratila tovar na L (požiadavka expired). Neuvoľnená C (priorita 50) drží X na M
    a ERP jej nahradí riadok 1 riadkom 3. Požiadavka výdajky s nižším poradím nie je súper — C si M ponechá
    v tej istej transakcii a stav nepreskočí na short (predtým M pustila a dostala ju A)."""
    w = world
    iid = _item(w, "V14X3")
    L, M = _loc(w, "V14X3-01", 10), _loc(w, "V14X3-02", 20)
    w.received_stock("V14X3", 2, to=L)
    oa, (la,), _ = _order(w, [("1", "V14X3", 2)], priority=1)
    w.received_stock("V14X3", 2, to=M)
    oc, _, _ = _order(w, [("1", "V14X3", 2)], release=False, priority=50)
    rid = _replan(w, L, iid, _alloc(w, la), "expired")
    r = w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2, lines=[("3", "V14X3", 2)])
    assert r["status"] == "allocated", r
    assert "short" not in _history(w, oc)
    assert _lines(w, oc) == {"1": ("cancelled", 0, 0), "3": ("allocated", 2, 0)}
    assert w.stock(M, iid) == (Decimal(2), Decimal(2))
    assert [x.location_id for x in _open_allocs(w, la)] == [L] and _status(w, "replan_request", rid) == "open"
    for oid in (oa, oc):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)
