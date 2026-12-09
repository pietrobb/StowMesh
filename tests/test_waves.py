"""Vlny, jazdy a pravidlá vychystávania (docs/behaviour.md 3.5, etapa 1): uvoľnenie, stavba jaziel podľa pravidiel, delenie
po zónach, zlučovanie zásielok, pridelenie skladníkom, plánovač. Oba dialekty, kontrolór po module."""
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from stowmesh.domain import Ctx, DomainError, _insert

S = "stowmesh"


def _item(w, code, kg=None, liters=None):
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        iid = _insert(c, "item", dict(owner_id=owner, sku=code, name=code, weight_kg=kg, volume_l=liters))
        _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code=code, item_id=iid),
                returning=False)
    return iid


def _zone(w, code):
    with w.db.begin() as c:
        z = c.scalar(f"SELECT id FROM {S}.zone WHERE warehouse_id = %(w)s AND code = %(c)s", {"w": w.wh, "c": code})
        return z or _insert(c, "zone", dict(warehouse_id=w.wh, code=code, name=code))


def _loc(w, code, walk, zone="A"):
    z = _zone(w, zone)
    with w.db.begin() as c:
        return _insert(c, "location", dict(warehouse_id=w.wh, zone_id=z, code=code, kind="storage", walk_seq=walk))


def _order(w, lines, **head):
    doc = w.next_doc("WV")
    o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=lines, **head)
    w.do("allocate", order_id=o["order_id"])
    return o["order_id"]


def _parcel(w, order_id):
    return w.do("open_parcel", order_id=order_id, sscc=f"77{uuid.uuid4().int % 10**16:016d}")["parcel_id"]


def _run(w, run_id):
    with w.db.connect() as c:
        return c.one(f"SELECT * FROM {S}.pick_run WHERE id = %(r)s", {"r": run_id})


def _wave(w, wave_id):
    with w.db.connect() as c:
        return c.one(f"SELECT * FROM {S}.wave WHERE id = %(w)s", {"w": wave_id})


def _run_tasks(w, run_id):
    with w.db.connect() as c:
        return c.all(f"SELECT id, outbound_order_id, stop_seq, slot_no, status, item_id FROM {S}.task "
                     "WHERE pick_run_id = %(r)s ORDER BY stop_seq, id", {"r": run_id})


def _pick_all(w, run_id, parcels):
    for t in _run_tasks(w, run_id):
        if t.status in ("open", "assigned", "in_progress"):
            with w.db.connect() as c:
                left = c.scalar(f"SELECT SUM(qty - picked_qty - short_qty) FROM {S}.allocation "
                                "WHERE task_id = %(t)s AND status = 'open'", {"t": t.id})
            w.do("pick", task_id=t.id, qty=left, parcel_id=parcels[t.outbound_order_id])


@pytest.fixture(scope="module")
def ww(world):
    """Sklad pre vlny: zóny A a B, artikle a zásoba na lokáciách v poradí trasy."""
    w = world
    w.office = Ctx(user_id=w.clerk)
    w.items = {code: _item(w, code) for code in ("W1", "W2", "W3", "W4", "W5")}
    w.locs = {"A-10": _loc(w, "WA-10", 10), "A-20": _loc(w, "WA-20", 20), "A-30": _loc(w, "WA-30", 30),
              "B-10": _loc(w, "WB-10", 110, zone="B"), "B-20": _loc(w, "WB-20", 120, zone="B")}
    for code, loc in (("W1", "A-30"), ("W2", "A-10"), ("W3", "A-20"), ("W4", "B-20"), ("W5", "B-10")):
        w.received_stock(code, 500, to=w.locs[loc])
    with w.db.begin() as c:
        w.picker2 = _insert(c, "app_user", dict(login="fero", display_name="Fero"))
        _insert(c, "user_role", dict(user_id=w.picker2, role="picker"), returning=False)
        w.dev2 = _insert(c, "device", dict(code="RF-02", kind="scanner"))
    w.ctx2 = Ctx(user_id=w.picker2, device_id=w.dev2)
    return w


def _rules(w, rules, reason="test"):
    return w.do("set_pick_rules", w.office, warehouse_id=w.wh, rules=rules, reason=reason)


