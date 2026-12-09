"""Nálezy E (docs/decisions.md) — regresné testy pre zmeny Z31–Z38."""
import uuid

import pytest

from stowmesh.domain import DomainError, _insert
from stowmesh.invariants import check

S = "stowmesh"


def _loc(w, code, kind="storage", walk=None):
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        return _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code=code, kind=kind, walk_seq=walk))


def _stock_id(w, loc, item):
    with w.db.connect() as c:
        return c.scalar(f"SELECT id FROM {S}.stock WHERE location_id = %(l)s AND item_id = %(i)s AND qty > 0",
                        {"l": loc, "i": item})


def _tag_id(w, code):
    with w.db.connect() as c:
        return c.scalar(f"SELECT id FROM {S}.location WHERE code = %(c)s", {"c": code})


def _order(w, code, qty):
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("E"),
               erp_doc_no="E", lines=[("1", code, qty)])["order_id"]
    w.do("allocate", order_id=oid)
    return oid


def _start_pick(w, oid, sscc):
    w.do("release", order_id=oid)
    pid = w.do("open_parcel", order_id=oid, sscc=sscc)["parcel_id"]
    with w.db.connect() as c:
        aid = c.scalar(f"SELECT MIN(id) FROM {S}.allocation WHERE order_id = %(o)s AND status = 'open'", {"o": oid})
    return pid, aid


def test_V1_movement_out_and_in_between_entries_requires_recount(world):
    """Z33: rovnaký zostatok neznamená bez pohybu — verzia obsahu sa zmení, artikel sa prepočíta; 10 bez rozdielu."""
    w = world
    loc, other = _loc(w, "V1-01"), _loc(w, "V1-02")
    w.received_stock("Y200", 10, to=loc)
    w.received_stock("Y200", 1, to=other)
    sid, sid_other = _stock_id(w, loc, w.y), _stock_id(w, other, w.y)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=5)          # krabica A: 5
    w.do("putaway", stock_id=sid, to_location_id=other, qty=1)                     # 1 ks z krabice B preč
    w.do("putaway", stock_id=sid_other, to_location_id=loc, qty=1)                 # 1 ks do krabice A
    r = w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=4, mode="add")
    assert r["needs_recount"] is True
    w.do("count_scan", count_id=cid, location_id=loc, item_id=w.y, qty=10, mode="recount")
    res = w.do("finish_location", count_id=cid, location_id=loc)
    assert res["changes"] == [] and w.stock(loc, w.y)[0] == 10


def test_E4_shortage_waiting_for_replan_is_not_written_off_twice(world):
    """E4: druhé kolo vidí snímku bez čakajúceho odpisu -> celkový odpis 7, nie 12."""
    w = world
    loc = _loc(w, "E4-01")
    w.received_stock("X100", 10, to=loc)
    with w.db.connect() as c:
        free_other = c.scalar(f"SELECT COALESCE(SUM(qty - allocated_qty), 0) FROM {S}.stock s JOIN {S}.lot l "
                              "ON l.id = s.lot_id WHERE s.item_id = %(i)s AND s.location_id IS NOT NULL "
                              "AND s.location_id <> %(l)s AND s.hold_code IS NULL "
                              "AND (l.receipt_part_id IS NULL OR l.erp_confirmed_at IS NOT NULL)",
                              {"i": w.x, "l": loc})
    _order(w, "X100", free_other + 8)                                       # 8 z 10 rezervovaných
    assert w.stock(loc, w.x)[1] == 8
    for _ in range(2):
        cid = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
        w.do("count_scan", count_id=cid, location_id=loc, item_id=w.x, qty=3)
        with w.deferred_replans():                                          # odpis ešte čaká (M1)
            w.do("finish_location", count_id=cid, location_id=loc)
    with w.db.connect() as c:
        reqs = c.column(f"SELECT id FROM {S}.replan_request WHERE location_id = %(l)s AND status = 'open'", {"l": loc})
    assert len(reqs) == 1                                                   # druhé kolo: rozdiel 0
    w.do("process_replan", request_id=reqs[0])
    assert w.stock(loc, w.x)[0] == 3


