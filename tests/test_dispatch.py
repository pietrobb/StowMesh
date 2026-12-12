"""Koniec výdajky: balíky, zabalenie s potvrdením do ERP, expedícia, zrušenie výdajky s vrátením tovaru
z balíka a nová verzia dokladu z ERP (docs/behaviour.md 3.6, 3.7; R2, R9, Z28). Oba dialekty, kontrolór po module."""
import json
import threading
import uuid
from decimal import Decimal

import pytest

from stowmesh.domain import DomainError, _insert

S = "stowmesh"


def _loc(w, code):
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        return _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code=code, kind="storage"))


def _order(w, lines, allocate=True, release=False):
    doc = w.next_doc("OD")
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
               lines=lines)["order_id"]
    if allocate:
        w.do("allocate", order_id=oid)
    if release:
        w.do("release", order_id=oid)
    return oid


def _sscc(n):
    return f"77{uuid.uuid4().int % 10**12:012d}{n:04d}"


def _allocs(w, oid):
    with w.db.connect() as c:
        return c.all(f"SELECT a.id, a.item_id, a.qty, a.status, s.location_id FROM {S}.allocation a "
                     f"JOIN {S}.stock s ON s.id = a.stock_id WHERE a.order_id = %(o)s ORDER BY a.id", {"o": oid})


def _status(w, table, row_id):
    with w.db.connect() as c:
        return c.scalar(f"SELECT status FROM {S}.{table} WHERE id = %(id)s", {"id": row_id})


def _messages(w, oid):
    with w.db.connect() as c:
        return [(m.message_type, json.loads(m.payload)) for m in c.all(
            f"SELECT message_type, payload FROM {S}.outbox_message WHERE aggregate_kind = 'outbound_order' "
            "AND aggregate_id = %(o)s ORDER BY seq", {"o": oid})]


def _lines(w, oid):
    with w.db.connect() as c:
        return {r.erp_line_id: r for r in c.all(f"SELECT * FROM {S}.outbound_line WHERE order_id = %(o)s",
                                                {"o": oid})}


def test_parcels_pack_ship(world):
    w = world
    loc = _loc(w, "DS-01")
    w.received_stock("X100", 5, to=loc)
    w.received_stock("Y200", 2, to=loc)
    oid = _order(w, [("1", "X100", 5), ("2", "Y200", 2)], release=True)

    # kód balíka: zlý tvar a duplicita sú hneď zrozumiteľná chyba (nie 6 opakovaní a chyba databázy)
    with pytest.raises(DomainError) as e:
        w.do("open_parcel", order_id=oid, sscc="12345")
    assert e.value.code == "bad_sscc"
    s1, s2, s3 = _sscc(1), _sscc(2), _sscc(3)
    p1 = w.do("open_parcel", order_id=oid, sscc=s1)["parcel_id"]
    with pytest.raises(DomainError) as e:
        w.do("open_parcel", order_id=oid, sscc=s1)
    assert e.value.code == "duplicate_sscc"
    p2 = w.do("open_parcel", order_id=oid, sscc=s2)["parcel_id"]
    p3 = w.do("open_parcel", order_id=oid, sscc=s3)["parcel_id"]

    ax, ay = _allocs(w, oid)
    w.do("pick", task_id=w.task(ax.id), qty=3, parcel_id=p1)
    # prázdny balík uzavretie zruší (skladník rušiť nesmie — inak slepá ulička, keď nič nenašiel)
    p4 = w.do("open_parcel", order_id=oid, sscc=_sscc(4))["parcel_id"]
    assert w.do("close_parcel", parcel_id=p4)["status"] == "cancelled"
    with w.db.connect() as c:
        r = c.one(f"SELECT status, cancel_reason FROM {S}.parcel WHERE id = %(p)s", {"p": p4})
    assert (r.status, r.cancel_reason) == ("cancelled", "prázdny pri uzavretí")
    assert w.do("close_parcel", parcel_id=p1)["units"] == "3"
    with pytest.raises(DomainError) as e:                                # do uzavretého sa nevychystáva
        w.do("pick", task_id=w.task(ax.id), qty=2, parcel_id=p1)
    assert e.value.code == "bad_parcel"
    w.do("reopen_parcel", parcel_id=p1)
    w.do("pick", task_id=w.task(ax.id), qty=2, parcel_id=p1)
    assert w.do("pick", task_id=w.task(ay.id), qty=2, parcel_id=p2)["order_status"] == "picked"

    w.do("close_parcel", parcel_id=p1)
    with pytest.raises(DomainError) as e:
        w.do("pack_order", order_id=oid)
    assert e.value.code == "parcel_open"
    with pytest.raises(DomainError) as e:
        w.do("cancel_parcel", parcel_id=p2, reason="omyl")
    assert e.value.code == "parcel_not_empty"
    w.do("cancel_parcel", parcel_id=p3, reason="navyše")
    w.do("close_parcel", parcel_id=p2)
    with pytest.raises(DomainError) as e:
        w.do("ship_order", order_id=oid)
    assert e.value.code == "bad_state"

    res = w.do("pack_order", order_id=oid)
    assert res["status"] == "confirmed" and res["parcels"] == 2
    with pytest.raises(DomainError):
        w.do("reopen_parcel", parcel_id=p1)                              # po odovzdaní do ERP sa balík nemení
    (t1, _), (t2, ship) = _messages(w, oid)
    assert (t1, t2) == ("pick.confirmed", "shipment.confirmed")
    assert [(p["sscc"], p["units"], [(ln["erp_line_id"], ln["qty"]) for ln in p["lines"]]) for p in ship["parcels"]] \
        == [(s1, "5", [("1", "5")]), (s2, "2", [("2", "2")])]

    res = w.do("ship_order", order_id=oid, tracking={str(p1): "DPD123"})
    assert res["status"] == "shipped" and res["units"] == "7"
    with w.db.connect() as c:
        assert c.scalar(f"SELECT COALESCE(SUM(qty), 0) FROM {S}.stock WHERE parcel_id IN (%(a)s, %(b)s)",
                        {"a": p1, "b": p2}) == 0
        assert c.column(f"SELECT status FROM {S}.parcel WHERE outbound_order_id = %(o)s ORDER BY id", {"o": oid}) \
            == ["shipped", "shipped", "cancelled", "cancelled"]
        assert c.scalar(f"SELECT tracking_no FROM {S}.parcel WHERE id = %(p)s", {"p": p1}) == "DPD123"
        assert c.scalar(f"SELECT SUM(qty) FROM {S}.stock_movement WHERE kind = 'ship' AND from_parcel_id IN "
                        "(%(a)s, %(b)s)", {"a": p1, "b": p2}) == 7
    with pytest.raises(DomainError):
        w.do("ship_order", order_id=oid)


