"""Nálezy U1–U17 (docs/decisions.md; v texte druhej code review označené V1–V17) — regresné testy. Oba dialekty,
kontrolór po module.

U1 (stredné): dorezervovanie po kroku v samostatnej transakcii sa po chybe stratilo — výdajka ostala short, hoci
    tovar ležal voľný. Teraz každá výdajka vo vlastnej transakcii, plánovač (wave_tick) dorezervuje zvyšok a kontrolór
    hlási výdajku short s voľnou zásobou jej artikla staršou ako 30 min.
U2: storno počas zberu na vozík nie je poplach kontrolóra.
U3 (stredné): osamotená polovica páru UTF-16 (emoji skrátené adaptérom) = 422, nie 500 (adaptér by opakoval).
U8: dorezervovanie v jednej transakcii zamyká všetky výdajky podľa id pred prvou zásobou.
U5–U7, U9–U12, U15–U17 (nízke): sken cez dve dávky, nálepka iného skladu, poradie zámkov s erp_system, náhrobok
    storna voči ERP, zlý čiarový kód, obranná kontrola outbox.fetch, opustená jazda po zámku, príjem na nálepku,
    porovnanie histórie PG a MSSQL v test_synth (čas vzniku zo scenára), drobnosti API a databázy.
"""
import json
import uuid
from decimal import Decimal

import pytest

import stowmesh.domain as dom
from stowmesh.core import DomainError
from stowmesh.domain import _insert
from stowmesh.invariants import check
from tests.test_review_v6 import (_bearer, _clean, _erp, _item, _loc, _order, _q, _sscc, _status, _stock_id, _task, _x,
                                  api)  # noqa: F401 — fixture

LONE = "Kľúč \ud83d"                       # emoji skrátené podľa dĺžky v UTF-16: ostala polovica páru

S = "stowmesh"


def _age_stock(w, location_id, item_id, minutes):
    """Zásoba a potvrdenie jej dávky ERP staršie o minutes (kontrolór hlási až po 30 min)."""
    p = dict(l=location_id, i=item_id, m=minutes)
    if w.dialect == "postgresql":
        _x(w, f"UPDATE {S}.stock SET updated_at = updated_at - make_interval(mins => %(m)s) "
              "WHERE location_id = %(l)s AND item_id = %(i)s", **p)
        _x(w, f"UPDATE {S}.lot SET erp_confirmed_at = erp_confirmed_at - make_interval(mins => %(m)s) "
              f"WHERE id IN (SELECT lot_id FROM {S}.stock WHERE location_id = %(l)s AND item_id = %(i)s)", **p)
    else:
        _x(w, f"UPDATE {S}.stock SET updated_at = DATEADD(minute, -%(m)s, updated_at) "
              "WHERE location_id = %(l)s AND item_id = %(i)s", **p)
        _x(w, f"UPDATE {S}.lot SET erp_confirmed_at = DATEADD(minute, -%(m)s, erp_confirmed_at) "
              f"WHERE id IN (SELECT lot_id FROM {S}.stock WHERE location_id = %(l)s AND item_id = %(i)s)", **p)


def _boom_for(monkeypatch, order_ids):
    real = dom.INTERNAL["refill_order"]

    def refill_order(c, ctx, *, order_id, item_ids):
        if order_id in order_ids:
            raise DomainError("bad_state", "pád dorezervovania")
        return real(c, ctx, order_id=order_id, item_ids=item_ids)
    monkeypatch.setitem(dom.INTERNAL, "refill_order", refill_order)


