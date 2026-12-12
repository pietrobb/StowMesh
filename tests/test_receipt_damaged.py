"""Tovar poškodený pri príjme od dodávateľa (Z67): iba do karantény, blokovaný, vlastná dávka, počíta sa do
prijatého; ERP dostane počet poškodených po riadkoch v receipt.progress aj receipt.closed."""
import json

import pytest

from stowmesh.domain import DomainError, _insert

S = "stowmesh"


@pytest.fixture(scope="module")
def dmg(world):
    w = world
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        w.quarantine_rcv = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code="KARANTENA-PRIJEM",
                                                        kind="quarantine"))
    return w


def _purchase(w, qty=5, **kw):
    doc = w.next_doc("PD")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "X100", qty)], **kw)
    return o["order_id"], o["lines"][0]["line_id"]


def _messages(w, order_id):
    with w.db.connect() as c:
        rows = c.all(f"SELECT message_type, payload FROM {S}.outbox_message WHERE aggregate_kind = 'inbound_order' "
                     "AND aggregate_id = %(o)s ORDER BY id", {"o": order_id})
    return [(r.message_type, json.loads(r.payload) if isinstance(r.payload, str) else r.payload) for r in rows]


def _stock(w, stock_id):
    with w.db.connect() as c:
        return c.one(f"SELECT s.qty, s.hold_code, s.location_id, l.damaged, l.erp_confirmed_at FROM {S}.stock s "
                     f"JOIN {S}.lot l ON l.id = s.lot_id WHERE s.id = %(s)s", {"s": stock_id})


def test_damaged_goods_go_to_quarantine_on_hold_and_erp_learns_the_count(dmg):
    w = dmg
    oid, line = _purchase(w)
    ok = w.do("receive", inbound_line_id=line, qty=3, location_id=w.dock)
    bad = w.do("receive", inbound_line_id=line, qty=2, location_id=w.quarantine_rcv, condition="damaged")
    assert (ok["condition"], ok["hold"]) == ("sellable", None)
    assert (bad["condition"], bad["hold"], bad["qty_received"], bad["line_status"]) == ("damaged", "DAMAGED", "5",
                                                                                         "complete")
    assert bad["lot_id"] != ok["lot_id"] and bad["part_id"] == ok["part_id"]       # vlastná dávka, tá istá časť
    s = _stock(w, bad["stock_id"])
    assert (s.qty, s.hold_code, s.location_id, bool(s.damaged)) == (2, "DAMAGED", w.quarantine_rcv, True)
    assert not _stock(w, ok["stock_id"]).damaged

    w.do("close_receipt_part", order_id=oid)
    progress = _messages(w, oid)[-1][1]
    assert [(ln["erp_line_id"], ln["qty"], ln.get("damaged")) for ln in progress["lines"]] == [("1", "5", "2")]
    assert progress["stock_effect"] == [{"erp_item_code": "X100", "qty": "5"}]     # aj poškodené sú v sklade

    w.do("ack_receipt_part", part_id=bad["part_id"])               # potvrdenie ERP blokovanie neuvoľní
    s = _stock(w, bad["stock_id"])
    assert s.erp_confirmed_at is not None and s.hold_code == "DAMAGED"

    # oprava skenu poškodeného kusu ide do ďalšej časti ako záporný riadok, aj so zápornými poškodenými
    assert w.do("correct_receipt", stock_id=bad["stock_id"], qty=1, reason="scan_error")["qty_received"] == "4"
    with pytest.raises(DomainError) as e:
        w.do("close_receipt", order_id=oid)
    assert e.value.code == "discrepancies"
    w.do("close_receipt", order_id=oid, confirm_discrepancies=True)
    msgs = _messages(w, oid)
    assert [t for t, _ in msgs] == ["receipt.progress", "receipt.progress", "receipt.closed"]
    assert [(ln["qty"], ln.get("damaged")) for ln in msgs[1][1]["lines"]] == [("-1", "-1")]
    closed = msgs[2][1]
    assert [(ln["expected"], ln["received"], ln.get("damaged")) for ln in closed["lines"]] == [("5", "4", "1")]


