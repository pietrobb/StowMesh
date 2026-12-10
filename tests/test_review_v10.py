"""Nálezy S1–S6 (docs/decisions.md; piata code review publikovaného kódu) — regresné testy. Oba dialekty,
kontrolór po module.

S1: mladá požiadavka na preplánovanie zastavila dorezervovanie artikla, aj keď o tovar nesúperila; kontrolór mlčal.
S2: limiter vlákien kontroly tela sa zasekol pri viacerých slučkách udalostí.
S3: požiadavka na preplánovanie zrušenej výdajky ostala otvorená a blokovala dorezervovanie.
S4: ten istý hlboký alebo nečitateľný vstup dostal rôzne odpovede podľa escape a tokenu; drobnosti (tracking,
    premenné prostredia, kód None).
S5: nová verzia výdajky uvoľnila tovar bez dorezervovania podľa priority.
S6: predkontrola tela s escape prechádzala celé telo v slučke udalostí.
"""
import threading
import time
from decimal import Decimal

from stowmesh.core import Replan, add_replan
from stowmesh.domain import _allowed
from stowmesh.invariants import check
from tests.test_review_v6 import _clean, _item, _loc, _open_allocs, _order, _q, _status, _task, api  # noqa: F401
from tests.test_review_v7 import _age_stock

S = "stowmesh"


def _alloc(w, line_id):
    return _q(w, f"SELECT id FROM {S}.allocation WHERE outbound_line_id = %(l)s AND status = 'open'", l=line_id)[0].id


def _replan(w, location_id, item_id, alloc_id, reason, **kw):
    with w.db.begin() as c:
        c.allowed = _allowed(w.db, c)
        return add_replan(c, w.boss_ctx, Replan(w.wh, location_id, item_id, alloc_id, reason, **kw))


def _short_since(w, order_id, minutes):
    """História stavov výdajky staršia o minutes (história je nemenná — trigger sa na chvíľu vypne)."""
    pg = w.dialect == "postgresql"
    trig = (("ALTER TABLE {S}.status_history DISABLE TRIGGER status_history_immutable",
             "ALTER TABLE {S}.status_history ENABLE TRIGGER status_history_immutable") if pg else
            ("DISABLE TRIGGER {S}.status_history_immutable ON {S}.status_history",
             "ENABLE TRIGGER {S}.status_history_immutable ON {S}.status_history"))
    shift = "changed_at - make_interval(mins => %(m)s)" if pg else "DATEADD(minute, -%(m)s, changed_at)"
    with w.db.begin() as c:
        c.execute(trig[0].format(S=S))
        c.execute(f"UPDATE {S}.status_history SET changed_at = {shift} "
                  "WHERE entity = 'outbound_order' AND entity_id = %(o)s", {"m": minutes, "o": order_id})
        c.execute(trig[1].format(S=S))


# ------------------------------------------------------------------ S1: iba súperiace požiadavky, bez ohľadu na vek

