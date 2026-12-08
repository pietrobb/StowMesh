"""Úlohy vychystania (recenzia v4f bod 4.1): stabilné ID práce pre čítačku. Úloha = riadok výdajky; prežije
„Nenašiel som“ a preplánovanie, uzavrie sa po vychystaní, zrušení alebo nedodaní. Oba dialekty, kontrolór po module."""
import uuid

import pytest

from stowmesh.db import DatabaseError
from stowmesh.domain import DomainError, _insert

S = "stowmesh"


def _item(w, code):
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        iid = _insert(c, "item", dict(owner_id=owner, sku=code, name=code))
        _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code=code, item_id=iid),
                returning=False)
    return iid


def _loc(w, code, walk):
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        return _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code=code, kind="storage", walk_seq=walk))


def _order(w, lines, release=True):
    doc = w.next_doc("OT")
    o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=lines)
    w.do("allocate", order_id=o["order_id"])
    if release:
        w.do("release", order_id=o["order_id"])
    pid = w.do("open_parcel", order_id=o["order_id"], sscc=f"66{uuid.uuid4().int % 10**16:016d}")["parcel_id"] \
        if release else None
    return o["order_id"], [ln["line_id"] for ln in o["lines"]], pid


def _tasks(w, line_id):
    with w.db.connect() as c:
        return c.all(f"SELECT id, status, qty_done, cancel_reason, assigned_to, later_at FROM {S}.task "
                     "WHERE outbound_line_id = %(l)s ORDER BY id", {"l": line_id})


def _task_allocs(w, task_id):
    with w.db.connect() as c:
        return c.all(f"SELECT a.id, a.status, s.location_id FROM {S}.allocation a JOIN {S}.stock s "
                     "ON s.id = a.stock_id WHERE a.task_id = %(t)s ORDER BY a.id", {"t": task_id})


def test_one_task_per_line_route_order_and_closing(world):
    w = world
    _item(w, "T1"), _item(w, "T2")
    l1, l2 = _loc(w, "TA-10", 10), _loc(w, "TA-20", 20)
    w.received_stock("T1", 3, to=l2)                        # príjem na neskoršie miesto trasy ako prvý
    w.received_stock("T1", 3, to=l1)
    w.received_stock("T2", 1, to=l1)
    oid, (ln1, ln2), pid = _order(w, [("1", "T1", 5), ("2", "T2", 1)])

    (t1,), (t2,) = _tasks(w, ln1), _tasks(w, ln2)
    assert t1.id != t2.id and (t1.status, t2.status) == ("open", "open")
    assert {a.location_id for a in _task_allocs(w, t1.id)} == {l1, l2}     # jedna úloha, dve miesta

    r = w.do("pick", task_id=t1.id, qty=3, parcel_id=pid)                  # bez skenu: prvé miesto trasy
    assert r["allocation_id"] in [a.id for a in _task_allocs(w, t1.id) if a.location_id == l1]
    assert (r["task_id"], r["task_status"], r["task_done"], r["task_left"]) == (t1.id, "in_progress", "3", "2")
    (t,) = _tasks(w, ln1)
    assert t.assigned_to == w.worker

    r = w.do("pick", task_id=t1.id, qty=2, parcel_id=pid, location_id=l2)
    assert (r["task_status"], r["task_done"], r["task_left"]) == ("done", "5", "0")
    with pytest.raises(DomainError) as e:
        w.do("pick", task_id=t1.id, qty=1, parcel_id=pid)
    assert e.value.code == "task_closed" and e.value.data == {"task_id": t1.id, "status": "done"}
    assert w.do("pick", task_id=t2.id, qty=1, parcel_id=pid)["order_status"] == "picked"
    with pytest.raises(DomainError) as e:
        w.do("pick", task_id=999999, qty=1, parcel_id=pid)
    assert e.value.code == "not_found"


