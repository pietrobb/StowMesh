"""Výpis záznamu ovládania aplikácie (tabuľka ui_event): časová os a čísla, kde práca na čítačke viazne.

Pripojenie ako server (STOWMESH_DB_*). Príklady:
    python tools/ui_timeline.py                         # posledných 24 h: súhrn a časová os každého behu
    python tools/ui_timeline.py --since 2026-12-15 --user jano
    python tools/ui_timeline.py --summary               # iba čísla
    python tools/ui_timeline.py --csv udalosti.csv      # všetky udalosti do CSV (tabuľkový procesor, prehrávanie)

Časová os: čas, odstup od predošlej udalosti, obrazovka, druh a podrobnosti. Pauza dlhšia ako --pause sekúnd je
zvýraznená (skladník čaká, hľadá alebo nevie, čo ďalej). Súhrn: počty skenov, ťuknutí, návratov späť a chýb,
odpovede servera (priemer, najdlhšia) a čas od skenu po odpoveď servera, po obrazovkách.
"""
import argparse
import csv
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from stowmesh.api.__main__ import database  # noqa: E402
from stowmesh.core import S  # noqa: E402


def load(c, since, until, user=None, device=None):
    p, where = {"since": since, "until": until}, ["e.occurred_at >= %(since)s", "e.occurred_at < %(until)s"]
    if user:
        where.append("u.login = %(u)s")
        p["u"] = user
    if device:
        where.append("d.code = %(d)s")
        p["d"] = device
    return c.all(f"""
SELECT e.id, e.device_id, d.code AS device, e.run_id, e.seq, e.occurred_at, e.screen, e.kind, e.payload,
       e.user_id, u.login
  FROM {S}.ui_event e
  JOIN {S}.device d ON d.id = e.device_id
  LEFT JOIN {S}.app_user u ON u.id = e.user_id
 WHERE {' AND '.join(where)}
 ORDER BY e.device_id, e.run_id, e.seq""", p)


def payload(r):
    v = r.payload
    return v if isinstance(v, dict) else json.loads(v or "{}")


def detail(kind, d):
    if kind == "scan":
        return f"{d.get('code', '')} ({d.get('source', '?')}{', ' + d['sym'] if d.get('sym') else ''})"
    if kind == "api":
        err = f" {d['err']}" if d.get("err") else ""
        return f"{d.get('m', '')} {d.get('p', '')} → {d.get('st', '?')}{err} {d.get('ms', '?')} ms"
    if kind == "tap":
        # od 0.1.0+5: posun prsta (ťuk < 18), trvanie, vypnuté tlačidlo, ďalší prst, zrušený dotyk
        extra = [f"posun {d['mv']}" if "mv" in d else None, f"{d['ms']} ms" if "ms" in d else None,
                 "VYPNUTÉ" if d.get("off") else None, f"prstov {d['fingers']}" if d.get("fingers") else None,
                 "ZRUŠENÝ" if d.get("cancel") else None]
        extra = ", ".join(x for x in extra if x)
        return f"{d.get('w', '?')} „{d.get('label', '')}“" + (f" [{extra}]" if extra else "")
    if kind == "msg" and d.get("level") == "busy_input":
        return f"POČAS ČAKANIA {d.get('what')} {d.get('code') or ''} ({'čaká na server' if d.get('busy') else 'čaká na Skúsiť znova'})"
    if kind == "screen":
        return f"{d.get('how', '')} {d.get('from') or ''} → {d.get('to') or ''}".strip()
    if kind == "error":
        if d.get("code") != "crash":
            return d.get("text", "")
        stack = "".join(f"\n{' ' * 20}{line}" for line in (d.get("stack") or "").splitlines())
        return f"{d.get('text', '')} [{d.get('where') or '?'}]{stack}"
    return " ".join(f"{k}={v}" for k, v in d.items())


def runs(rows):
    out = defaultdict(list)
    for r in rows:
        out[(r.device, r.run_id)].append(r)
    return out