def test_S1_young_replan_is_processed_before_refill(world):
    """Mladá požiadavka uvoľnenej výdajky A sa po príjme spracuje hneď a zvyšok tovaru dostane neuvoľnená S
    (predtým dorezervovanie čakalo, kým požiadavka nebola staršia ako 2 min — pri stálom prúde nikdy)."""
    w = world
    _item(w, "V10S1")
    L, M = _loc(w, "V10S1-01", 10), _loc(w, "V10S1-02", 20)
    w.received_stock("V10S1", 4, to=L)
    oa, (la,), _ = _order(w, [("1", "V10S1", 2)], priority=50)
    ox, (lx,), _ = _order(w, [("1", "V10S1", 2)])
    os_, _, _ = _order(w, [("1", "V10S1", 2)], release=False, priority=90)
    assert _status(w, "outbound_order", os_) == "short"
    with w.deferred_replans():
        (rid,) = w.do("pick_short", task_id=_task(w, lx), location_id=L)["replans"]
    r = w.received_stock("V10S1", 5, to=M)
    assert r["refilled"] == [{"order_id": os_, "status": "allocated"}]
    assert _status(w, "replan_request", rid) == "done"
    assert [x.location_id for x in _open_allocs(w, la)] == [M]
    for oid in (oa, ox, os_):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_S1_swap_request_does_not_block_refill(world):
    """Výmena so žiadateľom (reserved_by_other) voľný tovar nepotrebuje — dorezervovanie artikla nezastaví."""
    w = world
    iid = _item(w, "V10S1R")
    L, M = _loc(w, "V10S1R-01", 10), _loc(w, "V10S1R-02", 20)
    w.received_stock("V10S1R", 2, to=L)
    oa, (la,), _ = _order(w, [("1", "V10S1R", 2)])
    os_, _, _ = _order(w, [("1", "V10S1R", 2)], release=False, priority=90)
    al = _alloc(w, la)
    rid = _replan(w, L, iid, al, "reserved_by_other", qty=Decimal(1), for_allocation_id=al)
    r = w.received_stock("V10S1R", 2, to=M)
    assert r["refilled"] == [{"order_id": os_, "status": "allocated"}]
    assert _status(w, "replan_request", rid) == "open"
    w.do("process_replan", ctx=w.boss_ctx, request_id=rid)
    for oid in (oa, os_):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_S1_checker_waits_only_first_30_min_of_short(world):
    """Súperiaca požiadavka ospravedlní výdajku short s voľným tovarom iba prvých 30 min jej stavu short
    (predtým bez ohraničenia — stály prúd mladých požiadaviek kontrolór neodhalil)."""
    w = world
    iid = _item(w, "V10S1I")
    L, M = _loc(w, "V10S1I-01", 10), _loc(w, "V10S1I-02", 20)
    w.received_stock("V10S1I", 2, to=L)
    oa, (la,), _ = _order(w, [("1", "V10S1I", 2)])
    os_, _, _ = _order(w, [("1", "V10S1I", 2)], release=False, priority=90)
    rid = _replan(w, L, iid, _alloc(w, la), "expired")
    with w.deferred_replans():
        assert w.received_stock("V10S1I", 3, to=M)["refilled"] == []
    _age_stock(w, M, iid, 31)
    with w.db.connect() as c:
        assert "12_short_refill_stale" not in check(c)
    _short_since(w, os_, 31)
    with w.db.connect() as c:
        assert check(c).get("12_short_refill_stale") == [os_]
    t = w.do("wave_tick", ctx=w.clerk_ctx, warehouse_id=w.wh)
    assert {"order_id": os_, "status": "allocated"} in t["refilled"] and not t["errors"]
    assert _status(w, "replan_request", rid) == "done"
    for oid in (oa, os_):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


# ------------------------------------------------------------------ S3: storno zruší požiadavky svojich rezervácií

def test_S3_cancel_closes_replan_and_refills(world):
    """Storno výdajky A s otvorenou požiadavkou na preplánovanie: požiadavka sa zruší a uvoľnený tovar hneď dostane
    výdajka short (predtým požiadavka visela, dorezervovanie čakalo a kontrolór hlásil 12_replan_closed_allocation)."""
    w = world
    iid = _item(w, "V10S3")
    L = _loc(w, "V10S3-01", 10)
    w.received_stock("V10S3", 2, to=L)
    oa, (la,), _ = _order(w, [("1", "V10S3", 2)])
    os_, _, _ = _order(w, [("1", "V10S3", 2)], release=False, priority=90)
    rid = _replan(w, L, iid, _alloc(w, la), "expired")
    r = w.do("cancel_order", order_id=oa, reason="storno")
    assert r["refilled"] == [{"order_id": os_, "status": "allocated"}]
    assert _status(w, "replan_request", rid) == "cancelled"
    _clean(w)
    w.do("cancel_order", order_id=os_, reason="koniec testu")
    _clean(w)


# ------------------------------------------------------------------ S5: nová verzia výdajky dorezervuje

