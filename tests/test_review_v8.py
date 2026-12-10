"""Nálezy Y1–Y14 (docs/decisions.md; v texte tretej code review označené W1–W14) — regresné testy. Oba dialekty,
kontrolór po module.

Y1 (stredné): riadok s neznámym kódom, ktorý po príchode artikla z ERP dostal stav open, sa už nikdy
    nedorezervoval — plánovač aj kontrolór hľadali iba riadky short a výdajka visela potichu.
Y2 (stredné): čísla zásielok (tracking) sa cez HTTP nedali poslať — slovník 422, text 500.
Y3–Y14 (nízke): izolácia a poradie dorezervovania v plánovači, čiarové kódy = CHECK, hlboký JSON, kontrola tela
    mimo slučky udalostí, preťaženie pri overení tokenu, HTTP:// v aplikácii (flutter test), relácie a premenné
    prostredia, delený ručný sken, kódy chýb pri polovici páru, uzavretá kontrola „Nenašiel som“ v kontrolórovi.
"""
import json
import uuid
from decimal import Decimal

import pytest

from stowmesh.api.auth import set_pin
from stowmesh.core import DomainError
from stowmesh.dispatch import tracking_numbers
from stowmesh.domain import _insert
from stowmesh.invariants import check
from tests.test_review_v6 import (_clean, _device, _item, _loc, _order, _q, _status, _task, _x,
                                  api)  # noqa: F401 — fixture
from tests.test_review_v7 import _age_stock, _boom_for

S = "stowmesh"


# ------------------------------------------------------------------ Y1: riadok open po premapovaní

def test_Y1_doc_before_item_then_receipt(world):
    """Doklad príde skôr ako artikel: riadok čaká v error, výdajka sa rezervuje bez neho. Artikel z ERP riadok
    premapuje (výdajka short) a príjem artikla ho dorezervuje."""
    w = world
    _item(w, "V8Y1A")
    L = _loc(w, "V8Y1-01", 10)
    w.received_stock("V8Y1A", 3, to=L)
    oid, (la, lb), _ = _order(w, [("1", "V8Y1A", 1), ("2", "V8Y1B", 2)], release=False)
    assert (_status(w, "outbound_order", oid), _status(w, "outbound_line", lb)) == ("allocated", "error")
    r = w.do("upsert_item", ctx=w.boss_ctx, erp_system_id=w.erp, erp_code="V8Y1B", sku="V8Y1B", name="Nový")
    iid = r["item_id"]
    assert r["remapped"]
    # dorezervovanie po kroku riadok open skúsilo (tovar ešte nie je) — predtým ostal open navždy
    assert (_status(w, "outbound_order", oid), _status(w, "outbound_line", lb)) == ("short", "short")
    r = w.received_stock("V8Y1B", 4, to=L)
    assert r["refilled"] == [{"order_id": oid, "status": "allocated"}]
    assert w.stock(L, iid) == (Decimal(4), Decimal(2))
    w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_Y1_new_code_for_stocked_item(world):
    """ERP pošle nový kód pre artikel, ktorý už leží na regáli: riadok sa premapuje a dorezervuje hneď po kroku."""
    w = world
    iid = _item(w, "V8Y1C")
    L = _loc(w, "V8Y1C-01", 10)
    w.received_stock("V8Y1C", 5, to=L)
    oid, (line,), _ = _order(w, [("1", "V8Y1C-NEW", 2)], release=False)
    w.do("allocate", order_id=oid)
    assert _status(w, "outbound_line", line) == "error"
    w.do("upsert_item", ctx=w.boss_ctx, erp_system_id=w.erp, erp_code="V8Y1C-NEW", sku="V8Y1C", name="V8Y1C")
    assert _status(w, "outbound_order", oid) == "allocated"
    assert w.stock(L, iid) == (Decimal(5), Decimal(2))
    w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_Y1_lost_refill_of_open_line_is_watched_and_swept(world, monkeypatch):
    """Dorezervovanie po premapovaní sa stratí: kontrolór výdajku s riadkom open po 30 min nahlási a plánovač ju
    dorezervuje."""
    w = world
    iid = _item(w, "V8Y1D")
    L = _loc(w, "V8Y1D-01", 10)
    w.received_stock("V8Y1D", 5, to=L)
    _item(w, "V8Y1E")
    w.received_stock("V8Y1E", 1, to=L)
    oid, _, _ = _order(w, [("1", "V8Y1E", 1), ("2", "V8Y1D-NEW", 2)], release=False)
    assert _status(w, "outbound_order", oid) == "allocated"
    _boom_for(monkeypatch, {oid})
    w.do("upsert_item", ctx=w.boss_ctx, erp_system_id=w.erp, erp_code="V8Y1D-NEW", sku="V8Y1D", name="V8Y1D")
    monkeypatch.undo()
    assert _status(w, "outbound_order", oid) == "short"
    _age_stock(w, L, iid, 31)
    with w.db.connect() as c:
        assert check(c).get("12_short_refill_stale") == [oid]
    r = w.do("wave_tick", ctx=w.clerk_ctx, warehouse_id=w.wh)
    assert {"order_id": oid, "status": "allocated"} in r["refilled"] and not r["errors"]
    assert w.stock(L, iid) == (Decimal(5), Decimal(2))
    w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


