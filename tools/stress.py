"""Záťažový test doménovej vrstvy na plných dátach (stowmesh_play) — hľadá slabé miesta, nie presné čísla výkonu.

Každé vlákno = jeden skladník s vlastnou čítačkou; všetky zdieľajú jeden zásobník spojení (Database, pool).
Mix práce: výdajka (založenie, rezervácia, uvoľnenie, balík, vychystanie každej rezervácie), príjem (príjemka,
príjem na lokáciu, potvrdenie ERP, zaskladnenie inam), inventúra lokácie a čítania. Časť riadkov výdajok ide na
malú skupinu „horúcich“ artiklov, aby sa skladníci stretávali na tej istej zásobe.

Meria: operácie/s, latenciu každého príkazu (medián, p95, max; vrátane čakania na spojenie), opakovania transakcií
(deadlock, serializácia, unikátnosť, Retry), čakanie na spojenie zo zásobníka, preťaženie (Overloaded) a chyby
podľa kódu. Na konci voliteľne kontrolór invariantov.

Mení databázu (zapisuje) — iba stowmesh_play, stowmesh_synth* alebo stowmesh_stress*; umelý sklad na test pripraví
tools/synth.py bulk (napr. --size medium), potom --db stowmesh_synth.

    .venv\\Scripts\\python tools\\stress.py --dialect pg --workers 20 --seconds 60
    .venv\\Scripts\\python tools\\stress.py --dialect mssql --workers 40 --pool 20 --hot 0.8 --check
"""
import argparse
import os
import random
import statistics
import sys
import threading
import time
import uuid
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stowmesh import domain  # noqa: E402
from stowmesh.core import Retry  # noqa: E402
from stowmesh.db import MS, PG, Database, DatabaseError, Overloaded, is_retryable  # noqa: E402
from stowmesh.domain import Ctx, DomainError, run  # noqa: E402
from stowmesh.invariants import check  # noqa: E402
from tests.dbs import SERVERS  # noqa: E402

S = "stowmesh"
_tls = threading.local()


def _stats():
    st = getattr(_tls, "st", None)
    if st is None:
        st = _tls.st = {"lat": defaultdict(list), "err": Counter(), "retry": Counter(), "wait": []}
        with _all_lock:
            _all.append(st)
    return st


_all, _all_lock = [], threading.Lock()


# --------------------------------------------------------------- meranie bez zásahu do kódu Stowmeshu

_orig_attempt = domain._attempt
_orig_acquire = Database._acquire


def _attempt(db, ctx, command, fn, fp, kw):
    try:
        return _orig_attempt(db, ctx, command, fn, fp, kw)
    except Retry:
        _stats()["retry"][f"{command}:Retry"] += 1
        raise
    except DatabaseError as e:
        if is_retryable(e):
            o = e.orig
            code = getattr(o, "pgcode", None) or (o.args[0] if getattr(o, "args", None) else "?")
            _stats()["retry"][f"{command}:{code}"] += 1
        raise


def _acquire(self):
    t0 = time.perf_counter()
    try:
        return _orig_acquire(self)
    finally:
        _stats()["wait"].append(time.perf_counter() - t0)


domain._attempt = _attempt
Database._acquire = _acquire


# --------------------------------------------------------------- svet

class Setup:
    def __init__(self, db, n_hot):
        with db.connect() as c:
            self.wh = c.scalar(f"SELECT MIN(id) FROM {S}.warehouse")
            self.erp = c.scalar(f"SELECT MIN(id) FROM {S}.erp_system")
            self.users = c.column(f"SELECT DISTINCT user_id FROM {S}.user_role WHERE role = 'picker' ORDER BY user_id")
            self.devices = c.column(f"SELECT id FROM {S}.device ORDER BY id")
            self.boss = c.scalar(f"SELECT MIN(user_id) FROM {S}.user_role WHERE role = 'supervisor'")
            code = {r.item_id: r.erp_code for r in c.all(f"SELECT item_id, MIN(erp_code) AS erp_code "
                                                          f"FROM {S}.erp_item_ref GROUP BY item_id")}
            avail = c.all(f"SELECT item_id, available FROM {S}.item_stock WHERE available > 0")
            self.locs = c.column(f"SELECT id FROM {S}.location WHERE kind = 'storage' AND is_active = %(t)s",
                                 {"t": True})
        avail = [r for r in avail if r.item_id in code]
        avail.sort(key=lambda r: -r.available)
        self.code = code
        self.hot = [r.item_id for r in avail[:n_hot]]
        self.cold = [r.item_id for r in avail[n_hot:]]
        self.all_items = list(code)


def timed(st, name, fn):
    t0 = time.perf_counter()
    try:
        return fn()
    except DomainError as e:
        st["err"][f"{name}:{e.code}"] += 1
        raise
    except Overloaded:
        st["err"][f"{name}:Overloaded"] += 1
        raise
    except Exception as e:  # noqa: BLE001
        st["err"][f"{name}:{type(e).__name__}:{str(e)[:90]}"] += 1
        raise
    finally:
        st["lat"][name].append(time.perf_counter() - t0)