def test_E1_tag_counted_in_two_rounds_single_writeoff(world):
    """E1 (scenár B): nálepka K naskenovaná v kole A, prenesená na B, kde beží iné kolo -> zadanie ostane
    v kole A, jediný rozdiel −2, presun dohľadateľný."""
    w = world
    a, b = _loc(w, "E1-A"), _loc(w, "E1-B")
    (k,) = w.tags(1)
    w.received_stock("Y200", 10, to=a, tag_code=k)
    ca = w.do("create_count", warehouse_id=w.wh, location_ids=[a])["count_id"]
    cb = w.do("create_count", warehouse_id=w.wh, location_ids=[b])["count_id"]
    w.do("count_scan", count_id=ca, location_id=a, tag_code=k, qty=8)
    w.do("count_scan", count_id=cb, location_id=b, tag_code=k, qty=8)           # K nájdená na B
    w.do("finish_location", count_id=cb, location_id=b)
    w.do("finish_location", count_id=ca, location_id=a)
    kid = _tag_id(w, k)
    assert w.stock(kid, w.y)[0] == 8
    with w.db.connect() as c:
        deltas = c.column(f"SELECT delta FROM {S}.stock_difference WHERE location_id = %(k)s", {"k": kid})
        moves = c.all(f"SELECT from_parent_id, to_parent_id FROM {S}.tag_move WHERE tag_id = %(k)s ORDER BY id",
                      {"k": kid})
        parent = c.scalar(f"SELECT parent_id FROM {S}.location WHERE id = %(k)s", {"k": kid})
    assert deltas == [-2]
    assert [(m.from_parent_id, m.to_parent_id) for m in moves][-1] == (a, b) and parent == b


def test_E10_tag_moved_away_does_not_make_location_incomplete(world):
    w = world
    a, m = _loc(w, "E10-A"), _loc(w, "E10-M")
    k1, k2 = w.tags(2)
    w.received_stock("Y200", 4, to=a, tag_code=k1)
    w.received_stock("Y200", 6, to=a, tag_code=k2)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[a])["count_id"]
    w.do("count_scan", count_id=cid, location_id=a, tag_code=k1, qty=4)          # prvý sken: K1 aj K2 evidované
    w.do("tag_move", tag_code=k2, to_location_id=m)                              # K2 riadne odnesená
    res = w.do("finish_location", count_id=cid, location_id=a)
    assert res["status"] == "done"
    with w.db.connect() as c:
        assert c.scalar(f"SELECT status FROM {S}.count_location WHERE location_id = %(k)s",
                        {"k": _tag_id(w, k2)}) == "cancelled"


def test_E8_E9_receipt_parts_release_exactly_confirmed(world):
    """6 + 4 na jeden riadok v dvoch častiach, časť presunutá do nálepky; prvé potvrdenie dvakrát -> rezervovateľných
    presne 6; s QC na príjemke -> nič (potvrdenie ERP neuvoľní kontrolu kvality)."""
    w = world
    loc = _loc(w, "E8-01")
    (k,) = w.tags(1)
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("E8"),
             erp_doc_no="E8", lines=[("1", "X100", 10)])
    lid = o["lines"][0]["line_id"]
    r1 = w.do("receive", inbound_line_id=lid, qty=6, location_id=w.dock)
    p1 = w.do("close_receipt_part", order_id=o["order_id"])["part_id"]
    r2 = w.do("receive", inbound_line_id=lid, qty=4, location_id=w.dock)
    assert r2["part_id"] != p1 and r2["lot_id"] != r1["lot_id"]
    w.do("putaway", stock_id=r1["stock_id"], to_location_id=loc, qty=6)
    w.do("putaway", stock_id=r2["stock_id"], to_location_id=loc, qty=4)
    s1 = _stock_id(w, loc, w.x)
    w.do("putaway", stock_id=s1, qty=2, tag_code=k)                               # časť prvej dávky do nálepky
    w.do("ack_receipt_part", part_id=p1)
    w.do("ack_receipt_part", part_id=p1)
    with w.db.connect() as c:
        avail = c.scalar(f"SELECT COALESCE(SUM(s.qty - s.allocated_qty), 0) FROM {S}.stock s JOIN {S}.lot l "
                         "ON l.id = s.lot_id JOIN {S}.location_effective le ON le.id = s.location_id "
                         "WHERE le.effective_id = %(loc)s AND s.hold_code IS NULL "
                         "AND (l.receipt_part_id IS NULL OR l.erp_confirmed_at IS NOT NULL)".replace("{S}", S),
                         {"loc": loc})
    assert avail == 6
    with pytest.raises(DomainError) as e:                                         # E9: rejected -> resend
        w.do("reject_receipt_part", part_id=p1, reason="x")
    assert e.value.code == "bad_transition"