# ------------------------------------------------------------------ Y2: čísla zásielok cez HTTP

def _login_role(w, api, login, role, device):
    with w.db.begin() as c:
        if c.scalar(f"SELECT id FROM {S}.app_user WHERE login = %(l)s", {"l": login}) is None:
            u = _insert(c, "app_user", dict(login=login, display_name=login))
            _insert(c, "user_role", dict(user_id=u, role=role), returning=False)
    set_pin(w.db, login, "246802")
    return api.login(_device(w, device), login, "246802")


def test_Y2_tracking_over_http(world, api):
    """Čísla zásielok {balík: číslo} prejdú cez HTTP (predtým slovník 422 a text 500); zlý tvar = 422."""
    w = world
    _item(w, "V8Y2")
    L = _loc(w, "V8Y2-01", 10)
    w.received_stock("V8Y2", 1, to=L)
    oid, (line,), pid = _order(w, [("1", "V8Y2", 1)])
    w.do("pick", task_id=_task(w, line), qty=1, parcel_id=pid, location_id=L)
    w.do("close_parcel", parcel_id=pid)
    w.do("pack_order", order_id=oid)
    packer = _login_role(w, api, "v8-balic", "packer", "RF-V8Y2")
    for bad in ("DPD123", {str(pid): ""}, {str(pid): "x" * 65}, {"balik": "DPD"}, {str(pid): 5}):
        for cmd, key in (("ship_order", "order_id"), ("ship_shipment", "shipment_id")):
            r = api.cmd(cmd, packer, **{key: oid}, tracking=bad)
            assert r.status_code == 422, (cmd, bad, r.text)
    r = api.cmd("ship_order", packer, order_id=oid, tracking={str(pid): " DPD-Y2 "})
    assert r.status_code == 200 and r.json()["status"] == "shipped", r.text
    assert _q(w, f"SELECT tracking_no FROM {S}.parcel WHERE id = %(p)s", p=pid)[0].tracking_no == "DPD-Y2"
    _clean(w)


def test_Y2_tracking_shape_in_domain():
    """Adaptér volajúci doménu priamo dostane rovnakú chybu ako HTTP (invalid_value), nie AttributeError."""
    assert tracking_numbers(None) == {} and tracking_numbers({"7": " A1 "}) == {7: "A1"}
    for bad in ("DPD", ["7"], {"x": "A"}, {"7": ""}, {"7": None}, {"7": "x" * 65}):
        with pytest.raises(DomainError) as e:
            tracking_numbers(bad)
        assert e.value.code == "invalid_value"


# ------------------------------------------------------------------ Y3, Y4: dorezervovanie v plánovači

def test_Y3_refill_failure_in_scheduler_is_isolated(world, monkeypatch):
    """Chyba pri výbere výdajok na dorezervovanie (napr. časový limit dotazu) zastaví iba dorezervovanie:
    šablóny prebehnú a chyba je vo výsledku ticku."""
    import stowmesh.domain as dom
    import stowmesh.waves as waves
    w = world
    w.do("upsert_wave_template", ctx=w.clerk_ctx, warehouse_id=w.wh, code="V8T1", name="V8T1",
         release_mode="scheduled", times="06:00")
    seen, real = [], dom.INTERNAL["tick_template"]

    def tick(c, ctx, *, warehouse_id, template_id, now=None):
        seen.append(template_id)
        return real(c, ctx, warehouse_id=warehouse_id, template_id=template_id, now=now)

    def boom(c, wh):
        raise RuntimeError("časový limit dotazu")
    monkeypatch.setitem(dom.INTERNAL, "tick_template", tick)
    monkeypatch.setattr(waves, "refill_ready_items", boom)
    r = w.do("wave_tick", ctx=w.clerk_ctx, warehouse_id=w.wh)
    monkeypatch.undo()
    assert seen and [(e["step"], e["code"]) for e in r["errors"]] == [("refill", "internal")]
    _x(w, f"UPDATE {S}.wave_template SET is_active = %(f)s WHERE code = 'V8T1'", f=False)
    _clean(w)


