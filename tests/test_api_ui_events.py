"""Záznam ovládania aplikácie (POST /v1/ui-events): zapisuje sa iba so zapnutým ui_events, opakovaná dávka raz,
človek podľa relácie tohto zariadenia, čas posunutý o rozdiel hodín zariadenia a servera."""
import time

import pytest
from fastapi.testclient import TestClient

from stowmesh.api import create_app
from stowmesh.api.auth import issue_token, register_device, set_pin
from stowmesh.core import S
from stowmesh.domain import _insert


class Ui:
    def __init__(self, w):
        self.w = w
        with w.db.begin() as c:
            erp = _insert(c, "app_user", dict(login="erp-ui", display_name="ERP"))
            _insert(c, "user_role", dict(user_id=erp, role="integration"), returning=False)
        register_device(w.db, "ERP-UI", "integration")
        register_device(w.db, "RF-UI1", "scanner")
        register_device(w.db, "RF-UI2", "scanner")
        set_pin(w.db, "jano", "123456")
        self.on = TestClient(create_app(w.db, ui_events=True))
        self.off = TestClient(create_app(w.db))
        self.erp = issue_token(w.db, "ERP-UI", "erp-ui", erp_code="ERP")
        self.rf1 = issue_token(w.db, "RF-UI1")
        self.rf2 = issue_token(w.db, "RF-UI2")

    @staticmethod
    def h(token):
        return {"Authorization": f"Bearer {token}"}

    def send(self, token, events, sent=None, client=None):
        return (client or self.on).post("/v1/ui-events", headers=self.h(token),
                                        json={"sent": sent if sent is not None else _now(), "events": events})

    def login(self, device_token):
        r = self.on.post("/v1/auth/login", headers=self.h(device_token), json={"login": "jano", "pin": "123456"})
        assert r.status_code == 200, r.text
        return r.json()["token"], r.json()["session_id"]

    def rows(self, run):
        with self.w.db.connect() as c:
            return c.all(f"SELECT seq, user_id, session_id, screen, kind, payload, occurred_at, clock_skew_ms "
                         f"FROM {S}.ui_event WHERE run_id = %(r)s ORDER BY seq", {"r": run})


def _now():
    return int(time.time() * 1000)


def _ev(run, n, kind="tap", t=None, w=None, **d):
    e = {"r": run, "n": n, "t": t if t is not None else _now(), "s": "PickOrderScreen", "k": kind, "d": d}
    if w is not None:
        e["w"] = w
    return e


@pytest.fixture(scope="module")
def ui(world):
    return Ui(world)


def test_off_by_default(ui):
    r = ui.send(ui.rf1, [_ev("aa000001", 0)], client=ui.off)
    assert r.json() == {"accepted": 0, "enabled": False}
    assert ui.rows("aa000001") == []
    assert ui.off.get("/v1/auth/me", headers=ui.h(ui.rf1)).json()["ui_events"] is False
    assert ui.on.get("/v1/auth/me", headers=ui.h(ui.rf1)).json()["ui_events"] is True


def test_batch_written_once_with_person_of_this_device(ui):
    tok, sid = ui.login(ui.rf1)
    other_tok, other_sid = ui.login(ui.rf2)
    run = "bb000001"
    batch = [_ev(run, 0, "app", what="start"),                                # pred prihlásením: bez človeka
             _ev(run, 1, "scan", w=sid, code="4251475129659", source="device"),
             _ev(run, 2, "tap", w=other_sid, label="Hotovo")]                  # relácia iného zariadenia: bez človeka
    r = ui.send(tok, batch)
    assert r.status_code == 200, r.text
    assert r.json() == {"accepted": 3, "enabled": True}
    assert ui.send(tok, batch + [_ev(run, 3, "back")]).json()["accepted"] == 1   # opakovaná dávka sa nezdvojí
    rows = ui.rows(run)
    assert [(x.seq, x.kind) for x in rows] == [(0, "app"), (1, "scan"), (2, "tap"), (3, "back")]
    assert rows[0].user_id is None and rows[2].user_id is None and rows[2].session_id is None
    assert rows[1].user_id is not None and rows[1].session_id == sid
    assert "4251475129659" in rows[1].payload
    # udalosti spred odhlásenia odoslané tokenom zariadenia patria tomu, kto ich urobil
    assert ui.send(ui.rf1, [_ev(run, 4, "tap", w=sid)]).json()["accepted"] == 1
    assert ui.rows(run)[4].session_id == sid
    assert other_tok


def test_device_clock_is_corrected(ui):
    late = 3_600_000                                          # hodiny zariadenia idú o hodinu dozadu
    t = _now() - late
    assert ui.send(ui.rf1, [_ev("cc000001", 0, t=t - 500)], sent=t).json()["accepted"] == 1
    row = ui.rows("cc000001")[0]
    assert abs(row.clock_skew_ms - late) < 60_000
    assert abs(row.occurred_at.timestamp() * 1000 - (_now() - 500)) < 60_000


