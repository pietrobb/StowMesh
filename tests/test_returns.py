"""Vratky od zákazníka (Z40): vratka z ERP aj založená v sklade, dôvod a stav, poškodené do karantény,
vypínač vratiek bez dokladu, správy pre ERP."""
import json

import pytest

from stowmesh.domain import DomainError, _insert

S = "stowmesh"


@pytest.fixture(scope="module")
def ret(world):
    w = world
    w.do("upsert_return_reason", ctx=w.clerk_ctx, code="wrong_part", name="Nesprávny diel")
    w.do("upsert_return_reason", ctx=w.clerk_ctx, code="DAMAGED_TRANSPORT", name="Poškodené pri preprave")
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        w.quarantine = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code="KARANTENA",
                                                    kind="quarantine"))
    return w


def _messages(w, order_id):
    with w.db.connect() as c:
        rows = c.all(f"""
SELECT m.message_type, m.payload FROM {S}.outbox_message m
 WHERE m.aggregate_kind = 'inbound_order' AND m.aggregate_id = %(o)s
 ORDER BY m.id""", {"o": order_id})
    return [(r.message_type, json.loads(r.payload) if isinstance(r.payload, str) else r.payload) for r in rows]


def _held(w, location_id, item_id):
    with w.db.connect() as c:
        return {r.hold_code: r.qty for r in c.all(
            f"SELECT hold_code, SUM(qty) AS qty FROM {S}.stock WHERE location_id = %(l)s AND item_id = %(i)s "
            "AND qty > 0 GROUP BY hold_code", {"l": location_id, "i": item_id})}


def test_reason_codes_normalized_and_renamed(ret):
    w = ret
    r = w.do("upsert_return_reason", ctx=w.clerk_ctx, code=" wrong_part ", name="Zlý diel")
    assert r == {"code": "WRONG_PART", "created": False}


def test_unannounced_return_with_reason_and_condition(ret):
    w = ret
    o = w.do("create_return", warehouse_id=w.wh, orig_doc_no="fa-2026-0815")
    assert o["erp_doc_no"] == f"VR{o['order_id']}" and o["orig_doc_no"] == "FA-2026-0815"
    oid = o["order_id"]

    r = w.do("receive_return", order_id=oid, item_id=w.x, qty=2, location_id=w.dock, reason="wrong_part",
             condition="sellable")
    assert r["line_status"] == "complete" and r["hold"] is None
    w.do("receive_return", order_id=oid, item_id=w.x, qty=1, location_id=w.quarantine, reason="DAMAGED_TRANSPORT",
         condition="damaged")
    again = w.do("receive_return", order_id=oid, item_id=w.x, qty=1, location_id=w.dock, reason="WRONG_PART",
                 condition="sellable")
    assert again["line_id"] == r["line_id"] and again["qty_received"] == "3"

    with pytest.raises(DomainError) as e:            # poškodený tovar iba do karantény
        w.do("receive_return", order_id=oid, item_id=w.y, qty=1, location_id=w.a1, reason="WRONG_PART",
             condition="damaged")
    assert e.value.code == "quarantine_required"
    for kw, code in ((dict(reason=""), "reason_required"), (dict(reason="NIC"), "bad_reason"),
                     (dict(condition="used"), "bad_condition")):
        args = dict(order_id=oid, item_id=w.y, qty=1, location_id=w.dock, reason="WRONG_PART", condition="sellable")
        with pytest.raises(DomainError) as e:
            w.do("receive_return", **{**args, **kw})
        assert e.value.code == code

    assert _held(w, w.quarantine, w.x) == {"DAMAGED": 1}       # poškodené blokované, nerezervuje sa
    res = w.do("close_receipt", order_id=oid)                  # vratka zo skladu nemá s čím porovnať
    assert res["discrepancies"] == 0

    msgs = _messages(w, oid)
    assert [t for t, _ in msgs] == ["receipt.progress", "receipt.closed"]
    progress, closed = msgs[0][1], msgs[1][1]
    assert progress["origin"] == "wms" and progress["kind"] == "customer_return"
    assert progress["orig_doc_no"] == "FA-2026-0815" and progress["erp_doc_id"] == f"WMS-VR{oid}"
    assert [(ln["erp_line_id"], ln["erp_item_code"], ln["qty"], ln["return_reason"], ln["return_condition"])
            for ln in progress["lines"]] == [(None, "X100", "3", "WRONG_PART", "sellable"),
                                              (None, "X100", "1", "DAMAGED_TRANSPORT", "damaged")]
    assert progress["stock_effect"] == [{"erp_item_code": "X100", "qty": "4"}]
    assert [(ln["received"], ln["return_condition"]) for ln in closed["lines"]] == [("3", "sellable"), ("1", "damaged")]


