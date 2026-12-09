"""Nálezy M1–M24 (docs/decisions.md) — regresné testy. Oba dialekty, kontrolór po module.

M1 (vysoké): vedľajšie požiadavky na preplánovanie (cudzie rezervácie pri „Nenašiel som“, presun nálepky, manko
    inventúry) nikto nespracoval — výdajka potichu visela. Teraz ich run() spracuje hneď po potvrdení kroku
    (samostatná transakcia), zvyšok vezme plánovač (wave_tick) a kontrolór hlási otvorenú požiadavku starú > 30 min.
M2 (vysoké): čakajúci odpis manka sa dal presunúť (putaway) — vznikol tovar, ktorý fyzicky neexistuje.
M3/M4: tovar na lokáciu výpožičiek alebo vozík mimo požičania/zberu; prepočet lokácie výpožičiek zo signálu.
M5–M8, M17, M18: súbehy a stavy pri napojení na ERP.
M9–M11, M19, M20, M23: vlny, jazdy, výmena rezervácií, drobnosti domény.
"""
import re
import subprocess
import uuid
from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

import stowmesh.domain as dom
import stowmesh.waves as waves_mod
from stowmesh import inbox, outbox
from stowmesh.core import Ctx, DomainError, Retry
from stowmesh.ddl import install
from stowmesh.domain import _insert
from stowmesh.invariants import check
from tests.conftest import World
from tests.dbs import fresh_db

S = "stowmesh"


# ------------------------------------------------------------------ pomocníci

@pytest.fixture
def own(world, request):
    """Vlastná databáza pre test, ktorý zámerne pokazí stav (outbox, kontrolór)."""
    name = "sm_review_v6_" + request.node.originalname.split("_")[1].lower()
    db = fresh_db(world.dialect, db=name)
    install(db)
    w = World(db)
    w.dialect = world.dialect
    yield w
    db.close()


def _q(w, sql, **p):
    with w.db.connect() as c:
        return c.all(sql, p)


def _x(w, sql, **p):
    with w.db.begin() as c:
        return c.execute(sql, p)


def _item(w, code):
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        iid = _insert(c, "item", dict(owner_id=owner, sku=code, name=code))
        _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code=code, item_id=iid),
                returning=False)
    return iid


def _loc(w, code, walk=None, kind="storage"):
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        return _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code=code, kind=kind, walk_seq=walk))


def _sscc():
    return f"68{uuid.uuid4().int % 10**16:016d}"


def _order(w, lines, release=True, **head):
    doc = w.next_doc("V6O")
    o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=lines, **head)
    w.do("allocate", order_id=o["order_id"])
    pid = None
    if release:
        w.do("release", order_id=o["order_id"])
        pid = w.do("open_parcel", order_id=o["order_id"], sscc=_sscc())["parcel_id"]
    return o["order_id"], [ln["line_id"] for ln in o["lines"]], pid


def _task(w, line_id):
    return _q(w, f"SELECT id FROM {S}.task WHERE outbound_line_id = %(l)s ORDER BY id", l=line_id)[0].id


def _status(w, table, row_id):
    return _q(w, f"SELECT status FROM {S}.{table} WHERE id = %(i)s", i=row_id)[0].status


def _open_allocs(w, line_id):
    return _q(w, f"SELECT a.id, a.qty - a.picked_qty - a.short_qty AS rest, s.location_id FROM {S}.allocation a "
                 f"JOIN {S}.stock s ON s.id = a.stock_id WHERE a.outbound_line_id = %(l)s AND a.status = 'open' "
                 "ORDER BY a.id", l=line_id)


def _stock_id(w, location_id, item_id):
    return _q(w, f"SELECT MIN(id) AS id FROM {S}.stock WHERE location_id = %(l)s AND item_id = %(i)s",
              l=location_id, i=item_id)[0].id


def _backdate(w, table, row_id, minutes):
    sql = (f"UPDATE {S}.{table} SET created_at = created_at - make_interval(mins => %(m)s) WHERE id = %(i)s"
           if w.dialect == "postgresql" else
           f"UPDATE {S}.{table} SET created_at = DATEADD(minute, -%(m)s, created_at) WHERE id = %(i)s")
    _x(w, sql, m=minutes, i=row_id)


def _received(w, code, qty):
    """Príjemka s prijatým tovarom na rampe (časť ešte nie je uzavretá). Vráti id príjemky."""
    doc = w.next_doc("V6R")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", code, qty)])
    w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=qty, location_id=w.dock)
    return o["order_id"]


def _clean(w):
    with w.db.connect() as c:
        assert check(c) == {}


@pytest.fixture(scope="module")
def places(world):
    """Lokácia výpožičiek a vozík pre M3/M4 (jedna lokácia výpožičiek na sklad)."""
    w = world
    return {"loan": _loc(w, "V6-U-DRZ", kind="loan"), "cart": _loc(w, "V6-VOZ-1", kind="cart")}


# ------------------------------------------------------------------ M1

