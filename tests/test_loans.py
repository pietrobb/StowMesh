"""Výpožičky (Z64, docs/behaviour.md 3.9) a vybavenie mimo ERP (Z65): držiteľ s menom a ID, požičanie, vrátenie po
častiach aj poškodené, strata = výdaj, lokácia loan sa nerezervuje, nepresúva ani neinventarizuje, do ERP nič."""
import json
from datetime import date

import pytest

from stowmesh.domain import Ctx, DomainError, _insert

S = "stowmesh"


@pytest.fixture(scope="module")
def ln(world):
    w = world
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})

        def loc(code, kind="storage"):
            return _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code=code, kind=kind))

        w.shelf = {n: loc(f"D-{n:02d}") for n in range(1, 9)}
        w.quarantine = loc("KARANTENA", "quarantine")
        w.lender = _insert(c, "app_user", dict(login="vydajna", display_name="Výdajňa"))
        _insert(c, "user_role", dict(user_id=w.lender, role="lender"), returning=False)
        w.own = _insert(c, "owner", dict(code="VYBAVENIE", name="Vybavenie dielne"))
    w.lender_ctx = Ctx(user_id=w.lender)
    w.mig = 0
    with pytest.raises(DomainError) as e:                       # bez lokácie loan sa nepožičiava
        w.do("lend", ctx=w.lender_ctx, location_id=w.a1, item_id=w.x, qty=1, ident="X", name="X")
    assert e.value.code == "loans_disabled"
    with w.db.begin() as c:
        w.loan_loc = loc("U-DRZITELOV", "loan")
    w.do("upsert_issue_reason", ctx=w.clerk_ctx, code="LOST", name="Strata")
    return w


def put(w, loc, item, qty):
    w.mig += 1
    return w.do("opening", ctx=w.boss_ctx, location_id=loc, item_id=item, qty=qty, migration_id=w.mig)


def lend(w, **kw):
    return w.do("lend", ctx=kw.pop("ctx", w.lender_ctx), **kw)


def loan(w, loan_id):
    with w.db.connect() as c:
        return c.one(f"SELECT * FROM {S}.loan WHERE id = %(i)s", {"i": loan_id})


def outbox_count(w):
    with w.db.connect() as c:
        return c.scalar(f"SELECT COUNT(*) FROM {S}.outbox_message")


def test_local_item_only_for_owner_without_erp(ln):
    w = ln
    r = w.do("upsert_local_item", ctx=w.clerk_ctx, owner_id=w.own, sku="VRT-3", name="Vŕtačka č. 3",
             barcodes=["VRT0003"])
    assert r["created"] is True
    again = w.do("upsert_local_item", ctx=w.clerk_ctx, owner_id=w.own, sku="VRT-3", name="Vŕtačka Makita č. 3")
    assert again == {"item_id": r["item_id"], "created": False}
    with w.db.connect() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
    with pytest.raises(DomainError) as e:
        w.do("upsert_local_item", ctx=w.clerk_ctx, owner_id=owner, sku="X-999", name="Nie")
    assert e.value.code == "erp_owner"
    with pytest.raises(DomainError) as e:
        w.do("upsert_local_item", ctx=w.lender_ctx, owner_id=w.own, sku="VRT-4", name="Nie")
    assert e.value.code == "forbidden"
    w.drill = r["item_id"]


def test_borrower_by_ident(ln):
    w = ln
    b = w.do("upsert_borrower", ctx=w.lender_ctx, ident=" os-0042 ", name="Ján Kováč")
    assert b["ident"] == "OS-0042" and b["created"] is True
    assert w.do("upsert_borrower", ctx=w.lender_ctx, ident="OS-0042", note="dielňa")["created"] is False
    for kw in (dict(ident="", name="Nikto"), dict(ident="OS-9999")):
        with pytest.raises(DomainError) as e:
            w.do("upsert_borrower", ctx=w.lender_ctx, **kw)
        assert e.value.code == "bad_borrower"
    u = w.do("upsert_borrower", ctx=w.lender_ctx, ident="KARTA-7", user_id=w.worker)
    with w.db.connect() as c:
        assert c.scalar(f"SELECT name FROM {S}.borrower WHERE id = %(b)s", {"b": u["borrower_id"]}) == "Jano"
    with pytest.raises(DomainError) as e:
        w.do("upsert_borrower", ctx=w.ctx, ident="OS-0043", name="Bez roly")
    assert e.value.code == "forbidden"


