"""Nálezy Q1–Q8 (docs/decisions.md; štvrtá code review publikovaného kódu) — regresné testy. Oba dialekty,
kontrolór po module.

Q1: mladá požiadavka na preplánovanie prehrala s dorezervovaním — uvoľnená výdajka dostala manko, kontrolór mlčal.
Q2: kontrolór hlásil riadok allocated bez rezervácie pri výdajke cancel_pending.
Q3: storno nedorezervovalo — uvoľnený tovar vzal ktokoľvek mimo poradia priority.
Q4–Q8: tvar čísel zásielok, prázdne čiarové kódy, odpovede na zlé telo, hranice premenných prostredia, veľké telo
    iba s tokenom používateľa alebo ERP.
"""
from decimal import Decimal

import pytest

from stowmesh.core import DomainError
from stowmesh.dispatch import tracking_numbers
from stowmesh.invariants import check
from tests.test_review_v6 import (_backdate, _clean, _item, _loc, _open_allocs, _order, _q, _status, _task,
                                  api)  # noqa: F401 — fixture
from tests.test_review_v8 import _barcodes, _login_role

S = "stowmesh"


# ------------------------------------------------------------------ Q1, Q3: preplánovanie a storno pred dorezervovaním

def test_Q1_young_replan_wins_over_refill(world):
    """Uvoľnená výdajka A čaká na preplánovanie (požiadavka mladšia ako 2 min), storno C uvoľní tovar: ani
    dorezervovanie po storne, ani plánovač ho nedajú neuvoľnenej S. Keď plánovač požiadavku spracuje, tovar dostane
    A (predtým S a A skončila s trvalým mankom, kontrolór mlčal)."""
    w = world
    _item(w, "V9Q1")
    L, M = _loc(w, "V9Q1-01", 10), _loc(w, "V9Q1-02", 20)
    w.received_stock("V9Q1", 4, to=L)
    oa, (la,), _ = _order(w, [("1", "V9Q1", 2)], priority=50)
    ox, (lx,), _ = _order(w, [("1", "V9Q1", 2)])
    w.received_stock("V9Q1", 2, to=M)
    oc, _, _ = _order(w, [("1", "V9Q1", 2)], release=False)
    os_, _, _ = _order(w, [("1", "V9Q1", 2)], release=False, priority=10)
    assert (_status(w, "outbound_order", oc), _status(w, "outbound_order", os_)) == ("allocated", "short")
    with w.deferred_replans():
        (rid,) = w.do("pick_short", task_id=_task(w, lx), location_id=L)["replans"]
    r = w.do("cancel_order", order_id=oc, reason="storno")
    assert r["refilled"] == [] and _status(w, "outbound_order", os_) == "short"
    t = w.do("wave_tick", ctx=w.clerk_ctx, warehouse_id=w.wh)
    assert rid not in t["replans"] and t["refilled"] == [] and not t["errors"]
    with w.db.connect() as c:
        assert "12_short_refill_stale" not in check(c)
    _backdate(w, "replan_request", rid, 3)
    t = w.do("wave_tick", ctx=w.clerk_ctx, warehouse_id=w.wh)
    assert rid in t["replans"] and not t["errors"]
    assert [x.location_id for x in _open_allocs(w, la)] == [M]
    assert _status(w, "outbound_order", os_) == "short"
    for oid in (oa, ox, os_):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_Q3_cancel_refills_by_priority(world):
    """Storno hneď po kroku ponúkne uvoľnený tovar výdajkám short v poradí priority (predtým čakal na plánovač
    a vzal ho ktokoľvek)."""
    w = world
    iid = _item(w, "V9Q3")
    L = _loc(w, "V9Q3-01", 10)
    w.received_stock("V9Q3", 2, to=L)
    oc, _, _ = _order(w, [("1", "V9Q3", 2)], release=False)
    low, _, _ = _order(w, [("1", "V9Q3", 2)], release=False, priority=10)
    high, _, _ = _order(w, [("1", "V9Q3", 2)], release=False, priority=54)
    r = w.do("cancel_order", order_id=oc, reason="storno")
    assert r["refilled"] == [{"order_id": high, "status": "allocated"}]
    assert (_status(w, "outbound_order", high), _status(w, "outbound_order", low)) == ("allocated", "short")
    assert w.stock(L, iid) == (Decimal(2), Decimal(2))
    for oid in (low, high):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


# ------------------------------------------------------------------ Q2: kontrolór pri cancel_pending

