"""Brána pred APK pre skladníka: nová verzia aplikácie ide na zariadenie, až keď prejde celá kontrola.

    python -m tools.app_gate                # kontrola + APK + build/app_gate.json (commit, SHA-256 APK)
    python -m tools.app_gate --no-apk       # iba kontrola (počas vývoja)
    python -m tools.app_gate --verify X.apk # smie toto APK na zariadenie? (pečiatka, hash, main)

Poradie: Flutter presne vo verzii z app/.flutter-version → pub get --enforce-lockfile → žiadny preskočený test →
flutter analyze → celá sada testov aplikácie (aj scenáre chýb obsluhy a rozloženie čítačky) → simulátory chýb
obsluhy (vychystávanie, inventúra, príjem) s MONKEY_SEEDS behmi (predvolene 1000) na telefóne a znova na obrazovke
Zebry, semienka posunuté podľa commitu → strom app/ je stále čistý (testy nesmú zmeniť pubspec.lock) → flutter build apk --release so
STOWMESH_COMMIT. APK sa staví iba z čistého stromu app/, aby verzia v aplikácii zodpovedala commitu. Na zariadenie
(server) sa nahráva iba APK, ktoré prejde --verify: jeho SHA-256 je v build/app_gate.json s plným počtom behov
simulátora a commit je na origin/main.
"""
import argparse
import hashlib
import json
import os
import re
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
FULL_SEEDS = 1000
SCREENS = ("phone", "zebra")
# simulátory chýb obsluhy (každý beží na každej obrazovke) — názov do výpisu a súbor testu
SIMULATORS = (
    ("vychystávanie", "test/operator_monkey_test.dart"),
    ("inventúra", "test/count_monkey_test.dart"),
    ("príjem", "test/receive_monkey_test.dart"),
)


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()


def closed(why, code=1):
    print(f"\nBRÁNA ZATVORENÁ: {why} — APK pre skladníka nevzniká.")
    sys.exit(code)


def step(name, cmd, env=None):
    print(f"\n== {name}: {' '.join(cmd)}", flush=True)
    start = time.monotonic()
    r = subprocess.run(cmd, cwd=APP, env={**os.environ, **(env or {})})
    took = round(time.monotonic() - start)
    if r.returncode != 0:
        closed(f"{name} zlyhal (exit {r.returncode}, {took} s)")
    print(f"== {name}: OK ({took} s)", flush=True)
    return {"step": name, "seconds": took}


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def flutter_version():
    """Verzia Fluttera, ktorou brána beží; iná ako pripnutá zatvorí bránu (iný analyzátor, iné závislosti)."""
    out = subprocess.run([FLUTTER, "--version", "--machine"], cwd=APP, capture_output=True, text=True).stdout
    return json.loads(out[out.index("{"):])["frameworkVersion"]


SKIP = re.compile(r"\bskip:(?!\s*(?:false|null)\b)")


def skipped_tests():
    """Test so skip: by prešiel ako zelený bez toho, aby niečo overil."""
    return [f"{p.relative_to(ROOT)}:{i}" for p in sorted((APP / "test").rglob("*.dart"))
            for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if SKIP.search(line)]


def seed_base(commit):
    """Každý commit stretne iné behy simulátora (rovnaké pre ten istý commit, aby sa chyba dala zopakovať)."""
    return int(commit[:7], 16) % 1_000_000