def test_E9_correct_receipt_goes_to_next_part(world):
    w = world
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("E9"),
             erp_doc_no="E9", lines=[("1", "Y200", 90)])
    lid = o["lines"][0]["line_id"]
    r = w.do("receive", inbound_line_id=lid, qty=100, location_id=w.dock)
    p1 = w.do("close_receipt_part", order_id=o["order_id"])["part_id"]
    c2 = w.do("correct_receipt", stock_id=r["stock_id"], qty=10, reason="preklep")
    assert c2["part_id"] != p1 and c2["qty_received"] == "90"
    p2 = w.do("close_receipt_part", order_id=o["order_id"])["part_id"]
    with w.db.connect() as c:
        import json
        body = [b for b in map(json.loads, c.column(
            f"SELECT payload FROM {S}.outbox_message WHERE aggregate_kind = 'inbound_order' "
            "AND aggregate_id = %(o)s AND message_type = 'receipt.progress'", {"o": o["order_id"]}))
            if b["part_id"] == p2][0]
    assert body["lines"] == [{"erp_line_id": "1", "erp_item_code": "Y200", "qty": "-10"}]
    w.do("reject_receipt_part", part_id=p2, reason="chýba cena")
    assert w.do("resend_receipt_part", ctx=w.clerk_ctx, part_id=p2)["status"] == "queued"
    res = w.do("close_receipt", order_id=o["order_id"])
    assert res["status"] == "closed" and res["discrepancies"] == 0
    with pytest.raises(DomainError):
        w.do("correct_receipt", stock_id=r["stock_id"], qty=1, reason="neskoro")   # po uzavretí už iba inventúra


def test_E2_tag_moved_to_quarantine_replans_reservation(world):
    w = world
    a, q = _loc(w, "E2-A"), _loc(w, "E2-Q", kind="quarantine")
    alt = _loc(w, "E2-ALT")
    (k,) = w.tags(1)
    w.received_stock("Y200", 3, to=a, tag_code=k)
    with w.db.connect() as c:
        free_other = c.scalar(f"SELECT COALESCE(SUM(qty - allocated_qty), 0) FROM {S}.stock s JOIN {S}.lot l "
                              "ON l.id = s.lot_id JOIN {S}.location_effective le ON le.id = s.location_id "
                              "WHERE s.item_id = %(i)s AND le.effective_kind IN ('storage', 'pick') "
                              "AND s.hold_code IS NULL AND (l.receipt_part_id IS NULL OR l.erp_confirmed_at IS NOT NULL)"
                              .replace("{S}", S), {"i": w.y})
    oid = _order(w, "Y200", free_other)                                          # rezervuje všetko vrátane K
    kid = _tag_id(w, k)
    assert w.stock(kid, w.y)[1] == 3
    w.received_stock("Y200", 3, to=alt)                                           # náhrada inde
    r = w.do("tag_move", tag_code=k, to_location_id=q)
    assert r["replans"]
    for rid in r["replans"]:
        w.do("process_replan", request_id=rid)
    assert w.stock(kid, w.y)[1] == 0 and w.stock(alt, w.y)[1] == 3
    with w.db.connect() as c:
        assert c.scalar(f"SELECT status FROM {S}.outbound_order WHERE id = %(o)s", {"o": oid}) == "allocated"


def test_E3_scan_of_empty_tag_with_goods_is_a_signal(world):
    w = world
    a = _loc(w, "E3-A")
    k1, k2 = w.tags(2)
    w.received_stock("X100", 3, to=a, tag_code=k1)
    w.received_stock("X100", 3, to=a, tag_code=k2)
    with w.db.connect() as c:
        free_other = c.scalar(f"SELECT COALESCE(SUM(qty - allocated_qty), 0) FROM {S}.stock s JOIN {S}.lot l "
                              "ON l.id = s.lot_id JOIN {S}.location_effective le ON le.id = s.location_id "
                              "WHERE s.item_id = %(i)s AND le.effective_kind IN ('storage', 'pick') "
                              "AND le.effective_id <> %(a)s AND s.hold_code IS NULL "
                              "AND (l.receipt_part_id IS NULL OR l.erp_confirmed_at IS NOT NULL)".replace("{S}", S),
                              {"i": w.x, "a": a})
    oid = _order(w, "X100", free_other + 3)
    pid, _ = _start_pick(w, oid, "940000000000000003")
    with w.db.connect() as c:
        aid = c.scalar(f"SELECT a.id FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
                       "WHERE a.order_id = %(o)s AND s.location_id = %(k)s AND a.status = 'open'",
                       {"o": oid, "k": _tag_id(w, k1)})
    w.do("pick", task_id=w.task(aid), qty=3, parcel_id=pid, tag_code=k1)             # K1 v systéme prázdna
    with pytest.raises(DomainError) as e:
        w.do("pick", task_id=w.task(aid), qty=1, parcel_id=pid, tag_code=k1)
    assert e.value.code in ("empty_tag", "over_pick")
    with w.db.connect() as c:
        if e.value.code == "empty_tag":
            assert c.scalar(f"SELECT COUNT(*) FROM {S}.stock_signal WHERE kind = 'inactive_tag_scan'") >= 1


