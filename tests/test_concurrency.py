"""Súbežnosť (D3): viac skladníkov naraz nad tým istým artiklom — bez deadlocku a bez prerezervovania.
Pevné poradie zámkov: doklad -> riadok -> rezervácia -> zásoba (podľa id, jedným príkazom) -> balík."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

S = "stowmesh"
WORKERS = 8


def _parallel(fn, args):
    errors, results = [], []
    with ThreadPoolExecutor(WORKERS) as pool:
        for f in [pool.submit(fn, a) for a in args]:
            try:
                results.append(f.result())
            except Exception as e:  # noqa: BLE001 — test zbiera všetky chyby
                errors.append(repr(e)[:300])
    return results, errors


def test_parallel_allocate_and_pick_same_item(world):
    w = world
    for loc in (w.a1, w.a2, w.a3):
        w.received_stock("X100", 10, to=loc)                              # 30 ks na troch lokáciách
    orders = [w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("PAR"),
                   erp_doc_no="PAR", lines=[("1", "X100", 1)])["order_id"] for _ in range(40)]

    res, errors = _parallel(lambda oid: w.do("allocate", order_id=oid), orders)
    assert errors == []
    assert sorted(r["status"] for r in res) == ["allocated"] * 30 + ["short"] * 10
    assert w.stock(w.a1, w.x)[1] + w.stock(w.a2, w.x)[1] + w.stock(w.a3, w.x)[1] == 30

    ready = [r["order_id"] for r in res if r["status"] == "allocated"]
    for i, oid in enumerate(ready):
        w.do("release", order_id=oid)
        w.do("open_parcel", order_id=oid, sscc=f"{900000000000000000 + i}")

    def pick_order(oid):
        with w.db.connect() as c:
            aid = c.scalar(f"SELECT id FROM {S}.allocation WHERE order_id = %(o)s", {"o": oid})
            pid = c.scalar(f"SELECT id FROM {S}.parcel WHERE outbound_order_id = %(o)s", {"o": oid})
        return w.do("pick", task_id=w.task(aid), qty=1, parcel_id=pid)

    res, errors = _parallel(pick_order, ready)
    assert errors == []
    assert all(r["order_status"] == "picked" for r in res)
    with w.db.connect() as c:
        on_loc = c.scalar(f"SELECT SUM(qty) FROM {S}.stock WHERE item_id = %(x)s "
                          "AND location_id IN (%(a1)s, %(a2)s, %(a3)s)", {"x": w.x, "a1": w.a1, "a2": w.a2, "a3": w.a3})
    assert on_loc == Decimal(0)


def test_parallel_picks_same_allocation(world):
    """Kontrola #106: 8 skenov po 1 ks naraz na TÚ ISTÚ rezerváciu — žiadny stratený zápis picked_qty."""
    w = world
    w.received_stock("X100", 8, to=w.a1)
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("SAME"),
               erp_doc_no="SAME", lines=[("1", "X100", 8)])["order_id"]
    assert w.do("allocate", order_id=oid)["status"] == "allocated"
    w.do("release", order_id=oid)
    w.do("open_parcel", order_id=oid, sscc="910000000000000000")
    with w.db.connect() as c:
        aid = c.scalar(f"SELECT id FROM {S}.allocation WHERE order_id = %(o)s", {"o": oid})
        pid = c.scalar(f"SELECT id FROM {S}.parcel WHERE outbound_order_id = %(o)s", {"o": oid})

    _, errors = _parallel(lambda _: w.do("pick", task_id=w.task(aid), qty=1, parcel_id=pid), range(8))
    assert errors == []
    with w.db.connect() as c:
        a = c.one(f"SELECT * FROM {S}.allocation WHERE id = %(id)s", {"id": aid})
        line = c.one(f"SELECT * FROM {S}.outbound_line WHERE order_id = %(o)s", {"o": oid})
        order = c.scalar(f"SELECT status FROM {S}.outbound_order WHERE id = %(o)s", {"o": oid})
    assert (a.picked_qty, a.status) == (Decimal(8), "done")
    assert (line.qty_picked, line.qty_allocated) == (Decimal(8), Decimal(0))
    assert order == "picked"
    assert w.stock(w.a1, w.x)[0] == 0