def test_release_single_order_is_wave_with_run_in_route_order(ww):
    w = ww
    _rules(w, [])
    oid = _order(w, [("1", "W1", 2), ("2", "W2", 1), ("3", "W3", 1)])
    res = w.do("release", w.office, order_id=oid)
    assert res["status"] == "released" and len(res["runs"]) == 1
    run = _run(w, res["runs"][0])
    assert (run.method, run.status, run.slots, run.wave_id) == ("discrete", "open", 1, res["wave_id"])
    tasks = _run_tasks(w, run.id)
    with w.db.connect() as c:
        items = [c.scalar(f"SELECT sku FROM {S}.item WHERE id = %(i)s", {"i": t.item_id}) for t in tasks]
    assert items == ["W2", "W3", "W1"] and [t.stop_seq for t in tasks] == [1, 2, 3]   # poradie trasy (walk_seq)
    assert _wave(w, res["wave_id"]).status == "released"

    taken = w.do("take_next_run", warehouse_id=w.wh)
    assert (taken["run_id"], taken["taken"]) == (run.id, True)
    assert w.do("take_next_run", warehouse_id=w.wh)["taken"] is False             # moja jazda ostáva moja
    pid = _parcel(w, oid)
    t1 = tasks[0]
    w.do("pick", task_id=t1.id, qty=1, parcel_id=pid)
    assert _run(w, run.id).status == "in_progress" and _wave(w, res["wave_id"]).status == "picking"
    _pick_all(w, run.id, {oid: pid})
    assert _run(w, run.id).status == "done"
    assert _wave(w, res["wave_id"]).status == "done"


def test_cluster_packs_orders_into_slots(ww):
    w = ww
    _rules(w, [{"name": "Vozík", "pick": "cluster", "slots": 3}])
    oids = [_order(w, [("1", "W2", 1), ("2", "W1", 1)]) for _ in range(5)]
    res = w.do("create_wave", w.office, warehouse_id=w.wh, order_ids=oids, release=True)
    assert len(res["runs"]) == 2
    sizes = []
    for rid in res["runs"]:
        run = _run(w, rid)
        tasks = _run_tasks(w, rid)
        by_order = {}
        for t in tasks:
            by_order.setdefault(t.outbound_order_id, set()).add(t.slot_no)
        assert all(len(s) == 1 for s in by_order.values())                     # výdajka = jedna priehradka
        assert sorted(s.pop() for s in by_order.values()) == list(range(1, len(by_order) + 1))
        assert run.slots == len(by_order) and run.method == "cluster"
        sizes.append(len(by_order))
    assert sorted(sizes) == [2, 3]
    parcels = {o: _parcel(w, o) for o in oids}
    for rid in res["runs"]:
        _pick_all(w, rid, parcels)
    assert _wave(w, res["wave_id"]).status == "done"


def test_split_by_zone_pass_runs_one_after_another(ww):
    w = ww
    _rules(w, [{"name": "Po zónach", "pick": "discrete", "split_by": "zone", "split_mode": "pass"}])
    oid = _order(w, [("1", "W4", 1), ("2", "W2", 1), ("3", "W5", 1)])
    res = w.do("release", w.office, order_id=oid)
    assert len(res["runs"]) == 2
    first, second = (_run(w, r) for r in res["runs"])
    with w.db.connect() as c:
        zones = {r: c.scalar(f"SELECT code FROM {S}.zone WHERE id = %(z)s", {"z": _run(w, r).zone_id})
                 for r in res["runs"]}
    assert (zones[first.id], zones[second.id]) == ("A", "B") and second.after_run_id == first.id
    assert len(_run_tasks(w, first.id)) == 1 and len(_run_tasks(w, second.id)) == 2

    got = w.do("take_next_run", warehouse_id=w.wh)
    assert got["run_id"] == first.id
    assert w.do("take_next_run", w.ctx2, warehouse_id=w.wh)["run_id"] is None    # časť B čaká na časť A
    pid = _parcel(w, oid)
    _pick_all(w, first.id, {oid: pid})
    assert w.do("take_next_run", w.ctx2, warehouse_id=w.wh)["run_id"] == second.id
    _pick_all(w, second.id, {oid: pid})
    assert _wave(w, res["wave_id"]).status == "done"


