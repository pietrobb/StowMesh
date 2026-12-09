"""Súbežnosť (Z17, Z25, Z31): krížové vychystanie, výmena nálepiek a preplánovanie počas vychystávania.
Chyba = deadlock, ktorý neprešiel opakovaním (Z14), alebo nález kontrolóra invariantov."""
import os
import threading
import uuid

from stowmesh.domain import _insert
from stowmesh.invariants import check

S = "stowmesh"
ROUNDS = int(os.environ.get("STOWMESH_ROUNDS", 25))   # v noci 150: set STOWMESH_ROUNDS=150


def _locs(w, prefix, n):
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        return [_insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code=f"{prefix}-{i}", kind="storage"))
                for i in range(n)]


def _item(w, sku):
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        item = _insert(c, "item", dict(owner_id=owner, sku=sku, name=sku, tag_tracked=True))
        _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code=sku.replace("-", ""),
                                        item_id=item), returning=False)
    return item, sku.replace("-", "")


def _ready(w, code, qty, sscc):
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("CC"),
               erp_doc_no="CC", lines=[("1", code, qty)])["order_id"]
    assert w.do("allocate", order_id=oid)["status"] == "allocated"
    w.do("release", order_id=oid)
    pid = w.do("open_parcel", order_id=oid, sscc=sscc)["parcel_id"]
    with w.db.connect() as c:
        a = c.one(f"SELECT a.id, s.location_id FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
                  "WHERE a.order_id = %(o)s AND a.status = 'open'", {"o": oid})
    return oid, pid, a.id, a.location_id