def test_U1_lost_refill_is_swept_by_scheduler(world, monkeypatch):
    """Dorezervovanie po kroku zlyhá: krok platí, výdajka ostane short. Kontrolór ju po 30 min nahlási a plánovač
    ju dorezervuje."""
    w = world
    iid = _item(w, "V7V1")
    L = _loc(w, "V7V1-01", 10)
    oid, _, _ = _order(w, [("1", "V7V1", 2)], release=False)
    assert _status(w, "outbound_order", oid) == "short"
    _boom_for(monkeypatch, {oid})
    r = w.received_stock("V7V1", 5, to=L)
    monkeypatch.undo()
    assert r["refilled"] == [] and w.stock(L, iid) == (Decimal(5), Decimal(0))
    assert _status(w, "outbound_order", oid) == "short"
    with w.db.connect() as c:
        assert "12_short_refill_stale" not in check(c)          # čerstvá zásoba — plánovač má ešte čas
    _age_stock(w, L, iid, 31)
    with w.db.connect() as c:
        assert check(c).get("12_short_refill_stale") == [oid]
    r = w.do("wave_tick", ctx=w.clerk_ctx, warehouse_id=w.wh)
    assert {"order_id": oid, "status": "allocated"} in r["refilled"] and not r["errors"]
    assert _status(w, "outbound_order", oid) == "allocated" and w.stock(L, iid) == (Decimal(5), Decimal(2))
    _clean(w)
    w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_U1_one_order_failure_does_not_block_others(world, monkeypatch):
    """Každá výdajka sa dorezervuje vo vlastnej transakcii: chyba prednostnej výdajky nezastaví ďalšiu. Zvyšok
    vezme plánovač; chyba je v jeho výsledku."""
    w = world
    iid = _item(w, "V7V1B")
    L = _loc(w, "V7V1B-01", 10)
    o1, _, _ = _order(w, [("1", "V7V1B", 2)], release=False, priority=90)
    o2, _, _ = _order(w, [("1", "V7V1B", 2)], release=False)
    _boom_for(monkeypatch, {o1})
    r = w.received_stock("V7V1B", 4, to=L)
    assert r["refilled"] == [{"order_id": o2, "status": "allocated"}]
    assert (_status(w, "outbound_order", o1), _status(w, "outbound_order", o2)) == ("short", "allocated")
    t = w.do("wave_tick", ctx=w.clerk_ctx, warehouse_id=w.wh)          # chyba pretrváva — je vo výsledku
    assert [e["id"] for e in t["errors"] if e["step"] == "refill_order"] == [o1]
    monkeypatch.undo()
    t = w.do("wave_tick", ctx=w.clerk_ctx, warehouse_id=w.wh)
    assert t["refilled"] == [{"order_id": o1, "status": "allocated"}]
    assert w.stock(L, iid) == (Decimal(4), Decimal(4))
    for o in (o1, o2):
        w.do("cancel_order", order_id=o, reason="koniec testu")
    _clean(w)


def test_U1_freed_by_cancel_is_swept(world, monkeypatch):
    """Zásobu uvoľnenú stornom inej výdajky dostane výdajka short pri najbližšom ticku plánovača (Q3: storno
    dorezervuje hneď po kroku — tu sa to dorezervovanie stratí)."""
    w = world
    iid = _item(w, "V7V1C")
    L = _loc(w, "V7V1C-01", 10)
    w.received_stock("V7V1C", 2, to=L)
    o1, _, _ = _order(w, [("1", "V7V1C", 2)], release=False)
    o2, _, _ = _order(w, [("1", "V7V1C", 2)], release=False)
    assert (_status(w, "outbound_order", o1), _status(w, "outbound_order", o2)) == ("allocated", "short")
    _boom_for(monkeypatch, {o2})
    w.do("cancel_order", order_id=o1, reason="storno")
    monkeypatch.undo()
    assert _status(w, "outbound_order", o2) == "short"
    t = w.do("wave_tick", ctx=w.clerk_ctx, warehouse_id=w.wh)
    assert t["refilled"] == [{"order_id": o2, "status": "allocated"}]
    assert w.stock(L, iid) == (Decimal(2), Decimal(2))
    w.do("cancel_order", order_id=o2, reason="koniec testu")
    _clean(w)