def test_refused(ui):
    assert ui.send(ui.erp, [_ev("dd000001", 0)]).json()["error"] == "erp_adapter"
    assert ui.send(ui.rf1, [_ev("dd000001", 0, t=_now() + 3_600_000)]).status_code == 422     # po odoslaní
    assert ui.send(ui.rf1, [_ev("dd000001", 0, kind="keystroke")]).status_code == 422
    assert ui.send(ui.rf1, [_ev("DD-1", 0)]).status_code == 422
    assert ui.send(ui.rf1, [_ev("dd000001", n) for n in range(501)]).status_code == 422
    assert ui.send(ui.rf1, [_ev("dd000001", 0, text="x" * 3000)]).status_code == 422
    assert ui.send(None, [_ev("dd000001", 0)]).status_code == 401
    assert ui.rows("dd000001") == []


def test_timeline_tool(ui, tmp_path):
    import io
    from datetime import datetime, timedelta, timezone

    from tools import ui_timeline
    run, t = "ff000001", _now()
    tok, sid = ui.login(ui.rf1)
    ui.send(tok, [_ev(run, 0, "screen", t=t - 30_000, w=sid, to="PickOrderScreen", how="push"),
                  _ev(run, 1, "scan", t=t - 20_000, w=sid, code="3BW05B1", source="device"),
                  _ev(run, 2, "scan", t=t - 19_000, w=sid, code="4251475129659", source="device"),
                  _ev(run, 3, "api", t=t - 18_500, w=sid, m="POST", p="/v1/commands/pick", st=200, ms=180),
                  _ev(run, 4, "error", t=t - 5_000, w=sid, text="Iný artikel"),
                  _ev(run, 5, "back", t=t - 1_000, w=sid)])
    now = datetime.now(timezone.utc)
    with ui.w.db.connect() as c:
        rows = [r for r in ui_timeline.load(c, now - timedelta(minutes=5), now + timedelta(minutes=5), user="jano")
                if r.run_id == run]
    out = io.StringIO()
    ui_timeline.timeline(rows, 10, out)
    ui_timeline.summary(rows, out)
    text = out.getvalue()
    assert "beh ff000001  jano" in text and "/v1/commands/pick → 200 180 ms" in text
    assert "‼" in text                                                   # 13,5 s bez udalosti pred chybou
    line = next(x for x in text.splitlines() if x.startswith("jano") and "PickOrderScreen" in x)
    assert line.split()[2:7] == ["2", "0", "1", "1", "1"]                 # skeny, ťuk, späť, chyby, server
    assert line.split()[-1] == "0.5"                                      # posledný sken → zápis na serveri
    ui_timeline.to_csv(rows, tmp_path / "u.csv")
    assert "3BW05B1" in (tmp_path / "u.csv").read_text(encoding="utf-8-sig")


def test_timeline_shows_app_fault_with_stack():
    from tools import ui_timeline
    text = ui_timeline.detail("error", {"text": "CRASH: Bad state: boom", "code": "crash", "where": "async",
                                        "stack": "#0 PickOrderScreen.onScan\n#1 ScanHub.add"})
    assert text.startswith("CRASH: Bad state: boom [async]")
    assert text.splitlines()[1:] == [" " * 20 + "#0 PickOrderScreen.onScan", " " * 20 + "#1 ScanHub.add"]
    assert ui_timeline.detail("error", {"text": "Iný artikel"}) == "Iný artikel"


def test_timeline_shows_touch_details_and_input_while_waiting():
    """Pilot 12.12.2026: ťuknutie, ktoré nezabralo — vypnuté tlačidlo, posunutý prst, druhý prst, čakanie na server."""
    from tools import ui_timeline
    tap = ui_timeline.detail("tap", {"w": "FilledButton", "label": "POTVRDIŤ", "mv": 3, "ms": 120, "off": True,
                                     "fingers": 2})
    assert tap == "FilledButton „POTVRDIŤ“ [posun 3, 120 ms, VYPNUTÉ, prstov 2]"
    assert ui_timeline.detail("tap", {"w": "key", "label": "5"}) == "key „5“"
    assert ui_timeline.detail("msg", {"level": "busy_input", "what": "scan", "code": "A-01", "busy": True}) == \
        "POČAS ČAKANIA scan A-01 (čaká na server)"


def test_large_batch(ui):
    r = ui.send(ui.rf1, [_ev("ee000001", n, code=f"C{n}") for n in range(500)])
    assert r.json()["accepted"] == 500
    assert len(ui.rows("ee000001")) == 500
