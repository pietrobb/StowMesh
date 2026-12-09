"""Výdaj bez dokladu z ERP (Z63, docs/behaviour.md 3.9): dôvod, voľná a blokovaná zásoba, rezervovaná nie, všetko alebo
nič, správa stock.issued, vlastník bez ERP, vypínač, rola, opakovanie kroku."""
import json
import uuid
from datetime import date
from decimal import Decimal

import pytest

from stowmesh.domain import Ctx, DomainError, _insert, run

S = "stowmesh"


@pytest.fixture(scope="module")
def iss(world):
    w = world
    w.do("upsert_issue_reason", ctx=w.clerk_ctx, code="damaged", name="Poškodené / likvidácia")
    w.do("upsert_issue_reason", ctx=w.clerk_ctx, code="SAMPLE", name="Vzorka")
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})

        def loc(code, kind="storage"):
            return _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code=code, kind=kind))

        w.b = {n: loc(f"B-{n:02d}") for n in range(1, 9)}
        w.cart = loc("VOZIK-1", "cart")
        w.own = _insert(c, "owner", dict(code="VYBAVENIE", name="Vybavenie dielne"))
        w.drill = _insert(c, "item", dict(owner_id=w.own, sku="VRTACKA", name="Vŕtačka"))
    w.mig = 0
    return w


def put(w, loc, item, qty, best_before=None):
    w.mig += 1
    return w.do("opening", ctx=w.boss_ctx, location_id=loc, item_id=item, qty=qty, migration_id=w.mig,
                best_before=best_before)


def issue(w, lines, ctx=None, **kw):
    return w.do("issue_stock", ctx=ctx or w.boss_ctx, warehouse_id=w.wh, reason=kw.pop("reason", "SAMPLE"),
                issue_lines=lines, **kw)


def messages(w, issue_id):
    with w.db.connect() as c:
        rows = c.all(f"SELECT message_type, payload FROM {S}.outbox_message WHERE aggregate_kind = 'stock_issue' "
                     "AND aggregate_id = %(i)s ORDER BY id", {"i": issue_id})
    return [(r.message_type, json.loads(r.payload) if isinstance(r.payload, str) else r.payload) for r in rows]


def movements(w, issue_id):
    with w.db.connect() as c:
        return [(r.kind, r.from_location_id, r.lot_id, r.qty, r.from_hold, r.reason_code) for r in c.all(
            f"SELECT * FROM {S}.stock_movement WHERE issue_id = %(i)s ORDER BY id", {"i": issue_id})]


def test_reason_codes(iss):
    w = iss
    assert w.do("upsert_issue_reason", ctx=w.clerk_ctx, code=" sample ", name="Vzorka pre zákazníka") == {
        "code": "SAMPLE", "created": False}
    with pytest.raises(DomainError) as e:
        w.do("upsert_issue_reason", ctx=w.clerk_ctx, code="", name="x")
    assert e.value.code == "bad_reason"


def test_issue_oldest_lot_first_and_message(iss):
    w = iss
    late = put(w, w.b[1], w.x, 3, best_before=date(2031, 1, 1))
    early = put(w, w.b[1], w.x, 2, best_before=date(2030, 1, 1))
    ylot = put(w, w.b[2], w.y, 4)["lot_id"]
    r = issue(w, [{"location_id": w.b[1], "item_id": w.x, "qty": 3}, {"location_id": w.b[2], "item_id": w.y, "qty": 1},
                  {"location_id": w.b[1], "item_id": w.x, "qty": "1"}], recipient=" Autoservis Novák ", note="výstava")
    assert r["issue_no"] == f"VY{r['issue_id']}" and r["erp_system_id"] == w.erp
    assert [(ln["location_id"], ln["item_id"], ln["qty"]) for ln in r["lines"]] == [(w.b[1], w.x, "4"),
                                                                                     (w.b[2], w.y, "1")]
    assert w.stock(w.b[1], w.x) == (1, 0) and w.stock(w.b[2], w.y) == (3, 0)
    assert movements(w, r["issue_id"]) == [("issue", w.b[1], early["lot_id"], 2, None, "SAMPLE"),
                                           ("issue", w.b[1], late["lot_id"], 2, None, "SAMPLE"),
                                           ("issue", w.b[2], ylot, 1, None, "SAMPLE")]
    [(kind, body)] = messages(w, r["issue_id"])
    assert kind == "stock.issued"
    assert body["erp_doc_no"] == r["issue_no"] and body["warehouse"] == "W1"
    assert body["reason"] == {"code": "SAMPLE", "name": "Vzorka pre zákazníka"}
    assert body["recipient"] == "Autoservis Novák" and body["note"] == "výstava"
    assert body["lines"] == [{"erp_item_code": "X100", "qty": "4"}, {"erp_item_code": "Y200", "qty": "1"}]
    assert body["stock_effect"] == [{"erp_item_code": "X100", "qty": "-4"}, {"erp_item_code": "Y200", "qty": "-1"}]
    assert "item_id" not in json.dumps(body)