def test_U8_single_transaction_refill_locks_orders_first(world, monkeypatch):
    """Dorezervovanie v jednej transakcii (mimo run()) zamkne všetky kandidátske výdajky podľa id skôr, než
    rezervuje prvú zásobu."""
    import stowmesh.outbound as ob
    w = world
    iid = _item(w, "V7V8")
    L = _loc(w, "V7V8-01", 10)
    o2, _, _ = _order(w, [("1", "V7V8", 1)], release=False)
    o1, _, _ = _order(w, [("1", "V7V8", 1)], release=False, priority=90)
    _boom_for(monkeypatch, {o1, o2})                            # príjem bez dorezervovania
    w.received_stock("V7V8", 2, to=L)
    monkeypatch.undo()
    seen, real_lock, real_alloc = [], ob.lock_ids, ob._allocate_order

    def lock_ids(c, table, ids):
        seen.append(("lock", table, sorted(ids)))
        return real_lock(c, table, ids)

    def allocate(c, ctx, order, item_ids=None):
        seen.append(("allocate", order.id))
        return real_alloc(c, ctx, order, item_ids)
    monkeypatch.setattr(ob, "lock_ids", lock_ids)
    monkeypatch.setattr(ob, "_allocate_order", allocate)
    with w.db.begin() as c:
        c.allowed = dom._allowed(w.db, c)
        res = ob.refill(c, w.boss_ctx, warehouse_id=w.wh, item_ids=[iid])
    monkeypatch.undo()
    assert seen[0] == ("lock", "outbound_order", sorted([o1, o2]))
    assert [s[1] for s in seen if s[0] == "allocate"] == [o1, o2]          # priorita, nie id
    assert {r["order_id"] for r in res["refilled"]} == {o1, o2}
    for o in (o1, o2):
        w.do("cancel_order", order_id=o, reason="koniec testu")
    _clean(w)


def test_U2_cancel_during_batch_collect_is_not_an_alarm(world):
    """Batch jazda nazbiera tovar dvoch výdajok na vozík, jednu zrušia, druhá sa dotriedi (jazda done): tovar
    zrušenej výdajky na vozíku čaká na zaskladnenie — správny stav toku, kontrolór ho nehlási."""
    w = world
    iid = _item(w, "V7U2")
    L = _loc(w, "V7U2-01", 10)
    _loc(w, "V7U2-TR", 20, kind="shipping")
    cart = _loc(w, "V7U2-VZ", kind="cart")
    w.received_stock("V7U2", 5, to=L)
    w.do("set_pick_rules", ctx=w.clerk_ctx, warehouse_id=w.wh, reason="test",
         rules=[{"name": "Batch", "pick": "batch", "sort_at": "V7U2-TR"}])
    try:
        o1, _, _ = _order(w, [("1", "V7U2", 3)], release=False)
        o2, _, _ = _order(w, [("1", "V7U2", 2)], release=False)
        (rid,) = w.do("create_wave", ctx=w.clerk_ctx, warehouse_id=w.wh, order_ids=[o1, o2], release=True)["runs"]
        w.do("assign_run", ctx=w.boss_ctx, run_id=rid, user_id=w.worker)
        w.do("start_run", run_id=rid, cart_code="V7U2-VZ")
        w.do("collect_stop", run_id=rid, item_id=iid, qty=5, location_id=L)
        w.do("cancel_order", order_id=o1, reason="zákazník zrušil")
        pid = w.do("open_parcel", order_id=o2, sscc=_sscc())["parcel_id"]
        assert w.do("sort_item", run_id=rid, item_id=iid, parcel_id=pid, qty=2)["order_status"] == "picked"
        assert _status(w, "pick_run", rid) == "done" and w.stock(cart, iid) == (Decimal(3), Decimal(0))
        with w.db.connect() as c:
            assert "15_cart_free_goods" not in check(c)
        w.do("putaway", stock_id=_stock_id(w, cart, iid), to_location_id=L, qty=3)
        _clean(w)
        w.do("cancel_order", order_id=o2, reason="koniec testu")
    finally:
        w.do("set_pick_rules", ctx=w.clerk_ctx, warehouse_id=w.wh, rules=[], reason="test")
    _clean(w)


