"""HTTP API (stowmesh/api): prihlásenie, roly, príkazy cez HTTP, opakovanie kroku, preklad chýb, preťaženie."""
import threading
import time
import urllib.parse
import uuid

import pytest
from fastapi.testclient import TestClient

from stowmesh.api import create_app
from stowmesh.api.auth import BADGE_ALPHABET, connect_link, issue_token, register_device, set_badge, set_pin
from stowmesh.api.commands import PARAMS, ROLES
from stowmesh.core import S
from stowmesh.db import DatabaseError
from stowmesh.domain import COMMANDS, _insert

ALL_ROLES = {"picker", "receiver", "counter", "packer", "supervisor", "office", "admin", "integration", "lender"}


class Api:
    def __init__(self, w):
        self.w = w
        with w.db.begin() as c:
            self.erp_user = _insert(c, "app_user", dict(login="erp", display_name="ERP adaptér"))
            _insert(c, "user_role", dict(user_id=self.erp_user, role="integration"), returning=False)
        register_device(w.db, "ERP-1", "integration")
        register_device(w.db, "RF-02", "scanner")
        set_pin(w.db, "jano", "123456")
        set_pin(w.db, "ucto", "567890")
        self.client = TestClient(create_app(w.db))
        self.erp = issue_token(w.db, "ERP-1", "erp", erp_code="ERP")
        self.rf1 = issue_token(w.db, "RF-01")
        self.rf2 = issue_token(w.db, "RF-02")

    def post(self, path, token=None, **body):
        return self.client.post(path, json=body, headers={"Authorization": f"Bearer {token}"} if token else {})

    def cmd(self, name, token, /, step_id=None, **args):        # príkaz môže mať vlastný argument name
        return self.post(f"/v1/commands/{name}", token, step_id=str(step_id or uuid.uuid4()), **args)

    def login(self, device_token, login, pin):
        r = self.post("/v1/auth/login", device_token, login=login, pin=pin)
        assert r.status_code == 200, r.text
        return r.json()["token"]


@pytest.fixture(scope="module")
def api(world):
    return Api(world)


def test_role_map_covers_every_command():
    assert set(ROLES) == set(COMMANDS)
    assert all(set(r) <= ALL_ROLES and r for r in ROLES.values())
    assert PARAMS                                          # model každého príkazu sa zložil pri importe


def test_connect_link():
    """Kód pripojenia čítačky — rovnaký tvar číta aplikácia (app/lib/connect_link.dart)."""
    link = connect_link("http://10.0.0.5:8080", "a-b_c")
    assert link == "stowmesh://connect?server=http%3A%2F%2F10.0.0.5%3A8080&token=a-b_c"
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(link).query)
    assert q == {"server": ["http://10.0.0.5:8080"], "token": ["a-b_c"]}


def test_health_and_openapi(api):
    assert api.client.get("/v1/health").json() == {"status": "ok"}
    paths = TestClient(create_app(api.w.db, docs=True)).get("/openapi.json").json()["paths"]   # serve --docs
    assert "/v1/commands/pick" in paths and "/v1/auth/login" in paths
    quiet = api.client                                                    # M22: predvolene bez popisu API
    assert [quiet.get(p).status_code for p in ("/docs", "/redoc", "/openapi.json")] == [404, 404, 404]
    assert quiet.get("/v1/health").json() == {"status": "ok"}


def test_tokens_and_login(api):
    assert api.cmd("allocate", None, order_id=1).json()["error"] == "unauthorized"
    assert api.cmd("allocate", "nesmysel", order_id=1).status_code == 401
    r = api.cmd("allocate", api.rf1, order_id=1)                       # token zariadenia nestačí
    assert (r.status_code, r.json()["error"]) == (403, "login_required")
    assert api.post("/v1/auth/login", api.rf1, login="jano", pin="0000").json()["error"] == "bad_login"
    assert api.post("/v1/auth/login", api.rf1, login="nikto", pin="123456").status_code == 401
    assert api.post("/v1/auth/login", api.erp, login="jano", pin="123456").json()["error"] == "device_token_required"

    tok = api.login(api.rf1, "jano", "123456")
    me = api.client.get("/v1/auth/me", headers={"Authorization": f"Bearer {tok}"}).json()
    assert me["user"]["login"] == "jano" and me["device_id"] == api.w.device
    assert "pick" in me["commands"] and "create_outbound_order" not in me["commands"]


