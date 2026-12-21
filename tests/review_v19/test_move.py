"""Review v19 — reproductions for the move (Z92) and the receipt location. Each test fails while the finding exists."""
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from stowmesh.api import create_app
from stowmesh.api.auth import issue_token, set_pin
from stowmesh.domain import _insert
from stowmesh.putaway import suggest

S = "stowmesh"


@pytest.fixture(scope="module")
def mw(world):
    """X lies 5 at A-01 (the only place of X); A-02 and A-03 are empty; NEZ is a shelf place used as receipt location."""
    w = world
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(l)s", {"l": w.a1})
        w.nez = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code="NEZ", kind="storage"))
    w.received_stock("X100", 5, to=w.a1)
    return w


def _client(w):
    set_pin(w.db, "jano", "123456")
    client = TestClient(create_app(w.db))
    device = issue_token(w.db, "RF-01")
    token = client.post("/v1/auth/login", json={"login": "jano", "pin": "123456"},
                        headers={"Authorization": f"Bearer {device}"}).json()["token"]
    return client, {"Authorization": f"Bearer {token}"}


def _reserved(w):
    with w.db.connect() as c:
        return c.all(f"SELECT location_id, item_id, reserved_by FROM {S}.putaway_reserve ORDER BY location_id")


def test_V19_M_home_tile_count_holds_no_places(mw):
    """The home tile of Move reads GET /v1/work/putaway only for its count (app/lib/screens/home.dart:96). The same
    read suggests places and holds every suggested empty place for 15 min under the reader's name — on every home
    screen refresh of every worker. A count must not reserve anything."""
    w = mw
    sx = w.received_stock("X100", 2)["stock_id"]                  # on the ramp
    w.do("mark_full", location_id=w.a1, item_id=w.x)              # the place of X is full: an empty place is suggested
    try:
        client, h = _client(w)
        r = client.get("/v1/work/putaway", headers=h)             # exactly what the home tile sends
        assert r.status_code == 200 and r.json()["total"] >= 1
        assert _reserved(w) == [], "a count on the home screen reserved empty places"
    finally:
        with w.db.begin() as c:
            c.execute(f"DELETE FROM {S}.putaway_full")
            c.execute(f"DELETE FROM {S}.putaway_reserve")
        w.do("putaway", stock_id=sx, qty=2, to_location_id=w.a1)


def test_V19_M_goods_on_a_shelf_receipt_location_are_not_picked_before_the_move(mw):
    """receipt_location may be a shelf place (kind storage: Dielňa NEZARADENE, waves.py:141 refuses only tag/cart/loan).
    Goods received there without a scanned place are allocatable at once: an order is picked from the receiving shelf,
    and the allocated part cannot be moved to its place (put() moves only the free quantity)."""
    w = mw
    w.set("receipt_location", "NEZ")
    try:
        doc = w.next_doc("V19R")
        o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
                 lines=[("1", "Y200", 4)])
        w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=4)           # no place scanned: NEZ
        part = w.do("close_receipt_part", order_id=o["order_id"])["part_id"]
        w.do("ack_receipt_part", part_id=part)
        assert w.stock(w.nez, w.y)[0] == Decimal(4)
        doc = w.next_doc("V19O")
        out = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
                   lines=[("1", "Y200", 3)])
        w.do("allocate", order_id=out["order_id"])
        assert w.stock(w.nez, w.y)[1] == 0, "goods not yet put away were allocated on the receipt location"
    finally:
        w.set("receipt_location", "")
        with w.db.connect() as c:
            oid = c.scalar(f"SELECT MAX(id) FROM {S}.outbound_order")
        if oid:
            w.do("cancel_order", ctx=w.boss_ctx, order_id=oid, reason="test")


def test_V19_M_full_mark_of_an_empty_place_does_not_hide_it_forever(mw):
    """FULL on a suggested empty place writes qty_at_mark 0 (putaway.py:37). The worker then puts X there anyway (it
    fitted after all) — from then on A-02 is a place where X lies, but places_of skips it while qty >= 0, i.e.
    forever, and nothing deletes the mark."""
    w = mw
    w.do("mark_full", location_id=w.a1, item_id=w.x)                    # A-01 full: an empty place is suggested
    try:
        with w.db.connect() as c:
            first = suggest(c, w.wh, [w.x])[w.x]
        assert first["rule"] == "empty_near"
        w.do("mark_full", location_id=first["location_id"], item_id=w.x)   # "JE PLNÉ" on the empty place
        sx = w.received_stock("X100", 1)["stock_id"]
        w.do("putaway", stock_id=sx, qty=1, to_location_id=first["location_id"])  # it fitted after all
        with w.db.connect() as c:
            again = suggest(c, w.wh, [w.x])[w.x]
        assert again["location_id"] == first["location_id"], (
            f"X lies at {first['location_code']} now, the suggestion is {again['location_code']} ({again['rule']})")
    finally:
        with w.db.begin() as c:
            c.execute(f"DELETE FROM {S}.putaway_full")
            c.execute(f"DELETE FROM {S}.putaway_reserve")


def test_V19_M_goods_allocated_on_the_receipt_location_can_be_moved_to_their_place(mw):
    """Consequence of the finding above: put() moves only the free quantity (stockops.py:92-93), so the allocated part
    of goods received onto a shelf receipt location cannot be put away — it stays on the receiving shelf until picked."""
    w = mw
    w.set("receipt_location", "NEZ")
    oid = None
    try:
        doc = w.next_doc("V19S")
        o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
                 lines=[("1", "X100", 2)])
        r = w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=2)
        part = w.do("close_receipt_part", order_id=o["order_id"])["part_id"]
        w.do("ack_receipt_part", part_id=part)
        with w.db.connect() as c:                                   # all free X of the warehouse: NEZ is used too
            free = c.scalar(f"SELECT SUM(s.qty - s.allocated_qty) FROM {S}.stock s JOIN {S}.location l "
                            "ON l.id = s.location_id WHERE s.item_id = %(i)s AND l.kind = 'storage'", {"i": w.x})
        doc = w.next_doc("V19P")
        out = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
                   lines=[("1", "X100", int(free))])
        oid = out["order_id"]
        w.do("allocate", order_id=oid)
        w.do("putaway", stock_id=r["stock_id"], qty=2, to_location_id=w.a1)   # the mover puts both pieces away
    finally:
        w.set("receipt_location", "")
        if oid:
            w.do("cancel_order", ctx=w.boss_ctx, order_id=oid, reason="test")