def test_task_survives_not_found_and_replan(world):
    """„Nenašiel som“ presunie rezerváciu inam — čítačka pokračuje s tým istým ID úlohy."""
    w = world
    _item(w, "T3")
    l3, l4 = _loc(w, "TB-30", 30), _loc(w, "TB-40", 40)
    w.received_stock("T3", 2, to=l3)
    w.received_stock("T3", 5, to=l4)
    oid, (ln,), pid = _order(w, [("1", "T3", 2)])
    (t,) = _tasks(w, ln)
    assert [a.location_id for a in _task_allocs(w, t.id)] == [l3]

    r = w.do("pick_short", task_id=t.id, reason="not_found")
    assert (r["task_id"], r["task_status"], r["task_left"], r["reallocated"]) == (t.id, "open", "2", "2")
    assert [a.location_id for a in _task_allocs(w, t.id) if a.status == "open"] == [l4]

    r = w.do("pick", task_id=t.id, qty=2, parcel_id=pid, location_id=l4)
    assert (r["task_status"], r["order_status"]) == ("done", "picked")
    assert [x.id for x in _tasks(w, ln)] == [t.id]                         # stále jediná úloha riadka


def test_not_found_everywhere_cancels_task(world):
    w = world
    _item(w, "T6")
    l6 = _loc(w, "TC-60", 60)
    w.received_stock("T6", 2, to=l6)
    oid, (ln,), pid = _order(w, [("1", "T6", 2)])
    (t,) = _tasks(w, ln)
    r = w.do("pick_short", task_id=t.id, reason="not_found")
    assert (r["task_status"], r["short"], r["line_status"]) == ("cancelled", "2", "short")
    (t,) = _tasks(w, ln)
    assert t.cancel_reason == "riadok short"


def test_cancel_and_new_version_close_tasks(world):
    w = world
    _item(w, "T4"), _item(w, "T5")
    l5, back = _loc(w, "TD-50", 50), _loc(w, "TD-51", 51)
    w.received_stock("T4", 3, to=l5)
    w.received_stock("T5", 3, to=l5)
    oid, (ln4, ln5), pid = _order(w, [("1", "T4", 2), ("2", "T5", 1)])
    (t4,), (t5,) = _tasks(w, ln4), _tasks(w, ln5)
    w.do("pick", task_id=t4.id, qty=1, parcel_id=pid)

    res = w.do("change_outbound_order", order_id=oid, erp_version=2, lines=[("1", "T4", 2)])
    assert res["removed"] == 1
    (t5,) = _tasks(w, ln5)
    assert (t5.status, t5.cancel_reason) == ("cancelled", "verzia 2")

    res = w.do("cancel_order", order_id=oid, reason="storno")
    assert res["status"] == "cancel_pending"
    (t4,) = _tasks(w, ln4)
    assert (t4.status, t4.qty_done) == ("done", 1)                         # čo sa vychystalo, ostáva v histórii
    w.do("unpick", parcel_id=pid, item_id=c_item(w, "T4"), qty=1, location_id=back)


def c_item(w, code):
    with w.db.connect() as c:
        return c.scalar(f"SELECT id FROM {S}.item WHERE sku = %(s)s", {"s": code})


def test_later_puts_task_at_end(world):
    w = world
    _item(w, "T7")
    l7 = _loc(w, "TE-70", 70)
    w.received_stock("T7", 2, to=l7)
    oid, (ln,), pid = _order(w, [("1", "T7", 1)])
    (t,) = _tasks(w, ln)
    assert t.later_at is None
    r = w.do("pick_later", task_id=t.id)
    assert (r["task_id"], r["later_by"]) == (t.id, 1)
    (t,) = _tasks(w, ln)
    assert t.later_at is not None and t.status == "open"
    w.do("pick", task_id=t.id, qty=1, parcel_id=pid)


def test_database_guards_live_task_per_line(world):
    w = world
    _item(w, "T8")
    l8 = _loc(w, "TF-80", 80)
    w.received_stock("T8", 2, to=l8)
    oid, (ln,), _ = _order(w, [("1", "T8", 1)], release=False)
    item = c_item(w, "T8")
    with pytest.raises(DatabaseError):                                     # druhá živá úloha toho istého riadka
        with w.db.begin() as c:
            _insert(c, "task", dict(warehouse_id=w.wh, kind="pick", item_id=item, outbound_order_id=oid,
                                    outbound_line_id=ln))
    with pytest.raises(DatabaseError):                                     # úloha vychystania bez riadka
        with w.db.begin() as c:
            _insert(c, "task", dict(warehouse_id=w.wh, kind="pick", item_id=item, outbound_order_id=oid))
    w.do("cancel_order", order_id=oid, reason="koniec testu")
    (t,) = _tasks(w, ln)
    assert (t.status, t.cancel_reason) == ("cancelled", "order_cancelled")