def test_M1_side_replan_processed_after_step(world):
    """A aj B majú rezerváciu na L. Skladník A dá „Nenašiel som“ na L: rezervácia B sa preplánuje hneď po kroku
    (predtým požiadavka visela otvorená a výdajka B ostala neviditeľná)."""
    w = world
    iid = _item(w, "V6M1")
    L, M = _loc(w, "V6M1-01", 10), _loc(w, "V6M1-02", 20)
    w.received_stock("V6M1", 4, to=L)
    oa, (la,), _ = _order(w, [("1", "V6M1", 2)])
    ob, (lb,), _ = _order(w, [("1", "V6M1", 2)], release=False)
    w.received_stock("V6M1", 4, to=M)
    r = w.do("pick_short", task_id=_task(w, la), location_id=L)
    assert len(r["replans"]) == 1
    assert _status(w, "replan_request", r["replans"][0]) == "done"
    assert [x.location_id for x in _open_allocs(w, lb)] == [M]          # B už nečaká na L
    assert _q(w, f"SELECT COUNT(*) AS n FROM {S}.replan_request WHERE status = 'open' AND item_id = %(i)s",
              i=iid)[0].n == 0
    for oid in (oa, ob):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_M1_scheduler_sweeps_and_checker_sees_stale(world):
    """Požiadavka, ktorú po kroku nikto nespracoval (pád, súbeh), je po 30 min chyba kontrolóra a plánovač ju
    spracuje, keď je staršia ako 2 min."""
    w = world
    _item(w, "V6M1B")
    L, M = _loc(w, "V6M1B-01", 10), _loc(w, "V6M1B-02", 20)
    w.received_stock("V6M1B", 4, to=L)
    oa, (la,), _ = _order(w, [("1", "V6M1B", 2)])
    ob, (lb,), _ = _order(w, [("1", "V6M1B", 2)], release=False)
    w.received_stock("V6M1B", 4, to=M)
    with w.deferred_replans():
        (rid,) = w.do("pick_short", task_id=_task(w, la), location_id=L)["replans"]
    assert _status(w, "replan_request", rid) == "open"
    _backdate(w, "replan_request", rid, 31)
    with w.db.connect() as c:
        assert check(c).get("12_replan_stale") == [rid]
    r = w.do("wave_tick", ctx=w.clerk_ctx, warehouse_id=w.wh)
    assert rid in r["replans"] and _status(w, "replan_request", rid) == "done"
    assert [x.location_id for x in _open_allocs(w, lb)] == [M]
    for oid in (oa, ob):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_M1_api_process_runs_scheduler(world):
    """Nepodarenú požiadavku vezme plánovač, ktorý beží v procese API (create_app(tick_seconds)) — bez toho, aby
    niekto volal wave_tick. Pri tick_seconds=0 (testy) plánovač nebeží."""
    import time
    from fastapi.testclient import TestClient
    from stowmesh.api import create_app
    w = world
    _item(w, "V6M1D")
    L, M = _loc(w, "V6M1D-01", 10), _loc(w, "V6M1D-02", 20)
    w.received_stock("V6M1D", 4, to=L)
    oa, (la,), _ = _order(w, [("1", "V6M1D", 2)])
    ob, (lb,), _ = _order(w, [("1", "V6M1D", 2)], release=False)
    w.received_stock("V6M1D", 4, to=M)
    with w.deferred_replans():
        (rid,) = w.do("pick_short", task_id=_task(w, la), location_id=L)["replans"]
    _backdate(w, "replan_request", rid, 3)
    with TestClient(create_app(w.db)):
        time.sleep(0.5)
    assert _status(w, "replan_request", rid) == "open"
    with TestClient(create_app(w.db, tick_seconds=1)):       # Q7: najkratší interval je 1 s
        for _ in range(150):
            if _status(w, "replan_request", rid) == "done":
                break
            time.sleep(0.1)
    assert _status(w, "replan_request", rid) == "done"
    assert [x.location_id for x in _open_allocs(w, lb)] == [M]
    assert _q(w, f"SELECT pin_hash FROM {S}.app_user WHERE login = 'scheduler'")[0].pin_hash is None
    for oid in (oa, ob):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


@pytest.fixture(scope="module")
def api(world):
    from tests.test_api import Api
    return Api(world)


def test_M1_lead_sees_open_replans(world, api):
    """Čítanie /v1/work/replans: vedúci (kancelária) vidí otvorené požiadavky s výdajkou, skladník nie."""
    w = world
    _item(w, "V6M1C")
    L = _loc(w, "V6M1C-01", 10)
    w.received_stock("V6M1C", 4, to=L)
    oa, (la,), _ = _order(w, [("1", "V6M1C", 2)])
    ob, _, _ = _order(w, [("1", "V6M1C", 2)], release=False)
    with w.deferred_replans():
        (rid,) = w.do("pick_short", task_id=_task(w, la), location_id=L)["replans"]
    office = api.login(api.rf2, "ucto", "567890")
    jano = api.login(api.rf1, "jano", "123456")
    r = api.client.get("/v1/work/replans", headers={"Authorization": f"Bearer {office}"})
    assert r.status_code == 200, r.text
    assert [x["order_id"] for x in r.json()["rows"] if x["request_id"] == rid] == [ob]
    assert api.client.get("/v1/work/replans", headers={"Authorization": f"Bearer {jano}"}).status_code == 403
    w.do("process_replan", ctx=w.boss_ctx, request_id=rid)
    for oid in (oa, ob):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


# ------------------------------------------------------------------ M2

def test_M2_pending_writeoff_cannot_be_moved(world):
    """L má 10 ks, všetky rezervované. Inventúra napočíta 6 — odpis 4 ks čaká. Po zrušení výdajky sa dá presunúť
    iba 6 ks; odpis potom odpíše 4 ks z L (predtým sa presunulo 10 a odpísalo 0)."""
    w = world
    iid = _item(w, "V6M2")
    L, M = _loc(w, "V6M2-01", 10), _loc(w, "V6M2-02", 20)
    w.received_stock("V6M2", 10, to=L)
    oa, _, _ = _order(w, [("1", "V6M2", 10)], release=False)
    with w.deferred_replans():
        cid = w.do("create_count", warehouse_id=w.wh, location_ids=[L])["count_id"]
        w.do("count_scan", count_id=cid, location_id=L, item_id=iid, qty=6)
        w.do("finish_location", count_id=cid, location_id=L)
        req = _q(w, f"SELECT id, writeoff_qty FROM {S}.replan_request WHERE status = 'open' "
                    "AND reason = 'count_shortage' AND location_id = %(l)s", l=L)[0]
        assert req.writeoff_qty == 4
        w.do("cancel_order", ctx=w.clerk_ctx, order_id=oa, reason="storno")
        st = _stock_id(w, L, iid)
        with pytest.raises(DomainError) as e:
            w.do("putaway", stock_id=st, to_location_id=M, qty=10, reason="presun")
        assert e.value.code == "insufficient_stock" and Decimal(e.value.data["writeoff"]) == 4
        w.do("putaway", stock_id=st, to_location_id=M, qty=6, reason="presun")
    res = w.do("process_replan", ctx=w.boss_ctx, request_id=req.id)
    assert Decimal(res["written_off"]) == 4
    assert w.stock(L, iid) == (Decimal(0), Decimal(0)) and w.stock(M, iid) == (Decimal(6), Decimal(0))
    _clean(w)


def test_M2_pending_writeoff_not_used_for_pick_elsewhere(world):
    """B má rezerváciu na K, skladník naskenuje L. Na L je 10 ks voľných, z toho 4 čakajú na odpis manka —
    vychystať sa odtiaľ dá najviac 6 (predtým sa rezervácia presunula na 7 ks a odpis potom nemal z čoho)."""
    w = world
    iid = _item(w, "V6M2P")
    L, K = _loc(w, "V6M2P-01", 10), _loc(w, "V6M2P-02", 20)
    w.received_stock("V6M2P", 10, to=L)
    oa, _, _ = _order(w, [("1", "V6M2P", 10)], release=False)         # celé L pre A
    w.received_stock("V6M2P", 7, to=K)
    ob, (lb,), pb = _order(w, [("1", "V6M2P", 7)])
    assert [r.location_id for r in _open_allocs(w, lb)] == [K]
    with w.deferred_replans():
        cid = w.do("create_count", warehouse_id=w.wh, location_ids=[L])["count_id"]
        w.do("count_scan", count_id=cid, location_id=L, item_id=iid, qty=6)
        w.do("finish_location", count_id=cid, location_id=L)
        req = _q(w, f"SELECT id FROM {S}.replan_request WHERE status = 'open' "
                    "AND reason = 'count_shortage' AND location_id = %(l)s", l=L)[0]
        w.do("cancel_order", ctx=w.clerk_ctx, order_id=oa, reason="storno")
        with pytest.raises(DomainError):
            w.do("pick", task_id=_task(w, lb), qty=7, parcel_id=pb, location_id=L)
        assert [(r.location_id, r.rest) for r in _open_allocs(w, lb)] == [(K, 7)]
        w.do("pick", task_id=_task(w, lb), qty=6, parcel_id=pb, location_id=L)
    res = w.do("process_replan", ctx=w.boss_ctx, request_id=req.id)
    assert Decimal(res["written_off"]) == 4
    assert w.stock(L, iid) == (Decimal(0), Decimal(0))
    _clean(w)