def test_receipt_flow_over_http(api):
    w = api.w
    o = api.cmd("create_inbound_order", api.erp, warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id="API-PRI-1",
                erp_doc_no="API-PRI-1", lines=[["1", "X100", "5"]])
    assert o.status_code == 200, o.text
    line = o.json()["lines"][0]["line_id"]

    jano = api.login(api.rf1, "jano", "123456")
    step = uuid.uuid4()
    r = api.cmd("receive", jano, step, inbound_line_id=line, qty=5, location_id=w.dock,
                best_before="2027-03-15")                             # ako čítačka: dátum spotreby z obalu
    assert r.status_code == 200, r.text
    again = api.cmd("receive", jano, step, inbound_line_id=line, qty="5.000", location_id=w.dock,
                    best_before="2027-03-15")
    assert again.json()["replayed"] is True and again.json()["stock_id"] == r.json()["stock_id"]
    row = api.client.get(f"/v1/stock?location_id={w.dock}&item_id={w.x}",
                         headers={"Authorization": f"Bearer {jano}"}).json()["rows"]
    assert [x["best_before"] for x in row if x["stock_id"] == r.json()["stock_id"]] == ["2027-03-15"]
    assert w.stock(w.dock, w.x)[0] == 5                                  # opakovanie nič nezapísalo
    clash = api.cmd("receive", jano, step, inbound_line_id=line, qty=4, location_id=w.dock)
    assert (clash.status_code, clash.json()["error"]) == (409, "step_conflict")

    part = api.cmd("close_receipt_part", jano, order_id=o.json()["order_id"]).json()["part_id"]
    assert api.cmd("ack_receipt_part", api.erp, part_id=part).status_code == 200
    p = api.cmd("putaway", jano, stock_id=r.json()["stock_id"], qty=5, to_location_id=w.a1)
    assert p.status_code == 200, p.text
    assert w.stock(w.a1, w.x)[0] == 5


def test_damaged_receipt_over_http(api):
    """Z67: čítačka pošle stav tovaru; poškodený iba do karantény."""
    w = api.w
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        quarantine = _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code="API-KAR", kind="quarantine"))
    o = api.cmd("create_inbound_order", api.erp, warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id="API-PRI-DMG",
                erp_doc_no="API-PRI-DMG", lines=[["1", "X100", "2"]])
    line = o.json()["lines"][0]["line_id"]
    jano = api.login(api.rf1, "jano", "123456")
    r = api.cmd("receive", jano, inbound_line_id=line, qty=1, location_id=w.dock, condition="damaged")
    assert (r.status_code, r.json()["error"]) == (409, "quarantine_required")
    r = api.cmd("receive", jano, inbound_line_id=line, qty=1, location_id=quarantine, condition="damaged")
    assert r.status_code == 200, r.text
    assert (r.json()["condition"], r.json()["hold"]) == ("damaged", "DAMAGED")


def test_roles_and_domain_errors(api):
    w = api.w
    jano = api.login(api.rf1, "jano", "123456")
    r = api.cmd("create_outbound_order", jano, warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id="API-VYD-1",
                erp_doc_no="API-VYD-1", lines=[["1", "X100", "1"]])
    assert (r.status_code, r.json()["error"]) == (403, "forbidden")
    ucto = api.login(api.rf2, "ucto", "567890")
    assert api.cmd("pick", ucto, task_id=1, qty=1, parcel_id=1).status_code == 403

    r = api.cmd("putaway", jano, stock_id=999999, qty=1, to_location_id=w.a1)
    assert (r.status_code, r.json()["error"]) == (404, "not_found")
    r = api.cmd("report_signal", jano, location_id=w.a1, kind="nesmysel")
    assert (r.status_code, r.json()["error"]) == (422, "bad_kind")


