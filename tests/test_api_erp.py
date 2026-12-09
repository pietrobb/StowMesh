"""HTTP API — výmena správ s ERP: /v1/inbox a /v1/outbox, väzba tokenu adaptéra na systém ERP, roly."""
import uuid

import pytest
from fastapi.testclient import TestClient

from stowmesh.api import create_app
from stowmesh.api.auth import issue_token, register_device
from stowmesh.domain import _insert

S = "stowmesh"


class Erp:
    def __init__(self, w):
        self.w = w
        with w.db.begin() as c:
            for login in ("erp", "erp2"):
                u = _insert(c, "app_user", dict(login=login, display_name=login))
                _insert(c, "user_role", dict(user_id=u, role="integration"), returning=False)
            owner = c.scalar(f"SELECT owner_id FROM {S}.erp_system WHERE id = %(e)s", {"e": w.erp})
            self.erp2 = _insert(c, "erp_system", dict(code="ERP2", adapter="test", owner_id=owner))
        register_device(w.db, "ERP-1", "integration")
        register_device(w.db, "PC-1", "pc")
        self.client = TestClient(create_app(w.db))
        self.adapter = issue_token(w.db, "ERP-1", "erp", erp_code="ERP")
        self.adapter2 = issue_token(w.db, "ERP-1", "erp2", erp_code="ERP2")
        self.unbound = issue_token(w.db, "ERP-1", "erp")
        self.office = issue_token(w.db, "PC-1", "ucto")
        self.worker = issue_token(w.db, "PC-1", "jano")

    def post(self, path, token, **body):
        return self.client.post(path, json=body, headers={"Authorization": f"Bearer {token}"})

    def get(self, path, token, **params):
        return self.client.get(path, params=params, headers={"Authorization": f"Bearer {token}"})

    def msg(self, token, kind, action, doc, version, **payload):
        return self.post("/v1/inbox", token, doc_kind=kind, action=action, erp_doc_id=doc, erp_version=version,
                         payload=payload)


@pytest.fixture(scope="module")
def api(world):
    return Erp(world)


def test_binding_and_roles(api):
    assert api.msg(api.unbound, "item", "upsert", "A1", 1, sku="A-1", name="A").json()["error"] == "erp_binding_required"
    assert api.msg(api.worker, "item", "upsert", "A1", 1, sku="A-1", name="A").json()["error"] == "forbidden"
    assert api.msg(api.office, "item", "upsert", "A1", 1, sku="A-1", name="A").status_code == 403
    assert api.get("/v1/auth/me", api.adapter).json()["erp_system_id"] == api.w.erp
    with pytest.raises(ValueError):
        issue_token(api.w.db, "ERP-1", None, erp_code="ERP")              # ERP iba so služobným účtom
    assert api.get("/v1/inbox", api.worker).status_code == 403


def test_inbox_over_http(api):
    r = api.msg(api.adapter, "item", "upsert", "H100", 1, sku="H-100", name="Hadica")
    assert (r.status_code, r.json()["status"]) == (200, "applied"), r.text
    again = api.msg(api.adapter, "item", "upsert", "H100", 1, sku="H-100", name="Hadica").json()
    assert again["replayed"] is True
    clash = api.msg(api.adapter, "item", "upsert", "H100", 1, sku="H-100", name="Iná")
    assert (clash.status_code, clash.json()["error"]) == (409, "message_conflict")
    bad = api.msg(api.adapter, "nieco", "upsert", "1", 1)
    assert (bad.status_code, bad.json()["error"]) == (422, "bad_kind")
    r = api.msg(api.adapter, "outbound_order", "upsert", "OBJ-H1", 1, warehouse_code="W1", erp_doc_no="OBJ-H1",
                lines=[{"erp_line_id": "1", "item_code": "H100", "qty": 2}])
    assert r.json()["status"] == "applied" and r.json()["result"]["lines"][0]["status"] == "open"

    rows = api.get("/v1/inbox", api.office, erp_doc_id="OBJ-H1").json()["rows"]
    assert [(x["doc_kind"], x["status"]) for x in rows] == [("outbound_order", "applied")]
    one = api.get(f"/v1/inbox/{rows[0]['message_id']}", api.adapter).json()
    assert one["payload"]["erp_doc_no"] == "OBJ-H1" and one["line_results"]["order_id"]
    assert api.get(f"/v1/inbox/{rows[0]['message_id']}", api.adapter2).status_code == 404   # cudzí systém ERP
    assert api.get("/v1/inbox", api.adapter2).json()["rows"] == []
    assert api.get("/v1/inbox", api.adapter2, erp_system_id=api.w.erp).status_code == 403
    assert api.post("/v1/inbox/process", api.office).json() == {"processed": []}