def verify(apk):
    """Smie APK na zariadenie: hash je v pečiatke brány, simulátor bežal celý na oboch obrazovkách, commit na main."""
    if not STAMP.exists():
        return "chýba build/app_gate.json — APK neprešlo bránou"
    stamp = json.loads(STAMP.read_text(encoding="utf-8"))
    problems = []
    if sha256(apk) != stamp.get("sha256"):
        problems.append("SHA-256 APK nie je v pečiatke brány")
    if stamp.get("monkey_seeds", 0) < FULL_SEEDS:
        problems.append(f"simulátor bežal {stamp.get('monkey_seeds')} behov, treba {FULL_SEEDS}")
    if tuple(stamp.get("monkey_screens", ())) != SCREENS:
        problems.append(f"simulátor nebežal na {', '.join(SCREENS)}")
    if missing := [f for _, f in SIMULATORS if f not in stamp.get("monkey_simulators", ())]:
        problems.append(f"nebežali simulátory {', '.join(missing)}")
    if subprocess.run(["git", "merge-base", "--is-ancestor", stamp.get("commit", "-"), "origin/main"],
                      cwd=ROOT, capture_output=True).returncode != 0:
        problems.append(f"commit {stamp.get('commit')} nie je na origin/main")
    return "; ".join(problems) or None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--no-apk", action="store_true", help="iba kontrola, APK sa nestaví")
    ap.add_argument("--seeds", type=int, default=FULL_SEEDS, help="behov simulátora na obrazovku (predvolene 1000)")
    ap.add_argument("--verify", metavar="APK", help="iba over, či APK smie na zariadenie")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    if a.verify:
        why = verify(a.verify)
        print(f"APK {a.verify}: {'NESMIE na zariadenie — ' + why if why else 'smie na zariadenie'}")
        sys.exit(1 if why else 0)

    pinned = (APP / ".flutter-version").read_text(encoding="utf-8").strip()
    have = flutter_version()
    if have != pinned:
        closed(f"Flutter {have}, brána je pripnutá na {pinned} (app/.flutter-version) — iný Flutter = iný výsledok")
    dirty = git("status", "--porcelain", "--", "app")
    if dirty and not a.no_apk:
        print("Strom app/ nie je commitnutý — APK by nezodpovedalo commitu:\n" + dirty)
        sys.exit(2)
    if skips := skipped_tests():
        closed("preskočené testy: " + ", ".join(skips))
    commit = git("rev-parse", "--short", "HEAD")
    base = seed_base(commit)
    done = [
        step("závislosti z pubspec.lock", [FLUTTER, "pub", "get", "--enforce-lockfile"]),
        step("analyze", [FLUTTER, "analyze"]),
        step("testy aplikácie", [FLUTTER, "test"]),
    ]
    for name, test in SIMULATORS:
        for screen in SCREENS:
            done.append(step(f"simulátor chýb obsluhy {name}, {screen} ({a.seeds} behov od {base + 1})",
                             [FLUTTER, "test", test],
                             {"MONKEY_SEEDS": str(a.seeds), "MONKEY_SEED_BASE": str(base), "MONKEY_SCREEN": screen,
                              "MONKEY_STATS": "1"}))
    if a.no_apk:
        print("\nBRÁNA OTVORENÁ (bez APK).")
        return
    if after := git("status", "--porcelain", "--", "app"):
        closed("testy zmenili strom app/ (pubspec.lock?) — APK by nezodpovedalo commitu:\n" + after)
    done.append(step("APK", [FLUTTER, "build", "apk", "--release", f"--dart-define=STOWMESH_COMMIT={commit}"]))
    data = APK.read_bytes()
    stamp = {"commit": commit, "apk": str(APK.relative_to(ROOT)), "size": len(data),
             "sha256": hashlib.sha256(data).hexdigest(), "flutter": have,
             "pubspec_lock_sha256": sha256(APP / "pubspec.lock"), "monkey_seeds": a.seeds,
             "monkey_seed_base": base, "monkey_screens": list(SCREENS),
             "monkey_simulators": [f for _, f in SIMULATORS], "steps": done,
             "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    STAMP.parent.mkdir(exist_ok=True)
    STAMP.write_text(json.dumps(stamp, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nBRÁNA OTVORENÁ: APK {commit}, {len(data)} B, SHA-256 {stamp['sha256']}\n→ {STAMP}")


if __name__ == "__main__":
    main()
