"""Nálezy T1–T6 (docs/decisions.md; šiesta code review publikovaného kódu) — regresné testy. Oba dialekty,
kontrolór po module.

T1: kontrola hĺbky tela posielala každé telo s viac ako 66 zátvorkami cez json.loads a prechod v Pythone.
T2: nová verzia uvoľnenej výdajky nevidela tovar, ktorý sama práve uvoľnila — riadok ostal natrvalo short.
T3: dorezervovanie jedného artikla rezervovalo celú výdajku, aj artikel so súperiacou požiadavkou.
T4: nová verzia rušila požiadavky na preplánovanie po riadkoch (dve verzie naraz sa zamkli krížom).
T5: premenné prostredia prijímali 1e-400, -0, 1e3 … a obrovský parameter dal anglickú chybu.
T6: tabuľka chýb v docs/http-api.md, Content-Type pri kontrole tela, dvojité hlásenie chyby v plánovači.
"""
import json
import random

from decimal import Decimal

from stowmesh.core import MAX_DEPTH, bad_text
from tests.test_review_v6 import _clean, _item, _loc, _open_allocs, _order, _q, _status, api  # noqa: F401
from tests.test_review_v10 import _alloc, _deep, _replan

S = "stowmesh"


def _lines(w, order_id):
    """{erp_line_id: (stav, rezervované, nedodané)}"""
    return {r.erp_line_id: (r.status, r.qty_allocated, r.qty_short) for r in _q(
        w, f"SELECT erp_line_id, status, qty_allocated, qty_short FROM {S}.outbound_line WHERE order_id = %(o)s",
        o=order_id)}


# ------------------------------------------------------------------ T2: nová verzia uvoľnenej výdajky

def test_T2_released_order_new_line_gets_own_stock(world):
    """Uvoľnená výdajka C: ERP nahradí riadok 1 (X, 2 ks) riadkom 3 (X, 2 ks). Riadok 3 dostane tovar, ktorý C
    práve pustila — aj keď čaká výdajka short s vyššou prioritou (predtým riadok 3 natrvalo short 2 a C odišla do
    ERP ako vychystaná s mankom)."""
    w = world
    iid = _item(w, "V11T2")
    L = _loc(w, "V11T2-01", 10)
    w.received_stock("V11T2", 2, to=L)
    oc, _, _ = _order(w, [("1", "V11T2", 2)])
    high, _, _ = _order(w, [("1", "V11T2", 2)], release=False, priority=90)
    r = w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2, lines=[("3", "V11T2", 2)])
    assert r["status"] == "released" and r["refilled"] == [], r
    assert _lines(w, oc) == {"1": ("cancelled", 0, 0), "3": ("allocated", 2, 0)}
    assert w.stock(L, iid) == (Decimal(2), Decimal(2))
    assert _status(w, "outbound_order", high) == "short"
    for oid in (oc, high):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_T2_released_order_moves_qty_between_lines(world):
    """Presun množstva medzi riadkami toho istého artikla (3 + 1 → 1 + 3): oba riadky plne rezervované, nič
    nedodané (predtým riadok 2 short 2, hoci 2 ks ležali voľné)."""
    w = world
    iid = _item(w, "V11T2B")
    L = _loc(w, "V11T2B-01", 10)
    w.received_stock("V11T2B", 4, to=L)
    oc, _, _ = _order(w, [("1", "V11T2B", 3), ("2", "V11T2B", 1)])
    r = w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2,
             lines=[("1", "V11T2B", 1), ("2", "V11T2B", 3)])
    assert r["status"] == "released", r
    assert _lines(w, oc) == {"1": ("allocated", 1, 0), "2": ("allocated", 3, 0)}
    assert w.stock(L, iid) == (Decimal(4), Decimal(4))
    w.do("cancel_order", order_id=oc, reason="koniec testu")
    _clean(w)


# ------------------------------------------------------------------ T5: prísne premenné prostredia