def test_grouping_same_customer_into_one_run(ww):
    w = ww
    w.set("pick_grouping", "pick")
    _rules(w, [{"name": "Spolu", "pick": "discrete", "grouping": "pick"}])
    ship = {"street": "Hlavná 1", "zip": "90301"}
    a = _order(w, [("1", "W1", 1)], customer_ref="C-1", ship_to=ship)
    b = _order(w, [("1", "W2", 1)], customer_ref="C-1", ship_to=ship)
    other = _order(w, [("1", "W3", 1)], customer_ref="C-2", ship_to=ship)
    res = w.do("create_wave", w.office, warehouse_id=w.wh, order_ids=[a, b, other], release=True)
    runs = {rid: {t.outbound_order_id for t in _run_tasks(w, rid)} for rid in res["runs"]}
    assert sorted(map(sorted, runs.values())) == [sorted([a, b]), [other]]
    together = next(r for r, o in runs.items() if a in o)
    slots = {t.outbound_order_id: t.slot_no for t in _run_tasks(w, together)}
    assert slots[a] != slots[b]                                                   # balíky zvlášť
    parcels = {o: _parcel(w, o) for o in (a, b, other)}
    for rid in res["runs"]:
        _pick_all(w, rid, parcels)
    w.set("pick_grouping", "none")
    _rules(w, [])


def test_rule_conditions_choose_method(ww):
    w = ww
    _rules(w, [{"name": "Veľké", "when": {"lines_min": 3}, "pick": "discrete"},
               {"name": "E-shop", "when": {"channel": ["web", "app"]}, "pick": "cluster", "slots": 4},
               {"name": "Expres", "when": {"attrs": {"express": "1"}}, "pick": "discrete", "priority": 90},
               {"name": "Zvyšok", "pick": "cluster", "slots": 2}])
    big = _order(w, [("1", "W1", 1), ("2", "W2", 1), ("3", "W3", 1)], channel="web")
    web = _order(w, [("1", "W1", 1)], channel="web")
    exp = _order(w, [("1", "W2", 1)], attrs={"express": "1"})
    rest = _order(w, [("1", "W3", 1)])
    res = w.do("create_wave", w.office, warehouse_id=w.wh, order_ids=[big, web, exp, rest], release=True)
    with w.db.connect() as c:
        rows = c.all(f"SELECT r.id, r.method, r.priority, pr.name, t.outbound_order_id FROM {S}.pick_run r "
                     f"JOIN {S}.pick_rule pr ON pr.id = r.rule_id JOIN {S}.task t ON t.pick_run_id = r.id "
                     "WHERE r.wave_id = %(w)s", {"w": res["wave_id"]})
    rule_of = {r.outbound_order_id: (r.name, r.method) for r in rows}
    assert rule_of == {big: ("Veľké", "discrete"), web: ("E-shop", "cluster"), exp: ("Expres", "discrete"),
                       rest: ("Zvyšok", "cluster")}
    assert {r.priority for r in rows if r.outbound_order_id == exp} == {90}
    parcels = {o: _parcel(w, o) for o in (big, web, exp, rest)}
    for rid in res["runs"]:
        _pick_all(w, rid, parcels)
    _rules(w, [])


def test_rules_validation(ww):
    w = ww
    with pytest.raises(DomainError) as e:
        _rules(w, [{"name": "Default", "pick": "discrete"}, {"name": "Neskôr", "when": {"lines_max": 1}}])
    assert e.value.code == "bad_rules" and "nikdy" in " ".join(e.value.data["errors"])
    with pytest.raises(DomainError) as e:
        _rules(w, [{"name": "X", "when": {"colour": "red"}, "pick": "teleport", "slotz": 3}])
    errs = " | ".join(e.value.data["errors"])
    assert "colour" in errs and "teleport" in errs and "slotz" in errs
    with pytest.raises(DomainError) as e:                                          # zlučovanie nad nastavením skladu
        _rules(w, [{"name": "Spolu", "pick": "cluster", "slots": 2, "grouping": "parcel"}])
    assert "pick_grouping" in " ".join(e.value.data["errors"])
    with pytest.raises(DomainError) as e:
        _rules(w, [{"name": "B", "pick": "batch"}, {"name": "Z", "when": {"zones_any": ["Q"]}}])
    errs = " | ".join(e.value.data["errors"])
    assert "sort_at" in errs and "Q" in errs
    with pytest.raises(DomainError) as e:
        w.do("set_pick_rules", w.office, warehouse_id=w.wh, rules=[], reason=" ")
    assert e.value.code == "reason_required"