def test_erp_return_splits_damaged_piece_to_own_line(ret):
    w = ret
    doc = w.next_doc("DV")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "Y200", 3)], kind="customer_return")
    oid, ordered = o["order_id"], o["lines"][0]["line_id"]

    with pytest.raises(DomainError) as e:            # vratka sa neprijíma bez dôvodu a stavu
        w.do("receive", inbound_line_id=ordered, qty=1, location_id=w.dock)
    assert e.value.code == "return_details_required"

    a = w.do("receive_return", order_id=oid, item_id=w.y, qty=2, location_id=w.dock, reason="WRONG_PART",
             condition="sellable")
    b = w.do("receive_return", order_id=oid, item_id=w.y, qty=1, location_id=w.quarantine,
             reason="DAMAGED_TRANSPORT", condition="damaged")
    assert a["line_id"] == ordered and b["line_id"] != ordered
    assert w.do("close_receipt", order_id=oid)["discrepancies"] == 0     # 2 + 1 = 3 za artikel
    closed = _messages(w, oid)[-1][1]
    assert [(ln["erp_line_id"], ln["expected"], ln["received"], ln["return_condition"]) for ln in closed["lines"]] == [
        ("1", "3", "2", "sellable"), (None, "0", "1", "damaged")]


def test_erp_return_short_needs_confirmation(ret):
    w = ret
    doc = w.next_doc("DV")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "X100", 2)], kind="customer_return")
    w.do("receive_return", order_id=o["order_id"], item_id=w.x, qty=1, location_id=w.dock, reason="WRONG_PART",
         condition="sellable")
    with pytest.raises(DomainError) as e:
        w.do("close_receipt", order_id=o["order_id"])
    assert e.value.code == "discrepancies"
    assert w.do("close_receipt", order_id=o["order_id"], confirm_discrepancies=True)["discrepancies"] == 1


def test_scan_error_on_return_can_be_corrected(ret):
    w = ret
    oid = w.do("create_return", warehouse_id=w.wh)["order_id"]
    r = w.do("receive_return", order_id=oid, item_id=w.y, qty=5, location_id=w.dock, reason="WRONG_PART",
             condition="sellable")
    assert w.do("correct_receipt", stock_id=r["stock_id"], qty=4, reason="scan_error")["qty_received"] == "1"


def test_unused_unannounced_return_can_be_cancelled(ret):
    """Omylom založená vratka (nič neprijaté) sa zruší a zmizne zo zoznamu; ERP o nej nevie, outbox mlčí."""
    w = ret
    oid = w.do("create_return", warehouse_id=w.wh)["order_id"]
    with pytest.raises(DomainError) as e:            # prázdnu vratku nemožno uzavrieť ...
        w.do("close_receipt", order_id=oid)
    assert e.value.code == "bad_state"
    assert w.do("cancel_return", order_id=oid) == {"order_id": oid, "status": "cancelled"}   # ... ale zrušiť
    with w.db.connect() as c:
        assert c.scalar(f"SELECT status FROM {S}.inbound_order WHERE id = %(o)s", {"o": oid}) == "cancelled"
    assert _messages(w, oid) == []

    used = w.do("create_return", warehouse_id=w.wh)["order_id"]       # s prijatým tovarom sa uzatvára
    w.do("receive_return", order_id=used, item_id=w.x, qty=1, location_id=w.dock, reason="WRONG_PART",
         condition="sellable")
    doc = w.next_doc("DV")                                             # vratku z ERP ruší ERP
    erp = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
               lines=[("1", "X100", 1)], kind="customer_return")["order_id"]
    for order_id in (used, erp):
        with pytest.raises(DomainError) as e:
            w.do("cancel_return", order_id=order_id)
        assert e.value.code == "bad_state"


def test_unannounced_returns_can_be_switched_off(ret):
    w = ret
    w.set("returns_unannounced", 0)
    try:
        with pytest.raises(DomainError) as e:
            w.do("create_return", warehouse_id=w.wh)
        assert e.value.code == "returns_disabled"
    finally:
        w.set("returns_unannounced", 1)


def test_purchase_is_not_a_return(ret):
    w = ret
    doc = w.next_doc("PRI")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "X100", 1)])
    with pytest.raises(DomainError) as e:
        w.do("receive_return", order_id=o["order_id"], item_id=w.x, qty=1, location_id=w.dock, reason="WRONG_PART",
             condition="sellable")
    assert e.value.code == "bad_state"
    with w.db.connect() as c, pytest.raises(Exception):         # doklad zo skladu je iba vratka (CHECK)
        c.execute(f"UPDATE {S}.inbound_order SET origin = 'wms' WHERE id = %(o)s", {"o": o["order_id"]})