def test_sellable_receipt_messages_have_no_damaged_field(dmg):
    w = dmg
    oid, line = _purchase(w, qty=2)
    w.do("receive", inbound_line_id=line, qty=2, location_id=w.dock)
    w.do("close_receipt", order_id=oid)
    for _, payload in _messages(w, oid):
        assert all("damaged" not in ln for ln in payload["lines"])


def test_damaged_only_into_quarantine_and_known_condition(dmg):
    w = dmg
    oid, line = _purchase(w, qty=1)
    with pytest.raises(DomainError) as e:
        w.do("receive", inbound_line_id=line, qty=1, location_id=w.dock, condition="damaged")
    assert e.value.code == "quarantine_required"
    with pytest.raises(DomainError) as e:
        w.do("receive", inbound_line_id=line, qty=1, location_id=w.dock, condition="used")
    assert e.value.code == "bad_condition"
    with w.db.connect() as c:                              # nič sa nezapísalo
        assert c.scalar(f"SELECT qty_received FROM {S}.inbound_line WHERE id = %(l)s", {"l": line}) == 0


def test_damaged_into_existing_tag_only_if_the_tag_lies_in_quarantine(dmg):
    """Sken nálepky ležiacej na rampe + naskenovaná karanténa nesmie poslať poškodené kusy na rampu."""
    w = dmg
    oid, line = _purchase(w, qty=3)
    dock_tag, quar_tag = w.tags(2)
    w.do("receive", inbound_line_id=line, qty=1, location_id=w.dock, tag_code=dock_tag)
    with pytest.raises(DomainError) as e:
        w.do("receive", inbound_line_id=line, qty=1, location_id=w.quarantine_rcv, tag_code=dock_tag,
             condition="damaged")
    assert e.value.code == "quarantine_required"
    with w.db.connect() as c:
        assert c.scalar(f"SELECT qty_received FROM {S}.inbound_line WHERE id = %(l)s", {"l": line}) == 1

    bad = w.do("receive", inbound_line_id=line, qty=1, location_id=w.quarantine_rcv, tag_code=quar_tag,
               condition="damaged")                                # nová nálepka vznikne v karanténe
    again = w.do("receive", inbound_line_id=line, qty=1, location_id=w.dock, tag_code=quar_tag,
                 condition="damaged")                              # nálepka leží v karanténe: rampa nevadí
    assert again["stock_id"] == bad["stock_id"]
    with w.db.connect() as c:
        assert c.scalar(f"SELECT effective_kind FROM {S}.location_effective WHERE id = %(t)s",
                        {"t": bad["tag_id"]}) == "quarantine"


def test_damaged_hold_wins_over_receipt_hold_and_follows_setting(dmg):
    w = dmg
    with w.db.begin() as c:
        if not c.scalar(f"SELECT COUNT(*) FROM {S}.hold_code WHERE code = 'QC'"):
            _insert(c, "hold_code", dict(code="QC", name="Kontrola kvality"), returning=False)
        if not c.scalar(f"SELECT COUNT(*) FROM {S}.hold_code WHERE code = 'CLAIM'"):
            _insert(c, "hold_code", dict(code="CLAIM", name="Reklamácia dodávateľovi"), returning=False)
    oid, line = _purchase(w, qty=2, hold_on_receipt="QC")
    assert w.do("receive", inbound_line_id=line, qty=1, location_id=w.dock)["hold"] == "QC"
    assert w.do("receive", inbound_line_id=line, qty=1, location_id=w.quarantine_rcv,
                condition="damaged")["hold"] == "DAMAGED"

    with pytest.raises(DomainError) as e:
        w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name="receipt_damaged_hold", value="NEEXISTUJE")
    assert e.value.code == "bad_setting"
    w.do("set_setting", ctx=w.boss_ctx, warehouse_id=w.wh, name="receipt_damaged_hold", value="CLAIM")
    try:
        oid, line = _purchase(w, qty=1)
        assert w.do("receive", inbound_line_id=line, qty=1, location_id=w.quarantine_rcv,
                    condition="damaged")["hold"] == "CLAIM"
    finally:
        w.set("receipt_damaged_hold", "DAMAGED")