def test_Q2_cancel_pending_line_is_not_reported(world):
    """Storno čiastočne vychystanej výdajky: riadok allocated bez rezervácie čaká na vrátenie tovaru z balíka —
    kontrolór ho nehlási (predtým 12_line_status_qty až do unpick)."""
    w = world
    iid = _item(w, "V9Q2")
    L = _loc(w, "V9Q2-01", 10)
    w.received_stock("V9Q2", 3, to=L)
    oid, (line,), pid = _order(w, [("1", "V9Q2", 3)])
    w.do("pick", task_id=_task(w, line), qty=1, parcel_id=pid, location_id=L)
    assert w.do("cancel_order", order_id=oid, reason="storno")["status"] == "cancel_pending"
    assert _status(w, "outbound_line", line) == "allocated"
    with w.db.connect() as c:
        assert "12_line_status_qty" not in check(c)
    w.do("unpick", parcel_id=pid, item_id=iid, qty=1, location_id=L)
    assert _status(w, "outbound_order", oid) == "cancelled"
    _clean(w)


# ------------------------------------------------------------------ Q4, Q5: vstup od ERP a skladu

def test_Q4_tracking_shape_in_domain():
    """Kľúč balíka iba ako kladné celé číslo bez ozdôb; dva kľúče toho istého balíka a netlačiteľné znaky = chyba
    (predtým "05" a "5" potichu ten istý balík, "1_0" balík 10, \\n a U+202E do dokladov)."""
    assert tracking_numbers({"5": "A1", 7: " B2 "}) == {5: "A1", 7: "B2"}
    for bad in ({"05": "A"}, {" 5": "A"}, {"+5": "A"}, {"5.0": "A"}, {"1_0": "A"}, {"-5": "A"}, {"0": "A"},
                {-5: "A"}, {True: "A"}, {"5": "A", 5: "B"}, {"5": "A\nB"}, {"5": "A\tB"}, {"5": "\u202eAB"},
                {"5": "A\U0001F600"}):
        with pytest.raises(DomainError) as e:
            tracking_numbers(bad)
        assert e.value.code == "invalid_value", bad


def test_Q4_tracking_shape_over_http(world, api):
    """Cez HTTP rovnako: zlý kľúč aj záporný balík = 422 (predtým "05" prešiel a záporný dal 409)."""
    w = world
    _item(w, "V9Q4")
    L = _loc(w, "V9Q4-01", 10)
    w.received_stock("V9Q4", 1, to=L)
    oid, (line,), pid = _order(w, [("1", "V9Q4", 1)])
    w.do("pick", task_id=_task(w, line), qty=1, parcel_id=pid, location_id=L)
    w.do("close_parcel", parcel_id=pid)
    w.do("pack_order", order_id=oid)
    packer = _login_role(w, api, "v9-balic", "packer", "RF-V9Q4")
    for bad in ({"0" + str(pid): "DPD"}, {"-1": "DPD"}, {str(pid): "DPD\u202e1"}, {"1_0": "DPD"}):
        r = api.cmd("ship_order", packer, order_id=oid, tracking=bad)
        assert (r.status_code, r.json()["error"]) == (422, "invalid_value"), (bad, r.text)
    r = api.cmd("ship_order", packer, order_id=oid, tracking={str(pid): "DPD-Q4"})
    assert r.status_code == 200 and r.json()["status"] == "shipped", r.text
    assert _q(w, f"SELECT tracking_no FROM {S}.parcel WHERE id = %(p)s", p=pid)[0].tracking_no == "DPD-Q4"
    _clean(w)


def test_Q5_blank_barcode_is_skipped(world):
    """Prázdny text v zozname čiarových kódov je zlý kód: vynechá sa a vráti, kódy artikla ostanú (predtým [""]
    zmazal všetky kódy bez skipped_barcodes). Prázdny zoznam ostáva „bez kódov“."""
    from tests.test_review_v6 import _erp
    w = world
    send = _erp(w)
    r = send("item", "upsert", "V9Q5", 1, {"sku": "V9Q5", "name": "Kód", "barcodes": ["8590000950001"]})
    iid = r["result"]["item_id"]
    for v, bad in ((2, [""]), (3, ["   "])):
        r = send("item", "upsert", "V9Q5", v, {"sku": "V9Q5", "name": "Kód", "barcodes": bad})
        assert r["status"] == "applied" and r["result"]["skipped_barcodes"] == [""], r
        assert _barcodes(w, iid) == ["8590000950001"]
    r = send("item", "upsert", "V9Q5", 4, {"sku": "V9Q5", "name": "Kód", "barcodes": ["", "8590000950002"]})
    assert r["result"]["skipped_barcodes"] == [""] and _barcodes(w, iid) == ["8590000950002"]
    r = send("item", "upsert", "V9Q5", 5, {"sku": "V9Q5", "name": "Kód", "barcodes": []})
    assert _barcodes(w, iid) == []
    _clean(w)


# ------------------------------------------------------------------ Q6, Q7, Q8: odpovede na zlé telo, štart, veľké telo

def _deep(n):
    return '{"a":' * n + "1" + "}" * n