def test_reserved_stock_is_not_issued(iss):
    w = iss
    put(w, w.a3, w.y, 5, best_before=date(2029, 1, 1))          # FEFO: rezervácia vezme práve túto dávku
    doc = w.next_doc("OBJ")
    o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "Y200", 3)])
    w.do("allocate", order_id=o["order_id"])
    reserved = w.stock(w.a3, w.y)[1]
    free = w.stock(w.a3, w.y)[0] - reserved
    assert (reserved, free) == (3, 2)
    with pytest.raises(DomainError) as e:
        issue(w, [{"location_id": w.a3, "item_id": w.y, "qty": free + 1}])
    assert e.value.code == "insufficient_stock"
    assert Decimal(e.value.data["available"]) == free and Decimal(e.value.data["allocated"]) == reserved
    issue(w, [{"location_id": w.a3, "item_id": w.y, "qty": free}])
    assert w.stock(w.a3, w.y) == (reserved, reserved)
    w.do("cancel_order", ctx=w.boss_ctx, order_id=o["order_id"], reason="koniec testu")


def test_held_stock_only_explicitly(iss):
    w = iss
    held = w.received_stock("X100", 2, to=w.b[3], hold="QC")
    assert held
    with pytest.raises(DomainError) as e:
        issue(w, [{"location_id": w.b[3], "item_id": w.x, "qty": 1}], reason="DAMAGED")
    assert e.value.code == "insufficient_stock"
    r = issue(w, [{"location_id": w.b[3], "item_id": w.x, "qty": 2, "hold": "qc"}], reason="DAMAGED")
    assert [(m[0], m[3], m[4]) for m in movements(w, r["issue_id"])] == [("issue", 2, "QC")]
    assert w.stock(w.b[3], w.x) == (0, 0)


def test_unconfirmed_receipt_is_not_issued(iss):
    w = iss
    before = w.stock(w.dock, w.y)[0]
    w.received_stock("Y200", 2, confirm=False)
    with pytest.raises(DomainError) as e:
        issue(w, [{"location_id": w.dock, "item_id": w.y, "qty": before + 1}])
    assert e.value.code == "insufficient_stock"


def test_all_or_nothing(iss):
    w = iss
    put(w, w.b[4], w.x, 2)
    with pytest.raises(DomainError) as e:
        issue(w, [{"location_id": w.b[4], "item_id": w.x, "qty": 2}, {"location_id": w.b[5], "item_id": w.y, "qty": 1}])
    assert e.value.code == "insufficient_stock" and e.value.data["location_id"] == w.b[5]
    assert w.stock(w.b[4], w.x) == (2, 0)
    with w.db.connect() as c:
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.stock_movement WHERE from_location_id = %(l)s AND kind = 'issue'",
                        {"l": w.b[4]}) == 0


@pytest.mark.parametrize("lines, code", [
    ([], "lines_required"),
    ([{"location_id": 0, "item_id": 1, "qty": 1}], "not_found"),
    ([{"item_id": 1, "qty": 1}], "bad_line"),
    ([{"location_id": 1, "item_id": 1, "qty": "0"}], "bad_qty"),
])
def test_bad_lines(iss, lines, code):
    w = iss
    with pytest.raises(DomainError) as e:
        issue(w, lines)
    assert e.value.code == code


def test_rules(iss):
    w = iss
    put(w, w.b[6], w.x, 3)
    one = [{"location_id": w.b[6], "item_id": w.x, "qty": 1}]
    for kw, code in ((dict(reason=""), "reason_required"), (dict(reason="OPRAVA"), "bad_reason")):
        with pytest.raises(DomainError) as e:
            issue(w, one, **kw)
        assert e.value.code == code
    with pytest.raises(DomainError) as e:                       # skladník bez roly vedúci / kancelária
        issue(w, one, ctx=w.ctx)
    assert e.value.code == "forbidden"
    with pytest.raises(DomainError) as e:                       # vozík = rozpracované vychystanie
        issue(w, [{"location_id": w.cart, "item_id": w.x, "qty": 1}])
    assert e.value.code == "bad_location"
    w.set("issue_unannounced", 0)
    try:
        with pytest.raises(DomainError) as e:
            issue(w, one)
        assert e.value.code == "issues_disabled"
    finally:
        w.set("issue_unannounced", 1)
    assert w.stock(w.b[6], w.x) == (3, 0)