def test_Z31_swap_within_location_does_not_lock_foreign_order(world):
    """Skladník A berie z nálepky, ktorú má rezervovanú výdajka B (tá istá lokácia regálu) -> výmena rezervácií;
    B pokračuje bez zmeny (ide na tú istú lokáciu)."""
    w = world
    loc = _loc(w, "SW-01")
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.item SET tag_tracked = %(t)s WHERE id = %(i)s", {"t": True, "i": w.y})
    k1, k2 = w.tags(2)
    w.set("tags_enabled", 1)
    try:
        w.received_stock("Y200", 2, to=loc, tag_code=k1)
        w.received_stock("Y200", 2, to=loc, tag_code=k2)
        with w.db.connect() as c:
            free_other = c.scalar(f"SELECT COALESCE(SUM(qty - allocated_qty), 0) FROM {S}.stock s JOIN {S}.lot l "
                                  "ON l.id = s.lot_id JOIN {S}.location_effective le ON le.id = s.location_id "
                                  "WHERE s.item_id = %(i)s AND le.effective_kind IN ('storage', 'pick') "
                                  "AND le.effective_id <> %(a)s AND s.hold_code IS NULL "
                                  "AND (l.receipt_part_id IS NULL OR l.erp_confirmed_at IS NOT NULL)"
                                  .replace("{S}", S), {"i": w.y, "a": loc})
        filler = _order(w, "Y200", free_other) if free_other else None           # ostatná zásoba Y obsadená
        oa, ob = _order(w, "Y200", 2), _order(w, "Y200", 2)
        pa, aa = _start_pick(w, oa, "950000000000000001")
        pb, ab = _start_pick(w, ob, "950000000000000002")
        with w.db.connect() as c:
            tag_a = c.scalar(f"SELECT l.code FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
                             f"JOIN {S}.location l ON l.id = s.location_id WHERE a.id = %(a)s", {"a": aa})
        other_tag = k2 if tag_a == k1 else k1
        with pytest.raises(DomainError) as e:
            w.do("pick", task_id=w.task(aa), qty=1, parcel_id=pa)                  # bez nálepky (Vrstva 1)
        assert e.value.code == "tag_required"
        r = w.do("pick", task_id=w.task(aa), qty=2, parcel_id=pa, tag_code=other_tag)
        assert r["order_status"] == "picked"
        with w.db.connect() as c:
            b_open = c.all(f"SELECT a.id, l.code FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
                           f"JOIN {S}.location l ON l.id = s.location_id WHERE a.order_id = %(o)s "
                           "AND a.status = 'open'", {"o": ob})
        assert [x.code for x in b_open] == [tag_a]                               # B dostala pôvodnú nálepku A
        r = w.do("pick", task_id=w.task(b_open[0].id), qty=2, parcel_id=pb, tag_code=tag_a)
        assert r["order_status"] == "picked"
        with w.db.connect() as c:
            assert check(c) == {}
    finally:
        w.set("tags_enabled", 0)
        with w.db.begin() as c:
            c.execute(f"UPDATE {S}.item SET tag_tracked = %(t)s WHERE id = %(i)s", {"t": False, "i": w.y})


