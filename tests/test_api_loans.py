"""HTTP API — výdaj bez dokladu (Z63) a výpožičky (Z64): scenár požičať – vrátiť časť – stratiť zvyšok cez HTTP,
roly, čítania (dôvody, výdaje, držitelia, výpožičky po termíne) a token adaptéra ERP bez prístupu."""
import uuid
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from stowmesh.api import create_app
from stowmesh.api.auth import issue_token, register_device, set_pin
from stowmesh.domain import _insert

S = "stowmesh"


class Http:
    def __init__(self, w):
        self.w = w
        with w.db.begin() as c:
            lender = _insert(c, "app_user", dict(login="vydajna", display_name="Výdajňa"))
            _insert(c, "user_role", dict(user_id=lender, role="lender"), returning=False)
            erp_user = _insert(c, "app_user", dict(login="erp", display_name="ERP adaptér"))
            _insert(c, "user_role", dict(user_id=erp_user, role="integration"), returning=False)
            zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
            self.shelf = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code="N-01", kind="storage"))
            self.loan_loc = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code="U-DRZ", kind="loan"))
        register_device(w.db, "ERP-1", "integration")
        for login in ("vydajna", "ucto", "jano"):
            set_pin(w.db, login, "123456")
        self.client = TestClient(create_app(w.db))
        self.tok = {}
        for n, login in enumerate(("vydajna", "ucto", "jano")):           # jedna relácia na zariadenie
            if n:
                register_device(w.db, f"RF-0{n + 1}", "scanner")
            self.tok[login] = self.login(issue_token(w.db, f"RF-0{n + 1}"), login)
        self.tok["erp"] = issue_token(w.db, "ERP-1", "erp", erp_code="ERP")

    def login(self, device, login):
        r = self.client.post("/v1/auth/login", json={"login": login, "pin": "123456"},
                             headers={"Authorization": f"Bearer {device}"})
        assert r.status_code == 200, r.text
        return r.json()["token"]

    def cmd(self, who, command, /, **args):                    # príkaz môže mať vlastný argument name
        r = self.client.post(f"/v1/commands/{command}", json={"step_id": str(uuid.uuid4()), **args},
                             headers={"Authorization": f"Bearer {self.tok[who]}"})
        return r.status_code, r.json()

    def get(self, who, path, **params):
        r = self.client.get(path, params=params, headers={"Authorization": f"Bearer {self.tok[who]}"})
        return r.status_code, r.json()


@pytest.fixture(scope="module")
def h(world):
    h = Http(world)
    world.do("opening", ctx=world.boss_ctx, location_id=h.shelf, item_id=world.x, qty=3, migration_id=1)
    return h


def test_lend_return_part_lose_rest_over_http(h):
    w = h.w
    assert h.cmd("ucto", "upsert_issue_reason", code="LOST", name="Strata")[0] == 200
    assert h.get("vydajna", "/v1/issue-reasons")[1]["rows"] == [{"code": "LOST", "name": "Strata"}]

    status, body = h.cmd("jano", "lend", location_id=h.shelf, item_id=w.x, qty="2", ident="EXT-1", name="Technik")
    assert (status, body["error"]) == (403, "forbidden")                    # skladník bez roly lender nepožičia
    status, lent = h.cmd("vydajna", "lend", location_id=h.shelf, item_id=w.x, qty="2", ident="ext-1",
                         name="Technik Ext", due_on=str(date.today() + timedelta(days=1)))
    assert status == 200, lent
    lid = lent["loan_id"]
    with w.db.begin() as c:              # termín uplynul (termín v minulosti sa pri požičaní zadať nedá — M23)
        c.execute(f"UPDATE {S}.loan SET due_on = %(d)s WHERE id = %(i)s", {"d": date.today() - timedelta(days=1), "i": lid})

    (b,) = h.get("vydajna", "/v1/borrowers", ident="EXT-1")[1]["rows"]
    assert (b["name"], b["open_loans"], b["overdue_loans"]) == ("Technik Ext", 1, 1)
    overdue = h.get("ucto", "/v1/loans", overdue="true")[1]["rows"]
    assert [(r["loan_id"], r["outstanding_qty"], r["overdue"]) for r in overdue] == [(lid, "2.000", True)]

    assert h.cmd("vydajna", "return_loan", loan_id=lid, qty="1", location_id=h.shelf)[0] == 200
    status, body = h.cmd("vydajna", "lose_loan", loan_id=lid, qty="1", reason="LOST")
    assert (status, body["error"]) == (403, "forbidden")                    # stratu zapíše kancelária
    status, lost = h.cmd("ucto", "lose_loan", loan_id=lid, qty="1", reason="LOST", note="nenašiel")
    assert status == 200 and lost["status"] == "closed", lost

    status, one = h.get("vydajna", f"/v1/loans/{lid}")
    assert (one["status"], one["returned_qty"], one["lost_qty"], one["overdue"]) == ("closed", "1.000", "1.000", False)
    assert [m["kind"] for m in one["movements"]] == ["lend", "lend_return", "issue"]
    assert h.get("vydajna", "/v1/loans", overdue="true")[1]["rows"] == []
    assert [r["loan_id"] for r in h.get("ucto", "/v1/loans", item_id=w.x, status="closed")[1]["rows"]] == [lid]

    (iss,) = h.get("ucto", "/v1/issues", loan_id=lid)[1]["rows"]
    assert (iss["issue_no"], iss["reason_code"], iss["recipient"]) == (lost["issue_no"], "LOST", "Technik Ext (EXT-1)")
    status, detail = h.get("ucto", f"/v1/issues/{iss['issue_id']}")
    assert [(x["location_id"], x["qty"]) for x in detail["lines"]] == [(h.loan_loc, "1.000")]
    assert h.get("ucto", "/v1/issues/999999")[0] == 404
    assert w.stock(h.shelf, w.x) == (2, 0) and w.stock(h.loan_loc, w.x) == (0, 0)


def test_issue_over_http_and_erp_adapter_sees_nothing(h):
    w = h.w
    status, body = h.cmd("vydajna", "issue_stock", warehouse_id=w.wh, reason="LOST",
                         issue_lines=[{"location_id": h.shelf, "item_id": w.x, "qty": "1"}])
    assert (status, body["error"]) == (403, "forbidden")                    # výdaj iba vedúci / kancelária
    status, body = h.cmd("ucto", "issue_stock", warehouse_id=w.wh, reason="LOST",
                         issue_lines=[{"location_id": h.shelf, "item_id": w.x, "qty": "1", "extra": 1}])
    assert (status, body["error"]) == (422, "invalid_request")
    status, done = h.cmd("ucto", "issue_stock", warehouse_id=w.wh, reason="LOST", recipient="likvidácia",
                         issue_lines=[{"location_id": h.shelf, "item_id": w.x, "qty": "1"}])
    assert status == 200 and done["issue_no"].startswith("VY"), done
    for path in ("/v1/issues", "/v1/loans", "/v1/borrowers", "/v1/issue-reasons"):
        status, body = h.get("erp", path)
        assert (status, body["error"]) == (403, "erp_adapter"), path