def _parallel(*fns):
    errors, results = [], [None] * len(fns)
    barrier = threading.Barrier(len(fns))

    def go(i, fn):
        barrier.wait()
        try:
            results[i] = fn()
        except Exception as e:  # noqa: BLE001
            errors.append(repr(e)[:300])
    ts = [threading.Thread(target=go, args=(i, f)) for i, f in enumerate(fns)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    return results, errors


def test_crossed_picks_between_locations_replan_without_deadlock(world):
    """Z17/Z25: A berie z lokácie B a B z lokácie A naraz -> obe čakajú na preplánovanie, nikto nezamyká cudziu
    výdajku; po preplánovaní tie isté ID krokov vychystajú."""
    w = world
    for r in range(ROUNDS):
        item, code = _item(w, f"CR-{r}")
        l1, l2, l3, l4 = _locs(w, f"CR{r}", 4)
        for loc in (l1, l2):
            w.received_stock(code, 1, to=loc)
        oa, pa, aa, la = _ready(w, code, 1, f"98{r:04d}{1:012d}")
        ob, pb, ab, lb = _ready(w, code, 1, f"98{r:04d}{2:012d}")
        for loc in (l3, l4):
            w.received_stock(code, 1, to=loc)
        sa, sb = uuid.uuid4(), uuid.uuid4()
        res, errors = _parallel(
            lambda: w.step("pick", sa, task_id=w.task(aa), qty=1, parcel_id=pa, location_id=lb),
            lambda: w.step("pick", sb, task_id=w.task(ab), qty=1, parcel_id=pb, location_id=la))
        assert errors == [], errors
        ids = [rid for x in res if x.get("status") == "pending_replan" for rid in x["replan_ids"]]
        _, errors = _parallel(*[(lambda rid=rid: w.do("process_replan", request_id=rid)) for rid in ids])
        assert errors == [], errors
        for step, alloc, parcel, loc in ((sa, aa, pa, lb), (sb, ab, pb, la)):
            with w.db.connect() as c:
                st = c.scalar(f"SELECT status FROM {S}.outbound_order WHERE id = (SELECT order_id FROM "
                              f"{S}.allocation WHERE id = %(a)s)", {"a": alloc})
            if st != "picked":
                out = w.step("pick", step, task_id=w.task(alloc), qty=1, parcel_id=parcel, location_id=loc)
                if out.get("status") == "pending_replan":          # krok stihol aj druhý — zopakuje sa po preplánovaní
                    for rid in out["replan_ids"]:
                        w.do("process_replan", request_id=rid)
                    out = w.step("pick", step, task_id=w.task(alloc), qty=1, parcel_id=parcel, location_id=loc)
        with w.db.connect() as c:
            sts = c.column(f"SELECT status FROM {S}.outbound_order WHERE id IN (%(a)s, %(b)s)", {"a": oa, "b": ob})
        assert sts == ["picked", "picked"], (r, sts)
    with w.db.connect() as c:
        assert check(c) == {}


def test_concurrent_tag_swaps_same_location(world):
    """Z31: dvaja skladníci naraz berú každý z nálepky, ktorú má rezervovanú ten druhý -> výmena rezervácií
    zamyká iba rezervácie a zásobu v poradí id; bez deadlocku, obe výdajky vychystané."""
    w = world
    w.set("tags_enabled", 1)
    try:
        for r in range(ROUNDS):
            item, code = _item(w, f"SW-{r}")
            (loc,) = _locs(w, f"SWC{r}", 1)
            k1, k2 = w.tags(2)
            w.received_stock(code, 1, to=loc, tag_code=k1)
            w.received_stock(code, 1, to=loc, tag_code=k2)
            oa, pa, aa, ta = _ready(w, code, 1, f"97{r:04d}{1:012d}")
            ob, pb, ab, tb = _ready(w, code, 1, f"97{r:04d}{2:012d}")
            with w.db.connect() as c:
                codes = {lid: c.scalar(f"SELECT code FROM {S}.location WHERE id = %(l)s", {"l": lid}) for lid in (ta, tb)}
            res, errors = _parallel(
                lambda: w.do("pick", task_id=w.task(aa), qty=1, parcel_id=pa, tag_code=codes[tb]),
                lambda: w.do("pick", task_id=w.task(ab), qty=1, parcel_id=pb, tag_code=codes[ta]))
            assert errors == [], errors
            with w.db.connect() as c:
                sts = c.column(f"SELECT status FROM {S}.outbound_order WHERE id IN (%(a)s, %(b)s)", {"a": oa, "b": ob})
            assert sts == ["picked", "picked"], (r, sts, res)
        with w.db.connect() as c:
            assert check(c) == {}
    finally:
        w.set("tags_enabled", 0)


def test_count_shortage_replan_while_picking(world):
    """Z25 (N2): preplánovanie manka beží súbežne so skenom vychystania tej istej zásoby — bez deadlocku a bez
    dvojitého odpisu; kontrolór je čistý."""
    w = world
    for r in range(ROUNDS):
        item, code = _item(w, f"SH-{r}")
        loc, spare = _locs(w, f"SHC{r}", 2)
        w.received_stock(code, 4, to=loc)
        oa, pa, aa, _ = _ready(w, code, 2, f"96{r:04d}{1:012d}")
        ob, pb, ab, _ = _ready(w, code, 2, f"96{r:04d}{2:012d}")
        w.received_stock(code, 2, to=spare)
        cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
        w.do("count_scan", count_id=cid, location_id=loc, item_id=item, qty=2)       # 2 chýbajú, všetko rezervované
        with w.deferred_replans():                                  # súbeh sa robí na ručnom process_replan (M1)
            w.do("finish_location", count_id=cid, location_id=loc)
        with w.db.connect() as c:
            rid = c.scalar(f"SELECT id FROM {S}.replan_request WHERE location_id = %(l)s AND status = 'open'",
                           {"l": loc})
        res, errors = _parallel(lambda: w.do("process_replan", request_id=rid),
                                lambda: w.do("pick", task_id=w.task(aa), qty=1, parcel_id=pa))
        ok_errors = [e for e in errors if "over_pick" not in e and "bad_state" not in e]
        assert ok_errors == [], ok_errors
        with w.db.connect() as c:
            total = c.scalar(f"SELECT COALESCE(SUM(qty), 0) FROM {S}.stock WHERE item_id = %(i)s "
                             "AND location_id = %(l)s", {"i": item, "l": loc})
            picked = c.scalar(f"SELECT COALESCE(SUM(qty), 0) FROM {S}.stock WHERE item_id = %(i)s "
                              "AND parcel_id IN (%(a)s, %(b)s)", {"i": item, "a": pa, "b": pb})
        assert total + picked == 2, (r, total, picked)                               # fyzicky boli 2
    with w.db.connect() as c:
        assert check(c) == {}
