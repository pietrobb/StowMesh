"""Dorezervovanie (docs/behaviour.md 3.3): výdajka, ktorej chýbal tovar (short), sa pri novej použiteľnej zásobe sama dorezervuje —
po potvrdení príjmu z ERP, po zaskladnení z príjmovej zóny a po vrátení tovaru na lokáciu. Poradie priorita, termín."""
from datetime import datetime, timedelta, timezone

from tests.conftest import S
from tests.test_fefo import _allocs, _item, _order


def _short(w, code, qty, priority=50, due=None):
    oid = _order(w, code, qty)
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.outbound_order SET priority = %(p)s, due_at = %(d)s WHERE id = %(o)s",
                  {"p": priority, "d": due, "o": oid})
    assert w.do("allocate", order_id=oid)["status"] == "short"
    return oid


def _status(w, oid):
    with w.db.connect() as c:
        return c.scalar(f"SELECT status FROM {S}.outbound_order WHERE id = %(o)s", {"o": oid})


def _inbound(w, code, qty, location_id):
    doc = w.next_doc("PRI")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", code, qty)])
    r = w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=qty, location_id=location_id)
    part = w.do("close_receipt_part", order_id=o["order_id"])["part_id"]
    return r["stock_id"], part


def test_ack_refills_short_order(world):
    w = world
    code, item = _item(w)
    oid = _short(w, code, 3)
    stock_id, part = _inbound(w, code, 5, w.a1)           # priamo na lokáciu vychystávania
    assert _status(w, oid) == "short"                     # nepotvrdená dávka sa ešte nerezervuje (Z35)
    res = w.do("ack_receipt_part", part_id=part)
    assert res["refilled"] == [{"order_id": oid, "status": "allocated"}]
    assert sum(a.qty for a in _allocs(w, oid)) == 3
    assert w.stock(w.a1, item) == (5, 3)


def test_putaway_refills_by_priority_then_due(world):
    w = world
    code, item = _item(w)
    now = datetime.now(timezone.utc)
    low = _short(w, code, 2, priority=20)
    late = _short(w, code, 2, priority=70, due=now + timedelta(days=3))
    soon = _short(w, code, 2, priority=70, due=now + timedelta(days=1))
    stock_id, part = _inbound(w, code, 3, w.dock)
    assert w.do("ack_receipt_part", part_id=part)["refilled"] == []      # tovar je ešte v príjmovej zóne
    res = w.do("putaway", stock_id=stock_id, to_location_id=w.a1, qty=3)
    assert [r["order_id"] for r in res["refilled"]] == [soon, late]      # low už nedostal nič, artikel je vyčerpaný
    assert (_status(w, soon), _status(w, late), _status(w, low)) == ("allocated", "short", "short")
    assert sum(a.qty for a in _allocs(w, late)) == 1
    assert _allocs(w, low) == []