def timeline(rows, pause, out):
    for (device, run), evs in runs(rows).items():
        people = sorted({r.login for r in evs if r.login})
        print(f"\n=== {device}  beh {run}  {', '.join(people) or '(neprihlásený)'}  "
              f"{evs[0].occurred_at:%d.%m. %H:%M:%S} – {evs[-1].occurred_at:%H:%M:%S}  ({len(evs)} udalostí)", file=out)
        prev = None
        for r in evs:
            gap = (r.occurred_at - prev).total_seconds() if prev else 0.0
            mark = "  ‼" if gap >= pause else "   "
            print(f"{mark}{r.occurred_at:%H:%M:%S}.{r.occurred_at.microsecond // 1000:03d} {gap:+7.1f}s "
                  f"{(r.screen or '-')[:22]:22} {r.kind:6} {detail(r.kind, payload(r))}", file=out)
            prev = r.occurred_at


def summary(rows, out):
    by = defaultdict(lambda: {"scan": 0, "tap": 0, "back": 0, "error": 0, "api": [], "api_err": 0, "scan_to_api": []})
    for (_, _), evs in runs(rows).items():
        last_scan = None
        for r in evs:
            s, d = by[(r.login or "-", r.screen or "-")], payload(r)
            if r.kind in ("scan", "tap", "back", "error"):
                s[r.kind] += 1
            if r.kind == "scan":
                last_scan = r.occurred_at
            elif r.kind == "api":
                if isinstance(d.get("ms"), (int, float)):
                    s["api"].append(d["ms"])
                if d.get("err"):
                    s["api_err"] += 1
                if last_scan is not None and d.get("m") != "GET":
                    s["scan_to_api"].append((r.occurred_at - last_scan).total_seconds())
                    last_scan = None
    print(f"\n{'človek':12} {'obrazovka':24} {'skeny':>5} {'ťuk':>5} {'späť':>5} {'chyby':>5} {'server':>6} "
          f"{'zlyhal':>6} {'ø ms':>6} {'max ms':>7} {'ø sken→odpoveď s':>17}", file=out)
    for (login, screen), s in sorted(by.items()):
        api, sta = s["api"], s["scan_to_api"]
        print(f"{login[:12]:12} {screen[:24]:24} {s['scan']:5} {s['tap']:5} {s['back']:5} {s['error']:5} "
              f"{len(api):6} {s['api_err']:6} {sum(api) / len(api) if api else 0:6.0f} {max(api, default=0):7.0f} "
              f"{sum(sta) / len(sta) if sta else 0:17.1f}", file=out)


def to_csv(rows, path):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["device", "run_id", "seq", "occurred_at", "login", "screen", "kind", "detail", "payload"])
        for r in rows:
            d = payload(r)
            w.writerow([r.device, r.run_id, r.seq, r.occurred_at.isoformat(), r.login or "", r.screen or "", r.kind,
                        detail(r.kind, d), json.dumps(d, ensure_ascii=False)])


def main(argv=None, out=None):
    out = out or sys.stdout
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--since", type=datetime.fromisoformat, help="od (predvolene pred 24 h)")
    ap.add_argument("--until", type=datetime.fromisoformat, help="do (predvolene teraz)")
    ap.add_argument("--user", help="login skladníka")
    ap.add_argument("--device", help="kód zariadenia")
    ap.add_argument("--pause", type=float, default=10.0, help="zvýrazniť pauzu aspoň toľko sekúnd")
    ap.add_argument("--summary", action="store_true", help="iba súhrn")
    ap.add_argument("--csv", help="uložiť udalosti do CSV")
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    since = a.since or now - timedelta(days=1)
    until = a.until or now
    since, until = (t if t.tzinfo else t.astimezone() for t in (since, until))
    db = database(serve=False)
    try:
        with db.connect() as c:
            rows = load(c, since, until, a.user, a.device)
    finally:
        db.close()
    if not rows:
        print("Žiadne udalosti (je zapnuté STOWMESH_UI_EVENTS=1?)", file=out)
        return rows
    if a.csv:
        to_csv(rows, a.csv)
        print(f"{len(rows)} udalostí → {a.csv}", file=out)
    if not a.summary:
        timeline(rows, a.pause, out)
    summary(rows, out)
    return rows


if __name__ == "__main__":
    main()