def _post_ascii(api, path, token, **body):
    """JSON s escape sekvenciami (ako ho pošle adaptér): httpx by text s polovicou páru do UTF-8 nezakódoval."""
    return api.client.post(path, content=json.dumps(body),
                           headers={**_bearer(token), "Content-Type": "application/json"})


def test_U3_lone_surrogate_is_422(world, api):
    """Osamotená polovica páru UTF-16 v správe z ERP (názov artikla, attrs, ship_to) aj v príkaze = 422 a nič sa
    neuloží; doslovný text \\u0000 (spätná lomka a písmená) je platný."""
    w = world
    office = api.login(api.rf2, "ucto", "567890")
    order = {"warehouse_code": "W1", "erp_doc_no": "V7U3", "lines": [["1", "X100", "1"]]}
    for kind, payload in (("item", {"sku": "V7U3", "name": LONE}),
                          ("outbound_order", {**order, "attrs": {"pozn": LONE}}),
                          ("outbound_order", {**order, "ship_to": {LONE: "x"}})):
        r = _post_ascii(api, "/v1/inbox", api.erp, doc_kind=kind, action="upsert", erp_doc_id="V7U3",
                        erp_version=1, payload=payload)
        assert (r.status_code, r.json()["error"]) == (422, "invalid_value"), (kind, r.text)
    r = _post_ascii(api, "/v1/commands/upsert_issue_reason", office, step_id=str(uuid.uuid4()), code="V7U3",
                    name=LONE)
    assert (r.status_code, r.json()["error"]) == (422, "invalid_value")
    assert not _q(w, f"SELECT id FROM {S}.inbox_message WHERE erp_doc_id = 'V7U3'")
    with pytest.raises(DomainError) as e:                       # adaptér volajúci doménu priamo
        _erp(w)("item", "upsert", "V7U3", 1, {"sku": "V7U3", "name": LONE})
    assert e.value.code == "invalid_value"                      # Q6: ako cez HTTP
    r = api.cmd("upsert_issue_reason", office, code="V7U3", name="cesta C:\\u0000\\x")
    assert r.status_code == 200, r.text
    r = api.client.get("/v1/stock?sku=a%ED%A0%BDb", headers=_bearer(office))     # neplatné UTF-8 v dotaze
    assert r.status_code in (200, 422), r.text
    _clean(w)


# ------------------------------------------------------------------ U4, U13, U14: plánovač

def test_U4_any_failure_of_one_part_is_isolated(world, monkeypatch, caplog):
    """Chyba mimo domény (databáza, kód šablóny) zastaví iba svoju časť: ostatné šablóny a dorezervovanie
    prebehnú, chyba je vo výsledku a v logu."""
    w = world
    iid = _item(w, "V7U4")
    L = _loc(w, "V7U4-01", 10)
    for code in ("V7T1", "V7T2"):
        w.do("upsert_wave_template", ctx=w.clerk_ctx, warehouse_id=w.wh, code=code, name=code,
             release_mode="scheduled", times="06:00")
    ids = {x.code: x.id for x in _q(w, f"SELECT id, code FROM {S}.wave_template WHERE code IN ('V7T1', 'V7T2')")}
    oid, _, _ = _order(w, [("1", "V7U4", 1)], release=False)
    _boom_for(monkeypatch, {oid})
    w.received_stock("V7U4", 1, to=L)
    monkeypatch.undo()
    seen, real = [], dom.INTERNAL["tick_template"]

    def tick(c, ctx, *, warehouse_id, template_id, now=None):
        seen.append(template_id)
        if template_id == ids["V7T1"]:
            raise RuntimeError("chyba v kóde šablóny")
        return real(c, ctx, warehouse_id=warehouse_id, template_id=template_id, now=now)
    monkeypatch.setitem(dom.INTERNAL, "tick_template", tick)
    with caplog.at_level("ERROR", logger="stowmesh.waves"):
        r = w.do("wave_tick", ctx=w.clerk_ctx, warehouse_id=w.wh)
    monkeypatch.undo()
    assert ids["V7T2"] in seen and r["refilled"] == [{"order_id": oid, "status": "allocated"}]
    assert [(e["step"], e["id"], e["code"]) for e in r["errors"]] == [("tick_template", ids["V7T1"], "internal")]
    assert any("chyba v kóde šablóny" in (x.exc_text or "") for x in caplog.records)
    _x(w, f"UPDATE {S}.wave_template SET is_active = %(f)s WHERE code IN ('V7T1', 'V7T2')", f=False)
    w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_U13_wave_tick_over_http_has_no_clock(world, api):
    """Čas plánovača sa cez HTTP poslať nedá (budúci čas by vrátil rozrobené jazdy a vystrelil šablóny)."""
    w = world
    office = api.login(api.rf2, "ucto", "567890")
    r = api.cmd("wave_tick", office, warehouse_id=w.wh, now="2099-01-01T00:00:00+00:00")
    assert r.status_code == 422 and "now" in r.text
    assert api.cmd("wave_tick", office, warehouse_id=w.wh).status_code == 200


