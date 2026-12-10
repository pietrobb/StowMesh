"""Doménová vrstva na PostgreSQL 17 aj SQL Server 2022 — ten istý test, oba dialekty.

Spustenie: tools\\test_dbs.cmd (kontajnery) a potom .venv\\Scripts\\python -m pytest tests
"""
import json
import uuid
from decimal import Decimal

import pytest

from stowmesh import outbound
from stowmesh.domain import DomainError

S = "stowmesh"


def test_receipt_to_count(world):
    w = world
    # príjem: 3 riadky, tretí s neznámym kódom zastaví iba sám seba (R6); kód z ERP sa normalizuje (Z11)
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id="OBVCN1", erp_doc_no="OBVCN1",
             lines=[("1", " x100 ", 10), ("2", "Y200", 5), ("3", "ZZZ", 1)])
    lx, ly, lz = (ln["line_id"] for ln in o["lines"])
    assert [ln["status"] for ln in o["lines"]] == ["open", "open", "error"]
    with pytest.raises(DomainError) as e:
        w.do("receive", inbound_line_id=lz, qty=1, location_id=w.dock)
    assert e.value.code == "bad_state"
    r1 = w.do("receive", inbound_line_id=lx, qty=4, location_id=w.dock)
    assert r1["line_status"] == "partial" and r1["hold"] is None        # príjem sa NEBLOKUJE (N21)
    r2 = w.do("receive", inbound_line_id=lx, qty=6, location_id=w.dock)
    assert r2["stock_id"] == r1["stock_id"] and r2["line_status"] == "complete" and r2["part_id"] == r1["part_id"]
    ry = w.do("receive", inbound_line_id=ly, qty=5, location_id=w.dock)
    assert w.stock(w.dock, w.x) == (10, 0)

    # zaskladnenie
    w.do("putaway", stock_id=r1["stock_id"], to_location_id=w.a1, qty=6)
    w.do("putaway", stock_id=r1["stock_id"], to_location_id=w.a2, qty=4)
    w.do("putaway", stock_id=ry["stock_id"], to_location_id=w.a1, qty=5)
    with pytest.raises(DomainError) as e:
        w.do("putaway", stock_id=r1["stock_id"], to_location_id=w.a3, qty=1)
    assert e.value.code == "insufficient_stock"
    assert w.stock(w.dock, w.x) == (0, 0) and w.stock(w.a1, w.x) == (6, 0)

    # výdajka: kým ERP nepotvrdí časť príjmu, tovar sa nerezervuje (Z35)
    out = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id="OBJ1", erp_doc_no="OBJ1",
               lines=[("10", "X100", 8), ("20", "Y200", 5)])
    oid = out["order_id"]
    assert w.do("allocate", order_id=oid)["status"] == "short"
    part = w.do("close_receipt_part", order_id=o["order_id"])["part_id"]
    with w.db.connect() as c:
        msg = c.one(f"SELECT message_type, payload FROM {S}.outbox_message WHERE aggregate_kind = 'inbound_order' "
                    "AND aggregate_id = %(o)s AND message_type = 'receipt.progress'", {"o": o["order_id"]})
    assert json.loads(msg.payload)["part_id"] == part
    assert msg.message_type == "receipt.progress"
    assert [(ln["erp_line_id"], ln["qty"]) for ln in json.loads(msg.payload)["lines"]] == [("1", "10"), ("2", "5")]
    w.do("ack_receipt_part", part_id=part)
    assert w.do("ack_receipt_part", part_id=part)["already"] is True     # opakované potvrdenie nič nemení
    a = w.do("allocate", order_id=oid)
    assert a["status"] == "allocated"
    assert w.stock(w.a1, w.x) == (6, 6) and w.stock(w.a2, w.x) == (4, 2)
    with pytest.raises(DomainError):
        w.do("open_parcel", order_id=oid, sscc="000000000000000001")      # ešte nie je uvoľnená
    w.do("release", order_id=oid)
    parcel = w.do("open_parcel", order_id=oid, sscc="000000000000000001")["parcel_id"]

    with w.db.connect() as c:
        allocs = c.all(f"SELECT id, qty, stock_id FROM {S}.allocation WHERE order_id = %(o)s ORDER BY id", {"o": oid})
    assert [x.qty for x in allocs] == [6, 2, 5]

    # vychystanie po krokoch; opakovaný sken nič nezmení (B2); nad rezerváciu nejde
    step = uuid.uuid4()
    first = w.step("pick", step, task_id=w.task(allocs[0].id), qty=2, parcel_id=parcel)
    again = w.step("pick", step, task_id=w.task(allocs[0].id), qty=2, parcel_id=parcel)
    assert again == {**first, "replayed": True}
    assert w.stock(w.a1, w.x) == (4, 4)
    with pytest.raises(DomainError) as e:
        w.do("pick", task_id=w.task(allocs[0].id), qty=5, parcel_id=parcel)
    assert e.value.code == "over_pick"
    w.do("pick", task_id=w.task(allocs[0].id), qty=4, parcel_id=parcel)
    assert w.stock(w.a1, w.x) == (0, 0)
    w.do("pick", task_id=w.task(allocs[1].id), qty=2, parcel_id=parcel)
    res = w.do("pick", task_id=w.task(allocs[2].id), qty=5, parcel_id=parcel)
    assert res["order_status"] == "picked"
    with w.db.connect() as c:
        msgs = c.all(f"SELECT message_type, payload FROM {S}.outbox_message WHERE aggregate_kind = 'outbound_order' "
                     "AND aggregate_id = %(o)s", {"o": oid})
        in_parcel = c.column(f"SELECT qty FROM {S}.stock WHERE parcel_id = %(p)s", {"p": parcel})
    assert [m.message_type for m in msgs] == ["pick.confirmed"]
    assert [(ln["erp_line_id"], ln["picked"], ln["short"]) for ln in json.loads(msgs[0].payload)["lines"]] == \
        [("10", "8", "0"), ("20", "5", "0")]
    assert sum(in_parcel) == 13

    # inventúra A-02: v systéme 2 ks X, spočítané 3; príjem počas inventúry sa nestratí (snímka, Z3)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[w.a2])["count_id"]
    w.do("count_scan", count_id=cid, location_id=w.a2, item_id=w.x, qty=3)
    w.received_stock("X100", 1, to=w.a2)                                # počas inventúry pribudol 1 ks
    with pytest.raises(DomainError) as e:
        w.do("finish_location", ctx=w.clerk_ctx, count_id=cid, location_id=w.a2)   # bez oprávnenia (Z1)
    assert e.value.code == "forbidden"
    res = w.do("finish_location", count_id=cid, location_id=w.a2)        # schvaľovanie nie je (Z1)
    assert res["status"] == "done" and res["count_status"] == "closed"
    assert w.stock(w.a2, w.x) == (4, 0)                                  # 2 + 1 (príjem) + 1 (rozdiel)
    with w.db.connect() as c:
        d = c.one(f"SELECT expected_qty, counted_qty, delta FROM {S}.stock_difference WHERE item_id = %(i)s",
                  {"i": w.x})
    assert (d.expected_qty, d.counted_qty, d.delta) == (2, 3, 1)