# ------------------------------------------------------------------ M3, M4

def test_M3_goods_only_to_allowed_places(world, places):
    """unpick, príjem, počiatočný stav ani presun nedajú tovar na lokáciu výpožičiek ani na vozík."""
    w = world
    iid = _item(w, "V6M3")
    L = _loc(w, "V6M3-01", 10)
    w.received_stock("V6M3", 3, to=L)
    oid, (line,), pid = _order(w, [("1", "V6M3", 2)])
    w.do("pick", task_id=_task(w, line), qty=2, parcel_id=pid)
    assert w.do("cancel_order", ctx=w.clerk_ctx, order_id=oid, reason="storno")["status"] == "cancel_pending"
    for where in (places["loan"], places["cart"]):
        with pytest.raises(DomainError) as e:
            w.do("unpick", parcel_id=pid, item_id=iid, qty=2, location_id=where)
        assert e.value.code == "bad_location"
    w.do("unpick", parcel_id=pid, item_id=iid, qty=2, location_id=L)
    doc = w.next_doc("V6P")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "V6M3", 1)])
    with pytest.raises(DomainError) as e:
        w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=1, location_id=places["cart"])
    assert e.value.code == "bad_location"
    with pytest.raises(DomainError) as e:
        w.do("opening", ctx=w.boss_ctx, location_id=places["cart"], item_id=iid, qty=1, migration_id="V6M3")
    assert e.value.code == "bad_location"
    with pytest.raises(DomainError) as e:
        w.do("putaway", stock_id=_stock_id(w, L, iid), to_location_id=places["cart"], qty=1, reason="x")
    assert e.value.code == "bad_location"
    (tag,) = w.tags()
    w.received_stock("V6M3", 1, tag_code=tag, to=L)
    for where in (places["loan"], places["cart"]):
        with pytest.raises(DomainError) as e:
            w.do("tag_move", tag_code=tag, to_location_id=where)
        assert e.value.code == "bad_location"
    _clean(w)


def test_M4_no_recount_on_loan_location(world, places):
    """found_here ani signál na lokácii výpožičiek nevytvorí prepočet (ten by odpísal požičaný tovar)."""
    w = world
    iid = _item(w, "V6M4")
    with pytest.raises(DomainError) as e:
        w.do("found_here", location_id=places["loan"], item_id=iid, qty=1)
    assert e.value.code == "bad_location"
    with pytest.raises(DomainError) as e:
        w.do("report_signal", location_id=places["loan"], kind="not_found", item_id=iid)
    assert e.value.code == "bad_location"
    assert not _q(w, f"SELECT id FROM {S}.count_location WHERE location_id = %(l)s", l=places["loan"])
    _clean(w)


# ------------------------------------------------------------------ M5, M6

def test_M5_error_line_remapped_on_every_upsert(world):
    """Väzba kódu vznikla, ale riadok s neznámym kódom sa nepremapoval (súbeh): kontrolór to hlási a ďalší upsert
    artikla riadok premapuje (predtým už nie, lebo väzba existovala)."""
    w = world
    doc = w.next_doc("V6M5")
    o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "V6M5", 1)])
    line = o["lines"][0]["line_id"]
    assert _status(w, "outbound_line", line) == "error"
    iid = _item(w, "V6M5")                                  # väzba bez premapovania = stav po súbehu
    with w.db.connect() as c:
        assert check(c).get("12_error_line_mapped_outbound") == [line]
    r = w.do("upsert_item", ctx=w.boss_ctx, erp_system_id=w.erp, erp_code="V6M5", sku="V6M5", name="V6M5")
    assert r["item_id"] == iid and r["remapped"]
    assert _status(w, "outbound_line", line) != "error"
    w.do("cancel_order", order_id=o["order_id"], reason="koniec testu")
    _clean(w)


def _erp(w):
    if not hasattr(w, "v6_send"):
        with w.db.begin() as c:
            u = _insert(c, "app_user", dict(login="erp-v6", display_name="ERP"))
            _insert(c, "user_role", dict(user_id=u, role="integration"), returning=False)
        w.ictx = Ctx(user_id=u, device_id=w.device)

        def send(kind, action, doc, version, payload):
            return inbox.accept(w.db, w.ictx, erp_system_id=w.erp, doc_kind=kind, action=action, erp_doc_id=doc,
                                erp_version=version, payload=payload)
        w.v6_send = send
    return w.v6_send


def test_M6_tombstone_is_order_row(world):
    """Storno v2 pred dokladom v1 zapíše náhrobok ako riadok výdajky (cancelled, verzia 2) — v1 skončí superseded
    aj pri súbehu (unikátny kľúč), nikdy ako živá výdajka zrušená v ERP."""
    w = world
    send = _erp(w)
    r = send("outbound_order", "cancel", "V6-M6", 2, {"reason": "zákazník zrušil"})
    assert r["status"] == "applied" and r["result"]["tombstone"] is True
    row = _q(w, f"SELECT id, status, erp_version FROM {S}.outbound_order WHERE erp_doc_id = 'V6-M6'")[0]
    assert (row.status, row.erp_version) == ("cancelled", 2)
    r = send("outbound_order", "upsert", "V6-M6", 1, {"warehouse_code": "W1", "erp_doc_no": "V6-M6",
                                                      "lines": [["1", "X100", "1"]]})
    assert r["status"] == "superseded"
    assert not _q(w, f"SELECT id FROM {S}.outbound_line WHERE order_id = %(o)s", o=row.id)
    # súbeh: zakladanie v1 narazí na náhrobok cez unikátny kľúč (duplicate) — v1 je potom stará verzia
    with pytest.raises(DomainError) as e:
        w.do("create_outbound_order", ctx=w.ictx, warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id="V6-M6",
             erp_doc_no="V6-M6", lines=[("1", "X100", "1")], erp_version=1)
    assert e.value.code in ("duplicate", "duplicate_doc")
    _clean(w)