def test_U14_scheduler_from_environment(world, monkeypatch, caplog):
    """Iný spúšťač ASGI (create_app bez tick_seconds) zapne plánovač podľa STOWMESH_TICK_SECONDS; bez neho
    plánovač nebeží a v logu je varovanie."""
    from fastapi.testclient import TestClient
    import stowmesh.api.app as app_mod
    started = []

    class Fake:
        def __init__(self, db, seconds):
            started.append(seconds)

        def start(self):
            pass

        def stop(self):
            pass
    monkeypatch.setattr(app_mod, "Scheduler", Fake)
    monkeypatch.delenv("STOWMESH_TICK_SECONDS", raising=False)
    with caplog.at_level("WARNING", logger="stowmesh.api"):
        with TestClient(app_mod.create_app(world.db)):
            pass
    assert started == [] and any("plánovač" in x.getMessage() for x in caplog.records)
    monkeypatch.setenv("STOWMESH_TICK_SECONDS", "60")
    with TestClient(app_mod.create_app(world.db)):
        pass
    assert started == [60]


# ------------------------------------------------------------------ U5, U6, U15: miesto a nálepka

def test_U5_one_scan_over_two_lots(world):
    """Dva príjmy na tom istom mieste = dve rezervácie úlohy na rôznych riadkoch zásoby: jeden krok s celým
    množstvom ich vezme obe (predtým over_pick)."""
    w = world
    _item(w, "V7U5")
    L = _loc(w, "V7U5-01", 10)
    w.received_stock("V7U5", 1, to=L)
    w.received_stock("V7U5", 1, to=L)
    oid, (line,), pid = _order(w, [("1", "V7U5", 2)])
    assert len(_q(w, f"SELECT id FROM {S}.allocation WHERE outbound_line_id = %(l)s AND status = 'open'", l=line)) == 2
    w.do("pick", task_id=_task(w, line), qty=2, parcel_id=pid, location_id=L)
    assert _status(w, "outbound_order", oid) == "picked"
    w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def _other_warehouse_tag(w, code, item_id, suffix):
    with w.db.begin() as c:
        wh2 = _insert(c, "warehouse", dict(code=f"V7W{suffix}", name="Iný sklad"))
        z2 = _insert(c, "zone", dict(warehouse_id=wh2, code="Z", name="Z"))
        far = _insert(c, "location", dict(warehouse_id=wh2, zone_id=z2, code=f"V7W{suffix}-01", kind="storage"))
        _insert(c, "location", dict(warehouse_id=wh2, code=code, kind="tag", parent_id=far, parent_kind="storage",
                                    tag_item_id=item_id), returning=False)