def test_cancel_before_and_during_picking(world):
    w = world
    loc, back = _loc(w, "DC-01"), _loc(w, "DC-02")
    w.received_stock("X100", 6, to=loc)

    # pred vychystaním: rezervácie sa uvoľnia hneď, výdajka je zrušená
    oid = _order(w, [("1", "X100", 4)], release=True)
    p_empty = w.do("open_parcel", order_id=oid, sscc=_sscc(10))["parcel_id"]
    assert w.stock(loc, w.x) == (6, 4)
    with pytest.raises(DomainError) as e:
        w.do("cancel_order", order_id=oid, reason=" ")
    assert e.value.code == "reason_required"
    res = w.do("cancel_order", order_id=oid, reason="zákazník stornoval")
    assert res["status"] == "cancelled" and res["released"] == "4"
    assert w.stock(loc, w.x) == (6, 0)
    assert _status(w, "parcel", p_empty) == "cancelled"
    assert _messages(w, oid)[-1] == ("order.cancel.result", {"erp_doc_id": _doc(w, oid), "erp_version": 1,
                                                             "cancelled": True})
    assert w.do("cancel_order", order_id=oid, reason="znova")["already"] is True

    # počas vychystávania: tovar v balíku -> čaká na vrátenie, potom zrušená
    oid = _order(w, [("1", "X100", 5)], release=True)
    pid = w.do("open_parcel", order_id=oid, sscc=_sscc(11))["parcel_id"]
    a = _allocs(w, oid)[0]
    w.do("pick", task_id=w.task(a.id), qty=3, parcel_id=pid)
    res = w.do("cancel_order", order_id=oid, reason="storno v ERP")
    assert (res["status"], res["released"], res["in_parcels"]) == ("cancel_pending", "2", "3")
    assert w.stock(loc, w.x) == (3, 0)
    with pytest.raises(DomainError) as e:
        w.do("pick", task_id=w.task(a.id), qty=1, parcel_id=pid)
    assert e.value.code == "task_closed"
    with pytest.raises(DomainError) as e:
        w.do("unpick", parcel_id=pid, item_id=w.x, qty=4, location_id=back)
    assert e.value.code == "insufficient_stock"
    assert w.do("unpick", parcel_id=pid, item_id=w.x, qty=1, location_id=back)["order_status"] == "cancel_pending"
    res = w.do("unpick", parcel_id=pid, item_id=w.x, qty=2, location_id=back)
    assert res["order_status"] == "cancelled" and res["in_parcels"] == "0"
    assert w.stock(back, w.x) == (3, 0) and _status(w, "parcel", pid) == "cancelled"
    assert set(ln.status for ln in _lines(w, oid).values()) == {"cancelled"}
    with w.db.connect() as c:
        assert c.scalar(f"SELECT SUM(qty) FROM {S}.stock_movement WHERE kind = 'unpick' AND from_parcel_id = %(p)s",
                        {"p": pid}) == 3
    # vrátený tovar sa dá znova rezervovať
    assert w.do("allocate", order_id=_order(w, [("1", "X100", 6)], allocate=False))["status"] == "allocated"


