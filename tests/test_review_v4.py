"""Nálezy recenzie v4c — po úprave v4 regresné testy (Z20, Z21, Z33)."""
from stowmesh.domain import _insert

S = "stowmesh"


def _loc(w, code):
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        return _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code=code, kind="storage"))


def _stock_id(w, loc, item):
    with w.db.connect() as c:
        return c.scalar(f"SELECT id FROM {S}.stock WHERE location_id = %(l)s AND item_id = %(i)s AND qty > 0",
                        {"l": loc, "i": item})


def test_N13_count_surplus_on_held_stock_stays_held(world):
    """Z21 (N13): prebytok preberá blokovanie zásoby artikla na lokácii."""
    w = world
    loc = _loc(w, "N13-01")
    w.received_stock("Y200", 5, to=loc, hold="QC")
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=6)
    w.do("finish_location", count_id=cid, location_id=loc)
    with w.db.connect() as c:
        rows = c.all(f"SELECT hold_code, SUM(qty) AS qty FROM {S}.stock WHERE location_id = %(l)s AND qty > 0 "
                     "GROUP BY hold_code", {"l": loc})
    assert [(r.hold_code, r.qty) for r in rows] == [("QC", 6)]


def _recount_cycle(w, loc, physical):
    """Spoločný koniec: rozdiel sa neuplatní, kým sa artikel neprepočíta celý (Z20)."""
    with w.db.connect() as c:
        cid = c.scalar(f"SELECT MAX(count_id) FROM {S}.count_location WHERE location_id = %(l)s", {"l": loc})
    return cid


def test_N1_typo_fix_after_movement_requires_recount(world):
    """Oprava preklepu po pohybe: systém nevie, ktoré čísla platia -> prepočet celého artikla, nič fiktívne."""
    w = world
    loc, other = _loc(w, "N1-01"), _loc(w, "N1-02")
    w.received_stock("Y200", 6, to=loc)
    sid = _stock_id(w, loc, w.y)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=60)   # preklep (napočítal 6)
    w.do("putaway", stock_id=sid, to_location_id=other, qty=2)               # odnesú 2 -> fyzicky 4
    r = w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=6, mode="set")
    assert r["needs_recount"] is True
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=4, mode="recount")
    res = w.do("finish_location", count_id=cid, location_id=loc)
    assert res["status"] == "done" and res["changes"] == []
    assert w.stock(loc, w.y)[0] == 4


def test_N1b_add_after_movement_requires_recount(world):
    w = world
    loc, other = _loc(w, "N1B-01"), _loc(w, "N1B-02")
    w.received_stock("Y200", 10, to=loc)
    sid = _stock_id(w, loc, w.y)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=5)
    w.do("putaway", stock_id=sid, to_location_id=other, qty=3)
    assert w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=4, mode="add")["needs_recount"]
    res = w.do("finish_location", count_id=cid, location_id=loc)              # bez prepočtu = nezadaný (Z4)
    assert res["status"] == "incomplete" and res["changes"] == []
    assert w.stock(loc, w.y)[0] == 7


def test_R2_two_boxes_pick_from_counted_box(world):
    """Dve krabice po 5, z prvej (spočítanej) odíde 1, potom 'pripočítať 5' -> prepočet, systém 9 bez fikcie."""
    w = world
    loc, other = _loc(w, "R2-01"), _loc(w, "R2-02")
    w.received_stock("Y200", 10, to=loc)
    sid = _stock_id(w, loc, w.y)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=5)
    w.do("putaway", stock_id=sid, to_location_id=other, qty=1)
    assert w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=5, mode="add")["needs_recount"]
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=9, mode="recount")
    res = w.do("finish_location", count_id=cid, location_id=loc)
    assert res["changes"] == [] and w.stock(loc, w.y)[0] == 9