def test_settings_are_validated(ww):
    w = ww
    assert w.do("set_setting", w.office, warehouse_id=w.wh, name="pick_abandon_min", value="45")["value"] == "45"
    for name, value in (("pick_abandon_min", "-1"), ("pick_grouping", "box"), ("pick_group_key", "colour"),
                        ("route_start", "NIKDE"), ("live", "1")):
        with pytest.raises(DomainError) as e:
            w.do("set_setting", w.office, warehouse_id=w.wh, name=name, value=value)
        assert e.value.code == "bad_setting", name
    w.do("set_setting", w.office, warehouse_id=w.wh, name="pick_abandon_min", value="30")


def test_unrelease_and_cancel_wave(ww):
    w = ww
    _rules(w, [])
    a, b = _order(w, [("1", "W1", 1)]), _order(w, [("1", "W2", 1)])
    res = w.do("create_wave", w.office, warehouse_id=w.wh, order_ids=[a, b])
    assert res["status"] == "open"
    with pytest.raises(DomainError) as e:
        w.do("release", w.office, order_id=a)                                     # výdajka je vo vlne
    assert e.value.code == "bad_state"
    rel = w.do("release_wave", w.office, wave_id=res["wave_id"])
    assert len(rel["runs"]) == 2
    back = w.do("unrelease_wave", w.office, wave_id=res["wave_id"])
    assert back["runs_cancelled"] == 2
    with w.db.connect() as c:
        assert c.column(f"SELECT status FROM {S}.outbound_order WHERE id IN (%(a)s, %(b)s)", {"a": a, "b": b}) \
            == ["allocated", "allocated"]
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.task WHERE outbound_order_id IN (%(a)s, %(b)s) "
                        "AND pick_run_id IS NOT NULL AND status IN ('open', 'in_progress')", {"a": a, "b": b}) == 0
    w.do("cancel_wave", w.office, wave_id=res["wave_id"], reason="omyl")
    assert _wave(w, res["wave_id"]).status == "cancelled"
    res2 = w.do("create_wave", w.office, warehouse_id=w.wh, order_ids=[a, b], release=True)
    pid = {a: _parcel(w, a), b: _parcel(w, b)}
    for rid in res2["runs"]:
        _pick_all(w, rid, pid)

    # vychystávaná vlna sa vrátiť nedá
    c3 = _order(w, [("1", "W3", 2)])
    r3 = w.do("release", w.office, order_id=c3)
    p3 = _parcel(w, c3)
    (t,) = _run_tasks(w, r3["runs"][0])
    w.do("pick", task_id=t.id, qty=1, parcel_id=p3)
    with pytest.raises(DomainError) as e:
        w.do("unrelease_wave", w.office, wave_id=r3["wave_id"])
    assert e.value.code in ("wave_started", "bad_state")
    w.do("pick", task_id=t.id, qty=1, parcel_id=p3)


def test_new_line_of_released_order_joins_its_run_and_cancel_closes(ww):
    w = ww
    _rules(w, [])
    oid = _order(w, [("1", "W1", 1)])
    res = w.do("release", w.office, order_id=oid)
    run_id = res["runs"][0]
    w.do("change_outbound_order", w.office, order_id=oid, erp_version=2, lines=[("1", "W1", 1), ("2", "W3", 2)])
    tasks = _run_tasks(w, run_id)
    assert len(tasks) == 2 and tasks[1].stop_seq == 2
    w.do("cancel_order", w.office, order_id=oid, reason="storno")
    assert _run(w, run_id).status == "cancelled"
    assert _wave(w, res["wave_id"]).status == "cancelled"