def _doc(w, oid):
    with w.db.connect() as c:
        return c.scalar(f"SELECT erp_doc_id FROM {S}.outbound_order WHERE id = %(o)s", {"o": oid})


def test_cancel_after_handover_is_refused(world):
    w = world
    loc = _loc(w, "DR-01")
    w.received_stock("Y200", 1, to=loc)
    oid = _order(w, [("1", "Y200", 1)], release=True)
    pid = w.do("open_parcel", order_id=oid, sscc=_sscc(20))["parcel_id"]
    w.do("pick", task_id=w.task(_allocs(w, oid)[0].id), qty=1, parcel_id=pid)
    w.do("close_parcel", parcel_id=pid)
    w.do("pack_order", order_id=oid)
    res = w.do("cancel_order", order_id=oid, reason="neskoro")
    assert res == {"order_id": oid, "status": "confirmed", "cancelled": False}
    kind, payload = _messages(w, oid)[-1]
    assert kind == "order.cancel.result" and payload["cancelled"] is False
    assert _status(w, "outbound_order", oid) == "confirmed"


def test_duplicate_document_is_clear_error(world):
    w = world
    doc = w.next_doc("DUP")
    for table in ("create_outbound_order", "create_inbound_order"):
        w.do(table, warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc, lines=[("1", "X100", 1)])
        with pytest.raises(DomainError) as e:
            w.do(table, warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
                 lines=[("1", "X100", 1)])
        assert e.value.code == "duplicate_doc"


def test_new_version_before_picking(world):
    w = world
    loc = _loc(w, "DV-01")
    w.received_stock("X100", 10, to=loc)
    w.received_stock("Y200", 10, to=loc)

    # nová výdajka: verzia sa uplatní, rezervuje sa až príkazom allocate
    oid = _order(w, [("1", "X100", 2), ("2", "Y200", 2)], allocate=False)
    res = w.do("change_outbound_order", order_id=oid, erp_version=2, lines=[("1", "X100", 3), ("3", "Y200", 1)])
    assert (res["status"], res["changed"], res["added"], res["removed"]) == ("new", 1, 1, 1)
    ls = _lines(w, oid)
    assert (ls["1"].qty_ordered, ls["2"].status, ls["3"].qty_ordered, ls["3"].line_no) == (3, "cancelled", 1, 3)
    assert w.do("change_outbound_order", order_id=oid, erp_version=2, lines=[])["status"] == "already"
    assert w.do("change_outbound_order", order_id=oid, erp_version=1, lines=[])["status"] == "stale"

    # rezervovaná výdajka: zvýšenie dorezervuje, zníženie uvoľní, zrušený riadok uvoľní všetko
    oid = _order(w, [("1", "X100", 4), ("2", "Y200", 3)])
    before_x, before_y = w.stock(loc, w.x)[1], w.stock(loc, w.y)[1]
    res = w.do("change_outbound_order", order_id=oid, erp_version=2, lines=[("1", "X100", 6)], priority=90)
    assert res["status"] == "allocated"
    assert w.stock(loc, w.x)[1] == before_x + 2 and w.stock(loc, w.y)[1] == before_y - 3
    res = w.do("change_outbound_order", order_id=oid, erp_version=3, lines=[("1", "X100", 1)])
    assert res["status"] == "allocated" and w.stock(loc, w.x)[1] == before_x - 3
    ls = _lines(w, oid)
    assert (ls["1"].qty_ordered, ls["1"].qty_allocated, ls["2"].status) == (1, 1, "cancelled")
    with w.db.connect() as c:
        o = c.one(f"SELECT erp_version, priority FROM {S}.outbound_order WHERE id = %(o)s", {"o": oid})
    assert (o.erp_version, o.priority) == (3, 90)

    # zvýšenie nad zásobu: rezervovaná -> čaká na tovar
    res = w.do("change_outbound_order", order_id=oid, erp_version=4, lines=[("1", "X100", 100)])
    assert res["status"] == "short"
    # P4: čakajúca výdajka by si vzala ďalší príjem X100 — ďalšie testy modulu chcú zásobu pre seba
    w.do("change_outbound_order", order_id=oid, erp_version=5, lines=[("1", "X100", _lines(w, oid)["1"].qty_allocated)])


