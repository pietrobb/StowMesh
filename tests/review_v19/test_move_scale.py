"""Review v19 — the move list at the size of warehouse A with many workers at once: 20 workers open the ramp at the same
time (the home tile and the Move screen of 40 scanners do it all day). Every GET reserves the suggested empty places
(putaway_reserve) and commits; the answers must all be 200, the reservations consistent, and each read within 2 s."""
import random
import threading
import time

import pytest

from stowmesh.ddl import install
from stowmesh.domain import _insert
from tests.conftest import DIALECTS
from tests.dbs import fresh_db
from tests.test_putaway_scale import Site, _bulk

S = "stowmesh"
WORKERS = 20


@pytest.fixture(scope="module", params=DIALECTS)
def db(request):
    d = fresh_db(request.param, db="sm_v19_move_scale")
    install(d)
    yield d
    d.close()


def test_V19_twenty_workers_open_the_ramp_at_once(db):
    first = Site(db, 1)
    sites = [first] + [Site.__new__(Site) for _ in range(WORKERS - 1)]
    rnd = random.Random(1)
    with db.begin() as c:
        codes = [f"H{h}-{a:02d}-{r:02d}-{lv}" for h in range(1, 5) for a in range(1, 36) for r in range(1, 21)
                 for lv in range(1, 6)]
        loc = first.places(c, codes)
        ramp = first.places(c, ["RAMPA"], kind="receiving")["RAMPA"]
        items, lots = first.items(c, 13000)
        shelf = list(codes)
        rnd.shuffle(shelf)
        home = {items[i]: loc[shelf[i]] for i in range(10400)}
        first.stock(c, lots, list(home.items()))
        _bulk(c, "putaway_full", ("location_id", "item_id", "warehouse_id", "qty_at_mark", "marked_by"),
              [(home[items[i]], items[i], first.wh, 5, first.uid) for i in range(1000)])
        first.stock(c, lots, [(items[i], ramp) for i in range(2000)])
    # more workers of the same warehouse, each on his own scanner
    from fastapi.testclient import TestClient
    from stowmesh.api import create_app
    from stowmesh.api.auth import issue_token, register_device, set_pin
    for n, s in enumerate(sites[1:], start=2):
        with db.begin() as c:
            uid = _insert(c, "app_user", dict(login=f"w{n}", display_name=f"W{n}"))
            _insert(c, "user_role", dict(user_id=uid, role="receiver"), returning=False)
        register_device(db, f"RF-{n:02d}")
        set_pin(db, f"w{n}", "123456")
        s.db, s.wh, s.client = db, first.wh, TestClient(create_app(db))
        token = s.client.post("/v1/auth/login", json={"login": f"w{n}", "pin": "123456"},
                              headers={"Authorization": f"Bearer {issue_token(db, f'RF-{n:02d}')}"}).json()["token"]
        s.h = {"Authorization": f"Bearer {token}"}
    results, barrier = [], threading.Barrier(WORKERS)

    def worker(s):
        barrier.wait()
        t = time.perf_counter()
        r = s.client.get("/v1/work/putaway", headers=s.h, params={"warehouse_id": first.wh})
        results.append((r.status_code, time.perf_counter() - t, r.text[:200] if r.status_code != 200 else ""))

    threads = [threading.Thread(target=worker, args=(s,)) for s in sites]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    bad = [r for r in results if r[0] != 200]
    slow = sorted(r[1] for r in results)
    print(f"\n{db.dialect}: {WORKERS} parallel GET /work/putaway: max {slow[-1]:.2f} s, median {slow[len(slow) // 2]:.2f} s,"
          f" errors {len(bad)}")
    assert not bad, bad[:3]
    with db.connect() as c:
        held = c.all(f"SELECT location_id, item_id FROM {S}.putaway_reserve")
    assert len({h.location_id for h in held}) == len(held) and len({h.item_id for h in held}) == len(held)
    assert slow[-1] < 2.0, f"the slowest of {WORKERS} parallel reads took {slow[-1]:.2f} s"