class Worker:
    def __init__(self, db, w, n, hot_share, rnd):
        self.db, self.w, self.rnd, self.hot_share = db, w, rnd, hot_share
        self.user = w.users[n % len(w.users)]
        self.device = w.devices[n % len(w.devices)]
        self.boss_ctx = Ctx(user_id=w.boss)

    def do(self, name, **kw):
        ctx = Ctx(user_id=self.user, device_id=self.device, client_step_id=uuid.uuid4())
        return timed(_stats(), name, lambda: run(self.db, ctx, name, **kw))

    def step(self, name, step_id, **kw):
        ctx = Ctx(user_id=self.user, device_id=self.device, client_step_id=step_id)
        return timed(_stats(), name, lambda: run(self.db, ctx, name, **kw))

    def item(self):
        w = self.w
        pool = w.hot if (w.hot and self.rnd.random() < self.hot_share) else w.cold
        return self.rnd.choice(pool)

    # ---- výdajka
    def outbound(self):
        w, rnd = self.w, self.rnd
        items = {self.item() for _ in range(rnd.randint(1, 4))}
        doc = f"ST-{uuid.uuid4().hex[:20]}"
        o = self.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc,
                    erp_doc_no=doc[:20], lines=[(str(i), w.code[it], 1) for i, it in enumerate(sorted(items), 1)])
        oid = o["order_id"]
        if self.do("allocate", order_id=oid)["status"] != "allocated":
            return
        self.do("release", order_id=oid)
        pid = self.do("open_parcel", order_id=oid, sscc=f"{uuid.uuid4().int % 10**18:018d}")["parcel_id"]
        with self.db.connect() as c:
            allocs = c.all(f"SELECT a.id, a.task_id, a.qty, s.location_id FROM {S}.allocation a "
                           f"JOIN {S}.stock s ON s.id = a.stock_id WHERE a.order_id = %(o)s AND a.status = 'open' "
                           "ORDER BY a.id", {"o": oid})
        for a in allocs:
            sid = uuid.uuid4()
            try:
                out = self.step("pick", sid, task_id=a.task_id, location_id=a.location_id, qty=a.qty,
                                parcel_id=pid)
                if out.get("status") == "pending_replan":
                    for rid in out["replan_ids"]:
                        self.do("process_replan", request_id=rid)
                    out = self.step("pick", sid, task_id=a.task_id, location_id=a.location_id, qty=a.qty,
                                parcel_id=pid)
                ask = out.get("ask")
                if ask:
                    self.do("answer_check", location_id=ask["location_id"], item_id=ask["item_id"],
                            question=ask["question"], ok=True)
            except DomainError:
                continue

    # ---- príjem
    def inbound(self):
        w, rnd = self.w, self.rnd
        item = self.item() if rnd.random() < 0.5 else rnd.choice(w.all_items)
        qty = rnd.randint(1, 10)
        doc = f"SP-{uuid.uuid4().hex[:20]}"
        o = self.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc,
                    erp_doc_no=doc[:20], lines=[("1", w.code[item], qty)])
        r = self.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=qty, location_id=rnd.choice(w.locs))
        part = self.do("close_receipt_part", order_id=o["order_id"])["part_id"]
        self.do("ack_receipt_part", part_id=part)
        self.do("putaway", stock_id=r["stock_id"], to_location_id=rnd.choice(w.locs), qty=qty)

    # ---- inventúra lokácie, kde leží horúci artikel (súbeh s vychystávaním)
    def count(self):
        w, rnd = self.w, self.rnd
        item = rnd.choice(w.hot) if w.hot else rnd.choice(w.all_items)
        with self.db.connect() as c:
            loc = c.scalar(f"SELECT MIN(location_id) FROM {S}.stock WHERE item_id = %(i)s AND qty > 0 "
                           "AND location_id IS NOT NULL", {"i": item})
        if loc is None:
            return
        cid = self.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
        with self.db.connect() as c:
            rows = c.all(f"SELECT item_id, SUM(qty) AS q FROM {S}.stock WHERE location_id = %(l)s AND qty > 0 "
                         "GROUP BY item_id", {"l": loc})
        for r in rows:
            q = r.q - 1 if (r.q > 0 and rnd.random() < 0.2) else r.q      # 20 % manko 1 ks
            self.do("count_scan", count_id=cid, location_id=loc, item_id=r.item_id, qty=q)
        self.do("finish_location", count_id=cid, location_id=loc)

    # ---- čítania
    def read(self):
        st, w, rnd = _stats(), self.w, self.rnd
        item, loc = self.item(), rnd.choice(w.locs)

        def q(name, sql, p):
            def go():
                with self.db.connect() as c:
                    return c.all(sql, p)
            try:
                timed(st, name, go)
            except Exception:  # noqa: BLE001 — chyba je už zapísaná
                pass
        q("čítanie:stav artikla", f"SELECT on_hand, allocated, available FROM {S}.item_stock WHERE item_id = %(i)s",
          {"i": item})
        q("čítanie:obsah lokácie", f"SELECT item_id, qty, allocated_qty FROM {S}.stock WHERE location_id = %(l)s "
          "AND qty > 0", {"l": loc})
        top = "TOP 50 " if self.db.dialect == MS else ""
        lim = "" if self.db.dialect == MS else " LIMIT 50"
        q("čítanie:pohyby artikla", f"SELECT {top}id, kind, qty, occurred_at FROM {S}.stock_movement WHERE item_id = %(i)s "
          f"ORDER BY occurred_at DESC{lim}", {"i": item})

    def loop(self, deadline, mix):
        kinds, weights = zip(*mix.items())
        while time.monotonic() < deadline:
            kind = self.rnd.choices(kinds, weights)[0]
            try:
                getattr(self, kind)()
                _stats()["lat"][f"scenár:{kind}"].append(0)
            except (DomainError, Overloaded, DatabaseError):
                pass
            except Exception as e:  # noqa: BLE001 — neočakávaná chyba = nález
                _stats()["err"][f"scenár:{kind}:{type(e).__name__}:{str(e)[:90]}"] += 1