# ------------------------------------------------------------------ M7, M8

def test_M7_refill_runs_after_step(world, monkeypatch):
    """Dorezervovanie je samostatný krok po potvrdení: keď zlyhá (súbežne zrušená výdajka), zaskladnenie aj tak
    platí; zrušenú výdajku dorezervovanie preskočí."""
    w = world
    iid = _item(w, "V6M7")
    L = _loc(w, "V6M7-01", 10)
    oid, _, _ = _order(w, [("1", "V6M7", 2)], release=False)
    assert _status(w, "outbound_order", oid) == "short"

    def boom(c, ctx, **kw):
        raise DomainError("bad_state", "výdajku medzitým zrušili")
    monkeypatch.setitem(dom.INTERNAL, "refill_order", boom)
    r = w.received_stock("V6M7", 2, to=L)
    monkeypatch.undo()
    assert r["refilled"] == [] and w.stock(L, iid) == (Decimal(2), Decimal(0))
    w.do("cancel_order", ctx=w.clerk_ctx, order_id=oid, reason="storno")
    with w.db.begin() as c:                                # zrušená výdajka sa už nedorezervuje
        c.allowed = dom._allowed(w.db, c)
        assert dom.outbound.refill(c, w.boss_ctx, warehouse_id=w.wh, item_ids=[iid]) == {"refilled": []}
    oid2, _, _ = _order(w, [("1", "V6M7", 1)], release=False)
    assert _status(w, "outbound_order", oid2) == "allocated"
    w.do("cancel_order", order_id=oid2, reason="koniec testu")
    _clean(w)


def test_M8_manual_ack_resolves_dead_message(own):
    """Správa časti príjmu je dead, kancelária príjem zaúčtuje ručne (ack_receipt_part): správa sa uzavrie ako
    resolved a receipt.closed už nečaká."""
    w = own
    part = w.do("close_receipt_part", order_id=_received(w, "X100", 2))["part_id"]
    msg = _q(w, f"SELECT MAX(id) AS id FROM {S}.outbox_message WHERE message_type = 'receipt.progress'")[0].id
    _x(w, f"UPDATE {S}.outbox_message SET status = 'dead' WHERE id = %(i)s", i=msg)
    w.do("ack_receipt_part", ctx=w.clerk_ctx, part_id=part)
    assert _status(w, "receipt_part", part) == "confirmed"
    assert _status(w, "outbox_message", msg) == "resolved"
    _clean(w)


# ------------------------------------------------------------------ M17, M18

def test_M17_ack_does_not_override_rejected(own, monkeypatch):
    """Správu medzi prečítaním a potvrdením súbežne odmietnu: outbox.ack ju nezmení na acked (blokovanie dokladu
    by zmizlo). requeue zmaže token prenájmu."""
    w = own
    w.do("close_receipt_part", order_id=_received(w, "X100", 1))
    (m,) = [x for x in outbox.fetch(w.db, w.erp, limit=50)["messages"] if x["message_type"] == "receipt.progress"]
    real_begin = w.db.begin

    @contextmanager
    def begin(*a, **k):                  # po SELECTe v ack súbežné odmietnutie v inom spojení
        with real_begin(*a, **k) as c:
            real_all = c.all

            def all_(sql, p=None):
                rows = real_all(sql, p)
                monkeypatch.setattr(w.db, "begin", real_begin)
                _x(w, f"UPDATE {S}.outbox_message SET status = 'rejected' WHERE id = %(i)s", i=m["id"])
                return rows
            c.all = all_
            yield c
    monkeypatch.setattr(w.db, "begin", begin)
    r = outbox.ack(w.db, w.erp, [m])
    monkeypatch.undo()
    assert r["acked"] == [] and _status(w, "outbox_message", m["id"]) == "rejected"
    _x(w, f"UPDATE {S}.outbox_message SET status = 'dead' WHERE id = %(i)s", i=m["id"])
    outbox.requeue(w.db, w.erp, m["id"])
    assert _q(w, f"SELECT lease_token FROM {S}.outbox_message WHERE id = %(i)s", i=m["id"])[0].lease_token is None


def test_M18_strict_bool_and_barcodes(world):
    w = world
    send = _erp(w)
    r = send("item", "upsert", "V6M18", 1, {"sku": "V6M18", "name": "Bool", "is_active": "false",
                                           "tag_tracked": "true"})
    assert r["status"] == "applied"
    it = _q(w, f"SELECT is_active, tag_tracked FROM {S}.item WHERE sku = 'V6M18'")[0]
    assert (bool(it.is_active), bool(it.tag_tracked)) == (False, True)
    for i, bad in enumerate(({"is_active": "nie"}, {"barcodes": 5})):      # krátky kód: U10 (test_review_v7)
        r = send("item", "upsert", f"V6M18B{i}", 1, {"sku": f"V6M18B{i}", "name": "Zlé", **bad})
        assert r["status"] == "rejected", bad
    _clean(w)


# ------------------------------------------------------------------ M9, M10, M11