def test_lend_return_part_lose_rest(ln):
    """Hlavný scenár: požičať 3 – vrátiť 1 – vrátiť 1 poškodenú – stratiť 1 (výdaj s ERP správou)."""
    w = ln
    put(w, w.shelf[1], w.x, 5)
    before = outbox_count(w)
    r = lend(w, location_id=w.shelf[1], item_id=w.x, qty=3, ident="EXT-77", name="Technik Ext s.r.o.",
             due_on=date(2026, 12, 20), note="servis lisu")
    assert r["loan_no"] == f"VP{r['loan_id']}" and r["ident"] == "EXT-77" and r["due_on"] == "2026-12-20"
    assert w.stock(w.shelf[1], w.x) == (2, 0) and w.stock(w.loan_loc, w.x) == (3, 0)
    assert outbox_count(w) == before                             # výpožička do ERP nejde

    a = w.do("return_loan", ctx=w.lender_ctx, loan_id=r["loan_id"], qty=1, location_id=w.shelf[1])
    assert a["status"] == "open" and a["hold"] is None
    d = w.do("return_loan", ctx=w.lender_ctx, loan_id=r["loan_id"], qty=1, location_id=w.quarantine,
             condition="damaged")
    assert d["hold"] == "DAMAGED"
    with pytest.raises(DomainError) as e:                        # poškodené iba do karantény
        w.do("return_loan", ctx=w.lender_ctx, loan_id=r["loan_id"], qty=1, location_id=w.shelf[1],
             condition="damaged")
    assert e.value.code == "quarantine_required"
    with pytest.raises(DomainError) as e:
        w.do("return_loan", ctx=w.lender_ctx, loan_id=r["loan_id"], qty=2, location_id=w.shelf[1])
    assert e.value.code == "over_return"
    with pytest.raises(DomainError) as e:                        # stratu zapíše iba vedúci / kancelária
        w.do("lose_loan", ctx=w.lender_ctx, loan_id=r["loan_id"], qty=1, reason="LOST")
    assert e.value.code == "forbidden"

    w.set("issue_unannounced", 0)                                # strate vypnutý výdaj bez dokladu nebráni
    try:
        lost = w.do("lose_loan", ctx=w.boss_ctx, loan_id=r["loan_id"], qty=1, reason="lost", note="nenašiel")
    finally:
        w.set("issue_unannounced", 1)
    assert lost["status"] == "closed" and lost["issue_no"] == f"VY{lost['issue_id']}"
    row = loan(w, r["loan_id"])
    assert (row.status, row.returned_qty, row.lost_qty, row.closed_at is not None) == ("closed", 2, 1, True)
    assert w.stock(w.loan_loc, w.x) == (0, 0) and w.stock(w.shelf[1], w.x) == (3, 0)
    with w.db.connect() as c:
        body = c.scalar(f"SELECT payload FROM {S}.outbox_message WHERE aggregate_kind = 'stock_issue' "
                        "AND aggregate_id = %(i)s", {"i": lost["issue_id"]})
        assert c.scalar(f"SELECT loan_id FROM {S}.stock_issue WHERE id = %(i)s", {"i": lost["issue_id"]}) == r["loan_id"]
    body = json.loads(body) if isinstance(body, str) else body
    assert body["reason"]["code"] == "LOST" and body["recipient"] == "Technik Ext s.r.o. (EXT-77)"
    assert body["stock_effect"] == [{"erp_item_code": "X100", "qty": "-1"}]
    with pytest.raises(DomainError) as e:
        w.do("return_loan", ctx=w.lender_ctx, loan_id=r["loan_id"], qty=1, location_id=w.shelf[1])
    assert e.value.code == "bad_state"