def test_T5_strict_environment_numbers(world, monkeypatch):
    """1e-400 a -0 už potichu nevypnú limit nečinnosti; 1e3, 1_000, medzery, znamienko, iné číslice a True sú
    chyba; obrovský parameter má slovenskú správu; STOWMESH_POOL_SIZE rovnako."""
    import pytest
    from stowmesh.api import create_app
    from stowmesh.api.__main__ import database
    for raw in ("1e-400", "-0", "1e3", "1_000", " 5 ", "+5", "٥", "５", "inf", "nan", ""):
        monkeypatch.setenv("STOWMESH_IDLE_MINUTES", raw)
        with pytest.raises(ValueError, match="musí byť číslo"):
            create_app(world.db)
    monkeypatch.setenv("STOWMESH_IDLE_MINUTES", "45")
    assert create_app(world.db).state.idle_minutes == 45
    monkeypatch.delenv("STOWMESH_IDLE_MINUTES")
    with pytest.raises(ValueError, match="musí byť číslo"):
        create_app(world.db, idle_minutes=True)
    with pytest.raises(ValueError, match="^idle_minutes = 1000.*príliš veľké"):
        create_app(world.db, idle_minutes=10 ** 400)
    monkeypatch.setenv("STOWMESH_POOL_SIZE", "1e3")
    with pytest.raises(ValueError, match="STOWMESH_POOL_SIZE = '1e3': musí byť číslo"):
        database()


def test_T6_tick_reports_failed_replan_once(world, monkeypatch):
    """Chyba process_replan, ktorú plánovač už zapísal v prechode požiadaviek, sa pri dorezervovaní nezapíše znova."""
    import stowmesh.domain as domain
    from stowmesh.core import DomainError
    w = world
    iid = _item(w, "V11T6")
    L, M = _loc(w, "V11T6-01", 10), _loc(w, "V11T6-02", 20)
    w.received_stock("V11T6", 2, to=L)
    oa, (la,), _ = _order(w, [("1", "V11T6", 2)])
    rid = _replan(w, L, iid, _alloc(w, la), "expired")
    with w.deferred_replans():
        w.received_stock("V11T6", 2, to=M)
    real = domain.run

    def failing(db, ctx, command, **kw):
        if command == "process_replan":
            raise DomainError("bad_state", "skúška")
        return real(db, ctx, command, **kw)
    monkeypatch.setattr(domain, "run", failing)
    errors = [{"step": "process_replan", "id": rid, "code": "bad_state", "message": "skúška"}]
    domain._contesting_replans(w.db, w.boss_ctx, w.wh, {iid}, errors)
    assert len(errors) == 1, errors
    errors = []
    domain._contesting_replans(w.db, w.boss_ctx, w.wh, {iid}, errors)
    assert [x["id"] for x in errors] == [rid]
    monkeypatch.undo()
    w.do("process_replan", ctx=w.boss_ctx, request_id=rid)
    w.do("cancel_order", order_id=oa, reason="koniec testu")
    _clean(w)


# ------------------------------------------------------------------ T3, T4: dorezervovanie a rušenie požiadaviek

def test_T3_refill_takes_only_its_items(world):
    """Uvoľnená výdajka A má súperiacu požiadavku pre artikel Y a Y leží voľný. Príjem artikla X dorezervuje
    výdajku S iba v X — Y ostane pre požiadavku A (predtým si S vzala aj Y a A skončila short 2)."""
    w = world
    _item(w, "V11T3X")
    iy = _item(w, "V11T3Y")
    L, M, N = _loc(w, "V11T3-01", 10), _loc(w, "V11T3-02", 20), _loc(w, "V11T3-03", 30)
    w.received_stock("V11T3Y", 2, to=L)
    oa, (la,), _ = _order(w, [("1", "V11T3Y", 2)])
    os_, (sx, sy), _ = _order(w, [("1", "V11T3X", 1), ("2", "V11T3Y", 2)], release=False, priority=90)
    rid = _replan(w, L, iy, _alloc(w, la), "expired")
    with w.deferred_replans():
        assert w.received_stock("V11T3Y", 2, to=M)["refilled"] == []      # Y čaká na požiadavku A
        r = w.received_stock("V11T3X", 1, to=N)
    assert r["refilled"] == [{"order_id": os_, "status": "short"}], r
    assert _status(w, "outbound_line", sx) == "allocated" and _status(w, "outbound_line", sy) == "short"
    assert w.stock(M, iy) == (Decimal(2), Decimal(0))
    w.do("process_replan", ctx=w.boss_ctx, request_id=rid)
    assert [x.location_id for x in _open_allocs(w, la)] == [M]
    for oid in (oa, os_):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    _clean(w)