def test_U6_U15_tag_of_other_warehouse_or_inactive_place(world):
    """Nálepka iného skladu: pri vychystaní wrong_location (ako lokácia, M20), pri príjme a počiatočnom stave
    bad_location (predtým 422 z cudzieho kľúča / 500). Nálepka na neaktívnom regáli príjem nedostane."""
    w = world
    iid = _item(w, "V7U6")
    L = _loc(w, "V7U6-01", 10)
    w.received_stock("V7U6", 1, to=L)
    oid, (line,), pid = _order(w, [("1", "V7U6", 1)])
    far_tag, near_tag = w.tags(2)
    _other_warehouse_tag(w, far_tag, iid, "6")
    with pytest.raises(DomainError) as e:
        w.do("pick", task_id=_task(w, line), qty=1, parcel_id=pid, tag_code=far_tag)
    assert e.value.code == "wrong_location"
    doc = w.next_doc("V7P")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "V7U6", 2)])
    rline = o["lines"][0]["line_id"]
    with pytest.raises(DomainError) as e:
        w.do("receive", inbound_line_id=rline, qty=1, location_id=w.dock, tag_code=far_tag)
    assert e.value.code == "bad_location"
    with pytest.raises(DomainError) as e:
        w.do("opening", ctx=w.boss_ctx, location_id=L, item_id=iid, qty=1, migration_id="V7U6", tag_code=far_tag)
    assert e.value.code == "bad_location"
    # nálepka na regáli, ktorý medzitým vyradili
    w.do("receive", inbound_line_id=rline, qty=1, location_id=L, tag_code=near_tag)
    _x(w, f"UPDATE {S}.location SET is_active = %(f)s WHERE id = %(l)s", f=False, l=L)
    try:
        with pytest.raises(DomainError) as e:
            w.do("receive", inbound_line_id=rline, qty=1, location_id=w.dock, tag_code=near_tag)
        assert e.value.code == "bad_location"
    finally:
        _x(w, f"UPDATE {S}.location SET is_active = %(t)s WHERE id = %(l)s", t=True, l=L)
    w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


# ------------------------------------------------------------------ U7, U9, U10: ERP

def test_U7_new_version_with_unknown_code_then_item(world):
    """Nová verzia s kódom bez väzby zamkne systém ERP pred výdajkou (poradie ako upsert_item): riadok čaká
    v error a upsert artikla ho premapuje."""
    w = world
    _item(w, "V7U7")
    oid, _, _ = _order(w, [("1", "V7U7", 1)], release=False)
    r = w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oid, erp_version=2,
             lines=[("1", "V7U7", 1), ("2", "V7U7NEW", 1)])
    assert r["status"] != "rejected", r
    (err,) = _q(w, f"SELECT id FROM {S}.outbound_line WHERE order_id = %(o)s AND status = 'error'", o=oid)
    r = w.do("upsert_item", ctx=w.boss_ctx, erp_system_id=w.erp, erp_code="V7U7NEW", sku="V7U7NEW", name="Nový")
    assert r["remapped"] and _status(w, "outbound_line", err.id) != "error"
    w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_U9_tombstone_answers_and_cancel_is_final(world):
    """Storno pred dokladom: ERP dostane order.cancel.result ako pri bežnom storne, náhrobok patrí skladu zo
    storna a novšia verzia zrušenej výdajky je rejected (storno je konečné, docs/erp-protocol.md §5)."""
    w = world
    send = _erp(w)
    r = send("outbound_order", "cancel", "V7-U9", 2, {"reason": "zákazník zrušil", "warehouse_code": "W1"})
    assert r["result"]["tombstone"] is True
    oid = r["result"]["order_id"]
    row = _q(w, f"SELECT warehouse_id FROM {S}.outbound_order WHERE id = %(o)s", o=oid)[0]
    assert row.warehouse_id == w.wh
    msg = _q(w, f"SELECT payload FROM {S}.outbox_message WHERE message_type = 'order.cancel.result' "
                "AND aggregate_id = %(o)s", o=oid)
    assert len(msg) == 1 and json.loads(msg[0].payload)["cancelled"] is True
    r = send("outbound_order", "upsert", "V7-U9", 3, {"warehouse_code": "W1", "erp_doc_no": "V7-U9",
                                                      "lines": [["1", "X100", "1"]]})
    assert r["status"] == "rejected"
    _clean(w)