def test_outbox_over_http(api):
    first = api.post("/v1/outbox/fetch", api.adapter, limit=100).json()
    acks = [m for m in first["messages"] if m["message_type"] == "order.ack"]
    assert acks and acks[0]["payload"]["erp_doc_id"] == "OBJ-H1"
    assert api.post("/v1/outbox/fetch", api.adapter2).json()["messages"] == []
    ids = [m["id"] for m in first["messages"]]
    leases = [{"id": m["id"], "lease_token": m["lease_token"]} for m in first["messages"]]
    assert {m["schema_version"] for m in first["messages"]} == {1}
    assert api.post("/v1/outbox/ack", api.adapter, ids=ids).status_code == 422     # bez tokenu prenájmu (K25)
    r = api.post("/v1/outbox/ack", api.adapter, messages=leases).json()
    assert r["acked"] == ids and "acked_through" not in r
    assert api.post("/v1/outbox/ack", api.adapter2, messages=leases).json()["unknown"] == ids

    api.msg(api.adapter, "outbound_order", "upsert", "OBJ-H2", 1, warehouse_code="W1", erp_doc_no="OBJ-H2",
            lines=[["1", "H100", "1"]])
    (m,) = api.post("/v1/outbox/fetch", api.adapter).json()["messages"]
    r = api.post(f"/v1/outbox/{m['id']}/nack", api.adapter, error="x", lease_token="cudzi", retry=False)
    assert (r.status_code, r.json()["error"]) == (409, "lease_lost")
    r = api.post(f"/v1/outbox/{m['id']}/nack", api.adapter, error="Doklad v ERP neexistuje",
                 lease_token=m["lease_token"], retry=False)
    assert r.json()["status"] == "rejected", r.text
    assert api.post(f"/v1/outbox/{m['id']}/nack", api.adapter, error="",
                    lease_token=m["lease_token"]).status_code == 422
    seen = api.get("/v1/outbox", api.office, status="rejected").json()["rows"]
    assert [(x["message_id"], x["last_error"]) for x in seen] == [(m["id"], "Doklad v ERP neexistuje")]
    assert api.post(f"/v1/outbox/{m['id']}/requeue", api.adapter).status_code == 403
    assert api.post(f"/v1/outbox/{m['id']}/requeue", api.office).json()["status"] == "pending"
    assert [x["id"] for x in api.post("/v1/outbox/fetch", api.adapter).json()["messages"]] == [m["id"]]


def test_commands_limited_to_own_erp(api):
    w = api.w

    def create(token, doc, erp_system_id):
        return api.post("/v1/commands/create_outbound_order", token, step_id=str(uuid.uuid4()), warehouse_id=w.wh,
                        erp_system_id=erp_system_id, erp_doc_id=doc, erp_doc_no=doc, lines=[["1", "X100", "1"]])

    assert create(api.unbound, "OBJ-S1", w.erp).json()["error"] == "erp_binding_required"
    assert create(api.adapter2, "OBJ-S1", w.erp).json()["error"] == "forbidden"
    r = create(api.adapter, "OBJ-S1", w.erp)
    assert r.status_code == 200, r.text
    oid = r.json()["order_id"]
    assert create(api.office, "OBJ-S2", api.erp2).status_code == 200          # kancelária nie je viazaná

    def cancel(token):
        return api.post("/v1/commands/cancel_order", token, step_id=str(uuid.uuid4()), order_id=oid, reason="test")

    assert cancel(api.adapter2).json()["error"] == "not_found"               # cudzí doklad = neexistujúci
    assert cancel(api.unbound).json()["error"] == "erp_binding_required"
    assert cancel(api.adapter).json()["status"] == "cancelled"
    r = api.post("/v1/commands/cancel_order", api.adapter2, step_id=str(uuid.uuid4()), order_id=999999, reason="x")
    assert r.json()["error"] == "not_found"                                   # neexistujúci doklad rozhodne doména
