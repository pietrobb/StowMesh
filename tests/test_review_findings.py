"""Nálezy externej recenzie v3 (2. 12. 2026) — po úprave v4 regresné testy: overujú SPRÁVNE správanie."""
import threading
import uuid
from decimal import Decimal

import pytest

from stowmesh.db import DatabaseError
from stowmesh.domain import DomainError, _insert
from stowmesh.invariants import check

S = "stowmesh"


def _loc(w, code):
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        return _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code=code, kind="storage"))


def test_F1_second_count_waits_for_first(world):
    """Z2: lokácia je naraz najviac v jednom kole; druhé začne až po ukončení prvého a jeho snímka už obsahuje
    prvý rozdiel -> jediný odpis."""
    w = world
    loc = _loc(w, "F1-01")
    w.received_stock("Y200", 10, to=loc)
    c1 = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    c2 = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    w.do("count_scan", count_id=c1, location_id=loc, item_id=w.y, qty=8)
    with pytest.raises(DomainError) as e:
        w.do("count_scan", count_id=c2, location_id=loc, item_id=w.y, qty=8)
    assert e.value.code == "location_busy"
    w.do("finish_location", count_id=c1, location_id=loc)
    w.do("count_scan", count_id=c2, location_id=loc, item_id=w.y, qty=8)
    w.do("finish_location", count_id=c2, location_id=loc)
    assert w.stock(loc, w.y)[0] == 8
    with w.db.connect() as c:
        assert check(c) == {}


def test_F2_surplus_over_threshold_is_held_and_nothing_goes_to_erp(world):
    """Z21: zjavne chybné číslo sa zapíše, ale blokované (nerezervuje sa); Z34: rozdiel sa do ERP neposiela."""
    w = world
    loc = _loc(w, "F2-01")
    w.received_stock("X100", 10, to=loc)
    with w.db.connect() as c:
        out_before = c.scalar(f"SELECT COUNT(*) FROM {S}.outbox_message")
    cid = w.do("create_count", ctx=w.boss_ctx, warehouse_id=w.wh, location_ids=[loc])["count_id"]
    w.do("count_scan", ctx=w.boss_ctx, count_id=cid, location_id=loc, item_id=w.x, qty=999010)
    w.do("finish_location", ctx=w.boss_ctx, count_id=cid, location_id=loc)
    with w.db.connect() as c:
        held = c.scalar(f"SELECT SUM(qty) FROM {S}.stock WHERE location_id = %(l)s AND hold_code = 'COUNT'", {"l": loc})
        assert held == 999000
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.outbox_message") == out_before
        assert check(c) == {}


def test_F2b_receipt_goes_to_erp_by_parts(world):
    w = world
    with w.db.connect() as c:
        n0 = c.scalar(f"SELECT COUNT(*) FROM {S}.outbox_message")
    w.received_stock("X100", 3, to=w.a2, confirm=False)
    with w.db.connect() as c:
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.outbox_message") == n0       # sken príjmu nič neposiela
    w.received_stock("X100", 3, to=w.a2)                                           # časť sa uzavrie -> 1 správa
    with w.db.connect() as c:
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.outbox_message WHERE message_type = 'receipt.progress'") >= 1


def test_F3_same_step_different_args_is_conflict(world):
    """Z8: rovnaké ID kroku s inými údajmi = chyba, nie tichý návrat starého výsledku."""
    w = world
    w.received_stock("Y200", 5, to=w.a2)
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("F3"),
               erp_doc_no="F3", lines=[("1", "Y200", 5)])["order_id"]
    w.do("allocate", order_id=oid)
    w.do("release", order_id=oid)
    pid = w.do("open_parcel", order_id=oid, sscc="930000000000000001")["parcel_id"]
    with w.db.connect() as c:
        aid = c.scalar(f"SELECT MIN(id) FROM {S}.allocation WHERE order_id = %(o)s", {"o": oid})
    step = uuid.uuid4()
    w.step("pick", step, task_id=w.task(aid), qty=1, parcel_id=pid)
    assert w.step("pick", step, task_id=w.task(aid), qty="1.000", parcel_id=pid)["replayed"] is True   # N9
    with pytest.raises(DomainError) as e:
        w.step("pick", step, task_id=w.task(aid), qty=3, parcel_id=pid)
    assert e.value.code == "step_conflict"
    with w.db.connect() as c:
        assert c.scalar(f"SELECT picked_qty FROM {S}.allocation WHERE id = %(a)s", {"a": aid}) == 1


def test_F3b_device_step_without_id_is_rejected(world):
    """Z8: zapisujúci krok zo zariadenia bez ID kroku sa odmietne; s ID sa opakovanie neprijme dvakrát."""
    from stowmesh.domain import Ctx, run
    w = world
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("F3B"),
             erp_doc_no="F3B", lines=[("1", "X100", 20)])
    lid = o["lines"][0]["line_id"]
    with pytest.raises(DomainError) as e:
        run(w.db, Ctx(user_id=w.worker, device_id=w.device), "receive", inbound_line_id=lid, qty=5,
            location_id=w.dock)
    assert e.value.code == "step_required"
    step = uuid.uuid4()
    w.step("receive", step, inbound_line_id=lid, qty=5, location_id=w.dock)
    w.step("receive", step, inbound_line_id=lid, qty=5, location_id=w.dock)        # strata odpovede, opakovanie
    with w.db.connect() as c:
        assert c.scalar(f"SELECT qty_received FROM {S}.inbound_line WHERE id = %(l)s", {"l": lid}) == 5