def test_shortage_and_error_line_ignored(world):
    w = world
    w.received_stock("Y200", 3, to=w.a3)
    out = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("OBJ"),
               erp_doc_no="OBJ", lines=[("1", "Y200", 4), ("2", "ZZZ", 1)])
    assert [ln["status"] for ln in out["lines"]] == ["open", "error"]
    a = w.do("allocate", order_id=out["order_id"])
    assert a["status"] == "short" and a["lines"][0]["missing"] == "1"
    with pytest.raises(DomainError):
        w.do("release", order_id=out["order_id"])                       # neúplná výdajka sa neuvoľní
    out2 = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("OBJ"),
                erp_doc_no="OBJ", lines=[("1", "X100", 0.001), ("2", "ZZZ", 1)])
    w.received_stock("X100", 1, to=w.a3)
    assert w.do("allocate", order_id=out2["order_id"])["status"] == "allocated"   # Z9: chybný riadok nebráni
    w.do("release", order_id=out2["order_id"])


def test_hold_on_receipt_is_not_allocated(world):
    w = world
    w.received_stock("X100", 2, hold="QC")                              # príjemka s blokovaním (N21, voliteľné)
    out = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("OBJ"),
               erp_doc_no="OBJ", lines=[("1", "X100", 100)])
    a = w.do("allocate", order_id=out["order_id"])
    assert a["status"] == "short"
    assert w.stock(w.dock, w.x)[1] == 0                                 # blokovaný tovar ostal nerezervovaný