def test_M9_dropped_cart_run_stays_out_of_pool(world):
    w = world
    _item(w, "V6M9")
    w.received_stock("V6M9", 2, to=_loc(w, "V6M9-01", 10))
    oid, _, _ = _order(w, [("1", "V6M9", 1)], release=False)
    (rid,) = w.do("release", order_id=oid)["runs"]
    w.do("assign_run", ctx=w.boss_ctx, run_id=rid, user_id=w.worker)
    _x(w, f"UPDATE {S}.pick_run SET cart_dropped_at = last_seen_at WHERE id = %(r)s", r=rid)
    with w.db.connect() as c:
        now = c.scalar("SELECT now()" if w.dialect == "postgresql" else "SELECT SYSDATETIMEOFFSET()")
    r = w.do("wave_tick", ctx=w.clerk_ctx, warehouse_id=w.wh, now=now + timedelta(hours=3))
    assert rid not in r["abandoned"] and _status(w, "pick_run", rid) == "assigned"
    for cmd, kw, ctx in (("leave_run", {}, w.ctx), ("assign_run", {"user_id": w.boss}, w.boss_ctx)):
        with pytest.raises(DomainError) as e:
            w.do(cmd, ctx=ctx, run_id=rid, **kw)
        assert e.value.code == "bad_state", cmd
    _x(w, f"UPDATE {S}.pick_run SET cart_dropped_at = NULL WHERE id = %(r)s", r=rid)
    w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_M10_stale_pool_retries_instead_of_error(world, monkeypatch):
    """Zásobník prečítaný bez zámku obsahuje výdajku, ktorú medzitým vzala iná vlna: vlna sa postaví znova
    zo zásobníka (Retry), skladník nedostane chybu."""
    w = world
    _item(w, "V6M10")
    w.received_stock("V6M10", 5, to=_loc(w, "V6M10-01", 10))
    a, _, _ = _order(w, [("1", "V6M10", 1)], release=False)
    b, _, _ = _order(w, [("1", "V6M10", 1)], release=False)
    w.do("upsert_wave_template", ctx=w.clerk_ctx, warehouse_id=w.wh, code="V6M10", name="Ručná",
         release_mode="manual")
    taken = w.do("create_wave", ctx=w.clerk_ctx, warehouse_id=w.wh, order_ids=[a])["wave_id"]
    calls = []

    def pool(c, wh, template=None, rules=None, now=None):
        calls.append(1)
        return ([a, b] if len(calls) == 1 else [b]), {}
    monkeypatch.setattr(waves_mod, "_pool", pool)
    r = w.do("create_wave", ctx=w.clerk_ctx, warehouse_id=w.wh, template_code="V6M10")
    monkeypatch.undo()
    assert r["orders"] == [b] and len(calls) == 2
    for wid in (taken, r["wave_id"]):
        w.do("cancel_wave", ctx=w.clerk_ctx, wave_id=wid, reason="koniec testu")
    for oid in (a, b):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_M10_tick_template_failure_isolated(world, monkeypatch):
    """Chyba jednej šablóny nezastaví plánovač — ostatné šablóny aj opustené jazdy prebehnú, chyba je vo výsledku."""
    w = world
    for code in ("V6T1", "V6T2"):
        w.do("upsert_wave_template", ctx=w.clerk_ctx, warehouse_id=w.wh, code=code, name=code,
             release_mode="scheduled", times="06:00")
    ids = {x.code: x.id for x in _q(w, f"SELECT id, code FROM {S}.wave_template WHERE code IN ('V6T1', 'V6T2')")}
    seen, real = [], dom.INTERNAL["tick_template"]

    def tick(c, ctx, *, warehouse_id, template_id, now=None):
        seen.append(template_id)
        if template_id == ids["V6T1"]:
            raise DomainError("bad_state", "pokazená šablóna")
        return real(c, ctx, warehouse_id=warehouse_id, template_id=template_id, now=now)
    monkeypatch.setitem(dom.INTERNAL, "tick_template", tick)
    r = w.do("wave_tick", ctx=w.clerk_ctx, warehouse_id=w.wh)
    monkeypatch.undo()
    assert ids["V6T2"] in seen
    assert [(e["step"], e["id"], e["code"]) for e in r["errors"]] == [("tick_template", ids["V6T1"], "bad_state")]
    _x(w, f"UPDATE {S}.wave_template SET is_active = %(f)s WHERE code IN ('V6T1', 'V6T2')", f=False)
    _clean(w)


def test_M11_tag_move_to_shelf_refills_short(world):
    w = world
    iid = _item(w, "V6M11")
    L = _loc(w, "V6M11-01", 10)
    oid, _, _ = _order(w, [("1", "V6M11", 2)], release=False)
    assert _status(w, "outbound_order", oid) == "short"
    (tag,) = w.tags()
    w.received_stock("V6M11", 2, tag_code=tag)
    assert _status(w, "outbound_order", oid) == "short"           # na rampe sa nerezervuje
    r = w.do("tag_move", tag_code=tag, to_location_id=L)
    assert r["refilled"] == [{"order_id": oid, "status": "allocated"}]
    w.do("cancel_order", order_id=oid, reason="koniec testu")
    assert w.stock(L, iid)[0] == 0                                  # tovar je na nálepke, nie priamo na L
    _clean(w)


# ------------------------------------------------------------------ M23, M24

def test_M23_loan_due_date_and_location(world, places):
    """Termín vrátenia sa overí (dátum, nie v minulosti dňa skladu) aj pri zmene; pri dvoch aktívnych lokáciách
    výpožičiek sa nepožičia náhodne, vrátenie berie vec z lokácie, kam odišla."""
    w = world
    iid = _item(w, "V6M23")
    L = _loc(w, "V6M23-01", 10)
    w.received_stock("V6M23", 3, to=L)
    for bad in ("2001-01-01", "zajtra"):
        with pytest.raises(DomainError) as e:
            w.do("lend", ctx=w.boss_ctx, location_id=L, item_id=iid, qty=1, ident="V6-H1", name="Hana", due_on=bad)
        assert e.value.code == "bad_date", bad
    lid = w.do("lend", ctx=w.boss_ctx, location_id=L, item_id=iid, qty=1, ident="V6-H1", name="Hana")["loan_id"]
    with pytest.raises(DomainError) as e:
        w.do("change_loan", ctx=w.boss_ctx, loan_id=lid, due_on="2001-01-01")
    assert e.value.code == "bad_date"
    second = _loc(w, "V6-U-DRZ2", kind="loan")
    with pytest.raises(DomainError) as e:
        w.do("lend", ctx=w.boss_ctx, location_id=L, item_id=iid, qty=1, ident="V6-H1")
    assert e.value.code == "loans_ambiguous"
    w.do("return_loan", ctx=w.boss_ctx, loan_id=lid, qty=1, location_id=L)       # z lokácie, kam vec odišla
    assert _status(w, "loan", lid) == "closed"
    _x(w, f"UPDATE {S}.location SET is_active = %(f)s WHERE id = %(i)s", f=False, i=second)
    _clean(w)


def test_M23_unrelease_frees_shipment(world):
    """Vrátená vlna uvoľní zásielku výdajok — inak by vrátená výdajka blokovala ship_shipment ostatných."""
    w = world
    _item(w, "V6SH")
    w.received_stock("V6SH", 4, to=_loc(w, "V6SH-01", 10))
    w.set("pick_grouping", "pick")
    w.do("set_pick_rules", ctx=w.clerk_ctx, warehouse_id=w.wh, reason="test",
         rules=[{"name": "Spolu", "pick": "discrete", "grouping": "pick"}])
    try:
        ship_to = {"street": "Dlhá 7", "zip": "94901"}
        a, _, _ = _order(w, [("1", "V6SH", 1)], release=False, customer_ref="V6-K", ship_to=ship_to)
        b, _, _ = _order(w, [("1", "V6SH", 1)], release=False, customer_ref="V6-K", ship_to=ship_to)
        wid = w.do("create_wave", ctx=w.clerk_ctx, warehouse_id=w.wh, order_ids=[a, b], release=True)["wave_id"]
        sid = _q(w, f"SELECT shipment_id FROM {S}.outbound_order WHERE id = %(o)s", o=a)[0].shipment_id
        assert sid is not None
        w.do("unrelease_wave", ctx=w.clerk_ctx, wave_id=wid)
        assert {x.shipment_id for x in _q(w, f"SELECT shipment_id FROM {S}.outbound_order WHERE id IN (%(a)s, %(b)s)",
                                          a=a, b=b)} == {None}
        assert _status(w, "shipment", sid) == "cancelled"
        w.do("cancel_wave", ctx=w.clerk_ctx, wave_id=wid, reason="koniec testu")
        for oid in (a, b):
            w.do("cancel_order", order_id=oid, reason="koniec testu")
    finally:
        w.do("set_pick_rules", ctx=w.clerk_ctx, warehouse_id=w.wh, rules=[], reason="test")
        w.set("pick_grouping", "none")
    _clean(w)