def test_S5_new_version_refills_by_priority(world):
    """Verzia 2 výdajky C odoberie riadok: uvoľnený tovar hneď dostane výdajka short s vyššou prioritou (predtým
    ho mohlo vziať ručné allocate výdajky s nižšou)."""
    w = world
    iid = _item(w, "V10S5")
    _item(w, "V10S5B")
    L = _loc(w, "V10S5-01", 10)
    w.received_stock("V10S5", 2, to=L)
    w.received_stock("V10S5B", 1, to=L)
    oc, _, _ = _order(w, [("1", "V10S5", 2), ("2", "V10S5B", 1)], release=False)
    low, _, _ = _order(w, [("1", "V10S5", 2)], release=False, priority=1)
    high, _, _ = _order(w, [("1", "V10S5", 2)], release=False, priority=90)
    r = w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2, lines=[("2", "V10S5B", 1)])
    assert r["removed"] == 1 and r["refilled"] == [{"order_id": high, "status": "allocated"}]
    assert (_status(w, "outbound_order", high), _status(w, "outbound_order", low)) == ("allocated", "short")
    assert w.stock(L, iid) == (Decimal(2), Decimal(2))
    for oid in (oc, low, high):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


# ------------------------------------------------------------------ S2: limiter kontroly tela pre každú slučku