def test_invalid_request(api):
    jano = api.login(api.rf1, "jano", "123456")
    r = api.post("/v1/commands/putaway", jano, stock_id=1, qty=1)          # chýba step_id
    assert (r.status_code, r.json()["error"]) == (422, "invalid_request")
    assert "step_id" in [f["field"] for f in r.json()["fields"]]
    r = api.cmd("putaway", jano, stock_id=1, qty=1, foo=1)                 # neznáme pole sa neignoruje
    assert "foo" in [f["field"] for f in r.json()["fields"]]


def test_logout_and_relogin_revoke(api):
    first = api.login(api.rf2, "ucto", "567890")
    second = api.login(api.rf2, "ucto", "567890")                           # nové prihlásenie ukončí predošlú reláciu
    me = lambda t: api.client.get("/v1/auth/me", headers={"Authorization": f"Bearer {t}"})  # noqa: E731
    assert me(first).status_code == 401 and me(second).status_code == 200
    assert api.post("/v1/auth/logout", second).status_code == 200
    assert me(second).status_code == 401
    assert api.post("/v1/auth/logout", api.erp).json()["error"] == "session_required"


def test_badge_login(api):
    """Osobná karta namiesto písania loginu na čítačke: PIN ostáva a limit chybných PIN zdieľa s loginom."""
    db = api.w.db
    for code in ("RF-CARD", "RF-CARD2"):
        register_device(db, code, "scanner")
    rf, rf2 = issue_token(db, "RF-CARD"), issue_token(db, "RF-CARD2")
    login = lambda dev, badge, pin: api.post("/v1/auth/login", dev, badge=badge, pin=pin)  # noqa: E731
    card = set_badge(db, "ucto")
    assert len(card) == 12 and set(card) <= set(BADGE_ALPHABET)
    r = login(rf, card, "567890")
    assert r.status_code == 200, r.text
    assert r.json()["user"]["login"] == "ucto"
    assert login(rf, card, "000000").json()["error"] == "bad_login"
    assert login(rf, "NEZNAMA", "567890").json()["error"] == "bad_login"
    for body in ({"pin": "567890"}, {"login": "ucto", "badge": card, "pin": "567890"}):
        r = api.post("/v1/auth/login", rf, **body)                              # login alebo karta, práve jedno
        assert (r.status_code, r.json()["error"]) == (422, "invalid_request")
    with pytest.raises(ValueError):
        set_badge(db, "jano", card)                                             # jedna karta = jeden človek
    with pytest.raises(ValueError):
        set_badge(db, "nikto")
    assert set_badge(db, "ucto", " 004711 ") == "004711"                        # vlastný kód, napr. dochádzková karta
    assert login(rf, card, "567890").status_code == 401                         # stará karta prestala platiť
    assert login(rf, "004711", "567890").status_code == 200

    for _ in range(5):                                                          # chyby cez kartu zamknú aj login
        assert login(rf2, "004711", "000000").status_code == 401
    r = api.post("/v1/auth/login", rf2, login="ucto", pin="567890")
    assert (r.status_code, r.json()["error"]) == (429, "pin_locked")
    set_pin(db, "ucto", "567890")
    assert set_badge(db, "ucto", "") is None                                    # zrušená karta
    assert login(rf2, "004711", "567890").status_code == 401
    assert api.post("/v1/auth/login", rf2, login="ucto", pin="567890").status_code == 200