def test_count_shortage_on_allocation_goes_to_replan(world):
    """Z5/N2: manko na rezervovanej zásobe nezablokuje ukončenie; odpíše sa voľná časť, zvyšok preplánuje
    samostatná transakcia (zruší rezerváciu a odpíše)."""
    w = world
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        from stowmesh.domain import _insert
        loc = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code="CSA-01", kind="storage"))
    w.received_stock("X100", 5, to=loc)
    with w.db.connect() as c:
        free_elsewhere = c.scalar(f"SELECT COALESCE(SUM(qty - allocated_qty), 0) FROM {S}.stock "
                                  "WHERE item_id = %(i)s AND location_id IS NOT NULL", {"i": w.x}) - 5
    out = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("OBJ"),
               erp_doc_no="OBJ", lines=[("1", "X100", 5 + free_elsewhere)])
    w.do("allocate", order_id=out["order_id"])
    assert w.stock(loc, w.x) == (5, 5)                                  # celá zásoba lokácie rezervovaná
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.x, qty=2)
    with w.deferred_replans():                                          # medzistav pred preplánovaním (M1)
        res = w.do("finish_location", count_id=cid, location_id=loc)
    assert res["changes"][0]["deferred"] == "3"
    assert w.stock(loc, w.x)[0] == 5                                    # zatiaľ nič neodpísané z rezervovaného
    with w.db.connect() as c:
        rid = c.scalar(f"SELECT id FROM {S}.replan_request WHERE status = 'open' AND location_id = %(l)s", {"l": loc})
    r = w.do("process_replan", request_id=rid)
    assert r["written_off"] == "3"
    assert w.stock(loc, w.x) == (2, 2)                                  # rezervácia zmenšená, 2 ks ostali
    with w.db.connect() as c:
        st = c.scalar(f"SELECT status FROM {S}.outbound_order WHERE id = %(o)s", {"o": out["order_id"]})
    assert st == "short"                                                # neuvoľnená výdajka čaká na tovar


def test_allocate_locks_only_needed_stock(world, monkeypatch):
    """Rezervácia zamkne iba toľko zásoby v poradí FIFO, koľko treba (horúce artikle). Ak zamknutú zásobu
    medzitým zobral niekto iný a ďalšia ostala nezamknutá, transakcia sa zopakuje (Retry)."""
    w = world
    with w.db.connect() as c:                     # P4: čakajúce výdajky X100 z iných testov by si vzali nový príjem
        waiting = c.column(f"SELECT id FROM {S}.outbound_order WHERE status = 'short'")
    for oid in waiting:
        w.do("cancel_order", order_id=oid, reason="iný test")
    out = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("OBJ"),
               erp_doc_no="OBJ", lines=[("1", "X100", 100000)])
    got = w.do("allocate", order_id=out["order_id"])["lines"][0]["allocated"]   # všetka doterajšia zásoba X100
    # P4: výdajka short by si dorezervovala ďalší príjem — zníži sa na to, čo dostala
    if float(got):
        w.do("change_outbound_order", order_id=out["order_id"], erp_version=2, lines=[("1", "X100", got)])
    else:
        w.do("cancel_order", order_id=out["order_id"], reason="nič nedostala")
    with w.db.connect() as c:
        taken = c.scalar(f"SELECT MIN(id) FROM {S}.stock WHERE item_id = %(i)s AND qty > 0 AND qty = allocated_qty",
                         {"i": w.x})
    for loc in (w.a1, w.a2, w.a3):
        w.received_stock("X100", 5, to=loc)

    locked, calls = [], []
    real_lock, real_cand = outbound.lock_stock, outbound._candidates
    monkeypatch.setattr(outbound, "lock_stock", lambda c, ids: locked.append(sorted(ids)) or real_lock(c, ids))
    o1 = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("OBJ"),
              erp_doc_no="OBJ", lines=[("1", "X100", 3)])
    assert w.do("allocate", order_id=o1["order_id"])["status"] == "allocated"
    assert len(locked[-1]) == 1                                         # z troch voľných riadkov zamknutý jeden

    def stale(c, wh, items, exclude_eff=(), extra_free=None):          # 1. čítanie ukáže zobratú zásobu ako voľnú
        res = real_cand(c, wh, items, exclude_eff, extra_free)
        if not calls:
            res[w.x] = [(taken, Decimal(1000))] + res[w.x]
        calls.append(1)
        return res
    monkeypatch.setattr(outbound, "_candidates", stale)
    o2 = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("OBJ"),
              erp_doc_no="OBJ", lines=[("1", "X100", 3)])
    assert w.do("allocate", order_id=o2["order_id"])["status"] == "allocated"
    assert len(calls) == 2 and locked[-2] == [taken]                    # 1. pokus zamkol iba zobratý riadok -> Retry
    with w.db.connect() as c:
        got = c.scalar(f"SELECT SUM(qty) FROM {S}.allocation WHERE order_id = %(o)s AND stock_id <> %(t)s",
                       {"o": o2["order_id"], "t": taken})
    assert got == 3