def test_T4_version_cancels_replans_once(world, monkeypatch):
    """Nová verzia, ktorá zruší dva riadky s požiadavkami, zruší požiadavky jedným volaním so zámkami v poradí id
    (predtým po riadkoch — dve verzie naraz sa zamkli krížom, 40P01)."""
    import stowmesh.orders as orders
    w = world
    ia, ib = _item(w, "V11T4A"), _item(w, "V11T4B")
    L = _loc(w, "V11T4-01", 10)
    w.received_stock("V11T4A", 1, to=L)
    w.received_stock("V11T4B", 1, to=L)
    oc, (l1, l2), _ = _order(w, [("1", "V11T4A", 1), ("2", "V11T4B", 1)])
    r1 = _replan(w, L, ia, _alloc(w, l1), "expired")
    r2 = _replan(w, L, ib, _alloc(w, l2), "expired")
    calls, real = [], orders.cancel_replans

    def spy(c, ctx, alloc_ids, reason):
        calls.append(sorted(alloc_ids))
        return real(c, ctx, alloc_ids, reason)
    monkeypatch.setattr(orders, "cancel_replans", spy)
    w.do("change_outbound_order", ctx=w.boss_ctx, order_id=oc, erp_version=2, lines=[("3", "V11T4A", 1)])
    assert len(calls) == 1 and len(calls[0]) == 2, calls
    assert (_status(w, "replan_request", r1), _status(w, "replan_request", r2)) == ("cancelled", "cancelled")
    w.do("cancel_order", order_id=oc, reason="koniec testu")
    _clean(w)


# ------------------------------------------------------------------ T1: hĺbka tela v C

def _reference(body):
    """Doterajšia kontrola (json.loads + celý prechod bad_text)."""
    try:
        return bad_text(json.loads(body), MAX_DEPTH + 1)
    except ValueError:
        return None
    except RecursionError:
        return f"Údaje sú vnorené hlbšie ako {MAX_DEPTH} úrovní"


def _guard(body):
    """To, čo rozhodne InputGuard: lacné testy v slučke, pri podozrení _body_problem."""
    from stowmesh.api import errors
    text, deep = errors._needs_check(body)
    if text or (deep and not errors._depth_ok(body)):
        return errors._body_problem(body, text)
    return None


def _random_body(rnd):
    """Telo pri hranici hĺbky: reťazce so zátvorkami, úvodzovkami a spätnými lomkami, občas escape NUL alebo
    polovica páru, občas porušené."""
    plain = ['"a"', '"[["', '"\\\\"', '"\\"[{"', '"x\\\\\\"]"', '1', 'null', '"\\u0022["', '"}}}"']
    text = ['"\\u0000"', '"\\ud83d"', '"\\ud83d\\ude00"', '"\\\\u0000"']
    target = rnd.randint(60, 70)

    def value(d):
        if d >= target:
            return rnd.choice(plain + text if rnd.random() < 0.1 else plain)
        if rnd.random() < 0.003:
            return rnd.choice(text)
        kids = [value(d + 1)] + [rnd.choice(plain) if rnd.random() < 0.9 else value(d + 3)
                                 for _ in range(rnd.randint(0, 1))]
        rnd.shuffle(kids)
        if rnd.random() < 0.5:
            return "[" + ",".join(kids) + "]"
        keys = rnd.sample(plain[:5], len(kids))
        return "{" + ",".join(f"{k}:{v}" for k, v in zip(keys, kids)) + "}"
    s = value(0)
    for _ in range(rnd.choice((0, 0, 0, 1, 2))):
        i = rnd.randrange(max(len(s), 1))
        s = s[:i] + rnd.choice(['"', "\\", "[", "]", "}", "{", ""]) + s[i + 1:]
    return s.encode()