def test_S2_body_check_limiter_per_event_loop(world):
    """12 súbežných požiadaviek s escapovaným emoji, každá vo vlastnej slučke udalostí (TestClient bez with):
    všetky dostanú odpoveď (predtým spoločný limiter 2 vlákien ostal obsadený a ďalšie požiadavky viseli navždy)."""
    from fastapi.testclient import TestClient
    from stowmesh.api import create_app
    client = TestClient(create_app(world.db))
    body = '{"x": "\\ud83d\\ude00", "y": "%s"}' % ("z" * 2000)
    codes = []

    def post():
        r = client.post("/v1/inbox", content=body, headers={"Content-Type": "application/json"})
        codes.append(r.status_code)
    deadline = time.monotonic() + 30
    for _ in range(3):
        threads = [threading.Thread(target=post, daemon=True) for _ in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(max(0.0, deadline - time.monotonic()))
    assert len(codes) == 36 and set(codes) == {401}, codes        # platný pár prejde kontrolou, chýba token


# ------------------------------------------------------------------ S4, S6: ten istý zlý vstup = tá istá odpoveď

def _deep(n):
    return '{"a":' * n + "1" + "}" * n


def test_S4_deep_body_same_code_with_and_without_escape(world, api):
    """Príliš hlboké telo = 422 invalid_value bez escape, s escapovanou diakritikou aj s escapovaným párom, s tokenom
    aj bez neho (predtým podľa escape invalid_request alebo invalid_value, bez tokenu 401 alebo 422)."""
    erp = {"Authorization": f"Bearer {api.erp}", "Content-Type": "application/json"}
    anon = {"Content-Type": "application/json"}
    for n in (70, 20000):
        for k, name in enumerate(("Kod", "K\\u00e9d", "K\\ud83d\\ude00d")):
            body = ('{"doc_kind":"item","action":"upsert","erp_doc_id":"V10S4-%d-%d","erp_version":1,'
                    '"payload":{"sku":"V10S4","name":"%s","x":%s}}') % (n, k, name, _deep(n))
            for head in (erp, anon) if n < 1000 else (erp,):     # telo nad 64 KB chce najprv token (Q8)
                r = api.client.post("/v1/inbox", content=body, headers=head)
                assert (r.status_code, r.json()["error"]) == (422, "invalid_value"), (n, name, r.text[:200])
    _clean(world)


def test_S4_raw_nul_body_is_unreadable(api):
    """Telo v UTF-16 (surové bajty NUL) je nečitateľné telo — invalid_request ako iné telo mimo UTF-8."""
    body = '{"doc_kind":"item","action":"upsert","erp_doc_id":"V10S4N","erp_version":1,"payload":{}}'
    r = api.client.post("/v1/inbox", content=body.encode("utf-16-le"),
                        headers={"Authorization": f"Bearer {api.erp}", "Content-Type": "application/json"})
    assert (r.status_code, r.json()["error"]) == (422, "invalid_request"), r.text
    assert "Telo požiadavky" in r.json()["message"]


def test_S4_long_tracking_number_one_code(world, api):
    """Číslo zásielky dlhšie ako 64 znakov = invalid_value pri každej dĺžke (predtým nad 200 invalid_request)."""
    from tests.test_review_v8 import _login_role
    w = world
    _item(w, "V10S4T")
    L = _loc(w, "V10S4T-01", 10)
    w.received_stock("V10S4T", 1, to=L)
    oid, (line,), pid = _order(w, [("1", "V10S4T", 1)])
    w.do("pick", task_id=_task(w, line), qty=1, parcel_id=pid, location_id=L)
    w.do("close_parcel", parcel_id=pid)
    w.do("pack_order", order_id=oid)
    packer = _login_role(w, api, "v10-balic", "packer", "RF-V10S4")
    for n in (65, 201, 5000):
        r = api.cmd("ship_order", packer, order_id=oid, tracking={str(pid): "T" * n})
        assert (r.status_code, r.json()["error"]) == (422, "invalid_value"), (n, r.text[:200])
    r = api.cmd("ship_order", packer, order_id=oid, tracking={str(pid): "T" * 64})
    assert r.status_code == 200, r.text
    _clean(w)


def test_S6_body_scan_without_alternation():
    """Predkontrola: escapovaná diakritika ani kórejčina kontrolu mimo slučky nespustia; NUL, polovica páru
    (escape aj surová) a hlboké telo áno."""
    from stowmesh.api.errors import _needs_check
    assert not any(_needs_check(b'{"a": "K\\u00e9d", "b": [1, 2]}'))
    assert not any(_needs_check('{"a": "한국어"}'.encode()))
    for bad in (b'{"a": "\\u0000"}', b'{"a": "\\ud83d"}', b'{"a": "\xed\xa0\xbd"}', _deep(70).encode()):
        assert any(_needs_check(bad)), bad


# ------------------------------------------------------------------ drobnosti

def test_S4_environment_messages(world, monkeypatch):
    """Celé číslo smie mať tvar 30.0; nečíselná hodnota a hranica so slovenskou správou; chyba parametra menuje
    parameter, nie premennú prostredia."""
    import pytest
    from stowmesh.api import create_app
    monkeypatch.setenv("STOWMESH_IDLE_MINUTES", "30.0")
    assert create_app(world.db).state.idle_minutes == 30
    monkeypatch.setenv("STOWMESH_IDLE_MINUTES", "pol hodiny")
    with pytest.raises(ValueError, match="STOWMESH_IDLE_MINUTES = 'pol hodiny': musí byť číslo"):
        create_app(world.db)
    monkeypatch.setenv("STOWMESH_IDLE_MINUTES", "30.5")
    with pytest.raises(ValueError, match="celé číslo"):
        create_app(world.db)
    monkeypatch.delenv("STOWMESH_IDLE_MINUTES")
    monkeypatch.setenv("STOWMESH_SESSION_HOURS", "0.001")
    with pytest.raises(ValueError, match=r"povolené je 0\.01667 až"):
        create_app(world.db)
    monkeypatch.delenv("STOWMESH_SESSION_HOURS")
    with pytest.raises(ValueError, match="^tick_seconds = 0.5"):
        create_app(world.db, tick_seconds=0.5)


def test_S4_none_barcode_is_bad(world):
    """Kód None (priame volanie z Pythonu) je zlý kód, nie text "None"."""
    from tests.test_review_v8 import _barcodes
    w = world
    r = w.do("upsert_item", ctx=w.boss_ctx, erp_system_id=w.erp, erp_code="V10NONE", sku="V10NONE", name="N",
             barcodes=[None, "8590000951001"])
    assert r["skipped_barcodes"] == [""] and _barcodes(w, r["item_id"]) == ["8590000951001"]
    _clean(w)
