"""Spoločné fixtúry: každý testovací modul dostane vlastnú čistú databázu na PostgreSQL aj SQL Serveri.
Po module beží kontrolór invariantov — každá odchýlka = chyba testu."""
import uuid
from contextlib import contextmanager
from decimal import Decimal

import pytest

from stowmesh.db import MS, PG
from stowmesh.ddl import install
from stowmesh.domain import Ctx, _insert, run
from stowmesh.invariants import check
from tests.dbs import fresh_db

DIALECTS = (PG, MS)
S = "stowmesh"


def ins(c, table, **values):
    return _insert(c, table, values)


class World:
    """Kmeňové dáta: sklad, lokácie, artikle, ERP, ľudia."""

    def __init__(self, db):
        self.db = db
        with db.begin() as c:
            self.wh = ins(c, "warehouse", code="W1", name="Sklad Senec")
            zone = ins(c, "zone", warehouse_id=self.wh, code="A", name="Regály A")

            def loc(code, kind):
                return ins(c, "location", warehouse_id=self.wh, zone_id=zone, code=code, kind=kind)

            self.dock, self.a1, self.a2, self.a3 = (loc("PRIJEM", "receiving"), loc("A-01", "storage"),
                                                    loc("A-02", "storage"), loc("A-03", "storage"))
            owner = ins(c, "owner", code="DEMO", name="Demo Parts Ltd")
            self.erp = ins(c, "erp_system", code="ERP", adapter="test", owner_id=owner)
            self.x = ins(c, "item", owner_id=owner, sku="X-100", name="Filter X")
            self.y = ins(c, "item", owner_id=owner, sku="Y-200", name="Brzda Y")
            for code, item in (("X100", self.x), ("Y200", self.y)):
                _insert(c, "erp_item_ref", dict(erp_system_id=self.erp, owner_id=owner, erp_code=code, item_id=item),
                        returning=False)
            self.worker = ins(c, "app_user", login="jano", display_name="Jano")
            self.boss = ins(c, "app_user", login="vedúci", display_name="Vedúci")
            self.clerk = ins(c, "app_user", login="ucto", display_name="Účtáreň")
            for user, role in ((self.worker, "picker"), (self.worker, "receiver"), (self.worker, "counter"),
                               (self.boss, "supervisor"), (self.clerk, "office")):
                _insert(c, "user_role", dict(user_id=user, role=role), returning=False)
            self.device = ins(c, "device", code="RF-01", kind="scanner")
            _insert(c, "hold_code", dict(code="QC", name="Kontrola kvality"), returning=False)
        self.ctx = Ctx(user_id=self.worker, device_id=self.device)
        self.boss_ctx = Ctx(user_id=self.boss)
        self.clerk_ctx = Ctx(user_id=self.clerk)
        self.doc = 0

    @contextmanager
    def deferred_replans(self):
        """Požiadavky na preplánovanie z potvrdených krokov ostanú otvorené — test ich spracuje sám (súbeh,
        medzistav). Inak ich run() spracuje hneď po kroku (M1)."""
        self.db.defer_replans = True
        try:
            yield
        finally:
            self.db.defer_replans = False

    def do(self, command, ctx=None, **kw):
        """Krok zo zariadenia dostane nové ID kroku (Z8), ako by ho vygenerovala čítačka."""
        ctx = ctx or self.ctx
        if ctx.device_id is not None and ctx.client_step_id is None:
            ctx = Ctx(user_id=ctx.user_id, device_id=ctx.device_id, session_id=ctx.session_id,
                      client_step_id=uuid.uuid4())
        return run(self.db, ctx, command, **kw)

    def step(self, command, step_id, **kw):
        return run(self.db, Ctx(user_id=self.worker, device_id=self.device, client_step_id=step_id), command, **kw)

    def next_doc(self, prefix):
        self.doc += 1
        return f"{prefix}{self.doc:05d}"

    def stock(self, location_id, item_id):
        with self.db.connect() as c:
            r = c.all(f"SELECT qty, allocated_qty FROM {S}.stock WHERE location_id = %(l)s AND item_id = %(i)s",
                      {"l": location_id, "i": item_id})
        return sum((x.qty for x in r), Decimal(0)), sum((x.allocated_qty for x in r), Decimal(0))

    def received_stock(self, item_code, qty, *, to=None, hold=None, confirm=True, tag_code=None):
        """Príjem na rampu, potvrdenie časti príjmu ERP (Z35) a (voliteľne) zaskladnenie na lokáciu."""
        doc = self.next_doc("PRI")
        o = self.do("create_inbound_order", warehouse_id=self.wh, erp_system_id=self.erp, erp_doc_id=doc,
                    erp_doc_no=doc, lines=[("1", item_code, qty)], hold_on_receipt=hold)
        r = self.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=qty, location_id=self.dock,
                    tag_code=tag_code)
        if confirm:
            part = self.do("close_receipt_part", order_id=o["order_id"])["part_id"]
            self.do("ack_receipt_part", part_id=part)
        if to and tag_code:
            self.do("tag_move", tag_code=tag_code, to_location_id=to)
            return {**r, "to_stock_id": r["stock_id"]}
        if to:
            return self.do("putaway", stock_id=r["stock_id"], to_location_id=to, qty=qty)
        return r

    def task(self, allocation_id):
        """Úloha vychystania, do ktorej rezervácia patrí."""
        with self.db.connect() as c:
            return c.scalar(f"SELECT task_id FROM {S}.allocation WHERE id = %(a)s", {"a": allocation_id})

    def at(self, allocation_id):
        """Krok čítačky na mieste rezervácie: úloha + naskenovaná lokácia, kde rezervovaný tovar leží."""
        with self.db.connect() as c:
            r = c.one(f"SELECT a.task_id, s.location_id FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
                      "WHERE a.id = %(a)s", {"a": allocation_id})
        return {"task_id": r.task_id, "location_id": r.location_id}

    def tags(self, n=1):
        return self.do("print_tags", warehouse_id=self.wh, count=n)["codes"]

    def set(self, name, value):
        with self.db.begin() as c:
            c.execute(f"DELETE FROM {S}.setting WHERE warehouse_id = %(w)s AND name = %(n)s", {"w": self.wh, "n": name})
            _insert(c, "setting", dict(warehouse_id=self.wh, name=name, value=str(value)), returning=False)


@pytest.fixture(autouse=True)
def _cancel_leftover_short(request):
    """Svet je spoločný pre modul a výdajka short sa pri príjme sama dorezervuje (P4) — výdajka, ktorú test nechal
    short, by si zobrala tovar ďalšieho testu. Po teste sa preto zruší."""
    yield
    if "world" not in request.fixturenames:
        return
    w = request.getfixturevalue("world")
    with w.db.connect() as c:
        ids = c.column(f"SELECT id FROM {S}.outbound_order WHERE warehouse_id = %(w)s AND status = 'short'",
                       {"w": w.wh})
    for oid in ids:
        w.do("cancel_order", ctx=w.boss_ctx, order_id=oid, reason="koniec testu")


@pytest.fixture(scope="module", params=DIALECTS)
def world(request):
    db = fresh_db(request.param, db="sm_" + request.module.__name__.rsplit(".", 1)[-1])
    install(db)
    w = World(db)
    w.dialect = request.param
    yield w
    try:
        with db.connect() as c:
            assert check(c) == {}, "kontrolór invariantov našiel odchýlky"
    finally:
        db.close()