def test_Y3_refill_failure_after_step_keeps_step(world, monkeypatch):
    """Chyba pri výbere výdajok po potvrdenom kroku nevyletí z run() (krok platí, neopakuje sa) — výdajku
    dorezervuje plánovač."""
    import stowmesh.outbound as ob
    w = world
    iid = _item(w, "V8Y3")
    L = _loc(w, "V8Y3-01", 10)
    oid, _, _ = _order(w, [("1", "V8Y3", 2)], release=False)
    calls = []

    def boom(c, wh, item_ids):
        calls.append(wh)
        raise RuntimeError("časový limit dotazu")
    monkeypatch.setattr(ob, "refill_candidates", boom)
    r = w.received_stock("V8Y3", 3, to=L)
    monkeypatch.undo()
    assert r["refilled"] == [] and calls and w.stock(L, iid) == (Decimal(3), Decimal(0))
    t = w.do("wave_tick", ctx=w.clerk_ctx, warehouse_id=w.wh)
    assert {"order_id": oid, "status": "allocated"} in t["refilled"]
    w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_Y4_replan_before_refill(world):
    """Uvoľnená výdajka A čaká na preplánovanie (manko pod jej rezerváciou), storno C uvoľní tovar: plánovač ho
    najprv dá A (preplánovanie), až potom dorezervuje neuvoľnené výdajky. Predtým ho vzala neuvoľnená S a A
    skončila s trvalým mankom."""
    from tests.test_review_v6 import _backdate, _open_allocs
    w = world
    _item(w, "V8Y4")
    L, M = _loc(w, "V8Y4-01", 10), _loc(w, "V8Y4-02", 20)
    w.received_stock("V8Y4", 4, to=L)
    oa, (la,), _ = _order(w, [("1", "V8Y4", 2)], priority=50)
    ox, (lx,), _ = _order(w, [("1", "V8Y4", 2)])
    w.received_stock("V8Y4", 2, to=M)
    oc, _, _ = _order(w, [("1", "V8Y4", 2)], release=False)
    os_, _, _ = _order(w, [("1", "V8Y4", 2)], release=False, priority=10)
    assert (_status(w, "outbound_order", oc), _status(w, "outbound_order", os_)) == ("allocated", "short")
    with w.deferred_replans():
        (rid,) = w.do("pick_short", task_id=_task(w, lx), location_id=L)["replans"]
    _backdate(w, "replan_request", rid, 3)
    w.do("cancel_order", order_id=oc, reason="storno")      # S1: dorezervovanie po storne požiadavku spracuje samo
    assert _status(w, "replan_request", rid) == "done"
    r = w.do("wave_tick", ctx=w.clerk_ctx, warehouse_id=w.wh)
    assert not r["errors"]
    assert [x.location_id for x in _open_allocs(w, la)] == [M]
    assert _status(w, "outbound_order", os_) == "short" and r["refilled"] == []
    for oid in (oa, ox, os_):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


# ------------------------------------------------------------------ Y5, Y6, Y7, Y8: vstup od ERP a stabilita API

def _barcodes(w, item_id):
    return sorted(x.barcode for x in _q(w, f"SELECT barcode FROM {S}.item_barcode WHERE item_id = %(i)s", i=item_id))


def test_Y5_barcode_rules_match_check(world):
    """Kód v tvare nálepky a znak mimo BMP sa vynechajú (predtým CHECK odmietol celý artikel a jeho riadky ostali
    error); zoznam iba zo zlých kódov platné kódy nezmaže."""
    from tests.test_review_v6 import _erp
    w = world
    send = _erp(w)
    r = send("item", "upsert", "V8Y5", 1, {"sku": "V8Y5", "name": "Kód",
                                            "barcodes": ["TG0000001234", "8590000\U0001F600", "8590000810001"]})
    assert r["status"] == "applied", r
    assert r["result"]["skipped_barcodes"] == sorted(["TG0000001234", "8590000\U0001F600"])
    iid = r["result"]["item_id"]
    assert _barcodes(w, iid) == ["8590000810001"]
    r = send("item", "upsert", "V8Y5", 2, {"sku": "V8Y5", "name": "Kód", "barcodes": ["TG0000005678", "12"]})
    assert r["status"] == "applied" and r["result"]["skipped_barcodes"] == ["12", "TG0000005678"]
    assert _barcodes(w, iid) == ["8590000810001"]                 # platný kód ostal
    r = send("item", "upsert", "V8Y5", 3, {"sku": "V8Y5", "name": "Kód", "barcodes": []})
    assert r["status"] == "applied" and _barcodes(w, iid) == []    # prázdny zoznam = žiadne kódy (ako predtým)
    with pytest.raises(DomainError) as e:
        w.do("add_item_barcodes", ctx=w.boss_ctx, erp_system_id=w.erp, erp_code="V8Y5", barcodes=["TG0000001234"])
    assert e.value.code == "bad_payload"
    _clean(w)