def test_local_equipment_sends_nothing_and_owners_do_not_mix(iss):
    w = iss
    put(w, w.b[7], w.drill, 2)
    put(w, w.b[7], w.x, 1)
    with pytest.raises(DomainError) as e:
        issue(w, [{"location_id": w.b[7], "item_id": w.drill, "qty": 1}, {"location_id": w.b[7], "item_id": w.x, "qty": 1}])
    assert e.value.code == "mixed_owner"
    r = issue(w, [{"location_id": w.b[7], "item_id": w.drill, "qty": 1}], reason="DAMAGED")
    assert r["erp_system_id"] is None and messages(w, r["issue_id"]) == []
    with pytest.raises(DomainError) as e:
        issue(w, [{"location_id": w.b[7], "item_id": w.x, "qty": 1}], erp_system_id=w.erp + 99)
    assert e.value.code == "wrong_erp_system"


def test_tagged_stock_issued_by_tag(iss):
    """Z30/Z31: zásoba na nálepke sa vydá skenom nálepky; sken regálu ju neurčí a povie, ktorú nálepku skenovať."""
    from tests.test_concurrency_v4 import _item
    w = iss
    item, code = _item(w, "IS-TAG")
    tag_code = w.tags(1)[0]
    w.mig += 1
    tag = w.do("opening", ctx=w.boss_ctx, location_id=w.b[5], item_id=item, qty=2, migration_id=w.mig,
               tag_code=tag_code)["location_id"]
    with pytest.raises(DomainError) as e:
        issue(w, [{"location_id": w.b[5], "item_id": item, "qty": 1}], reason="DAMAGED")
    assert e.value.code == "tag_required" and e.value.data["tags"] == [tag_code]
    r = issue(w, [{"location_id": tag, "item_id": item, "qty": 1}], reason="DAMAGED")
    assert w.stock(tag, item) == (1, 0)
    assert [(m[0], m[1], m[3]) for m in movements(w, r["issue_id"])] == [("issue", tag, 1)]
    ((kind, payload),) = messages(w, r["issue_id"])
    assert kind == "stock.issued" and payload["lines"] == [{"erp_item_code": code, "qty": "1"}]


def test_concurrent_issue_and_allocate(iss):
    """Výdaj a rezervovanie tej istej poslednej zásoby, aj dva výdaje naraz: vyhrá jeden, zásoba nejde do mínusu."""
    from tests.test_concurrency_v4 import ROUNDS, _item, _locs, _parallel
    w = iss
    for r in range(max(ROUNDS // 5, 3)):
        item, code = _item(w, f"IS-{r}")
        (loc,) = _locs(w, f"IS{r}", 1)
        put(w, loc, item, 3)
        oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("IS"),
                   erp_doc_no="IS", lines=[("1", code, 3)])["order_id"]
        line = [{"location_id": loc, "item_id": item, "qty": 3}]
        res, err = _parallel(lambda: issue(w, line), lambda: w.do("allocate", order_id=oid))
        issued = res[0] is not None
        assert issued != (res[1]["status"] == "allocated"), (res, err)
        assert w.stock(loc, item) == ((0, 0) if issued else (3, 3))
        w.do("cancel_order", ctx=w.boss_ctx, order_id=oid, reason="koniec kola")

        put(w, loc, item, 3)
        have = w.stock(loc, item)[0]
        most = [{"location_id": loc, "item_id": item, "qty": have - 1}]
        res, err = _parallel(lambda: issue(w, most), lambda: issue(w, most))
        assert sum(x is not None for x in res) == 1 and len(err) == 1, (res, err)
        assert w.stock(loc, item) == (1, 0)


def test_step_replay(iss):
    w = iss
    put(w, w.b[8], w.y, 5)
    ctx = Ctx(user_id=w.boss, device_id=w.device, client_step_id=uuid.uuid4())
    lines = [{"location_id": w.b[8], "item_id": w.y, "qty": 2}]
    first = run(w.db, ctx, "issue_stock", warehouse_id=w.wh, reason="SAMPLE", issue_lines=lines)
    again = run(w.db, ctx, "issue_stock", warehouse_id=w.wh, reason="SAMPLE", issue_lines=lines)
    assert again["replayed"] is True and again["issue_id"] == first["issue_id"]
    assert w.stock(w.b[8], w.y) == (3, 0)
    with pytest.raises(DomainError) as e:
        run(w.db, ctx, "issue_stock", warehouse_id=w.wh, reason="SAMPLE",
            issue_lines=[{**lines[0], "qty": 3}])
    assert e.value.code == "step_conflict"