def test_take_next_run_respects_scope_priority_and_leave(ww):
    w = ww
    _rules(w, [])
    a = _order(w, [("1", "W4", 1)], priority=40)                                   # zóna B
    b = _order(w, [("1", "W2", 1)], priority=80)                                   # zóna A
    res = w.do("create_wave", w.office, warehouse_id=w.wh, order_ids=[a, b], release=True)
    run_of = {_run_tasks(w, r)[0].outbound_order_id: r for r in res["runs"]}
    w.do("set_work_scope", Ctx(user_id=w.boss), user_id=w.picker2, warehouse_id=w.wh, zone_codes=["B"])
    got = w.do("take_next_run", w.ctx2, warehouse_id=w.wh)
    assert got["run_id"] == run_of[a]                                             # iba zóna B
    w.do("leave_run", w.ctx2, run_id=run_of[a])
    assert _run(w, run_of[a]).status == "open"
    assert w.do("take_next_run", warehouse_id=w.wh)["run_id"] == run_of[b]        # vyššia priorita
    w.do("assign_run", Ctx(user_id=w.boss), run_id=run_of[a], user_id=w.picker2)
    assert _run(w, run_of[a]).assigned_to == w.picker2
    pa, pb = _parcel(w, a), _parcel(w, b)
    _pick_all(w, run_of[a], {a: pa})
    _pick_all(w, run_of[b], {b: pb})
    w.do("set_work_scope", Ctx(user_id=w.boss), user_id=w.picker2, warehouse_id=w.wh)


def test_tick_abandons_and_releases_scheduled_and_count(ww):
    w = ww
    office = w.office
    w.do("upsert_wave_template", office, warehouse_id=w.wh, code="AM", name="Ranná", release_mode="scheduled",
         times="06:00")
    w.do("upsert_wave_template", office, warehouse_id=w.wh, code="CNT", name="Po troch", release_mode="count",
         min_orders=3)
    _rules(w, [{"name": "Ráno", "when": {"channel": "post"}, "pick": "discrete", "wave": "AM"},
               {"name": "Počet", "when": {"channel": "shop"}, "pick": "cluster", "slots": 3, "wave": "CNT"},
               {"name": "Zvyšok", "pick": "discrete"}])
    with w.db.connect() as c:
        now = c.scalar("SELECT now()" if w.dialect == "postgresql" else "SELECT SYSDATETIMEOFFSET()")
    w.do("wave_tick", office, warehouse_id=w.wh, now=now)                       # dnešné 06:00 (ak už bolo) je preč
    shop = [_order(w, [("1", "W2", 1)], channel="shop") for _ in range(2)]
    post = [_order(w, [("1", "W1", 1)], channel="post") for _ in range(2)]
    r = w.do("wave_tick", office, warehouse_id=w.wh, now=now)
    fired = {x["template"] for x in r["released"]}
    assert not fired                                                              # dve z troch, ráno ešte nie
    assert len(post) == 2
    shop.append(_order(w, [("1", "W2", 1)], channel="shop"))
    r = w.do("wave_tick", office, warehouse_id=w.wh, now=now)
    cnt = [x for x in r["released"] if x["template"] == "CNT"]
    assert cnt and cnt[0]["orders"] == 3 and cnt[0]["runs"] == 1
    # ranná vlna: najbližší čas 06:00 po now (zajtra) — tick vtedy uvoľní obe výdajky
    tomorrow = now + timedelta(days=1)
    r = w.do("wave_tick", office, warehouse_id=w.wh, now=tomorrow.replace(hour=12))
    am = [x for x in r["released"] if x["template"] == "AM"]
    assert am and am[0]["orders"] == 2
    r = w.do("wave_tick", office, warehouse_id=w.wh, now=tomorrow.replace(hour=12))
    assert not [x for x in r["released"] if x["template"] == "AM"]               # ten istý čas sa neopakuje

    got = w.do("take_next_run", warehouse_id=w.wh)
    rid = got["run_id"]
    r = w.do("wave_tick", office, warehouse_id=w.wh, now=tomorrow.replace(hour=12) + timedelta(hours=2))
    assert rid in r["abandoned"] and _run(w, rid).status == "open"
    # upratanie: všetko vychystať
    with w.db.connect() as c:
        live = c.all(f"SELECT DISTINCT t.pick_run_id, t.outbound_order_id FROM {S}.task t "
                     "WHERE t.pick_run_id IS NOT NULL AND t.status IN ('open', 'in_progress')")
    parcels = {}
    for x in live:
        parcels.setdefault(x.outbound_order_id, _parcel(w, x.outbound_order_id))
    for rid in sorted({x.pick_run_id for x in live}):
        _pick_all(w, rid, parcels)
    _rules(w, [])


