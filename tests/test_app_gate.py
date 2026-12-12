"""Brána pred APK (tools/app_gate.py), recenzia v16 G1/G2/T9: pripnutý Flutter, preskočené testy, semienka, --verify."""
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


def test_no_test_of_the_app_is_skipped_today():
    assert app_gate.skipped_tests() == []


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
            "commit": app_gate.git("rev-parse", "--short", "origin/main")}
    stamp.write_text(json.dumps(good), encoding="utf-8")
    assert app_gate.verify(apk) is None
    for change, why in [({"monkey_seeds": 1}, "behov"), ({"monkey_screens": ["phone"]}, "nebežal"),
                        ({"sha256": "0" * 64}, "SHA-256"), ({"commit": "0000000"}, "origin/main")]:
        stamp.write_text(json.dumps({**good, **change}), encoding="utf-8")
        assert why in app_gate.verify(apk)