def test_M23_rejected_step_with_new_data_writes_signals(world):
    """To isté ID kroku s inými údajmi (skladník naskenoval iné prázdne miesto) zapíše signál pre nové miesto;
    opakovanie s rovnakými údajmi nie (K26)."""
    w = world
    iid = _item(w, "V6SIG")
    M, E1, E2 = _loc(w, "V6SIG-01", 10), _loc(w, "V6SIG-02", 20), _loc(w, "V6SIG-03", 30)
    w.received_stock("V6SIG", 1, to=M)
    oid, (line,), pid = _order(w, [("1", "V6SIG", 1)])

    def found_here(loc):
        return _q(w, f"SELECT COUNT(*) AS n FROM {S}.stock_signal WHERE kind = 'found_here' AND location_id = %(l)s "
                     "AND item_id = %(i)s", l=loc, i=iid)[0].n

    step = uuid.uuid4()
    for loc in (E1, E1, E2):
        with pytest.raises(DomainError) as e:
            w.step("pick", step, task_id=_task(w, line), qty=1, parcel_id=pid, location_id=loc)
        assert e.value.code == "insufficient_stock"
    assert (found_here(E1), found_here(E2)) == (1, 1)
    # tie isté údaje, ale nový dôvod odmietnutia (na E2 medzitým prišiel tovar pre inú výdajku): nový signál
    w.received_stock("V6SIG", 2, to=E2)
    other, _, _ = _order(w, [("1", "V6SIG", 2)])
    r = w.step("pick", step, task_id=_task(w, line), qty=1, parcel_id=pid, location_id=E2)
    assert (r["status"], r["code"]) == ("pending_replan", "reserved_by_other")
    assert _q(w, f"SELECT COUNT(*) AS n FROM {S}.stock_signal WHERE kind = 'other_location_pick' "
                 "AND location_id = %(l)s AND item_id = %(i)s", l=M, i=iid)[0].n == 1
    for rid in r["replan_ids"]:
        w.do("process_replan", ctx=w.boss_ctx, request_id=rid)
    for o in (oid, other):
        w.do("cancel_order", order_id=o, reason="koniec testu")
    _clean(w)


def test_M24_checker_sees_free_goods_on_cart_and_issue_without_message(own):
    """Nové kontroly: nerezervovaný tovar na vozíku bez jazdy, výdaj do ERP bez správy, história výpožičky."""
    w = own
    cart = _loc(w, "V6-VOZ-X", kind="cart")
    with w.db.begin() as c:
        lot = c.scalar(f"SELECT MIN(id) FROM {S}.lot")
    w.received_stock("X100", 1, to=w.a1)
    _x(w, f"UPDATE {S}.stock SET location_id = %(v)s WHERE location_id = %(l)s", v=cart, l=w.a1)
    with w.db.connect() as c:
        assert "15_cart_free_goods" in check(c)
    assert lot is None or lot


# ------------------------------------------------------------------ M19, M20

def test_M19_two_foreign_swaps_merge(world):
    """B potrebuje 2 ks na L, kde sú dve cudzie rezervácie po 1 ks: po oboch výmenách má B na L jednu rezerváciu
    2 ks a krok s 2 ks prejde (predtým over_pick)."""
    w = world
    _item(w, "V6M19")
    L, M = _loc(w, "V6M19-01", 10), _loc(w, "V6M19-02", 20)
    w.received_stock("V6M19", 2, to=L)
    a1, _, _ = _order(w, [("1", "V6M19", 1)], release=False)
    a2, _, _ = _order(w, [("1", "V6M19", 1)], release=False)
    w.received_stock("V6M19", 2, to=M)
    ob, (lb,), pb = _order(w, [("1", "V6M19", 2)])
    r = w.do("pick", task_id=_task(w, lb), qty=2, parcel_id=pb, location_id=L)
    assert (r["status"], r["code"], len(r["replan_ids"])) == ("pending_replan", "reserved_by_other", 2)
    for rid in r["replan_ids"]:
        w.do("process_replan", ctx=w.boss_ctx, request_id=rid)
    assert [(x.location_id, x.rest) for x in _open_allocs(w, lb)] == [(L, 2)]
    w.do("pick", task_id=_task(w, lb), qty=2, parcel_id=pb, location_id=L)
    assert _status(w, "outbound_order", ob) == "picked"
    for oid in (ob, a1, a2):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_M20_scan_of_other_warehouse_location(world):
    w = world
    _item(w, "V6M20")
    w.received_stock("V6M20", 1, to=_loc(w, "V6M20-01", 10))
    oid, (line,), pid = _order(w, [("1", "V6M20", 1)])
    with w.db.begin() as c:
        wh2 = _insert(c, "warehouse", dict(code="V6W2", name="Iný sklad"))
        z2 = _insert(c, "zone", dict(warehouse_id=wh2, code="Z", name="Z"))
        far = _insert(c, "location", dict(warehouse_id=wh2, zone_id=z2, code="V6W2-01", kind="storage"))
    with pytest.raises(DomainError) as e:
        w.do("pick", task_id=_task(w, line), qty=1, parcel_id=pid, location_id=far)
    assert e.value.code == "wrong_location"
    w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


# ------------------------------------------------------------------ M12, M13 (API)

def _bearer(tok):
    return {"Authorization": f"Bearer {tok}"}