def test_loan_location_is_closed_for_other_operations(ln):
    w = ln
    put(w, w.shelf[2], w.y, 4)
    r = lend(w, location_id=w.shelf[2], item_id=w.y, qty=4, ident="OS-0042")
    with w.db.connect() as c:
        sid = c.scalar(f"SELECT id FROM {S}.stock WHERE location_id = %(l)s AND item_id = %(i)s AND qty > 0",
                       {"l": w.loan_loc, "i": w.y})
    with pytest.raises(DomainError) as e:                        # nepresúva sa
        w.do("putaway", stock_id=sid, qty=1, to_location_id=w.shelf[3])
    assert e.value.code == "bad_location"
    with w.db.connect() as c:
        back = c.scalar(f"SELECT id FROM {S}.stock WHERE location_id = %(l)s AND item_id = %(i)s",
                        {"l": w.shelf[2], "i": w.y})
    put(w, w.shelf[2], w.y, 1)
    with pytest.raises(DomainError) as e:                        # ani naň
        w.do("putaway", stock_id=back, qty=1, to_location_id=w.loan_loc)
    assert e.value.code == "bad_location"
    with pytest.raises(DomainError) as e:                        # neinventarizuje sa
        w.do("create_count", warehouse_id=w.wh, location_ids=[w.loan_loc])
    assert e.value.code == "bad_location"
    with pytest.raises(DomainError) as e:                        # nevydá sa výdajom bez dokladu (iba strata)
        w.do("issue_stock", ctx=w.boss_ctx, warehouse_id=w.wh, reason="LOST",
             issue_lines=[{"location_id": w.loan_loc, "item_id": w.y, "qty": 1}])
    assert e.value.code == "bad_location"
    doc = w.next_doc("OBJ")                                      # nerezervuje sa: 1 kus na regáli, 4 u držiteľa
    o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "Y200", 100)])
    w.do("allocate", order_id=o["order_id"])
    assert w.stock(w.loan_loc, w.y) == (4, 0)
    w.do("cancel_order", ctx=w.boss_ctx, order_id=o["order_id"], reason="koniec testu")
    w.do("return_loan", ctx=w.lender_ctx, loan_id=r["loan_id"], qty=4, location_id=w.shelf[2])


def test_only_free_unheld_stock_and_due_default(ln):
    w = ln
    w.received_stock("X100", 2, to=w.shelf[4], hold="QC")
    with pytest.raises(DomainError) as e:
        lend(w, location_id=w.shelf[4], item_id=w.x, qty=1, ident="OS-0042")
    assert e.value.code == "insufficient_stock"
    put(w, w.shelf[5], w.x, 1)
    w.set("loan_days", 14)
    try:
        r = lend(w, location_id=w.shelf[5], item_id=w.x, qty=1, ident="OS-0042")
    finally:
        w.set("loan_days", 0)
    assert r["due_on"] is not None
    changed = w.do("change_loan", ctx=w.lender_ctx, loan_id=r["loan_id"], due_on=date(2027, 1, 31), note="predĺžené")
    assert changed["due_on"] == "2027-01-31"
    with pytest.raises(DomainError) as e:                        # držiteľ s otvorenou výpožičkou ostáva aktívny
        w.do("upsert_borrower", ctx=w.lender_ctx, ident="OS-0042", is_active=False)
    assert e.value.code == "open_loans"
    w.do("return_loan", ctx=w.lender_ctx, loan_id=r["loan_id"], qty=1, location_id=w.shelf[5])
    w.do("upsert_borrower", ctx=w.lender_ctx, ident="OS-0042", is_active=False)
    put(w, w.shelf[5], w.x, 1)
    with pytest.raises(DomainError) as e:
        lend(w, location_id=w.shelf[5], item_id=w.x, qty=1, ident="OS-0042")
    assert e.value.code == "inactive_borrower"