def test_F4_count_location_of_other_warehouse_rejected(world):
    w = world
    with w.db.begin() as c:
        wh2 = _insert(c, "warehouse", dict(code="WF4", name="F4"))
        z2 = _insert(c, "zone", dict(warehouse_id=wh2, code="F", name="F"))
        loc2 = _insert(c, "location", dict(warehouse_id=wh2, zone_id=z2, code="F4-01", kind="storage"))
    with pytest.raises(DomainError) as e:
        w.do("create_count", warehouse_id=w.wh, location_ids=[loc2])
    assert e.value.code == "bad_location"


def test_F5_error_line_does_not_block_order(world):
    w = world
    w.received_stock("Y200", 2, to=w.a2)
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("F5"),
               erp_doc_no="F5", lines=[("1", "Y200", 2), ("2", "NEZNAMY", 1)])["order_id"]
    a = w.do("allocate", order_id=oid)
    assert a["status"] == "allocated"
    w.do("release", order_id=oid)


def test_F6_concurrent_putaway_to_new_target_no_errors(world):
    """Z14: súbežné založenie toho istého riadku zásoby -> celá transakcia sa zopakuje, žiadna chyba."""
    w = world
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        s1 = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code="F6-S1", kind="storage"))
    r = w.received_stock("X100", 4)
    w.do("putaway", stock_id=r["stock_id"], to_location_id=s1, qty=2)
    with w.db.connect() as c:
        src = c.column(f"SELECT id FROM {S}.stock WHERE lot_id = %(l)s AND qty > 0 ORDER BY id", {"l": r["lot_id"]})
    errors = []
    for hits in range(1, 16):
        with w.db.begin() as c:
            tgt = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code=f"F6-T{hits}", kind="storage"))
        barrier = threading.Barrier(2)

        def go(sid):
            barrier.wait()
            try:
                w.do("putaway", stock_id=sid, to_location_id=tgt, qty=Decimal("0.001"))
            except Exception as e:  # noqa: BLE001
                errors.append(repr(e)[:200])
        ts = [threading.Thread(target=go, args=(s,)) for s in src]
        [t.start() for t in ts]
        [t.join() for t in ts]
    assert errors == []


def test_F7_checker_finds_qty_received_and_line_status(world):
    w = world
    w.received_stock("X100", 2, to=w.a2)
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("F7"),
               erp_doc_no="F7", lines=[("1", "X100", 2)])["order_id"]
    w.do("allocate", order_id=oid)
    with w.db.connect() as c:
        assert check(c) == {}
        lid = c.scalar(f"SELECT MIN(id) FROM {S}.inbound_line WHERE status = 'complete'")
        c.execute(f"UPDATE {S}.inbound_line SET qty_received = 0 WHERE id = %(l)s", {"l": lid})
        ol = c.scalar(f"SELECT id FROM {S}.outbound_line WHERE order_id = %(o)s", {"o": oid})
        c.execute(f"UPDATE {S}.outbound_line SET status = 'picked' WHERE id = %(l)s", {"l": ol})
        c.execute(f"INSERT INTO {S}.status_history (entity, entity_id, from_status, to_status) "
                  "VALUES ('outbound_line', %(l)s, 'allocated', 'picked')", {"l": ol})
        found = check(c)
    assert {"7_received_vs_movements", "12_line_status_qty"} <= set(found), found


def test_F8_uncounted_item_is_never_zeroed(world):
    """Z4: nenaskenovaný evidovaný artikel sa nevynuluje; lokácia je nedopočítaná a dostane nové kolo."""
    w = world
    loc = _loc(w, "F8-01")
    w.received_stock("X100", 3, to=loc)
    w.received_stock("Y200", 4, to=loc)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.x, qty=3)
    res = w.do("finish_location", count_id=cid, location_id=loc)
    assert res["status"] == "incomplete" and res["recount_count_location_id"]
    assert w.stock(loc, w.y)[0] == 4
    with w.db.connect() as c:
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.stock_check WHERE location_id = %(l)s AND item_id = %(i)s "
                        "AND reason = 'incomplete_count' AND status = 'open'", {"l": loc, "i": w.y}) == 1
        assert c.scalar(f"SELECT last_counted_at FROM {S}.location_last_count WHERE location_id = %(l)s",
                        {"l": loc}) is None                                    # nepočíta sa do pokrytia


def test_F9_count_over_one_million(world):
    """Z7: lokácia nad 1 mil. ks sa dá spočítať (set aj 2 × add)."""
    w = world
    loc = _loc(w, "F9-01")
    w.received_stock("Y200", 600000, to=loc)
    w.received_stock("Y200", 600000, to=loc)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=600000)
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=600000, mode="add")
    res = w.do("finish_location", count_id=cid, location_id=loc)
    assert res["status"] == "done" and res["changes"] == []
    assert w.stock(loc, w.y)[0] == 1200000


def test_C1_engines_differ_domain_normalizes(world):
    """PG: 'abc' a 'ABC ' sú dva kódy, SQL Server (CI kolácia) ich porovná ako rovnaké — preto doména kód
    pri vstupe normalizuje (Z11) a databáza drží povolenú množinu znakov."""
    w = world
    with w.db.connect() as c:
        same = c.scalar("SELECT CASE WHEN 'abc' = 'ABC ' THEN 1 ELSE 0 END")
    assert same == (1 if w.dialect == "mssql" else 0)
    from stowmesh.core import normalize_code
    assert normalize_code(" y200 ") == "Y200" and normalize_code("čap") == "čAP"
    with pytest.raises(DatabaseError):
        with w.db.begin() as c:
            zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
            _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code="a-1", kind="storage"))
