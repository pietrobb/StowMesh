"""Vlny a jazdy cez HTTP (docs/behaviour.md 3.5): pravidlá, náhľad, uvoľnenie vlny, „Ďalšia práca“ a moja jazda na čítačke."""
import uuid

import pytest

from stowmesh.api.auth import set_pin
from stowmesh.domain import _insert
from tests.test_api import Api

S = "stowmesh"


@pytest.fixture(scope="module")
def api(world):
    return Api(world)


def _h(tok):
    return {"Authorization": f"Bearer {tok}"}


def test_run_flow_over_http(api):
    w = api.w
    office = api.login(api.rf2, "ucto", "567890")
    jano = api.login(api.rf1, "jano", "123456")
    w.received_stock("X100", 20, to=w.a2)
    w.received_stock("Y200", 20, to=w.a1)

    r = api.cmd("set_pick_rules", office, warehouse_id=w.wh, reason="skúška",
                rules=[{"name": "Vozík", "pick": "cluster", "slots": 2}])
    assert r.status_code == 200, r.text
    bad = api.cmd("set_pick_rules", office, warehouse_id=w.wh, reason="x", rules=[{"name": "Z", "pikc": "x"}])
    assert bad.status_code == 422 and bad.json()["error"] == "bad_rules" and bad.json()["data"]["errors"]
    assert api.cmd("set_pick_rules", jano, warehouse_id=w.wh, reason="x", rules=[]).status_code == 403

    orders = []
    for i in range(3):
        o = api.cmd("create_outbound_order", api.erp, warehouse_id=w.wh, erp_system_id=w.erp,
                    erp_doc_id=f"API-WV-{i}", erp_doc_no=f"API-WV-{i}", lines=[["1", "X100", "1"], ["2", "Y200", "2"]],
                    customer_ref="K1", channel="web", due_at="2026-12-05T15:00:00+01:00", attrs={"route": "BA"})
        assert o.status_code == 200, o.text
        orders.append(o.json()["order_id"])
        assert api.cmd("allocate", office, order_id=orders[-1]).status_code == 200

    pv = api.client.post("/v1/waves/preview", json={"warehouse_id": w.wh}, headers=_h(office))
    assert pv.status_code == 200, pv.text
    assert pv.json()["orders"] == 3 and len(pv.json()["runs"]) == 2
    pv2 = api.client.post("/v1/waves/preview", headers=_h(office),
                          json={"warehouse_id": w.wh, "rules": [{"name": "Jedna", "pick": "discrete"}]})
    assert len(pv2.json()["runs"]) == 3
    assert pv2.json()["current"]["runs"] == 2 and pv2.json()["diff"]["runs"] == 1
    assert "estimated_m" in pv2.json()["runs"][0] and "current" not in pv.json()

    wave = api.cmd("create_wave", office, warehouse_id=w.wh, order_ids=orders, release=True)
    assert wave.status_code == 200, wave.text
    assert len(wave.json()["runs"]) == 2
    assert api.client.get(f"/v1/waves/{wave.json()['wave_id']}", headers=_h(office)).json()["status"] == "released"

    assert api.client.get("/v1/work/run", headers=_h(jano)).json() == {"run": None}
    taken = api.cmd("take_next_run", jano, warehouse_id=w.wh)
    assert taken.status_code == 200 and taken.json()["taken"] is True
    run = api.client.get("/v1/work/run", headers=_h(jano)).json()["run"]
    assert run["run_id"] == taken.json()["run_id"] and run["method"] == "cluster"
    assert [s["slot_no"] for s in run["slots"]] == list(range(1, len(run["slots"]) + 1))
    assert run["stops"][0]["place_code"] == "A-01"                              # Y200 na A-01 skôr ako X100 na A-02

    parcels = {}
    for s in run["slots"]:
        p = api.cmd("open_parcel", jano, order_id=s["order_id"], sscc=f"55{uuid.uuid4().int % 10**16:016d}")
        parcels[s["order_id"]] = p.json()["parcel_id"]
    for stop in run["stops"]:
        r = api.cmd("pick", jano, task_id=stop["task_id"], qty=stop["qty_to_pick"],
                    parcel_id=parcels[stop["order_id"]], location_id=stop["location_id"])
        assert r.status_code == 200, r.text
    done = api.client.get(f"/v1/runs/{run['run_id']}", headers=_h(jano)).json()
    assert (done["status"], done["tasks_left"], done["stops"]) == ("done", 0, [])
    assert api.client.get("/v1/work/run", headers=_h(jano)).json() == {"run": None}

    lst = api.client.get(f"/v1/runs?warehouse_id={w.wh}", headers=_h(office)).json()["rows"]
    assert len(lst) == 1 and lst[0]["status"] == "open"
    st = api.client.get(f"/v1/settings?warehouse_id={w.wh}", headers=_h(office)).json()["rows"]
    assert {"name": "pick_assign", "value": "pull", "default": "pull", "set": False} in st
    rules = api.client.get(f"/v1/pick-rules?warehouse_id={w.wh}", headers=_h(office)).json()["rows"]
    assert rules[0]["params"] == {"slots": 2} and rules[0]["method"] == "cluster"

    # upratanie: druhú jazdu vychystá druhý skladník cez príkazy
    taken2 = api.cmd("take_next_run", jano)                                    # čítačka sklad neposiela
    assert taken2.status_code == 200, taken2.text
    rest = taken2.json()["run_id"]
    run2 = api.client.get(f"/v1/runs/{rest}", headers=_h(jano)).json()
    rows = api.client.get(f"/v1/work/pick?run_id={rest}", headers=_h(jano)).json()["rows"]
    assert {x["task_id"] for x in rows} == {s["task_id"] for s in run2["stops"]}
    assert all(x["run_id"] == rest for x in rows)
    for s in run2["slots"]:
        pid = api.cmd("open_parcel", jano, order_id=s["order_id"], sscc=f"55{uuid.uuid4().int % 10**16:016d}")
        parcels[s["order_id"]] = pid.json()["parcel_id"]
    for stop in run2["stops"]:
        assert api.cmd("pick", jano, task_id=stop["task_id"], qty=stop["qty_to_pick"],
                       parcel_id=parcels[stop["order_id"]]).status_code == 200
    waves = api.client.get(f"/v1/waves?warehouse_id={w.wh}", headers=_h(office)).json()["rows"]
    assert waves[0]["status"] == "done" and waves[0]["runs_done"] == 2