def _deep(n):
    return '{"a":' * n + "1" + "}" * n


def test_Y6_deep_json_is_422(world, api):
    """Hlboko vnorený JSON (bez escape v tele) v správe z ERP aj v príkaze = 422, nie 500 (adaptér by opakoval)."""
    w = world
    office = api.login(api.rf2, "ucto", "567890")
    for n in (100, 900, 5000):
        body = ('{"doc_kind":"outbound_order","action":"upsert","erp_doc_id":"V8Y6","erp_version":1,'
                '"payload":{"warehouse_code":"W1","erp_doc_no":"V8Y6","lines":[["1","X100","1"]],"attrs":'
                + _deep(n) + "}}")
        r = api.client.post("/v1/inbox", content=body,
                            headers={"Authorization": f"Bearer {api.erp}", "Content-Type": "application/json"})
        assert r.status_code in (400, 422) and "error" in r.json(), (n, r.status_code, r.text[:200])
        body = '{"step_id":"%s","rules":[%s],"reason":"x"}' % (uuid.uuid4(), _deep(n))
        r = api.client.post("/v1/commands/set_pick_rules", content=body,
                            headers={"Authorization": f"Bearer {office}", "Content-Type": "application/json"})
        assert r.status_code in (400, 422) and "error" in r.json(), (n, r.status_code, r.text[:200])
    assert not _q(w, f"SELECT id FROM {S}.inbox_message WHERE erp_doc_id = 'V8Y6'")
    with pytest.raises(DomainError) as e:                       # doména volaná priamo
        w.do("set_pick_rules", ctx=w.clerk_ctx, warehouse_id=w.wh, reason="x", rules=[json.loads(_deep(100))])
    assert e.value.code == "invalid_value"
    _clean(w)


def test_Y8_overloaded_token_check_is_503(world, api, monkeypatch):
    """Plný zásobník spojení pri overení tokenu pred veľkým telom = 503 s Retry-After (predtým 500)."""
    import stowmesh.api.errors as errors
    from stowmesh.db import Overloaded

    def full(scope):
        raise Overloaded("všetky spojenia sú obsadené")
    monkeypatch.setattr(errors, "_token_ok", full)
    big = json.dumps({"step_id": str(uuid.uuid4()), "code": "V8BIG", "name": "x" * 70_000})
    r = api.client.post("/v1/commands/upsert_issue_reason", content=big,
                        headers={"Authorization": "Bearer x", "Content-Type": "application/json"})
    assert (r.status_code, r.json()["error"], r.headers.get("Retry-After")) == (503, "overloaded", "1")