def test_Q6_same_answer_for_same_bad_input(world, api):
    """Ten istý vstup = tá istá odpoveď s escape aj bez neho: v payload 63 vnorených objektov prejde, 64 je
    invalid_value (predtým bez escape bad_payload a s escape už 63 = 422, lebo InputGuard počítal od koreňa tela)."""
    head = {"Authorization": f"Bearer {api.erp}", "Content-Type": "application/json"}
    for n, ok in ((63, True), (64, False)):
        answers = set()
        for k, name in enumerate(("Kód", "K\\ud83d\\ude00d")):
            body = ('{"doc_kind":"item","action":"upsert","erp_doc_id":"V9Q6-%d-%d","erp_version":1,'
                    '"payload":{"sku":"V9Q6","name":"%s","x":%s}}') % (n, k, name, _deep(n))
            r = api.client.post("/v1/inbox", content=body, headers=head)
            answers.add((r.status_code, r.json().get("error")))
        assert len(answers) == 1, (n, answers)
        status, error = answers.pop()
        assert (status < 400) == ok and (ok or error == "invalid_value"), (n, status, error)
    _clean(world)


def test_Q6_unreadable_body_is_422(api):
    """Telo, ktoré nie je UTF-8, alebo extrémne vnorené = 422 invalid_request so slovenskou správou (predtým 400
    s anglickou)."""
    head = {"Authorization": f"Bearer {api.erp}", "Content-Type": "application/json"}
    bodies = (b'{"doc_kind":"item","action":"upsert","erp_doc_id":"V9Q6\xe9","erp_version":1,"payload":{}}',
              ('{"doc_kind":"item","action":"upsert","erp_doc_id":"V9Q6","erp_version":1,"payload":%s}'
               % _deep(20000)).encode())
    for body in bodies:
        r = api.client.post("/v1/inbox", content=body, headers=head)
        assert (r.status_code, r.json()["error"]) == (422, "invalid_request"), r.text[:200]
        assert "Telo požiadavky" in r.json()["message"]


def test_Q7_environment_bounds(world, monkeypatch):
    """Relácia kratšia ako 1 min a plánovač s intervalom pod 1 s zastavia štart (predtým relácia vypršala hneď
    po prihlásení a plánovač bežal bez prestávky)."""
    from stowmesh.api import create_app
    for name, bad in (("STOWMESH_SESSION_HOURS", "0"), ("STOWMESH_SESSION_HOURS", "0.001"),
                      ("STOWMESH_TICK_SECONDS", "1e-9"), ("STOWMESH_TICK_SECONDS", "0.5")):
        monkeypatch.setenv(name, bad)
        with pytest.raises(ValueError):
            create_app(world.db)
        monkeypatch.delenv(name)
    monkeypatch.setenv("STOWMESH_SESSION_HOURS", "0.02")
    monkeypatch.setenv("STOWMESH_TICK_SECONDS", "0")
    assert create_app(world.db).state.session_hours == 0.02


def test_Q7_bad_tick_does_not_break_other_subcommands(monkeypatch):
    """Zlá hodnota STOWMESH_TICK_SECONDS nezhodí revoke, pin ani device (predtým int() pri zostavení parsera)."""
    import sys
    import stowmesh.api.__main__ as cli
    closed = []

    class FakeDb:
        def close(self):
            closed.append(True)
    monkeypatch.setattr(cli, "database", FakeDb)
    monkeypatch.setattr(cli.auth, "revoke_device", lambda db, code: 0)
    for bad in ("30.5", "inf"):
        monkeypatch.setenv("STOWMESH_TICK_SECONDS", bad)
        monkeypatch.setattr(sys, "argv", ["stowmesh.api", "revoke", "RF-Q7"])
        cli.main()
    assert closed == [True, True]


def test_Q8_big_body_needs_login(api, monkeypatch):
    """Telo nad 64 KB s tokenom čítačky bez prihlásenia = 403 skôr, než sa telo rozparsuje (predtým sa 12 MB telo
    celé rozparsovalo); s prihlásením prejde ďalej."""
    import stowmesh.api.errors as errors
    seen, real = [], errors._off_loop

    async def spy(fn, *args):
        seen.append(fn.__name__)
        return await real(fn, *args)
    monkeypatch.setattr(errors, "_off_loop", spy)
    body = '{"login": "jano", "pin": "123456", "x": "\\ud83d\\ude00%s"}' % ("y" * 70_000)
    r = api.client.post("/v1/auth/login", content=body,
                        headers={"Authorization": f"Bearer {api.rf2}", "Content-Type": "application/json"})
    assert (r.status_code, r.json()["error"]) == (403, "login_required") and not seen, r.text[:200]
    office = api.login(api.rf2, "ucto", "567890")
    r = api.client.post("/v1/commands/upsert_issue_reason", content=body,
                        headers={"Authorization": f"Bearer {office}", "Content-Type": "application/json"})
    assert r.status_code == 422 and seen == ["_body_problem"], r.text[:200]
    assert errors._BODY_CHECKS.total_tokens == 2