def test_new_version_during_picking(world):
    w = world
    loc = _loc(w, "DW-01")
    w.received_stock("X100", 5, to=loc)
    w.received_stock("Y200", 5, to=loc)
    oid = _order(w, [("1", "X100", 4), ("2", "Y200", 2)], release=True)
    pid = w.do("open_parcel", order_id=oid, sscc=_sscc(30))["parcel_id"]
    ax = [a for a in _allocs(w, oid) if a.item_id == w.x][0]
    w.do("pick", task_id=w.task(ax.id), qty=3, parcel_id=pid)
    seq_before = len(_messages(w, oid))

    # zníženie pod vychystané a zrušenie vychystaného riadku sa odmietnu celé, nič sa nezmení
    res = w.do("change_outbound_order", order_id=oid, erp_version=2, lines=[("1", "X100", 2), ("2", "Y200", 1)])
    assert res["status"] == "rejected" and len(res["reasons"]) == 1
    res = w.do("change_outbound_order", order_id=oid, erp_version=2, lines=[("2", "Y200", 1)])
    assert res["status"] == "rejected"
    res = w.do("change_outbound_order", order_id=oid, erp_version=2, lines=[("1", "Y200", 4), ("2", "Y200", 2)])
    assert res["status"] == "rejected"                                  # zmena artikla na riadku
    msgs = _messages(w, oid)
    assert [m[0] for m in msgs[seq_before:]] == ["order.version.rejected"] * 3
    ls = _lines(w, oid)
    assert (ls["1"].qty_ordered, ls["2"].qty_ordered, ls["2"].qty_allocated) == (4, 2, 2)

    # zníženie na vychystané a zrušenie nevychystaného riadku -> výdajka je vychystaná
    res = w.do("change_outbound_order", order_id=oid, erp_version=2, lines=[("1", "X100", 3)])
    assert res["status"] == "picked"
    assert w.stock(loc, w.y)[1] == 0 and w.stock(loc, w.x) == (2, 0)
    kind, payload = _messages(w, oid)[-1]
    assert kind == "pick.confirmed" and payload["erp_version"] == 2
    assert [(ln["erp_line_id"], ln["picked"]) for ln in payload["lines"]] == [("1", "3"), ("2", "0")]
    res = w.do("change_outbound_order", order_id=oid, erp_version=3, lines=[("1", "X100", 3)])
    assert res["status"] == "rejected"                                  # po vychystaní už nie


def test_cancel_races_with_picks(world):
    """Zrušenie počas vychystávania: tovar je buď v balíku (vráti sa), alebo na lokácii — nikdy nikde dvakrát."""
    w = world
    loc, back = _loc(w, "DX-01"), _loc(w, "DX-02")
    for r in range(10):
        w.received_stock("X100", 4, to=loc)
        oid = _order(w, [("1", "X100", 4)], release=True)
        pid = w.do("open_parcel", order_id=oid, sscc=_sscc(100 + r))["parcel_id"]
        a = _allocs(w, oid)[0]
        errors, out = [], {}
        barrier = threading.Barrier(5)

        def pick():
            barrier.wait()
            try:
                w.do("pick", task_id=w.task(a.id), qty=1, parcel_id=pid)
            except DomainError as e:
                if e.code not in ("bad_state", "over_pick", "bad_parcel", "task_closed"):   # zrušenie bolo prvé
                    errors.append(e.code)
            except Exception as e:  # noqa: BLE001
                errors.append(repr(e))

        def cancel():
            barrier.wait()
            try:
                out["res"] = w.do("cancel_order", order_id=oid, reason="súbeh")
            except Exception as e:  # noqa: BLE001
                errors.append(repr(e))
        ts = [threading.Thread(target=pick) for _ in range(4)] + [threading.Thread(target=cancel)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        assert errors == [], errors
        in_parcel = Decimal(out["res"]["in_parcels"])
        if in_parcel:
            w.do("unpick", parcel_id=pid, item_id=w.x, qty=in_parcel, location_id=back)
        assert _status(w, "outbound_order", oid) == "cancelled"
        assert w.stock(loc, w.x)[1] == 0