def test_T1_depth_test_matches_full_check():
    """Rýchly test hĺbky dá na 3 000 náhodných telách pri hranici tú istú odpoveď ako json.loads + bad_text."""
    rnd = random.Random(11)
    seen = set()
    deep = f"Údaje sú vnorené hlbšie ako {MAX_DEPTH} úrovní"
    for _ in range(3000):
        body = _random_body(rnd)
        expected = _reference(body)
        got = _guard(body)
        try:
            json.loads(body)
        except ValueError:                   # H2: neplatné hlboké telo bez podozrivého textu môže dostať aj hĺbku
            assert got in (expected, deep), body[:300]
            continue
        assert got == expected, body[:300]
        seen.add(expected)
    assert len(seen) == 4                    # v pokuse sú všetky odpovede: v poriadku, NUL, polovica páru, hĺbka


def test_T1_shallow_body_without_python_walk(monkeypatch):
    """Plytké telo s miliónom zátvoriek: bez json.loads aj bez prechodu bad_text (predtým 4,5 MB `{}` = 1,5 s CPU)."""
    from stowmesh.api import errors

    def boom(*a, **k):
        raise AssertionError("pomalá cesta")
    monkeypatch.setattr(errors, "bad_text", boom)
    monkeypatch.setattr(errors.json, "loads", boom)
    body = b"[" + b",".join([b'{"a":["[x]",{"b":"\\\\"}]}'] * 200_000) + b"]"
    assert errors._needs_check(body) == (False, True)
    assert errors._body_problem(body, False) is None


def test_T1_small_body_checked_in_loop(monkeypatch):
    """Telo do 1 MB s mnohými zátvorkami sa zmeria v slučke bez vlákna; vlákno dostane iba hlboké telo."""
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
    client = TestClient(app)
    head = {"Content-Type": "application/json"}
    r = client.post("/x", content="[" + ",".join(['{"a":[1]}'] * 20_000) + "]", headers=head)
    assert r.status_code == 200 and seen == []
    r = client.post("/x", content=_deep(70), headers=head)
    assert (r.status_code, r.json()["error"]) == (422, "invalid_value") and seen == ["_body_problem"]


def test_T1_duplicate_key_does_not_hide_depth(monkeypatch):
    """Hlboká hodnota zdvojeného kľúča (json.loads ju zahodí) je hlboké telo s escape aj bez neho."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import stowmesh.api.errors as errors
    app = FastAPI()
    app.add_middleware(errors.InputGuard)

    @app.post("/x")
    def x():
        return {}
    client = TestClient(app)
    for name in ("a", "\\u00e9", "\\ud83d\\ude00"):
        body = '{"k": %s, "k": "%s"}' % (_deep(70), name)
        r = client.post("/x", content=body, headers={"Content-Type": "application/json"})
        assert (r.status_code, r.json()["error"]) == (422, "invalid_value"), (name, r.text[:200])


def test_T1_T6_non_json_body_not_checked(world, api):
    """Telo s Content-Type text/plain: plytké aj hlboké dostane od koncového bodu tú istú odpoveď (predtým
    plytké invalid_request a hlboké invalid_value)."""
    head = {"Authorization": f"Bearer {api.erp}", "Content-Type": "text/plain"}
    codes = set()
    for x in ("1", _deep(80)):
        body = ('{"doc_kind":"item","action":"upsert","erp_doc_id":"V11T1","erp_version":1,'
                '"payload":{"sku":"V11T1","name":"N","x":%s}}') % x
        r = api.client.post("/v1/inbox", content=body, headers=head)
        codes.add((r.status_code, r.json()["error"]))
    assert codes == {(422, "invalid_request")}, codes
    _clean(world)