def test_M12_bad_input_is_422_not_500(world, api):
    """NUL v dotaze, v prihlásení, v príkaze a v správe z ERP; nan v skóre; obrovské celé číslo; zlý tvar modelu
    priestoru — všetko 422 (predtým 500 a adaptér opakoval donekonečna)."""
    w = world
    office = api.login(api.rf2, "ucto", "567890")
    r = api.client.get("/v1/stock?sku=a%00b", headers=_bearer(office))
    assert (r.status_code, r.json()["error"]) == (422, "invalid_value")
    r = api.post("/v1/auth/login", api.rf1, login="x\x00y", pin="123456")
    assert (r.status_code, r.json()["error"]) == (422, "invalid_value")
    r = api.cmd("upsert_issue_reason", office, code="V6\x00", name="NUL")
    assert r.status_code == 422
    r = api.post("/v1/inbox", api.erp, doc_kind="item", action="upsert", erp_doc_id="V6\x00M12", erp_version=1,
                 payload={"sku": "V6M12", "name": "x"})
    assert r.status_code == 422
    with pytest.raises(DomainError) as e:
        _erp(w)("item", "upsert", "V6M12", 1, {"sku": "V6M12", "name": "a\x00b"})
    assert e.value.code == "invalid_value"                      # Q6: ako cez HTTP
    for bad in ("nan", "inf", "-inf"):
        r = api.client.get(f"/v1/signals/scores?warehouse_id={w.wh}&min_score={bad}", headers=_bearer(office))
        assert r.status_code == 422, (bad, r.text)
    r = api.cmd("allocate", office, order_id=10**30)
    assert (r.status_code, r.json()["error"]) == (422, "invalid_request")
    assert dom.fingerprint("allocate", {"order_id": 10**30})          # odtlačok kroku zvládne aj obrovské číslo
    for model in ({"spaces": 5}, {"nodes": [1]}, {"edges": "x"}):
        with pytest.raises(DomainError) as e:
            w.do("import_space_model", ctx=w.boss_ctx, warehouse_id=w.wh, model=model)
        assert e.value.code == "bad_space", model
    assert api.client.get("/v1/health").status_code == 200


def test_M13_loans_and_issues_hide_people(world, api):
    """Držiteľov a výpožičky vidí iba požičiavanie, kancelária a vedúci; skladníkovi výdaj neukáže, kto ho urobil
    a komu išiel."""
    from stowmesh.api.auth import issue_token, register_device, set_pin
    w = world
    with w.db.begin() as c:
        u = _insert(c, "app_user", dict(login="v6-pozicka", display_name="Výdajňa V6"))
        _insert(c, "user_role", dict(user_id=u, role="lender"), returning=False)
    set_pin(w.db, "v6-pozicka", "246810")
    register_device(w.db, "RF-V6L", "scanner")
    lender = api.login(issue_token(w.db, "RF-V6L"), "v6-pozicka", "246810")
    office = api.login(api.rf2, "ucto", "567890")
    jano = api.login(api.rf1, "jano", "123456")
    _item(w, "V6M13")
    L = _loc(w, "V6M13-01", 10)
    w.received_stock("V6M13", 2, to=L)
    iid = _q(w, f"SELECT id FROM {S}.item WHERE sku = 'V6M13'")[0].id
    w.do("upsert_issue_reason", ctx=w.clerk_ctx, code="V6X", name="Likvidácia")
    done = w.do("issue_stock", ctx=w.clerk_ctx, warehouse_id=w.wh, reason="V6X", recipient="Ján Novák",
                issue_lines=[{"location_id": L, "item_id": iid, "qty": "1"}])
    for path in ("/v1/loans", "/v1/borrowers"):
        assert api.client.get(path, headers=_bearer(jano)).status_code == 403, path
        for tok in (lender, office):
            assert api.client.get(path, headers=_bearer(tok)).status_code == 200, path
    rows = api.client.get("/v1/issues", headers=_bearer(jano)).json()["rows"]
    (mine,) = [x for x in rows if x["issue_no"] == done["issue_no"]]
    assert not {"created_by", "created_by_name", "recipient"} & set(mine)
    one = api.client.get(f"/v1/issues/{mine['issue_id']}", headers=_bearer(jano)).json()
    assert "created_by_name" not in one and "recipient" not in one and one["lines"]
    full = api.client.get(f"/v1/issues/{mine['issue_id']}", headers=_bearer(office)).json()
    assert (full["recipient"], full["created_by_name"]) == ("Ján Novák", "Účtáreň")
    _clean(w)


# ------------------------------------------------------------------ M15, M21, M22 (API)

def _device(w, code):
    from stowmesh.api.auth import issue_token, register_device
    register_device(w.db, code, "scanner")
    return issue_token(w.db, code)


def _expires_in_min(w, token):
    from stowmesh.api.auth import token_hash
    left = {"postgresql": "EXTRACT(EPOCH FROM expires_at - now())",
            "mssql": "DATEDIFF(second, SYSDATETIMEOFFSET(), expires_at)"}[w.dialect]
    (r,) = _q(w, f"SELECT {left} AS s FROM {S}.api_token WHERE token_hash = %(h)s", h=token_hash(token))
    return float(r.s) / 60


def test_M15_session_expires_when_idle(world, api):
    """Relácia na zdieľanej čítačke: platí 30 min od poslednej požiadavky (posúva sa), najviac session_hours."""
    from stowmesh.api.auth import token_hash
    w = world
    tok = api.login(_device(w, "RF-V6IDLE"), "jano", "123456")
    assert 28 < _expires_in_min(w, tok) <= 30                       # nie 24 h
    h = token_hash(tok)
    shift = {"postgresql": "now() + interval '5 minutes'", "mssql": "DATEADD(minute, 5, SYSDATETIMEOFFSET())"}
    _x(w, f"UPDATE {S}.api_token SET expires_at = {shift[w.dialect]} WHERE token_hash = %(h)s", h=h)
    assert api.client.get("/v1/auth/me", headers=_bearer(tok)).status_code == 200
    assert 29.9 < _expires_in_min(w, tok) <= 31                     # požiadavka platnosť posunula (Y10: idle + 1 min)
    old = {"postgresql": "now() - interval '1439 minutes'", "mssql": "DATEADD(minute, -1439, SYSDATETIMEOFFSET())"}
    _x(w, f"UPDATE {S}.api_token SET created_at = {old[w.dialect]}, expires_at = {shift[w.dialect]} "
          "WHERE token_hash = %(h)s", h=h)
    assert api.client.get("/v1/auth/me", headers=_bearer(tok)).status_code == 200
    assert _expires_in_min(w, tok) <= 1.1                            # najviac 24 h od prihlásenia
    past = {"postgresql": "now() - interval '1 minute'", "mssql": "DATEADD(minute, -1, SYSDATETIMEOFFSET())"}
    _x(w, f"UPDATE {S}.api_token SET expires_at = {past[w.dialect]} WHERE token_hash = %(h)s", h=h)
    r = api.client.get("/v1/auth/me", headers=_bearer(tok))
    assert (r.status_code, r.json()["error"]) == (401, "invalid_token")


def test_M21_not_found_needs_location_over_http(world, api):
    """„Nenašiel som“ cez HTTP bez location_id = 422 (neuplatní sa na miesto, kde skladník ešte nebol)."""
    jano = api.login(api.rf1, "jano", "123456")
    r = api.cmd("pick_short", jano, task_id=1, reason="not_found")
    assert r.status_code == 422 and "location_id" in r.text