def test_U10_bad_barcode_is_skipped_not_blocking(world):
    """Krátky alebo netlačiteľný kód sa vynechá a vráti vo výsledku — artikel vznikne a jeho doklady nečakajú."""
    w = world
    send = _erp(w)
    r = send("item", "upsert", "V7U10", 1, {"sku": "V7U10", "name": "Kód", "barcodes": ["123", "8590000710001",
                                                                                         "85900\t00710002"]})
    assert r["status"] == "applied" and r["result"]["skipped_barcodes"] == ["123", "85900\t00710002"]
    iid = r["result"]["item_id"]
    assert [x.barcode for x in _q(w, f"SELECT barcode FROM {S}.item_barcode WHERE item_id = %(i)s", i=iid)] == \
        ["8590000710001"]
    r = w.do("add_item_barcodes", ctx=w.boss_ctx, erp_system_id=w.erp, erp_code="V7U10", barcodes=["12", "8590000710003"])
    assert (r["added"], r["skipped_barcodes"]) == (["8590000710003"], ["12"])
    _clean(w)


# ------------------------------------------------------------------ U12: opustená jazda

def test_U12_abandon_rechecks_after_lock(world, monkeypatch):
    """Skladník urobí krok, kým plánovač čaká na zámok jazdy: po zámku sa čas overí znova a jazda mu ostane."""
    import stowmesh.waves as waves
    w = world
    _item(w, "V7U12")
    w.received_stock("V7U12", 1, to=_loc(w, "V7U12-01", 10))
    oid, _, _ = _order(w, [("1", "V7U12", 1)], release=False)
    (rid,) = w.do("release", order_id=oid)["runs"]
    w.do("assign_run", ctx=w.boss_ctx, run_id=rid, user_id=w.worker)
    old = {"postgresql": "now() - interval '3 hours'", "mssql": "DATEADD(hour, -3, SYSDATETIMEOFFSET())"}
    _x(w, f"UPDATE {S}.pick_run SET last_seen_at = {old[w.dialect]} WHERE id = %(r)s", r=rid)
    real = waves.lock
    now = {"postgresql": "now()", "mssql": "SYSDATETIMEOFFSET()"}[w.dialect]

    def lock(c, table, row_id, what):
        if table == "pick_run" and row_id == rid:         # krok skladníka tesne pred zámkom
            c.execute(f"UPDATE {S}.pick_run SET last_seen_at = {now} WHERE id = %(r)s", {"r": rid})
        return real(c, table, row_id, what)
    monkeypatch.setattr(waves, "lock", lock)
    r = w.do("wave_tick", ctx=w.clerk_ctx, warehouse_id=w.wh)
    monkeypatch.undo()
    assert rid not in r["abandoned"] and _status(w, "pick_run", rid) == "assigned"
    w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


# ------------------------------------------------------------------ U17: API a databáza