def test_batch_collect_over_http(api):
    """docs/behaviour.md 3.5: batch jazda ukáže zastávky miesto × artikel so súčtom; collect_stop ich zoberie na vozík."""
    w = api.w
    office = api.login(api.rf2, "ucto", "567890")
    jano = api.login(api.rf1, "jano", "123456")
    w.received_stock("X100", 10, to=w.a3)
    with w.db.begin() as c:
        z = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(l)s", {"l": w.a1})
        _insert(c, "location", dict(warehouse_id=w.wh, zone_id=z, code="VZ-H1", kind="cart"))
    r = api.cmd("set_pick_rules", office, warehouse_id=w.wh, reason="batch",
                rules=[{"name": "B", "pick": "batch", "sort_at": "PRIJEM"}])
    assert r.status_code == 200, r.text
    try:
        orders = []
        for i in (1, 2):
            o = api.cmd("create_outbound_order", api.erp, warehouse_id=w.wh, erp_system_id=w.erp,
                        erp_doc_id=f"API-B-{i}", erp_doc_no=f"API-B-{i}", lines=[["1", "X100", str(i)]])
            orders.append(o.json()["order_id"])
            assert api.cmd("allocate", office, order_id=orders[-1]).status_code == 200
        assert api.cmd("create_wave", office, warehouse_id=w.wh, order_ids=orders, release=True).status_code == 200
        run_id = api.cmd("take_next_run", jano, warehouse_id=w.wh).json()["run_id"]
        assert api.cmd("start_run", jano, run_id=run_id, cart_code="VZ-H1").status_code == 200
        run = api.client.get("/v1/work/run", headers=_h(jano)).json()["run"]
        assert run["method"] == "batch" and sum(float(g["qty"]) for g in run["collect"]) == 3
        for g in run["collect"]:
            r = api.cmd("collect_stop", jano, run_id=run_id, item_id=g["item_id"], qty=g["qty"],
                        location_id=g["location_id"])
            assert r.status_code == 200, r.text
        run = api.client.get(f"/v1/runs/{run_id}", headers=_h(jano)).json()
        assert run["collect"] == [] and {s["location_kind"] for s in run["stops"]} == {"cart"}
        for o in orders:
            assert api.cmd("open_parcel", jano, order_id=o, sscc=f"55{uuid.uuid4().int % 10**16:016d}").status_code == 200
        wrong = api.cmd("sort_item", office, run_id=run_id, item_id=w.x, parcel_id=1)
        assert wrong.status_code == 403
        targets = api.client.get(f"/v1/runs/{run_id}/sort?item_id={w.x}", headers=_h(jano)).json()["targets"]
        assert sorted((t["order_id"], float(t["qty"])) for t in targets) == [(orders[0], 1), (orders[1], 2)]
        for t in targets:
            r = api.cmd("sort_item", jano, run_id=run_id, item_id=w.x, parcel_id=t["parcels"][0], qty=t["qty"])
            assert r.status_code == 200, r.text
        assert api.client.get(f"/v1/runs/{run_id}/sort?item_id={w.x}", headers=_h(jano)).json()["targets"] == []
        assert api.client.get(f"/v1/runs/{run_id}", headers=_h(jano)).json()["status"] == "done"
    finally:
        assert api.cmd("set_pick_rules", office, warehouse_id=w.wh, reason="x", rules=[]).status_code == 200