# --------------------------------------------------------------- výstup

def pct(v, p):
    v = sorted(v)
    return v[min(len(v) - 1, int(len(v) * p))] if v else 0


def report(seconds, label):
    lat, err, retry, wait = defaultdict(list), Counter(), Counter(), []
    for st in _all:
        for k, v in st["lat"].items():
            lat[k].extend(v)
        err.update(st["err"])
        retry.update(st["retry"])
        wait.extend(st["wait"])
    print(f"\n=== {label}")
    scen = {k: len(v) for k, v in lat.items() if k.startswith("scenár:")}
    print("dokončené scenáre: " + ", ".join(f"{k[7:]} {n}" for k, n in sorted(scen.items())))
    total = sum(len(v) for k, v in lat.items() if not k.startswith(("scenár:", "čítanie:")))
    print(f"zápisové príkazy: {total} = {total / seconds:.1f}/s")
    print(f"{'príkaz':28s} {'počet':>6s} {'za s':>6s} {'medián':>8s} {'p95':>8s} {'max':>8s}  [ms]")
    for k in sorted(lat, key=lambda k: -len(lat[k])):
        if k.startswith("scenár:"):
            continue
        v = lat[k]
        print(f"{k:28s} {len(v):6d} {len(v) / seconds:6.1f} {statistics.median(v) * 1000:8.1f} "
              f"{pct(v, 0.95) * 1000:8.1f} {max(v) * 1000:8.1f}")
    print(f"čakanie na spojenie: {len(wait)}×, p95 {pct(wait, .95) * 1000:.1f} ms, max {max(wait or [0]) * 1000:.0f} ms, "
          f"nad 100 ms: {sum(1 for x in wait if x > 0.1)}")
    print("opakovania transakcií: " + (", ".join(f"{k} {n}" for k, n in retry.most_common()) or "žiadne"))
    print("chyby: " + ("" if err else "žiadne"))
    for k, n in err.most_common(25):
        print(f"  {n:6d}  {k}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dialect", choices=("pg", "mssql"), default="pg")
    ap.add_argument("--db", default="stowmesh_play")
    ap.add_argument("--workers", type=int, default=20)
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--pool", type=int, default=20)
    ap.add_argument("--pool-timeout", type=float, default=5.0)
    ap.add_argument("--hot", type=float, default=0.3, help="podiel riadkov výdajok na horúce artikle")
    ap.add_argument("--hot-items", type=int, default=20)
    ap.add_argument("--mix", default="outbound=50,inbound=20,count=5,read=25")
    ap.add_argument("--check", action="store_true", help="na konci kontrolór invariantov")
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    if a.db != "stowmesh_play" and not a.db.startswith(("stowmesh_stress", "stowmesh_synth")):
        sys.exit("zapisuje sa iba do stowmesh_play, stowmesh_synth* alebo stowmesh_stress*")
    dialect = PG if a.dialect == "pg" else MS
    base = SERVERS[dialect].with_db(a.db)
    db = Database(dialect, **base.params, pool_size=a.pool, pool_timeout=a.pool_timeout)
    w = Setup(db, a.hot_items)
    mix = {k: float(v) for k, v in (x.split("=") for x in a.mix.split(","))}
    label = (f"{a.dialect} {a.db}: {a.workers} skladníkov, zásobník {a.pool}, {a.seconds:.0f} s, "
             f"horúce {a.hot:.0%} z {a.hot_items} artiklov, mix {a.mix}")
    print(label, flush=True)
    deadline = time.monotonic() + a.seconds
    ts = [threading.Thread(target=Worker(db, w, n, a.hot, random.Random(a.seed * 1000 + n)).loop,
                           args=(deadline, mix)) for n in range(a.workers)]
    t0 = time.monotonic()
    [t.start() for t in ts]
    [t.join() for t in ts]
    elapsed = time.monotonic() - t0
    report(elapsed, label)
    print(f"spojení otvorených zásobníkom: {db.opened}")
    if a.check:
        t = time.monotonic()
        with db.connect() as c:
            found = check(c)
        print(f"kontrolór invariantov ({time.monotonic() - t:.0f} s): {'OK' if not found else found}")
    db.close()


if __name__ == "__main__":
    main()