def test_Y7_body_check_off_event_loop(monkeypatch):
    """Kontrola tela s escape sekvenciou beží vo vlákne (Q8: s vlastným limitom vlákien), nie v slučke udalostí."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import stowmesh.api.errors as errors
    seen, real = [], errors._off_loop

    async def spy(fn, *args):
        seen.append(fn.__name__)
        return await real(fn, *args)
    monkeypatch.setattr(errors, "_off_loop", spy)
    app = FastAPI()
    app.add_middleware(errors.InputGuard)

    @app.post("/x")
    def x():
        return {}
    r = TestClient(app).post("/x", content='{"a": "\\ud83d\\ude00"}', headers={"Content-Type": "application/json"})
    assert r.status_code == 200 and seen == ["_body_problem"]


# ------------------------------------------------------------------ Y10: relácie a spúšťanie

def test_Y10_session_lasts_full_idle_after_request(world, api):
    """Po každej požiadavke platí relácia aspoň idle minút (aplikácia s tým počíta); predtým pri idle 2 min
    po požiadavke v 40. sekunde iba 80 s."""
    from fastapi.testclient import TestClient
    from stowmesh.api import create_app
    from stowmesh.api.auth import token_hash
    from tests.test_review_v6 import _expires_in_min
    w = world
    two = TestClient(create_app(w.db, idle_minutes=2))
    tok = two.post("/v1/auth/login", json={"login": "jano", "pin": "123456"},
                   headers={"Authorization": f"Bearer {_device(w, 'RF-V8IDLE')}"}).json()["token"]
    left = {"postgresql": "now() + interval '80 seconds'", "mssql": "DATEADD(second, 80, SYSDATETIMEOFFSET())"}
    _x(w, f"UPDATE {S}.api_token SET expires_at = {left[w.dialect]} WHERE token_hash = %(h)s", h=token_hash(tok))
    assert two.get("/v1/auth/me", headers={"Authorization": f"Bearer {tok}"}).status_code == 200
    assert _expires_in_min(w, tok) >= 1.99


def test_Y11_split_manual_scan_writes_one_signal(world):
    """Ručne zadaný sken cez dve dávky na jednom mieste = jeden signál manual_entry (predtým dva)."""
    w = world
    iid = _item(w, "V8Y11")
    L = _loc(w, "V8Y11-01", 10)
    w.received_stock("V8Y11", 1, to=L)
    w.received_stock("V8Y11", 1, to=L)
    oid, (line,), pid = _order(w, [("1", "V8Y11", 2)])
    r = w.do("pick", task_id=_task(w, line), qty=2, parcel_id=pid, location_id=L, entry_method="manual")
    assert len(r["allocation_ids"]) == 2
    assert len(_q(w, f"SELECT id FROM {S}.stock_signal WHERE kind = 'manual_entry' AND item_id = %(i)s", i=iid)) == 1
    w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_Y13_raw_and_escaped_surrogate_same_code(world, api):
    """Polovica páru UTF-16 ako escape aj ako surové bajty (CESU-8) = ten istý kód invalid_value."""
    body = ('{"doc_kind":"item","action":"upsert","erp_doc_id":"V8Y13","erp_version":1,'
            '"payload":{"sku":"V8Y13","name":"%s"}}')
    head = {"Authorization": f"Bearer {api.erp}", "Content-Type": "application/json"}
    for content in ((body % "a\\ud83db").encode(), (body % "a").encode().replace(b'"a"', b'"a\xed\xa0\xbdb"')):
        r = api.client.post("/v1/inbox", content=content, headers=head)
        assert (r.status_code, r.json()["error"]) == (422, "invalid_value"), r.text
    assert not _q(world, f"SELECT id FROM {S}.inbox_message WHERE erp_doc_id = 'V8Y13'")


def test_Y14_closed_not_found_check_waits(world, monkeypatch):
    """Zásoba uvoľnená uzavretím kontroly „Nenašiel som“ sa nehlási ako zabudnuté dorezervovanie hneď,
    ale až 30 min po uzavretí kontroly."""
    w = world
    iid = _item(w, "V8Y14")
    L = _loc(w, "V8Y14-01", 10)
    oid, _, _ = _order(w, [("1", "V8Y14", 1)], release=False)
    _boom_for(monkeypatch, {oid})
    w.received_stock("V8Y14", 1, to=L)
    monkeypatch.undo()
    _age_stock(w, L, iid, 31)
    with w.db.connect() as c:
        assert check(c).get("12_short_refill_stale") == [oid]
    with w.db.begin() as c:
        _insert(c, "stock_check", dict(warehouse_id=w.wh, location_id=L, item_id=iid, reason="not_found",
                                       status="closed", result="was_there", opened_by=w.worker, closed_at=c.scalar("SELECT CURRENT_TIMESTAMP")),
                returning=False)
    with w.db.connect() as c:
        assert "12_short_refill_stale" not in check(c)
    w.do("cancel_order", order_id=oid, reason="koniec testu")
    _x(w, f"DELETE FROM {S}.stock_check WHERE location_id = %(l)s", l=L)
    _clean(w)


def test_Y10_create_app_reads_environment(world, monkeypatch):
    """create_app bez parametrov číta STOWMESH_IDLE_MINUTES a STOWMESH_SESSION_HOURS; nekonečný alebo záporný
    interval plánovača zastaví štart chybou (predtým tiché zlyhanie vlákna plánovača)."""
    from stowmesh.api import create_app
    monkeypatch.setenv("STOWMESH_IDLE_MINUTES", "7")
    monkeypatch.setenv("STOWMESH_SESSION_HOURS", "2.5")
    app = create_app(world.db)
    assert (app.state.idle_minutes, app.state.session_hours) == (7, 2.5)
    assert create_app(world.db, idle_minutes=3).state.idle_minutes == 3
    for bad in ("inf", "nan", "-1", "1e300"):
        monkeypatch.setenv("STOWMESH_TICK_SECONDS", bad)
        with pytest.raises(ValueError):
            create_app(world.db)