def test_merge_into_shared_parcel_and_ship_over_http(api):
    """docs/behaviour.md 3.5: časti po zónach súbežne na vozíky, odovzdanie na mieste spojenia, spojenie do
    spoločného balíka zásielky (parcel), stav častí na výdajke, zásielka a jej odoslanie — všetko cez HTTP."""
    w = api.w
    jano = api.login(api.rf1, "jano", "123456")
    set_pin(w.db, "vedúci", "432100")
    boss = api.login(api.rf2, "vedúci", "432100")
    with w.db.begin() as c:
        z = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(l)s", {"l": w.a1})
        z2 = _insert(c, "zone", dict(warehouse_id=w.wh, code="HTTP-Z2", name="Z2"))
        far = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=z2, code="HTTP-F1", kind="storage",
                                          walk_seq=9900))
        for code in ("VZ-H2", "VZ-H3"):
            _insert(c, "location", dict(warehouse_id=w.wh, zone_id=z, code=code, kind="cart"))
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        item = _insert(c, "item", dict(owner_id=owner, sku="HTTP-M2", name="HTTP-M2"))   # iba v zóne Z2
        _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code="HTTP-M2", item_id=item),
                returning=False)
    w.received_stock("X100", 10, to=w.a1)
    w.received_stock("HTTP-M2", 10, to=far)
    assert api.cmd("set_setting", boss, warehouse_id=w.wh, name="pick_grouping", value="parcel").status_code == 200
    r = api.cmd("set_pick_rules", boss, warehouse_id=w.wh, reason="spojenie",
                rules=[{"name": "M", "pick": "discrete", "split_by": "zone", "split_mode": "merge",
                        "merge_at": "PRIJEM", "grouping": "parcel"}])
    assert r.status_code == 200, r.text
    try:
        orders = []
        for i, lines in enumerate(([["1", "X100", "1"], ["2", "HTTP-M2", "2"]], [["1", "X100", "3"]])):
            o = api.cmd("create_outbound_order", api.erp, warehouse_id=w.wh, erp_system_id=w.erp,
                        erp_doc_id=f"API-M-{i}", erp_doc_no=f"API-M-{i}", lines=lines, customer_ref="KM",
                        ship_to={"street": "Krátka 1", "zip": "81101"})
            assert o.status_code == 200, o.text
            orders.append(o.json()["order_id"])
            assert api.cmd("allocate", boss, order_id=orders[-1]).status_code == 200
        a, b = orders
        assert len(api.cmd("create_wave", boss, warehouse_id=w.wh, order_ids=orders,
                           release=True).json()["runs"]) == 2
        doc = api.client.get(f"/v1/outbound-orders/{a}", headers=_h(boss)).json()
        sid = doc["shipment_id"]
        assert sid is not None and len(doc["parts"]) == 2 and not any(p["ready"] for p in doc["parts"])

        for k, cart in enumerate(("VZ-H2", "VZ-H3")):         # skladník zbiera obe časti po sebe
            run_id = api.cmd("take_next_run", jano, warehouse_id=w.wh).json()["run_id"]
            assert api.cmd("start_run", jano, run_id=run_id, cart_code=cart).status_code == 200
            run = api.client.get("/v1/work/run", headers=_h(jano)).json()["run"]
            assert run["merge_code"] == "PRIJEM" and run["cart"] == []
            for s in run["stops"]:
                r = api.cmd("move_allocated", jano, task_id=s["task_id"], qty=s["qty_to_pick"],
                            location_id=s["location_id"])
                assert r.status_code == 200, r.text
            run = api.client.get(f"/v1/runs/{run_id}", headers=_h(jano)).json()
            assert run["collect"] == [] and sum(float(x["qty"]) for x in run["cart"]) == \
                sum(float(s["qty_to_pick"]) for s in run["stops"])
            bad = api.cmd("drop_cart", jano, run_id=run_id, location_id=w.a1)
            assert bad.status_code == 409 and bad.json()["error"] == "wrong_location"
            dock = run["merge_location_id"]
            if k == 0:                                         # čítačka miesta spojenia: časť ešte chýba
                wait = api.client.get(f"/v1/work/merge?location_id={dock}", headers=_h(jano)).json()["rows"]
                assert {x["order_id"] for x in wait} == {a, b} and not any(x["ready"] for x in wait)
            assert api.cmd("drop_cart", jano, run_id=run_id, location_id=dock).status_code == 200
        assert api.client.get("/v1/work/run", headers=_h(jano)).json() == {"run": None}
        wait = api.client.get(f"/v1/work/merge?location_id={dock}", headers=_h(jano)).json()["rows"]
        assert [x["order_id"] for x in wait] == [a, b] and all(x["ready"] for x in wait)
        assert wait[0]["merge_level"] == "parcel" and wait[0]["shipment_id"] == sid and wait[0]["parcels"] == []
        assert sorted(p["cart_code"] for p in wait[0]["parts"]) == ["VZ-H2", "VZ-H3"]
        assert api.client.get(f"/v1/work/merge?location_id={w.a1}", headers=_h(jano)).json()["rows"] == []
        assert all(p["ready"] for p in api.client.get(f"/v1/outbound-orders/{a}", headers=_h(boss)).json()["parts"])

        pid = api.cmd("open_parcel", jano, shipment_id=sid, sscc=f"56{uuid.uuid4().int % 10**16:016d}")
        assert pid.status_code == 200, pid.text
        pid = pid.json()["parcel_id"]
        wait = api.client.get(f"/v1/work/merge?warehouse_id={w.wh}", headers=_h(jano)).json()["rows"]
        assert wait[0]["parcels"] == [{"parcel_id": pid, "sscc": wait[0]["parcels"][0]["sscc"], "shared": True}]
        for o in (a, b):
            r = api.cmd("merge_order", jano, order_id=o, parcel_id=pid)
            assert r.status_code == 200 and r.json()["order_status"] == "picked", r.text
        assert api.client.get(f"/v1/work/merge?location_id={dock}", headers=_h(jano)).json()["rows"] == []
        content = api.client.get(f"/v1/parcels/{pid}", headers=_h(jano)).json()["content"]
        per_order = {}
        for x in content:                                      # každý kus v spoločnom balíku nesie svoju výdajku
            per_order[x["outbound_order_id"]] = per_order.get(x["outbound_order_id"], 0) + float(x["qty"])
        assert per_order == {a: 3, b: 3}
        assert api.cmd("close_parcel", jano, parcel_id=pid).status_code == 200
        for o in (a, b):
            assert api.cmd("pack_order", boss, order_id=o).status_code == 200
        ship = api.client.get(f"/v1/shipments/{sid}", headers=_h(boss)).json()
        assert (ship["merge_level"], ship["status"], [x["order_id"] for x in ship["orders"]]) == ("parcel", "open", [a, b])
        assert [(p["parcel_id"], p["outbound_order_id"]) for p in ship["parcels"]] == [(pid, None)]
        bad = api.cmd("ship_order", boss, order_id=a)
        assert bad.status_code == 409 and bad.json()["error"] == "ship_with_shipment"
        r = api.cmd("ship_shipment", boss, shipment_id=sid, carrier_doc_no="CMR-H1")
        assert r.status_code == 200, r.text
        ship = api.client.get(f"/v1/shipments/{sid}", headers=_h(boss)).json()
        assert (ship["status"], ship["carrier_doc_no"], {x["status"] for x in ship["orders"]}) == \
            ("shipped", "CMR-H1", {"shipped"})
        assert api.client.get("/v1/shipments/999999", headers=_h(boss)).status_code == 404
    finally:
        assert api.cmd("set_pick_rules", boss, warehouse_id=w.wh, reason="x", rules=[]).status_code == 200
        assert api.cmd("set_setting", boss, warehouse_id=w.wh, name="pick_grouping", value="none").status_code == 200


