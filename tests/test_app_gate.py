"""Brána pred APK (tools/app_gate.py): pripnutý Flutter, preskočené testy, semienka, --verify."""
import json
import re
from pathlib import Path

from tools import app_gate

ROOT = Path(__file__).resolve().parent.parent


def test_ci_runs_the_pinned_flutter():
    pinned = (ROOT / "app" / ".flutter-version").read_text(encoding="utf-8").strip()
    ci = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    assert re.findall(r'flutter-version:\s*"([^"]+)"', ci) == [pinned]


def test_skip_is_found_but_not_skip_false():
    assert app_gate.SKIP.search("testWidgets('x', (t) async {}, skip: true);")
    assert app_gate.SKIP.search("test('x', () {}, skip: 'broken on CI');")
    assert not app_gate.SKIP.search("test('x', () {}, skip: false);")
    assert not app_gate.SKIP.search("final skipped = 3;")


def test_only_findings_of_the_simulators_are_skipped():
    """Preskočený test zatvorí bránu. Preskočiť smie iba nález simulátora, ktorý čaká na opravu v main
    (app/test/found_by_sim_test.dart, skupina s dôvodom 'nález Sxx'); nič iné."""
    for where in app_gate.skipped_tests():
        path, line = where.rsplit(":", 1)
        assert path == "app/test/found_by_sim_test.dart", where
        text = (ROOT / path).read_text(encoding="utf-8").splitlines()[int(line) - 1]
        assert re.search(r"skip: 'nález S\d+ — oprava v main'", text), where


def test_the_gate_runs_every_simulator_and_each_exists():
    files = [f for _, f in app_gate.SIMULATORS]
    assert files == ["test/operator_monkey_test.dart", "test/count_monkey_test.dart", "test/receive_monkey_test.dart"]
    for f in files:
        assert (ROOT / "app" / f).exists(), f


def test_seed_base_is_stable_per_commit_and_differs_between_commits():
    assert app_gate.seed_base("b3a4330") == app_gate.seed_base("b3a4330")
    assert app_gate.seed_base("b3a4330") != app_gate.seed_base("24a2c9c")
    assert 0 <= app_gate.seed_base("fffffff") < 1_000_000


def test_verify_refuses_an_apk_the_gate_did_not_stamp_fully(tmp_path, monkeypatch):
    apk = tmp_path / "app.apk"
    apk.write_bytes(b"apk")
    stamp = tmp_path / "app_gate.json"
    monkeypatch.setattr(app_gate, "STAMP", stamp)
    assert "chýba" in app_gate.verify(apk)

    good = {"sha256": app_gate.sha256(apk), "monkey_seeds": 1000, "monkey_screens": ["phone", "zebra"],
            "monkey_simulators": [f for _, f in app_gate.SIMULATORS],
            "commit": app_gate.git("rev-parse", "--short", "origin/main")}
    stamp.write_text(json.dumps(good), encoding="utf-8")
    assert app_gate.verify(apk) is None
    for change, why in [({"monkey_seeds": 1}, "behov"), ({"monkey_screens": ["phone"]}, "nebežal"),
                        ({"sha256": "0" * 64}, "SHA-256"), ({"commit": "0000000"}, "origin/main"),
                        ({"monkey_simulators": ["test/operator_monkey_test.dart"]}, "count_monkey_test")]:
        stamp.write_text(json.dumps({**good, **change}), encoding="utf-8")
        assert why in app_gate.verify(apk)