def test_Z17_Z38_pick_from_location_reserved_by_other_replans_and_repeats(world):
    """Z17 + Z38 (E5): krok narazí na cudziu rezerváciu na inej lokácii -> pending_replan (nekonečný výsledok);
    po preplánovaní to isté ID kroku vychystá."""
    w = world
    l1, l2, l3 = _loc(w, "Z17-1"), _loc(w, "Z17-2"), _loc(w, "Z17-3")
    w.received_stock("X100", 1, to=l1)
    w.received_stock("X100", 1, to=l2)
    w.received_stock("X100", 1, to=l3)
    with w.db.connect() as c:
        free_other = c.scalar(f"SELECT COALESCE(SUM(qty - allocated_qty), 0) FROM {S}.stock s JOIN {S}.lot l "
                              "ON l.id = s.lot_id JOIN {S}.location_effective le ON le.id = s.location_id "
                              "WHERE s.item_id = %(i)s AND le.effective_kind IN ('storage', 'pick') "
                              "AND le.effective_id NOT IN (%(a)s, %(b)s, %(c)s) AND s.hold_code IS NULL "
                              "AND (l.receipt_part_id IS NULL OR l.erp_confirmed_at IS NOT NULL)".replace("{S}", S),
                              {"i": w.x, "a": l1, "b": l2, "c": l3})
    if free_other:
        _order(w, "X100", free_other)
    oa, ob = _order(w, "X100", 1), _order(w, "X100", 1)                          # A má l1, B má l2; l3 voľná
    with w.db.connect() as c:
        locs = {o: c.scalar(f"SELECT s.location_id FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
                            "WHERE a.order_id = %(o)s AND a.status = 'open'", {"o": o}) for o in (oa, ob)}
    pa, aa = _start_pick(w, oa, "960000000000000001")
    step = uuid.uuid4()
    r = w.step("pick", step, task_id=w.task(aa), qty=1, parcel_id=pa, location_id=locs[ob])
    assert r["status"] == "pending_replan"
    with w.db.connect() as c:
        assert not c.scalar(f"SELECT final FROM {S}.client_command WHERE client_step_id = %(s)s", {"s": step})
    for rid in r["replan_ids"]:
        w.do("process_replan", request_id=rid)
    r2 = w.step("pick", step, task_id=w.task(aa), qty=1, parcel_id=pa, location_id=locs[ob])
    assert r2["order_status"] == "picked" and "replayed" not in r2
    assert w.step("pick", step, task_id=w.task(aa), qty=1, parcel_id=pa, location_id=locs[ob])["replayed"] is True
    with w.db.connect() as c:
        b_loc = c.scalar(f"SELECT s.location_id FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
                         "WHERE a.order_id = %(o)s AND a.status = 'open'", {"o": ob})
        assert check(c) == {}
    assert b_loc not in (locs[ob],)                                              # B preplánovaná inam


def test_R1_short_is_recorded_and_order_completes(world):
    """Z36: „Nenašiel som“, inde nič -> nedodané sa zapíše a výdajka sa ukončí s jedným potvrdením."""
    w = world
    loc = _loc(w, "R1S-01")
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        z = _insert(c, "item", dict(owner_id=owner, sku="Z-300", name="Zriedkavý Z"))
        _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code="Z300", item_id=z),
                returning=False)
    w.received_stock("Z300", 2, to=loc)
    w.received_stock("Y200", 1, to=loc)
    oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("R1"),
               erp_doc_no="R1", lines=[("1", "Z300", 2), ("2", "Y200", 1)])["order_id"]
    assert w.do("allocate", order_id=oid)["status"] == "allocated"
    pid, _ = _start_pick(w, oid, "970000000000000001")
    with w.db.connect() as c:
        az = c.scalar(f"SELECT id FROM {S}.allocation WHERE order_id = %(o)s AND item_id = %(i)s", {"o": oid, "i": z})
        ay = c.scalar(f"SELECT id FROM {S}.allocation WHERE order_id = %(o)s AND item_id = %(i)s", {"o": oid, "i": w.y})
    r = w.do("pick_short", task_id=w.task(az))
    assert r["short"] == "2" and r["order_status"] == "picking"
    res = w.do("pick", task_id=w.task(ay), qty=1, parcel_id=pid)
    assert res["order_status"] == "picked"
    with w.db.connect() as c:
        import json
        body = json.loads(c.scalar(f"SELECT payload FROM {S}.outbox_message WHERE aggregate_kind = 'outbound_order' "
                                   "AND aggregate_id = %(o)s AND message_type = 'pick.confirmed'", {"o": oid}))
        assert [(ln["picked"], ln["short"]) for ln in body["lines"]] == [("0", "2"), ("1", "0")]
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.stock_check WHERE location_id = %(l)s AND item_id = %(i)s "
                        "AND status = 'open' AND reason = 'not_found'", {"l": loc, "i": z}) == 1
    assert w.stock(loc, z)[0] == 2                                                # nič sa neodpísalo