def test_my_language(api):
    jano = api.login(api.rf1, "jano", "123456")
    h = {"Authorization": f"Bearer {jano}"}
    put = lambda tok, lang: api.client.put("/v1/auth/me/lang", json={"lang": lang},  # noqa: E731
                                           headers={"Authorization": f"Bearer {tok}"})
    assert put(jano, "de").json() == {"lang": "de"}
    assert api.client.get("/v1/auth/me", headers=h).json()["user"]["lang"] == "de"
    again = api.login(api.rf2, "jano", "123456")                            # jazyk ide s človekom na iné zariadenie
    assert api.client.get("/v1/auth/me", headers={"Authorization": f"Bearer {again}"}).json()["user"]["lang"] == "de"
    for bad in ("DE", "deutsch", "d", "de-AT", "1a"):
        r = put(again, bad)
        assert (r.status_code, r.json()["error"]) == (422, "invalid_request"), bad
    assert put(again, None).json() == {"lang": None}                         # späť na jazyk zariadenia
    assert put(api.rf1, "en").json()["error"] == "session_required"           # token zariadenia nemá človeka
    with pytest.raises(DatabaseError), api.w.db.begin() as c:                 # ani mimo API iný tvar kódu
        c.execute(f"UPDATE {S}.app_user SET lang = 'DE' WHERE login = 'jano'")


def test_pin_lockout(api):
    set_pin(api.w.db, "vedúci", "432100")

    def try_pin(pin):
        return api.post("/v1/auth/login", api.rf2, login="vedúci", pin=pin)

    for _ in range(4):
        assert try_pin("0000").json()["error"] == "bad_login"
    assert try_pin("432100").status_code == 200                              # úspech počítadlo vynuluje
    for _ in range(4):
        assert try_pin("0000").status_code == 401
    assert try_pin("0000").json()["error"] == "bad_login"                  # piaty chybný za sebou
    r = try_pin("432100")                                                    # aj správny PIN je teraz zablokovaný
    assert (r.status_code, r.json()["error"]) == (429, "pin_locked")
    set_pin(api.w.db, "vedúci", "432100")                                    # vedúci/admin nastaví nový PIN
    assert try_pin("432100").status_code == 200


def test_pin_lockout_parallel(api, monkeypatch):
    """Súbežné pokusy: overí sa najviac PIN_MAX_FAILURES PIN-ov, ostatné dostanú 429 (pokus sa berie pred overením)."""
    from stowmesh.api import auth
    with api.w.db.begin() as c:
        _insert(c, "app_user", dict(login="skladnik9", display_name="Skladník 9"))
    set_pin(api.w.db, "skladnik9", "432100")
    auth.register_device(api.w.db, "RF-PAR")                         # vlastné zariadenie: chyby iných testov
    rf = auth.issue_token(api.w.db, "RF-PAR")                       # sa na zariadení počítajú celé okno
    slow = auth.verify_pin
    monkeypatch.setattr(auth, "verify_pin", lambda pin, stored: (time.sleep(0.3), slow(pin, stored))[1])
    pins = ["0000"] * 11 + ["432100"]
    gate, codes = threading.Barrier(len(pins)), []

    def attempt(pin):
        gate.wait()
        r = api.post("/v1/auth/login", rf, login="skladnik9", pin=pin)
        codes.append((pin, r.status_code))

    threads = [threading.Thread(target=attempt, args=(p,)) for p in pins]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    checked = [c for c in codes if c[1] in (200, 401)]
    assert len(checked) <= auth.PIN_MAX_FAILURES, codes
    assert all(c == 429 for _, c in codes if c not in (200, 401)), codes
    with api.w.db.connect() as c:
        locked = c.scalar(f"SELECT locked_until FROM {auth.S}.pin_throttle WHERE subject = %(s)s",
                          {"s": auth._login_subject(c, "skladnik9")})
    assert (locked is None) == ((("432100", 200)) in codes), codes  # zámok zruší iba úspešné prihlásenie


def test_full_pool_is_503(api):
    db = api.w.db.with_db(api.w.db.params["dbname"])
    db.pool_size, db.pool_timeout = 1, 0.2
    try:
        client = TestClient(create_app(db))
        with db.connect():                                                 # jediné spojenie je požičané
            r = client.get("/v1/auth/me", headers={"Authorization": f"Bearer {api.erp}"})
        assert (r.status_code, r.json()["error"], r.headers["retry-after"]) == (503, "overloaded", "1")
        assert client.get("/v1/auth/me", headers={"Authorization": f"Bearer {api.erp}"}).status_code == 200
    finally:
        db.close()