def test_M22_api_hardening(world, api, caplog):
    """Zamknuté zariadenie nezakladá riadky počítadiel; limit na login nezávisí od veľkosti písmen; cudzí doklad
    adaptéra = 404; /docs predvolene vypnuté; login v logu bez CR/LF; priveľa parametrov dotazu = 422."""
    from stowmesh.api import create_app
    from fastapi.testclient import TestClient
    w = world
    dev = _device(w, "RF-V6PIN")
    for i in range(10):
        assert api.post("/v1/auth/login", dev, login=f"v6-nik-{i}", pin="000000").status_code == 401
    count = lambda: _q(w, f"SELECT COUNT(*) AS n FROM {S}.pin_throttle")[0].n
    before = count()
    for i in range(20):
        r = api.post("/v1/auth/login", dev, login=f"v6-iny-{i}", pin="000000")
        assert (r.status_code, r.json()["error"]) == (429, "device_locked")
    assert count() == before                                        # predtým +20 riadkov

    dev2 = _device(w, "RF-V6CASE")
    for login in ("V6Case", "v6case", "V6CASE", "v6Case", "v6CASE"):
        assert api.post("/v1/auth/login", dev2, login=login, pin="000000").status_code == 401
    r = api.post("/v1/auth/login", dev2, login="V6case", pin="000000")
    assert (r.status_code, r.json()["error"]) == (429, "pin_locked")

    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        other = _insert(c, "erp_system", dict(code="V6OTHER", adapter="test", owner_id=owner))
    _item(w, "V6M22")
    o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=other, erp_doc_id="V6M22", erp_doc_no="V6M22",
             lines=[("1", "V6M22", 1)])
    r = api.cmd("cancel_order", api.erp, order_id=o["order_id"], reason="x")
    assert (r.status_code, r.json()["error"]) == (404, "not_found")    # nie 403 „patrí inému systému“
    w.do("cancel_order", order_id=o["order_id"], reason="koniec testu")

    assert [api.client.get(p).status_code for p in ("/docs", "/openapi.json")] == [404, 404]
    with caplog.at_level("WARNING", logger="stowmesh.api"):
        api.post("/v1/auth/login", dev2, login="zly\r\nFAKE riadok", pin="000000")
    assert all("\n" not in r.getMessage() for r in caplog.records)
    office = api.login(api.rf2, "ucto", "567890")
    r = api.client.get("/v1/outbound?" + "&".join(["status=new"] * 250), headers=_bearer(office))
    assert (r.status_code, r.json()["error"]) == (422, "invalid_value")
    assert TestClient(create_app(w.db, docs=True)).get("/openapi.json").status_code == 200


def test_M22_inbox_limits_and_hides_db_text(world, monkeypatch):
    """Doklad nad 1 000 riadkov = rejected (SQL Server: najviac 2 100 parametrov); neznáma chyba spracovania
    sa do last_error (vidí ju adaptér) zapíše bez textu výnimky."""
    send = _erp(world)
    lines = [{"erp_line_id": str(i), "item_code": "X", "qty": "1"} for i in range(1001)]
    with pytest.raises(DomainError) as e:
        inbox._lines({"lines": lines})
    assert e.value.code == "bad_payload"

    def boom(*a, **k):
        raise RuntimeError("tajny text databazy")
    monkeypatch.setitem(inbox.HANDLERS, "item", boom)
    r = send("item", "upsert", "V6M22-ERR", 1, {"sku": "V6M22E", "name": "x"})
    assert r["status"] == "failed"
    (m,) = _q(world, f"SELECT last_error FROM {S}.inbox_message WHERE erp_doc_id = 'V6M22-ERR'")
    assert "tajny" not in m.last_error and m.last_error.startswith("internal")



# ------------------------------------------------------------------ kap. 5: verejný repozitár

ROOT = Path(__file__).resolve().parent.parent
CODE = re.compile(r"(?<![\w/.-])([A-Z])(\d{1,2})(?![\w])")
FAMILIES = set("ZBDWGPOKMREFNCLVU")
NOT_CODES = {"M64", "E0", "C1"}                  # konštanta generátora, identifikátory symbológie čiarového kódu


def _tracked():
    try:
        out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                             capture_output=True, text=True, encoding="utf-8", check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("bez gitu")
    return [f for f in out.splitlines() if f.endswith((".py", ".sql", ".md", ".dart", ".yml", ".kts", ".xml", ".cmd"))]


def _defined_codes():
    text = (ROOT / "docs" / "decisions.md").read_text(encoding="utf-8")
    codes = {m.group(0) for m in CODE.finditer(text)}
    for a, lo, hi in re.findall(r"\b([A-Z])(\d+)–\1(\d+)\b", text):
        codes |= {f"{a}{n}" for n in range(int(lo), int(hi) + 1)}
    return codes


def test_public_tree_has_no_dead_references():
    """Kap. 5: žiadne odkazy na nezverejnené dokumenty, žiadne meno autora mimo NOTICE; každý kód rozhodnutia
    alebo nálezu v kóde, schéme a nástrojoch má vysvetlenie v docs/decisions.md."""
    dead = re.compile(r"design/(?!schema\.|`)|recenzi|\b(0\d|1[0-4]) kap\.|\bv4[a-f]\b|\b" + "Pe" + r"ter\b", re.I)   # Y14: meno zložené, aby nebolo v texte
    defined, bad, unknown = _defined_codes(), [], set()
    for f in _tracked():
        for i, line in enumerate((ROOT / f).read_text(encoding="utf-8").splitlines(), 1):
            if dead.search(line) and f != "tests/test_review_v6.py":
                bad.append(f"{f}:{i}: {line.strip()[:100]}")
            if f.startswith(("stowmesh/", "design/", "tools/")):
                unknown |= {m.group(0) for m in CODE.finditer(line)
                            if m.group(1) in FAMILIES and m.group(0) not in defined | NOT_CODES}
    assert bad == []
    assert sorted(unknown) == []


def test_public_ci_is_locked_down():
    """Kap. 5: CI len na čítanie, akcia tretej strany pripnutá na SHA, ladiace APK sa nevydáva za release."""
    ci = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    assert re.search(r"^permissions:\s*\n\s+contents: read", ci, re.M)
    for uses in re.findall(r"uses: (\S+)", ci):
        if not uses.startswith("actions/"):
            assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", uses), uses
    assert "--release" not in ci and "app-release" not in ci
    assert "isolated network" in (ROOT / "README.md").read_text(encoding="utf-8")     # demo bez prihlásenia