def test_space_model_over_http(api):
    w = api.w
    set_pin(w.db, "vedúci", "432100")
    boss = api.login(api.rf1, "vedúci", "432100")                     # jedna relácia na zariadenie
    office = api.login(api.rf2, "ucto", "567890")
    model = {"travel_modes": [{"code": "walk", "name": "pešo", "speed_mps": 1}],
             "spaces": [{"code": "HALA", "name": "Hala", "level": "hala", "inner_rule": "coords"}],
             "nodes": [{"code": "HALA-IN", "space": "HALA", "kind": "door", "entry": True, "x": 0, "y": 0}],
             "locations": [{"code": "A-01", "space": "HALA", "x": 10, "y": 0},
                           {"code": "A-02", "space": "HALA", "x": 2, "y": 0},
                           {"code": "A-03", "space": "HALA", "x": 6, "y": 0}]}
    assert api.cmd("import_space_model", office, warehouse_id=w.wh, model=model).status_code == 403
    r = api.cmd("import_space_model", boss, warehouse_id=w.wh, model=model)
    assert r.status_code == 200, r.text
    bad = api.cmd("import_space_model", boss, warehouse_id=w.wh, model={"spaces": [{"code": "x"}]})
    assert bad.status_code == 422 and bad.json()["error"] == "bad_space" and bad.json()["data"]["errors"]
    exp = api.client.get(f"/v1/space/model?warehouse_id={w.wh}", headers=_h(office)).json()
    assert [s["code"] for s in exp["spaces"]] == ["HALA"] and len(exp["locations"]) == 3
    parts = api.client.get(f"/v1/space/model?warehouse_id={w.wh}&format=csv", headers=_h(office)).json()
    assert parts["locations"].splitlines()[1] == "A-01;HALA;;10;0;"
    one = api.client.get(f"/v1/space/model?warehouse_id={w.wh}&format=csv&part=nodes", headers=_h(office))
    assert one.headers["content-type"].startswith("text/csv") and one.text == parts["nodes"]
    r = api.cmd("import_space_model", boss, warehouse_id=w.wh, csv=parts, scope="*")
    assert r.status_code == 200, r.text
    assert api.client.get(f"/v1/space/model?warehouse_id={w.wh}", headers=_h(office)).json() == exp
    chk = api.client.get(f"/v1/space/check?warehouse_id={w.wh}", headers=_h(office)).json()["findings"]
    assert [f["check"] for f in chk] == ["location_without_space"]
    rt = api.client.get(f"/v1/space/route?warehouse_id={w.wh}&codes=A-01,A-03,A-02", headers=_h(office)).json()
    assert rt["order"] in (["A-02", "A-03", "A-01"], ["A-01", "A-03", "A-02"]) and rt["meters"] == 8
    assert api.cmd("derive_walk_seq", boss, warehouse_id=w.wh, start_code="A-02").status_code == 200
    with w.db.connect() as c:
        seq = c.column(f"SELECT code FROM {S}.location WHERE space_id IS NOT NULL ORDER BY walk_seq")
    assert seq == ["A-02", "A-03", "A-01"]