def test_concurrent_lend_allocate_and_return(ln):
    """Požičanie a rezervovanie poslednej zásoby naraz vyhrá jedno; vrátenie a strata posledného kusu naraz tiež."""
    from tests.test_concurrency_v4 import ROUNDS, _item, _locs, _parallel
    w = ln
    w.do("upsert_borrower", ctx=w.lender_ctx, ident="OS-7", name="Súbežný Držiteľ")
    for r in range(max(ROUNDS // 5, 3)):
        item, code = _item(w, f"LN-{r}")
        (loc,) = _locs(w, f"LN{r}", 1)
        put(w, loc, item, 2)
        oid = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=w.next_doc("LN"),
                   erp_doc_no="LN", lines=[("1", code, 2)])["order_id"]
        res, err = _parallel(lambda: lend(w, location_id=loc, item_id=item, qty=2, ident="OS-7"),
                             lambda: w.do("allocate", order_id=oid))
        lent = res[0] is not None
        assert lent != (res[1]["status"] == "allocated"), (res, err)
        assert w.stock(loc, item) == ((0, 0) if lent else (2, 2))
        w.do("cancel_order", ctx=w.boss_ctx, order_id=oid, reason="koniec kola")
        if not lent:
            res[0] = lend(w, location_id=loc, item_id=item, qty=2, ident="OS-7")
        lid = res[0]["loan_id"]
        w.do("return_loan", ctx=w.lender_ctx, loan_id=lid, qty=1, location_id=loc)
        res, err = _parallel(
            lambda: w.do("return_loan", ctx=w.lender_ctx, loan_id=lid, qty=1, location_id=loc),
            lambda: w.do("lose_loan", ctx=w.boss_ctx, loan_id=lid, qty=1, reason="LOST"))
        assert sum(x is not None for x in res) == 1 and len(err) == 1, (res, err)
        row = loan(w, lid)
        assert row.status == "closed" and row.returned_qty + row.lost_qty == 2
        assert w.stock(w.loan_loc, item) == (0, 0)


def test_local_equipment_loss_sends_nothing(ln):
    w = ln
    drill = w.do("upsert_local_item", ctx=w.clerk_ctx, owner_id=w.own, sku="KLUC-19", name="Kľúč 19")["item_id"]
    put(w, w.shelf[6], drill, 2)
    r = lend(w, location_id=w.shelf[6], item_id=drill, qty=2, ident="KARTA-7")
    before = outbox_count(w)
    lost = w.do("lose_loan", ctx=w.clerk_ctx, loan_id=r["loan_id"], qty=1, reason="LOST")
    assert lost["erp_system_id"] is None and lost["status"] == "open" and outbox_count(w) == before
    w.do("return_loan", ctx=w.lender_ctx, loan_id=r["loan_id"], qty=1, location_id=w.shelf[6])
    assert loan(w, r["loan_id"]).status == "closed"


def test_tagged_piece_lent_and_returned_by_tag(ln):
    """docs/behaviour.md 3.9: kus s nálepkou (vŕtačka č. 5) sa požičia aj vráti skenom nálepky — späť do tej istej nálepky."""
    w = ln
    drill = w.do("upsert_local_item", ctx=w.clerk_ctx, owner_id=w.own, sku="VRT-5", name="Vŕtačka č. 5",
                 tag_tracked=True)["item_id"]
    code = w.tags(1)[0]
    w.mig += 1
    tag = w.do("opening", ctx=w.boss_ctx, location_id=w.shelf[7], item_id=drill, qty=1, migration_id=w.mig,
               tag_code=code)["location_id"]
    with pytest.raises(DomainError) as e:                        # regál bez skenu nálepky kus neurčí
        lend(w, location_id=w.shelf[7], item_id=drill, qty=1, ident="KARTA-9", name="Dielňa 2")
    assert e.value.code == "tag_required" and e.value.data["tags"] == [code]
    r = lend(w, location_id=tag, item_id=drill, qty=1, ident="KARTA-9", name="Dielňa 2")
    assert loan(w, r["loan_id"]).from_location_id == tag and w.stock(tag, drill) == (0, 0)
    w.do("return_loan", ctx=w.lender_ctx, loan_id=r["loan_id"], qty=1, location_id=tag)
    with w.db.connect() as c:
        back = c.all(f"SELECT location_id, tag_item_id FROM {S}.stock WHERE item_id = %(i)s AND qty > 0", {"i": drill})
    assert [(b.location_id, b.tag_item_id) for b in back] == [(tag, drill)]
    assert loan(w, r["loan_id"]).status == "closed"
