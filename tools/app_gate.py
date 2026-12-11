"""Brána pred APK pre skladníka: nová verzia aplikácie ide na zariadenie, až keď prejde celá kontrola.

    python -m tools.app_gate            # kontrola + APK + build/app_gate.json (commit, SHA-256 APK)
    python -m tools.app_gate --no-apk   # iba kontrola (počas vývoja)

Poradie: flutter analyze → celá sada testov aplikácie (aj scenáre chýb obsluhy a rozloženie čítačky) → simulátor
chýb obsluhy s MONKEY_SEEDS behmi (predvolene 1000) → flutter build apk --release so STOWMESH_COMMIT. APK sa
staví iba z čistého stromu app/, aby verzia v aplikácii zodpovedala commitu. Na zariadenie (server) sa nahráva iba
APK, ktorého SHA-256 je v build/app_gate.json — inak nie je jasné, či ním brána prešla.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
APK = APP / "build" / "app" / "outputs" / "flutter-apk" / "app-release.apk"
STAMP = ROOT / "build" / "app_gate.json"
FLUTTER = "flutter.bat" if os.name == "nt" else "flutter"


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()


def step(name, cmd, env=None):
    print(f"\n== {name}: {' '.join(cmd)}", flush=True)
    start = time.monotonic()
    r = subprocess.run(cmd, cwd=APP, env={**os.environ, **(env or {})})
    took = round(time.monotonic() - start)
    if r.returncode != 0:
        print(f"\nBRÁNA ZATVORENÁ: {name} zlyhal (exit {r.returncode}, {took} s) — APK pre skladníka nevzniká.")
        sys.exit(1)
    print(f"== {name}: OK ({took} s)", flush=True)
    return {"step": name, "seconds": took}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--no-apk", action="store_true", help="iba kontrola, APK sa nestaví")
    ap.add_argument("--seeds", type=int, default=1000, help="behov simulátora chýb obsluhy (predvolene 1000)")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    dirty = git("status", "--porcelain", "--", "app")
    if dirty and not a.no_apk:
        print("Strom app/ nie je commitnutý — APK by nezodpovedalo commitu:\n" + dirty)
        sys.exit(2)
    done = [
        step("analyze", [FLUTTER, "analyze"]),
        step("testy aplikácie", [FLUTTER, "test"]),
        step(f"simulátor chýb obsluhy ({a.seeds} behov)", [FLUTTER, "test", "test/operator_monkey_test.dart"],
             {"MONKEY_SEEDS": str(a.seeds)}),
    ]
    if a.no_apk:
        print("\nBRÁNA OTVORENÁ (bez APK).")
        return
    commit = git("rev-parse", "--short", "HEAD")
    done.append(step("APK", [FLUTTER, "build", "apk", "--release", f"--dart-define=STOWMESH_COMMIT={commit}"]))
    data = APK.read_bytes()
    stamp = {"commit": commit, "apk": str(APK.relative_to(ROOT)), "size": len(data),
             "sha256": hashlib.sha256(data).hexdigest(), "monkey_seeds": a.seeds, "steps": done,
             "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    STAMP.parent.mkdir(exist_ok=True)
    STAMP.write_text(json.dumps(stamp, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nBRÁNA OTVORENÁ: APK {commit}, {len(data)} B, SHA-256 {stamp['sha256']}\n→ {STAMP}")


if __name__ == "__main__":
    main()