def test_U17_api_details(world, api):
    """Skóre s neexistujúcou lokáciou = 404; cudzí aj neexistujúci doklad adaptéra rovnaká odpoveď; limit
    nečinnosti 1 min sa posúva; telo nad 64 KB bez platného tokenu = 401 skôr, ako sa dočíta; nečitateľné telo
    a neznáma cesta vo formáte chýb API."""
    from fastapi.testclient import TestClient
    from stowmesh.api import create_app
    from tests.test_review_v6 import _device, _expires_in_min
    w = world
    office = api.login(api.rf2, "ucto", "567890")
    r = api.client.get(f"/v1/signals/scores?warehouse_id={w.wh}&location_id=999999", headers=_bearer(office))
    assert (r.status_code, r.json()["error"]) == (404, "not_found"), r.text

    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        other = _insert(c, "erp_system", dict(code="V7OTHER", adapter="test", owner_id=owner))
    _item(w, "V7U17")
    o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=other, erp_doc_id="V7U17", erp_doc_no="V7U17",
             lines=[("1", "V7U17", 1)])
    foreign = api.cmd("cancel_order", api.erp, order_id=o["order_id"], reason="x")
    missing = api.cmd("cancel_order", api.erp, order_id=999999, reason="x")
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json()
    w.do("cancel_order", order_id=o["order_id"], reason="koniec testu")

    short = TestClient(create_app(w.db, idle_minutes=1))
    tok = short.post("/v1/auth/login", json={"login": "jano", "pin": "123456"},
                     headers=_bearer(_device(w, "RF-V7IDLE"))).json()["token"]
    soon = {"postgresql": "now() + interval '20 seconds'", "mssql": "DATEADD(second, 20, SYSDATETIMEOFFSET())"}
    from stowmesh.api.auth import token_hash
    _x(w, f"UPDATE {S}.api_token SET expires_at = {soon[w.dialect]} WHERE token_hash = %(h)s", h=token_hash(tok))
    assert short.get("/v1/auth/me", headers=_bearer(tok)).status_code == 200
    assert _expires_in_min(w, tok) > 0.8                  # predtým sa pri limite 1 min neposunula nikdy

    big = json.dumps({"step_id": str(uuid.uuid4()), "code": "V7BIG", "name": "x" * 70_000})
    for headers in ({}, _bearer("nie-je-token")):
        r = api.client.post("/v1/commands/upsert_issue_reason", content=big,
                            headers={**headers, "Content-Type": "application/json"})
        assert (r.status_code, r.json()["error"]) == (401, "invalid_token"), r.text
    r = api.client.post("/v1/commands/upsert_issue_reason", content=big,
                        headers={**_bearer(office), "Content-Type": "application/json"})
    assert r.status_code == 200, r.text                   # s tokenom sa telo dočíta
    w.do("upsert_issue_reason", ctx=w.clerk_ctx, code="V7BIG", name="Veľké telo")
    deep = "[" * 40_000 + "]" * 40_000
    r = api.client.post("/v1/commands/upsert_issue_reason", content=deep,
                        headers={**_bearer(office), "Content-Type": "application/json"})
    assert r.status_code in (400, 422) and "error" in r.json(), r.text
    r = api.client.get("/v1/nic-take", headers=_bearer(office))
    assert (r.status_code, r.json()["error"]) == (404, "not_found")


def test_U17_pin_counter_follows_user(world, api):
    """Počítadlo chybných PIN patrí používateľovi, ktorého databáza nájde — zápisy s inou veľkosťou písmen
    zdieľajú jeden limit (SQL Server ich nájde podľa kolácie, PostgreSQL ich zjednotí casefold)."""
    from stowmesh.api.auth import set_pin
    from tests.test_review_v6 import _device
    w = world
    with w.db.begin() as c:
        u = _insert(c, "app_user", dict(login="v7pin", display_name="PIN"))
        _insert(c, "user_role", dict(user_id=u, role="picker"), returning=False)
    set_pin(w.db, "v7pin", "135790")
    dev = _device(w, "RF-V7PIN")
    variants = ("V7PIN", "v7Pin", "V7Pin", "v7PIN", "v7pin")
    for login in variants:
        assert api.post("/v1/auth/login", dev, login=login, pin="000000").status_code == 401, login
    r = api.post("/v1/auth/login", dev, login="v7pin", pin="135790")
    assert (r.status_code, r.json()["error"]) == (429, "pin_locked")


def test_U17_long_in_list(world):
    """Zoznam IN nad limit parametrov SQL Servera (2 100) prejde — hodnoty idú do textu príkazu."""
    from stowmesh.core import in_list
    w = world
    p = {}
    with w.db.connect() as c:
        rows = c.all(f"SELECT id FROM {S}.location WHERE id IN ({in_list('i', list(range(1, 2501)), p)})", p)
    assert rows