def test_carrier_release_doc_time_first_then_departure_plan(ww):
    """Šablóna podľa odvozu: čas odoslania z dokladu má prednosť (rezerva lead_min šablóny), výdajka bez času ide
    s najbližším odvozom z plánu prepravcu; každý odvoz raz, iný prepravca nie."""
    w = ww
    office = w.office
    with w.db.connect() as c:
        tz = ZoneInfo(c.scalar(f"SELECT time_zone FROM {S}.warehouse WHERE id = %(w)s", {"w": w.wh}))
    now = datetime(2030, 1, 7, 9, 0, tzinfo=tz)                                   # pondelok 9:00
    w.do("set_carrier_departures", office, warehouse_id=w.wh, carrier_code="GLS", times="14:00", lead_min=60)
    w.do("upsert_wave_template", office, warehouse_id=w.wh, code="GLS", name="GLS", release_mode="carrier",
         carrier_code="GLS", lead_min=90)
    _rules(w, [{"name": "Prepravcovia", "when": {"carrier": ["GLS", "DPD"]}, "pick": "discrete", "wave": "GLS"},
               {"name": "Zvyšok", "pick": "discrete"}])
    plan = _order(w, [("1", "W2", 1)], carrier_code="GLS")
    soon = _order(w, [("1", "W3", 1)], carrier_code="GLS", due_at=now + timedelta(minutes=60))
    later = _order(w, [("1", "W1", 1)], carrier_code="GLS", due_at=now + timedelta(hours=6))
    dpd = _order(w, [("1", "W1", 1)], carrier_code="DPD", due_at=now)

    def tick(at):
        got = w.do("wave_tick", office, warehouse_id=w.wh, now=at)["released"]
        out = []
        for x in got:
            assert x["template"] == "GLS"
            with w.db.connect() as c:
                ids = c.column(f"SELECT id FROM {S}.outbound_order WHERE wave_id = %(w)s ORDER BY id",
                               {"w": x["wave_id"]})
            out.append((_wave(w, x["wave_id"]).cutoff_at, ids))
        return out

    got = tick(now)                                     # 10:00 − 90 min už je; plán 14:00 − 90 = 12:30 ešte nie
    assert [ids for _, ids in got] == [[soon]] and got[0][0] == now + timedelta(minutes=60)
    got = tick(now.replace(hour=12, minute=45))
    assert [ids for _, ids in got] == [[plan]] and got[0][0] == now.replace(hour=14)
    assert tick(now.replace(hour=12, minute=50)) == []                          # ten istý odvoz sa neopakuje
    got = tick(now.replace(hour=13, minute=30))                                 # 15:00 − 90 min
    assert [ids for _, ids in got] == [[later]] and got[0][0] == now + timedelta(hours=6)
    with w.db.connect() as c:
        assert c.scalar(f"SELECT status FROM {S}.outbound_order WHERE id = %(o)s", {"o": dpd}) == "allocated"
    w.do("upsert_wave_template", office, warehouse_id=w.wh, code="GLS", name="GLS", release_mode="carrier",
         carrier_code="GLS", is_active=False)
    w.do("create_wave", office, warehouse_id=w.wh, order_ids=[dpd], release=True)
    with w.db.connect() as c:
        live = c.all(f"SELECT DISTINCT pick_run_id, outbound_order_id FROM {S}.task "
                     "WHERE pick_run_id IS NOT NULL AND status IN ('open', 'in_progress')")
    parcels = {}
    for x in live:
        parcels.setdefault(x.outbound_order_id, _parcel(w, x.outbound_order_id))
    for rid in sorted({x.pick_run_id for x in live}):
        _pick_all(w, rid, parcels)
    _rules(w, [])


def test_continuous_release_builds_run_on_demand(ww):
    w = ww
    _rules(w, [{"name": "Vozík", "pick": "cluster", "slots": 2}])
    w.set("pick_release", "continuous")
    oids = [_order(w, [("1", "W3", 1)], priority=p) for p in (10, 90, 50)]
    got = w.do("take_next_run", warehouse_id=w.wh)
    assert got["taken"] and got["slots"] == 2
    orders = {t.outbound_order_id for t in _run_tasks(w, got["run_id"])}
    assert orders == {oids[1], oids[2]}                                           # najvyššie priority
    with w.db.connect() as c:
        assert c.scalar(f"SELECT release_mode FROM {S}.wave WHERE id = %(w)s", {"w": got["wave_id"]}) == "continuous"
        assert c.scalar(f"SELECT status FROM {S}.outbound_order WHERE id = %(o)s", {"o": oids[0]}) == "allocated"
    parcels = {o: _parcel(w, o) for o in orders}
    _pick_all(w, got["run_id"], parcels)
    got2 = w.do("take_next_run", warehouse_id=w.wh)
    _pick_all(w, got2["run_id"], {oids[0]: _parcel(w, oids[0])})
    w.set("pick_release", "manual")
    _rules(w, [])


def test_cart_type_limits_and_cart_check(ww):
    """Typ vozíka: priehradky, objem a hmotnosť obmedzia jazdu; parameter pravidla má prednosť; start_run
    pustí iba vozík správneho typu."""
    w = ww
    w.do("upsert_cart_type", w.office, code="V4", name="Vozík 4", slots=4, max_volume_l=20, max_weight_kg=10)
    w.do("upsert_cart_type", w.office, code="V2", name="Vozík 2", slots=2)
    _item(w, "WK", kg=4)
    _item(w, "WL", liters=15)
    w.received_stock("WK", 50, to=_loc(w, "WA-40", 40))
    w.received_stock("WL", 50, to=_loc(w, "WA-50", 50))

    def wave(rules, item, n):
        _rules(w, rules)
        oids = [_order(w, [("1", item, 1)]) for _ in range(n)]
        res = w.do("create_wave", w.office, warehouse_id=w.wh, order_ids=oids, release=True)
        runs = [_run(w, r) for r in res["runs"]]
        assert all(r.cart_type_code == "V4" and r.method == "cluster" for r in runs)
        return res["wave_id"], runs, sorted(len({t.outbound_order_id for t in _run_tasks(w, r.id)}) for r in runs)

    cart = [{"name": "Vozík", "pick": "cluster", "cart": "V4"}]
    waves = []
    for rules, item, n, sizes in ((cart, "W2", 6, [2, 4]),                       # 4 priehradky
                                  (cart, "WK", 4, [2, 2]),                       # 10 kg = 2 × 4 kg
                                  (cart, "WL", 3, [1, 1, 1]),                    # 20 l < 2 × 15 l
                                  ([dict(cart[0], max_weight_kg=20)], "WK", 5, [1, 4])):   # pravidlo > vozík
        wave_id, runs, got = wave(rules, item, n)
        assert got == sizes, (item, got)
        waves.append((wave_id, runs))

    run = waves[1][1][0]
    w.do("assign_run", Ctx(user_id=w.boss), run_id=run.id, user_id=w.picker2)
    z = _zone(w, "A")
    with w.db.begin() as c:
        for code, typ in (("VZ-4", "V4"), ("VZ-2", "V2")):
            _insert(c, "location", dict(warehouse_id=w.wh, zone_id=z, code=code, kind="cart", cart_type_code=typ))
    for code, err in (("WA-10", "bad_cart"), ("VZ-2", "bad_cart")):
        with pytest.raises(DomainError) as e:
            w.do("start_run", w.ctx2, run_id=run.id, cart_code=code)
        assert e.value.code == err
    w.do("start_run", w.ctx2, run_id=run.id, cart_code="vz-4")
    with w.db.connect() as c:
        assert _run(w, run.id).cart_location_id == c.scalar(
            f"SELECT id FROM {S}.location WHERE warehouse_id = %(w)s AND code = 'VZ-4'", {"w": w.wh})
    w.do("leave_run", w.ctx2, run_id=run.id)
    for wave_id, _ in waves:
        w.do("unrelease_wave", w.office, wave_id=wave_id)
        w.do("cancel_wave", w.office, wave_id=wave_id, reason="test")
    _rules(w, [])
