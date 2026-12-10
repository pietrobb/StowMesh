"""Nálezy K (docs/decisions.md) — test PRECHÁDZA, KÝM CHYBA EXISTUJE; po oprave sa otočí na regresný
(assert opisuje dnešné chybné správanie, komentár „chyba: správne …“ hovorí, čo má platiť).

K1 (vysoké, OPRAVENÉ — regresný test): množstvo s viac ako 3 desatinnými miestami prešlo — DB ho zaokrúhlila v každom
    stĺpci inak (zásoba zdroja 1 − 0,0005 = 1,000, cieľ + 0,001, pohyb 0,001). Teraz core.quantity → bad_qty (doména,
    inbox) a 422 v API.
K3 (vysoké, OPRAVENÉ — regresný test): pád medzi commitom príkazu a zápisom výsledku správy z ERP — opakované
    doručenie výdajky našlo doklad a poslalo ho ako zmenu s tým istým ID kroku (step_conflict, bez order.ack).
    Teraz sa zopakuje ten istý create_* (run vráti uložený výsledok) a order.ack odíde.
K2 (vysoké, OPRAVENÉ — regresný test): správa so zlými údajmi (duplicitné erp_line_id, neexistujúci sklad, priorita
    mimo rozsahu, dlhé SKU) skončila výnimkou a zablokovala process_pending. Teraz rejected bad_payload, neznáma
    chyba failed s počítadlom, process_pending pokračuje; unikátnosť sa opakuje najviac raz.
K4, K20, K21, K22 (dorovnanie stavov s ERP, Z34 — ZRUŠENÉ s dorovnaním): bod acked_through pri potvrdení mimo
    poradia, sklad v správach, odmietnuté dorovnanie uviazne v sent, zásoba „čaká na prepočet“. Rozhodnutie:
    žiadne automatické opravné doklady do ERP; zásobu s ERP porovnáva nástroj mimo WMS. Regresný test
    overí, že dorovnanie (príkazy, tabuľky, inbox, acked_through) vo WMS nie je.
K6 (vysoké, OPRAVENÉ — regresný test): resend_receipt_part na časť, ktorá je ešte vo fronte (queued), pridal ďalšiu
    správu receipt.progress — ERP dostalo príjem viackrát. Teraz iba z rejected a iba kancelária/vedúci a každé
    odoslanie má vlastné číslo a kľúč receipt_part:<id>:<send_no>.
K18 (stredné, OPRAVENÉ — regresný test): receipt.closed (agregát inbound_order) predbehol poslednú receipt.progress
    (agregát receipt_part). Teraz sú správy časti pod príjemkou; odmietnutá časť (inbox nack aj outbox nack bez
    opakovania) má odmietnutú správu, ktorá receipt.closed zdrží, a resend pošle tú istú správu znova.
K5 (vysoké, OPRAVENÉ — regresný test): správa odmietnutá nack bez opakovania pustila ďalšie správy dokladu
    (shipment.confirmed bez pick.confirmed). Teraz ich zdrží, kým kancelária nedá requeue alebo resolve (O2).
K7 (vysoké, OPRAVENÉ — regresný test): upsert_item (nový artikel z ERP) nepremapoval riadky otvorených dokladov
    v stave error. Teraz ich priradí (open) a ERP dostane order.ack.
K25 (nízke, súbeh doručenia OPRAVENÝ — regresný test): to isté doručenie naraz dalo 2–3× order.ack; súbežné v1 a v2
    novej výdajky skončili duplicate_doc. Teraz _finish zamyká správu a prehratá verzia sa uplatní ako zmena.
    Zvyšok K25 (OPRAVENÝ): odpoveď ERP na časť nesie číslo odoslania (staršie = superseded), ack/nack vyžadujú
    token prenájmu (test_outbox::test_K25_lease_token), správy majú obálku a nenesú interné item_id.
K8 (vysoké, OPRAVENÉ — regresný test): krížový sken (tovar rezervovaný pre inú výdajku) — process_replan zrušil celú
    cudziu rezerváciu a zapísal ju ako nedodanú. Teraz si rezervácie vymenia iba potrebné množstvo.
K9 (vysoké, OPRAVENÉ — regresný test): výdajka uviazla v picking, keď sa požiadavka na preplánovanie stala
    bezpredmetnou. Teraz process_replan vždy posunie výdajku a kontrolór hlási výdajku bez ničoho otvoreného.
K15 (stredné, OPRAVENÉ — regresný test): druhé „Nenašiel som“ na L1 sa uplatnilo na novú rezerváciu na L2.
    Teraz not_at_location.
K14 (stredné, OPRAVENÉ — regresný test): odpis manka z inventúry (count_shortage) sa stratil, keď medzi čítaním
    rezervácií a zámkom výdajka B zarezervovala tú istú zásobu. Teraz čakajúci odpis nie je voľný na rezerváciu
    a zmena množiny rezervácií po zámkoch = Retry.
K19 (stredné, OPRAVENÉ — regresný test): storno pred dokladom skončilo rejected not_found a doklad v1 potom prešiel.
K16 (stredné, OPRAVENÉ — regresný test): vychystanie z karantény — sken lokácie mimo storage/pick sa prijal ako
    vychystanie. Teraz not_pickable.
K10 + K17 (stredné, OPRAVENÉ — regresný test): storno počas výmeny nálepiek nechalo otvorenú rezerváciu na zrušenej
    výdajke; na PG výmena čakala na zámok cudzej výdajky (FOR UPDATE vs. KEY SHARE kontroly FK). Teraz core.lock_open
    (po zámkoch over množinu, inak Retry) a na PG FOR NO KEY UPDATE.
K26 (nízke, OPRAVENÉ — regresný test): opakovanie odmietnutého kroku s tým istým ID zapísalo signály znova
    a vrátilo replan_ids: []; SQL Server 3960 sa neopakoval. Ďalej unpick zamyká zásobu jedným zámkom podľa id,
    putaway s nálepkou a výmena nálepiek dajú Retry, kontrolór má 12_replan_closed_allocation a 13_task_line_item
    (test_db_guards). Token relácie (api_token) má cudzí kľúč na reláciu s jej zariadením a používateľom.
K12 (stredné, OPRAVENÉ — regresný test): token adaptéra ERP2 čítal výdajku ERP1 s menom a adresou odberateľa,
    skladové čítania, inbox/process všetkých ERP a process_replan. Teraz auth.staff (skladové čítania bez tokenu
    adaptéra), auth.erp_scope a 404 na doklady cudzieho ERP, inbox/process iba svojho ERP.
K13 (stredné, OPRAVENÉ — regresný test): PIN sa dal hádať naprieč loginmi z jedného zariadenia a 429 aj čas
    prezradili, či login existuje. Teraz pin_throttle na login (aj neexistujúci) a zariadenie, PBKDF2 naprázdno,
    PIN aspoň 6 znakov.
K11 (stredné, OPRAVENÉ — regresný test): rovnaké ID kroku z iného zariadenia vrátilo cudzí výsledok a skladník
    mohol vopred obsadiť krok budúcej správy z ERP. Teraz client_command (step_scope, client_step_id): priestor
    zariadenia, kroky inboxu v priestore 0.
K23 (nízke, OPRAVENÉ — regresný test): /v1/work/count bez kontroly roly a loginy v /v1/movements pre všetkých.
K24 (nízke, OPRAVENÉ — regresný test): CHECK/dĺžka/rozsah → 500, zoznamy bez limitu, log „NoneType: None“,
    PIN nezrušil relácie, print_tags s device_id z tela, /v1/parcels/² → 500.
"""
import uuid
from decimal import Decimal

import pytest

import stowmesh.outbound as outbound_mod
from stowmesh import inbox, outbox
from stowmesh.core import Ctx, DomainError
from stowmesh.ddl import install
from stowmesh.domain import COMMANDS, _insert
from stowmesh.invariants import check
from tests.conftest import World
from tests.dbs import fresh_db

S = "stowmesh"


# ------------------------------------------------------------------ pomocníci

@pytest.fixture
def own(world, request):
    """Vlastná databáza pre test, ktorého chyba pokazí spoločný stav (kontrolór, inbox)."""
    name = "sm_review_v5_" + request.node.originalname.split("_")[1].lower()
    db = fresh_db(world.dialect, db=name)
    install(db)
    w = World(db)
    w.dialect = world.dialect
    yield w
    db.close()


def _q(w, sql, **p):
    with w.db.connect() as c:
        return c.all(sql, p)


def _item(w, code):
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(i)s", {"i": w.x})
        iid = _insert(c, "item", dict(owner_id=owner, sku=code, name=code))
        _insert(c, "erp_item_ref", dict(erp_system_id=w.erp, owner_id=owner, erp_code=code, item_id=iid),
                returning=False)
    return iid


def _loc(w, code, walk=None, kind="storage"):
    with w.db.begin() as c:
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        return _insert(c, "location", dict(warehouse_id=w.wh, zone_id=zone, code=code, kind=kind, walk_seq=walk))


def _order(w, lines, release=True):
    doc = w.next_doc("V5O")
    o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=lines)
    w.do("allocate", order_id=o["order_id"])
    pid = None
    if release:
        w.do("release", order_id=o["order_id"])
        pid = w.do("open_parcel", order_id=o["order_id"], sscc=f"66{uuid.uuid4().int % 10**16:016d}")["parcel_id"]
    return o["order_id"], [ln["line_id"] for ln in o["lines"]], pid


def _task(w, line_id):
    return _q(w, f"SELECT id FROM {S}.task WHERE outbound_line_id = %(l)s ORDER BY id", l=line_id)[0].id


def _picked_order(w, code, qty):
    oid, (line,), pid = _order(w, [("1", code, qty)])
    w.do("pick", task_id=_task(w, line), qty=qty, parcel_id=pid)
    return oid


def _erp(w):
    """Odosielateľ správ z ERP do inboxu (používateľ s rolou integration); jeden na databázu."""
    if not hasattr(w, "v5_send"):
        with w.db.begin() as c:
            u = _insert(c, "app_user", dict(login="erp-v5", display_name="ERP"))
            _insert(c, "user_role", dict(user_id=u, role="integration"), returning=False)
        w.ictx = Ctx(user_id=u, device_id=w.device)

        def send(kind, action, doc, version, payload):
            return inbox.accept(w.db, w.ictx, erp_system_id=w.erp, doc_kind=kind, action=action, erp_doc_id=doc,
                                erp_version=version, payload=payload)
        w.v5_send = send
    return w.v5_send


def _drain(w):
    """ERP spracuje (potvrdí) všetko, čo je vo fronte."""
    while True:
        f = outbox.fetch(w.db, w.erp, limit=500)
        if not f["messages"]:
            return
        outbox.ack(w.db, w.erp, f["messages"])


# ------------------------------------------------------------------ K1

def test_K1_qty_with_more_than_three_decimals(world, own):
    """Regresia K1: množstvo s viac ako 3 desatinnými miestami, nekonečné, nečíselné alebo mimo rozsahu stĺpca
    skončí bad_qty — nikdy tovar z ničoho ani chyba databázy (500)."""
    w = own
    st = w.received_stock("X100", 1)["stock_id"]
    for bad in ("0.0005", "1.0001", "NaN", "Infinity", "-1", "0", "abc", "1000000.001", True):
        with pytest.raises(DomainError) as e:
            w.do("putaway", stock_id=st, to_location_id=w.a1, qty=bad)
        assert e.value.code == "bad_qty", bad
    w.do("putaway", stock_id=st, to_location_id=w.a1, qty="0.5000")       # nuly navyše nevadia
    assert w.stock(w.dock, w.x) == (Decimal("0.500"), Decimal(0))
    assert w.stock(w.a1, w.x) == (Decimal("0.500"), Decimal(0))
    for bad in ("0.0004", "1e7"):                                       # predtým CHECK stĺpca → 500
        with pytest.raises(DomainError) as e:
            w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=f"V5-K1-{bad}",
                 erp_doc_no="K1", lines=[("1", "X100", bad)])
        assert e.value.code == "bad_qty"
    send = _erp(w)
    for kind, doc, qty in (("outbound_order", "V5-K1-ABC", "abc"), ("inbound_order", "V5-K1-IN", "0.0004")):
        r = send(kind, "upsert", doc, 1, {"warehouse_code": "W1", "erp_doc_no": doc, "lines": [["1", "X100", qty]]})
        assert (r["status"], r["result"]["error"]) == ("rejected", "bad_qty")
    with w.db.connect() as c:
        assert check(c) == {}


def test_K1_count_above_row_limit(world, own):
    """Regresia K1 (capability review #68): počet nad limit riadku zásoby (naskenovaný kód namiesto čísla) skončí
    bad_qty pri zadaní; prebytok, ktorý by riadok zásoby prelial, skončí bad_qty pri ukončení — nie CHECK (500)."""
    w = own
    loc = _loc(w, "K1-CNT")
    cnt = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    for bad in ("1000001", "12345678905"):
        with pytest.raises(DomainError) as e:
            w.do("count_scan", count_id=cnt, location_id=loc, item_id=w.x, qty=bad)
        assert e.value.code == "bad_qty", bad
    w.do("count_scan", count_id=cnt, location_id=loc, item_id=w.x, qty="600000")
    w.do("finish_location", count_id=cnt, location_id=loc)
    assert w.stock(loc, w.x) == (Decimal(600000), Decimal(0))
    cnt = w.do("create_count", warehouse_id=w.wh, location_ids=[loc])["count_id"]
    w.do("count_scan", count_id=cnt, location_id=loc, item_id=w.x, qty="1200000")   # rozdiel 600 000 prejde
    with pytest.raises(DomainError) as e:
        w.do("finish_location", count_id=cnt, location_id=loc)                      # riadok by mal 1 200 000
    assert e.value.code == "bad_qty"
    w.do("count_scan", count_id=cnt, location_id=loc, item_id=w.x, qty="600000", mode="set")
    w.do("finish_location", count_id=cnt, location_id=loc)
    assert w.stock(loc, w.x) == (Decimal(600000), Decimal(0))
    with w.db.connect() as c:
        assert check(c) == {}


def test_K1_api_rejects_qty_precision(world, own):
    """API: množstvo s viac ako 3 desatinnými miestami alebo nekonečné = 422 ešte pred doménou."""
    from tests.test_api import Api
    world, api = own, Api(own)
    jano = api.login(api.rf1, "jano", "123456")
    for bad in ("0.0005", "NaN", "Infinity", "1e20"):
        r = api.cmd("putaway", jano, stock_id=1, qty=bad, to_location_id=world.a1)
        assert (r.status_code, r.json()["error"]) == (422, "invalid_request"), bad
        assert "qty" in [f["field"] for f in r.json()["fields"]]
    r = api.cmd("create_outbound_order", api.erp, warehouse_id=world.wh, erp_system_id=world.erp,
                erp_doc_id="V5-K1-API", erp_doc_no="K1", lines=[["1", "X100", "0.0004"]])
    assert r.status_code == 422, r.text
    r = api.cmd("create_outbound_order", api.erp, warehouse_id=world.wh, erp_system_id=world.erp,
                erp_doc_id="V5-K1-API", erp_doc_no="K1", lines=[["1", "X100", "2000000"]])
    assert (r.status_code, r.json()["error"]) == (422, "bad_qty"), r.text   # rozsah overí doména


# ------------------------------------------------------------------ K3

def test_K3_inbox_redelivery_after_crash_before_finish(world, monkeypatch):
    """Regresia K3: príkaz domény sa commitne, proces spadne pred _finish; správa ostane received. Opakované
    doručenie výdajky vráti applied a pošle order.ack, process_pending pri príjemke tiež."""
    w = world
    send = _erp(w)

    def crash(*a, **kw):
        raise RuntimeError("pád servera pred zápisom výsledku")

    out = {"warehouse_code": "W1", "erp_doc_no": "V5-B1-O", "lines": [["1", "X100", "2"]]}
    with monkeypatch.context() as m:
        m.setattr(inbox, "_finish", crash)
        with pytest.raises(RuntimeError):
            send("outbound_order", "upsert", "V5-B1-O", 1, out)
    r = send("outbound_order", "upsert", "V5-B1-O", 1, out)
    assert r["status"] == "applied" and r["result"]["replayed"] is True
    oid = _q(w, f"SELECT id FROM {S}.outbound_order WHERE erp_doc_id = 'V5-B1-O'")[0].id
    acks = _q(w, f"SELECT id FROM {S}.outbox_message WHERE aggregate_kind = 'outbound_order' "
                 "AND aggregate_id = %(o)s AND message_type = 'order.ack'", o=oid)
    assert len(acks) == 1
    assert send("outbound_order", "upsert", "V5-B1-O", 1, out)["replayed"] is True   # ďalšie doručenie: uložený výsledok
    assert len(_q(w, f"SELECT id FROM {S}.outbox_message WHERE aggregate_kind = 'outbound_order' "
                     "AND aggregate_id = %(o)s AND message_type = 'order.ack'", o=oid)) == 1

    inb = {"warehouse_code": "W1", "erp_doc_no": "V5-B1-P", "lines": [["1", "X100", "5"]]}
    with monkeypatch.context() as m:
        m.setattr(inbox, "_finish", crash)
        with pytest.raises(RuntimeError):
            send("inbound_order", "upsert", "V5-B1-P", 1, inb)
    mid = _q(w, f"SELECT id FROM {S}.inbox_message WHERE erp_doc_id = 'V5-B1-P'")[0].id
    res = {x["message_id"]: x for x in inbox.process_pending(w.db, w.ictx)}
    assert res[mid]["status"] == "applied"
    pid = _q(w, f"SELECT id FROM {S}.inbound_order WHERE erp_doc_id = 'V5-B1-P'")[0].id
    assert len(_q(w, f"SELECT id FROM {S}.outbox_message WHERE aggregate_kind = 'inbound_order' "
                     "AND aggregate_id = %(o)s AND message_type = 'order.ack'", o=pid)) == 1
    w.do("cancel_order", order_id=oid, reason="koniec testu")


# ------------------------------------------------------------------ K19

def test_K19_cancel_before_upsert_is_tombstone(world):
    """Regresia K19: storno v2 príde skôr ako doklad v1 — storno je applied (náhrobok) a v1 potom superseded;
    výdajka v sklade nevznikne a nejde na rezerváciu."""
    w = world
    send = _erp(w)
    r = send("outbound_order", "cancel", "V5-K19", 2, {"reason": "zákazník zrušil"})
    assert r["status"] == "applied" and r["result"]["tombstone"] is True
    r = send("outbound_order", "upsert", "V5-K19", 1, {"warehouse_code": "W1", "erp_doc_no": "V5-K19",
                                                       "lines": [["1", "X100", "1"]]})
    assert r["status"] == "superseded"
    rows = _q(w, f"SELECT o.status, (SELECT COUNT(*) FROM {S}.outbound_line l WHERE l.order_id = o.id) AS n "
                 f"FROM {S}.outbound_order o WHERE o.erp_doc_id = 'V5-K19'")
    assert [(r.status, r.n) for r in rows] == [("cancelled", 0)]   # náhrobok je zrušená výdajka bez riadkov (M6)


# ------------------------------------------------------------------ K2

POISON = [
    ("outbound_order", "V5-B2-DUP", {"warehouse_code": "W1", "erp_doc_no": "D",
                                     "lines": [["1", "X100", "1"], ["1", "Y200", "1"]]}, "bad_payload"),
    ("inbound_order", "V5-B2-WH", {"warehouse_id": 999, "erp_doc_no": "W", "lines": [["1", "X100", "5"]]},
     "bad_payload"),
    ("outbound_order", "V5-B2-PRIO", {"warehouse_code": "W1", "erp_doc_no": "P", "priority": 100000,
                                      "lines": [["1", "X100", "1"]]}, "bad_payload"),
    ("item", "V5-B2-SKU", {"sku": "S" * 300, "name": "dlhé SKU"}, "bad_payload"),
]


def test_K2_poison_message_blocks_inbox(world, own, monkeypatch):
    """Regresia K2: zlé údaje skončia rejected (bad_payload), neznáma chyba failed s počítadlom pokusov
    a process_pending pokračuje ďalšou správou; failed sa po odstránení príčiny dospracuje."""
    w = own
    send = _erp(w)
    for kind, doc, payload, code in POISON:
        r = send(kind, "upsert", doc, 1, payload)
        assert (r["status"], r["result"]["error"]) == ("rejected", code), (doc, r)
    # neznáma chyba pri spracovaní (chyba v kóde, výpadok) → failed, nie výnimka
    real = inbox.HANDLERS["outbound_order"]
    monkeypatch.setitem(inbox.HANDLERS, "outbound_order", lambda *a: 1 / 0)
    r = send("outbound_order", "upsert", "V5-B2-BUG", 1, {"warehouse_code": "W1", "erp_doc_no": "B",
                                                         "lines": [["1", "X100", "1"]]})
    assert (r["status"], r["attempts"]) == ("failed", 1)
    # správna správa uložená tesne pred pádom servera (čaká na process_pending)
    with w.db.begin() as c:
        _insert(c, "inbox_message", dict(erp_system_id=w.erp, doc_kind="outbound_order", action="upsert",
                                                erp_doc_id="V5-B2-OK", erp_version=1, payload=inbox._canon(
                                                    {"warehouse_code": "W1", "erp_doc_no": "OK",
                                                     "lines": [["1", "X100", "1"]]})))
    monkeypatch.setitem(inbox.HANDLERS, "outbound_order",
                        lambda db, ctx, m, p: (1 / 0) if m.erp_doc_id == "V5-B2-BUG" else real(db, ctx, m, p))
    done = {r["message_id"]: r["status"] for r in inbox.process_pending(w.db, w.ictx)}
    assert sorted(done.values()) == ["applied", "failed"]
    monkeypatch.setitem(inbox.HANDLERS, "outbound_order", real)          # príčina odstránená
    inbox.process_pending(w.db, w.ictx)
    st = {r.erp_doc_id: (r.status, r.attempts) for r in _q(w, f"SELECT erp_doc_id, status, attempts FROM {S}.inbox_message")}
    assert st == {doc: ("rejected", 0) for _, doc, _, _ in POISON} | {"V5-B2-BUG": ("applied", 2),
                                                                       "V5-B2-OK": ("applied", 0)}
    with w.db.connect() as c:
        assert check(c) == {}


def test_K2_unique_violation_retried_once(world, own, monkeypatch):
    """Porušenie unikátnosti je súbeh iba raz — druhé už je duplicitný údaj (DomainError duplicate), nie 6 pokusov."""
    import stowmesh.domain as dom
    from stowmesh.db import IntegrityError
    w = own
    calls = []

    class Dup(Exception):
        pgcode, args = "23505", (2627,)

    def boom(c, ctx, **kw):
        calls.append(1)
        raise IntegrityError(Dup())
    monkeypatch.setitem(dom.COMMANDS, "report_signal", boom)
    with pytest.raises(DomainError) as e:
        w.do("report_signal", location_id=w.a1, kind="not_found")
    assert e.value.code == "duplicate" and len(calls) == 2


def test_K2_bad_envelope_is_bad_payload(world, own):
    """Obálka správy mimo stĺpca (erp_doc_id > 64 znakov, erp_version > INT) je trvalá chyba údajov:
    bad_payload (4xx), nie chyba databázy (500) ani zavádzajúce not_found."""
    from pydantic import ValidationError
    from stowmesh.api.erp import InboxMessage
    w = own
    send = _erp(w)
    p = {"warehouse_code": "W1", "erp_doc_no": "E", "lines": [["1", "X100", "1"]]}
    for doc, ver in (("X" * 65, 1), ("V5-B2-VER", 2 ** 31)):
        with pytest.raises(DomainError) as e:
            inbox.accept(w.db, w.ictx, erp_system_id=w.erp, doc_kind="outbound_order", action="upsert",
                         erp_doc_id=doc, erp_version=ver, payload=p)
        assert e.value.code == "bad_payload", (doc[:10], ver, e.value)
        with pytest.raises(ValidationError):
            InboxMessage(doc_kind="outbound_order", action="upsert", erp_doc_id=doc, erp_version=ver, payload=p)
    r = send("outbound_order", "upsert", "X" * 64, 1, p)             # hraničná dĺžka prejde
    assert r["status"] == "applied"


# ------------------------------------------------------------------ K4, K20, K21, K22

def test_K4_K20_K21_K22_reconciliation_removed(world, own):
    """Regresia: dorovnanie stavov s ERP je zo WMS vypustené (02 Z61) — žiadne príkazy reconcile_*, tabuľky
    reconciliation*, správa stock.reconcile, druh inboxu reconciliation ani bod acked_through vo fetch/ack."""
    w = own
    send = _erp(w)
    assert not [n for n in COMMANDS if n.startswith("reconcile")]
    with pytest.raises(DomainError) as e:
        send("reconciliation", "ack", "1", 1, {})
    assert e.value.code == "bad_kind"
    tables = _q(w, "SELECT table_name AS t FROM information_schema.tables WHERE table_schema = 'stowmesh' "
                   "AND table_name LIKE %(p)s", p="reconcil%")
    assert tables == []
    w.received_stock("X100", 1, to=w.a1)
    f = outbox.fetch(w.db, w.erp, limit=500)
    assert f["messages"] and "acked_through" not in f
    assert "acked_through" not in outbox.ack(w.db, w.erp, f["messages"])
    assert not hasattr(outbox, "acked_through")


# ------------------------------------------------------------------ K6

def test_K6_resend_only_rejected_receipt_part(world):
    """Časť príjmu je vo fronte (ERP ju ešte nevidelo): opätovné odoslanie sa odmietne a správa ostane jedna.
    Skladník znova posielať nesmie; odmietnutú časť kancelária pošle znova raz."""
    w = world
    _item(w, "V5B5")
    doc = w.next_doc("V5P")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "V5B5", 5)])
    _drain(w)
    w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=5, location_id=w.dock)
    part = w.do("close_receipt_part", order_id=o["order_id"])["part_id"]

    def progress():
        return len(_q(w, f"SELECT id FROM {S}.outbox_message WHERE aggregate_kind = 'inbound_order' "
                         "AND aggregate_id = %(o)s AND message_type = 'receipt.progress'", o=o["order_id"]))
    for _ in range(2):
        with pytest.raises(DomainError) as e:
            w.do("resend_receipt_part", ctx=w.clerk_ctx, part_id=part)
        assert e.value.code == "bad_state"
    assert progress() == 1
    w.do("reject_receipt_part", part_id=part, reason="chýba cena")
    with pytest.raises(DomainError) as e:
        w.do("resend_receipt_part", part_id=part)                       # skladník
    assert e.value.code == "forbidden"
    r = w.do("resend_receipt_part", ctx=w.clerk_ctx, part_id=part)
    assert (r["status"], r["send_no"]) == ("queued", 2)
    with pytest.raises(DomainError) as e:
        w.do("resend_receipt_part", ctx=w.clerk_ctx, part_id=part)
    assert e.value.code == "bad_state"
    assert progress() == 1                                              # tá istá správa ide znova (O2, K18)
    keys = []
    while f := outbox.fetch(w.db, w.erp, limit=500)["messages"]:
        outbox.ack(w.db, w.erp, f)
        keys += [m["idempotency_key"] for m in f
                 if m["message_type"] == "receipt.progress" and m["payload"]["part_id"] == part]
    assert keys == [f"receipt_part:{part}:2"]                           # ERP rozpozná nové odoslanie
    w.do("ack_receipt_part", part_id=part)
    _drain(w)
    w.do("close_receipt", order_id=o["order_id"], confirm_discrepancies=True)


def test_K6_seen_part_rejected_only_by_erp_answer(world):
    """ERP časť dostalo (fetch): kancelária ju bez odpovede ERP odmietnuť nesmie — resend by ten istý príjem poslal
    znova. Odpoveď ERP pre iné ako aktuálne odoslanie tiež nie. Až nack ERP na odoslanie 1 dovolí resend; ERP
    dostane 5 ks v odoslaní 1 (odmietnuté) a 5 ks v odoslaní 2 — zaúčtované iba raz."""
    w = world
    send = _erp(w)
    _item(w, "V5B5S")
    doc = w.next_doc("V5PS")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "V5B5S", 5)])
    _drain(w)
    w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=5, location_id=w.dock)
    part = w.do("close_receipt_part", order_id=o["order_id"])["part_id"]

    def handed():
        out = []
        while f := outbox.fetch(w.db, w.erp, limit=500)["messages"]:
            outbox.ack(w.db, w.erp, f)
            out += [(m["payload"]["send_no"], sum(Decimal(x["qty"]) for x in m["payload"]["lines"])) for m in f
                    if m["message_type"] == "receipt.progress" and m["payload"]["part_id"] == part]
        return out
    assert handed() == [(1, 5)]
    for kw in ({"ctx": w.clerk_ctx}, {}):
        with pytest.raises(DomainError) as e:
            w.do("reject_receipt_part", part_id=part, reason="chýba cena", **kw)
        assert e.value.code == "bad_state"
    with pytest.raises(DomainError) as e:
        w.do("resend_receipt_part", ctx=w.clerk_ctx, part_id=part)
    assert e.value.code == "bad_state"
    assert send("receipt_part", "nack", str(part), 1, {"reason": "chýba cena"})["status"] == "applied"
    assert w.do("resend_receipt_part", ctx=w.clerk_ctx, part_id=part)["send_no"] == 2
    assert handed() == [(2, 5)]
    assert send("receipt_part", "ack", str(part), 2, {})["status"] == "applied"
    _drain(w)
    w.do("close_receipt", order_id=o["order_id"], confirm_discrepancies=True)


def test_K6_requeued_dead_part_still_counts_as_handed(world):
    """Správa časti príjmu zomrela po 10 vydaniach bez potvrdenia — ERP ju mohlo zaúčtovať. Requeue príznak
    „ERP ju dostalo" nezruší (návrh 10 §2): kancelária ju bez odpovede ERP neodmietne, resend nepôjde."""
    w = world
    _erp(w)
    _item(w, "V5B5D")
    doc = w.next_doc("V5PD")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "V5B5D", 5)])
    _drain(w)
    w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=5, location_id=w.dock)
    part = w.do("close_receipt_part", order_id=o["order_id"])["part_id"]
    mid = _q(w, f"SELECT id FROM {S}.outbox_message WHERE message_type = 'receipt.progress' "
                "AND aggregate_id = %(o)s", o=o["order_id"])[0].id
    got = outbox.fetch(w.db, w.erp, limit=500)["messages"]
    assert mid in [m["id"] for m in got]                                # ERP dostalo odoslanie 1, bez ack
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.outbox_message SET attempts = %(n)s, next_attempt_at = created_at WHERE id = %(id)s",
                  {"n": outbox.MAX_ATTEMPTS, "id": mid})
    assert mid in outbox.fetch(w.db, w.erp, limit=500)["dead"]
    assert outbox.requeue(w.db, None, mid)["status"] == "pending"
    for kw in ({"ctx": w.clerk_ctx}, {}):
        with pytest.raises(DomainError) as e:
            w.do("reject_receipt_part", part_id=part, reason="x", **kw)
        assert e.value.code == "bad_state"
    with pytest.raises(DomainError) as e:
        w.do("resend_receipt_part", ctx=w.clerk_ctx, part_id=part)
    assert e.value.code == "bad_state"
    keys = []
    while f := outbox.fetch(w.db, w.erp, limit=500)["messages"]:
        outbox.ack(w.db, w.erp, f)
        keys += [m["idempotency_key"] for m in f if m["id"] == mid]
    assert keys == [f"receipt_part:{part}:1"]                           # requeue = to isté odoslanie, nie nové


# ------------------------------------------------------------------ K18

def test_K18_receipt_closed_waits_for_last_part(world):
    """Posledná časť príjmu dostane nack s opakovaním; receipt.closed sa ERP nevydá, kým časť nie je vybavená."""
    w = world
    _item(w, "V5K18")
    doc = w.next_doc("V5R")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "V5K18", 3)])
    _drain(w)
    w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=3, location_id=w.dock)
    w.do("close_receipt", order_id=o["order_id"])

    def mine(f):
        """Správy tejto príjemky; ostatné (iné testy v spoločnej DB) ERP hneď potvrdí."""
        out = [m for m in f["messages"] if m["aggregate_id"] == o["order_id"]
               and m["aggregate_kind"] == "inbound_order"]
        outbox.ack(w.db, w.erp, [m for m in f["messages"] if m not in out])
        return out
    first = mine(outbox.fetch(w.db, w.erp, limit=500))
    assert [m["message_type"] for m in first] == ["receipt.progress"]   # receipt.closed čaká za časťou
    prog = first[0]
    outbox.nack(w.db, w.erp, prog["id"], "ERP nebeží", lease_token=prog["lease_token"])
    with w.db.begin() as c:                                             # opakovanie hneď na rade
        c.execute(f"UPDATE {S}.outbox_message SET next_attempt_at = created_at WHERE id = %(id)s",
                  {"id": prog["id"]})
    again = mine(outbox.fetch(w.db, w.erp, limit=500))
    assert [m["message_type"] for m in again] == ["receipt.progress"]
    outbox.ack(w.db, w.erp, again)
    f = outbox.fetch(w.db, w.erp, limit=500)
    assert [m["message_type"] for m in mine(f)] == ["receipt.closed"]
    outbox.ack(w.db, w.erp, f["messages"])
    w.do("ack_receipt_part", part_id=prog["payload"]["part_id"])
    _drain(w)


def _mine(w, kind, agg):
    """Vydané správy dokladu; ostatné (iné testy v spoločnej DB) ERP hneď potvrdí."""
    f = outbox.fetch(w.db, w.erp, limit=500)["messages"]
    out = [m for m in f if (m["aggregate_kind"], m["aggregate_id"]) == (kind, agg)]
    outbox.ack(w.db, w.erp, [m for m in f if m not in out])
    return out


def _receipt_closed(w, code):
    doc = w.next_doc("V5S")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", code, 3)])
    _drain(w)
    w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=3, location_id=w.dock)
    w.do("close_receipt", order_id=o["order_id"])
    (prog,) = _mine(w, "inbound_order", o["order_id"])
    assert prog["message_type"] == "receipt.progress"
    return o["order_id"], prog


def test_K18_rejected_part_blocks_receipt_closed(world):
    """ERP správu časti doručenú prijme, potom časť odmietne cez inbox: správa je rejected a receipt.closed čaká.
    Outbox requeue/resolve časti nejde (rozhoduje príkaz časti); resend pošle tú istú správu (to isté seq) s novým
    číslom odoslania a až po nej príde receipt.closed."""
    w = world
    send = _erp(w)
    _item(w, "V5K18R")
    oid, prog = _receipt_closed(w, "V5K18R")
    part = prog["payload"]["part_id"]
    outbox.ack(w.db, w.erp, [prog])
    send("receipt_part", "nack", str(part), 1, {"reason": "chýba cena"})
    assert _q(w, f"SELECT status FROM {S}.outbox_message WHERE id = %(i)s", i=prog["id"])[0].status == "rejected"
    assert _mine(w, "inbound_order", oid) == []                         # receipt.closed čaká
    for fn in (lambda: outbox.requeue(w.db, None, prog["id"]),
               lambda: outbox.resolve(w.db, prog["id"], "ručne", user_id=w.clerk_ctx.user_id)):
        with pytest.raises(DomainError) as e:
            fn()
        assert e.value.code == "bad_state"
    w.do("resend_receipt_part", ctx=w.clerk_ctx, part_id=part)
    (again,) = _mine(w, "inbound_order", oid)
    assert (again["id"], again["idempotency_key"], again["payload"]["send_no"]) == (prog["id"], f"receipt_part:{part}:2", 2)
    outbox.ack(w.db, w.erp, [again])
    assert [m["message_type"] for m in _mine(w, "inbound_order", oid)] == ["receipt.closed"]
    send("receipt_part", "ack", str(part), 2, {})
    _drain(w)


def test_K18_outbox_nack_rejects_part_office_confirms(world):
    """Outbox nack bez opakovania na receipt.progress odmietne aj časť (jeden kanál). Kancelária príjem zaúčtuje
    v ERP ručne a časť potvrdí: správa je resolved a receipt.closed ide ďalej."""
    w = world
    _item(w, "V5K18N")
    oid, prog = _receipt_closed(w, "V5K18N")
    part = prog["payload"]["part_id"]
    with pytest.raises(DomainError):                                    # bez ctx nie je komu zapísať odmietnutie
        outbox.nack(w.db, w.erp, prog["id"], "chýba cena", lease_token=prog["lease_token"], retry=False)
    r = outbox.nack(w.db, w.erp, prog["id"], "chýba cena", lease_token=prog["lease_token"], retry=False,
                    ctx=w.clerk_ctx)
    assert (r["status"], r["part_id"]) == ("rejected", part)
    assert _q(w, f"SELECT status FROM {S}.receipt_part WHERE id = %(p)s", p=part)[0].status == "rejected"
    assert _mine(w, "inbound_order", oid) == []
    w.do("ack_receipt_part", ctx=w.clerk_ctx, part_id=part)
    row = _q(w, f"SELECT status, resolved_by FROM {S}.outbox_message WHERE id = %(i)s", i=prog["id"])[0]
    assert (row.status, row.resolved_by) == ("resolved", w.clerk_ctx.user_id)
    assert [m["message_type"] for m in _mine(w, "inbound_order", oid)] == ["receipt.closed"]
    _drain(w)


# ------------------------------------------------------------------ K5

def test_K5_rejected_message_blocks_document(world):
    """ERP odmietne pick.confirmed (nack bez opakovania): shipment.confirmed tej výdajky čaká, kým kancelária
    nerozhodne. requeue = poslať znova (poradie ostane), resolve = vyriešené ručne v ERP (s poznámkou)."""
    w = world
    _item(w, "V5K5")
    w.received_stock("V5K5", 4, to=_loc(w, "V5K5-01"))
    _drain(w)

    def picked_and_packed():
        oid, (line,), pid = _order(w, [("1", "V5K5", 1)])
        w.do("pick", task_id=_task(w, line), qty=1, parcel_id=pid)
        (pick,) = [m for m in _mine(w, "outbound_order", oid) if m["message_type"] == "pick.confirmed"]
        assert outbox.nack(w.db, w.erp, pick["id"], "doklad v ERP uzavretý", lease_token=pick["lease_token"],
                           retry=False)["status"] == "rejected"
        w.do("close_parcel", parcel_id=pid)
        w.do("pack_order", order_id=oid)
        assert _mine(w, "outbound_order", oid) == []                    # shipment.confirmed čaká za odmietnutou
        return oid, pick

    oid, pick = picked_and_packed()
    outbox.requeue(w.db, None, pick["id"])
    assert [m["message_type"] for m in _mine(w, "outbound_order", oid)] == ["pick.confirmed"]   # znova, v poradí
    _drain(w)

    oid, pick = picked_and_packed()
    with pytest.raises(DomainError) as e:
        outbox.resolve(w.db, pick["id"], " ", user_id=w.clerk_ctx.user_id)
    assert e.value.code == "reason_required"
    assert outbox.resolve(w.db, pick["id"], "výdaj zaúčtovaný ručne (tieňová objednávka)",
                          user_id=w.clerk_ctx.user_id)["status"] == "resolved"
    assert [m["message_type"] for m in _mine(w, "outbound_order", oid)] == ["shipment.confirmed"]
    with pytest.raises(DomainError) as e:
        outbox.resolve(w.db, pick["id"], "znova", user_id=w.clerk_ctx.user_id)
    assert e.value.code == "bad_state"
    _drain(w)


# ------------------------------------------------------------------ K25 (obsah a číslo odoslania)

def test_K25_messages_without_internal_ids(world):
    """pick.confirmed nesie kód artikla v ERP, nie interné item_id skladu; správa má obálku."""
    w = world
    _item(w, "V5K25I")
    w.received_stock("V5K25I", 1, to=_loc(w, "V5K25I-01"))
    _drain(w)
    oid = _picked_order(w, "V5K25I", 1)
    f = outbox.fetch(w.db, w.erp, limit=500)
    outbox.ack(w.db, w.erp, f["messages"])
    (m,) = [m for m in f["messages"] if m["aggregate_id"] == oid and m["message_type"] == "pick.confirmed"]
    assert [set(ln) for ln in m["payload"]["lines"]] == [{"erp_line_id", "erp_item_code", "picked", "short"}]
    assert (m["schema_version"], m["idempotency_key"]) == (1, str(m["id"]))

def test_K25_receipt_part_answer_by_send_no(world):
    """Časť odmietnutá (send_no 1), kancelária ju pošle znova (send_no 2). Neskoré potvrdenie prvého odoslania
    (ack v1) sa neuplatní (superseded, časť čaká ďalej); ack v3 neexistujúceho odoslania je chyba údajov;
    ack v2 časť potvrdí."""
    w = world
    send = _erp(w)
    _item(w, "V5K25P")
    doc = w.next_doc("V5Q")
    o = w.do("create_inbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id=doc, erp_doc_no=doc,
             lines=[("1", "V5K25P", 4)])
    w.do("receive", inbound_line_id=o["lines"][0]["line_id"], qty=4, location_id=w.dock)
    part = w.do("close_receipt_part", order_id=o["order_id"])["part_id"]
    w.do("reject_receipt_part", part_id=part, reason="chýba cena")
    w.do("resend_receipt_part", ctx=w.clerk_ctx, part_id=part)

    def status():
        return _q(w, f"SELECT status FROM {S}.receipt_part WHERE id = %(p)s", p=part)[0].status
    assert send("receipt_part", "ack", str(part), 1, {})["status"] == "superseded"
    assert status() == "queued"
    assert send("receipt_part", "ack", str(part), 3, {})["result"]["error"] == "bad_payload"
    assert send("receipt_part", "ack", str(part), 2, {})["status"] == "applied"
    assert status() == "confirmed"
    _drain(w)
    w.do("close_receipt", order_id=o["order_id"], confirm_discrepancies=True)
    _drain(w)


# ------------------------------------------------------------------ K7

def test_K7_upsert_item_remaps_error_lines(world):
    """Výdajka a príjemka prídu s kódom, ktorý sklad ešte nepozná (riadok error); potom ERP pošle artikel.
    Riadky otvorených dokladov sa premapujú (item_id, stav open), ERP dostane order.ack a nová verzia prejde."""
    w = world
    send = _erp(w)
    _drain(w)
    r = send("outbound_order", "upsert", "V5-B6-O", 1,
             {"warehouse_code": "W1", "erp_doc_no": "V5-B6-O", "lines": [["1", "V5NEW", "2"], ["2", "X100", "1"]]})
    oid = r["result"]["order_id"]
    r2 = send("inbound_order", "upsert", "V5-B6-P", 1,
              {"warehouse_code": "W1", "erp_doc_no": "V5-B6-P", "lines": [["1", "V5NEW", "5"]]})
    assert [x["status"] for x in r["result"]["lines"]] == ["error", "open"]
    assert [x["status"] for x in r2["result"]["lines"]] == ["error"]
    _drain(w)
    ri = send("item", "upsert", "V5NEW", 1, {"sku": "V5-NEW", "name": "Nový"})
    assert ri["status"] == "applied"
    item_id = ri["result"]["item_id"]
    assert sorted(x["kind"] for x in ri["result"]["remapped"]) == ["inbound_order", "outbound_order"]
    acks = [m for m in outbox.fetch(w.db, w.erp, limit=500)["messages"] if m["message_type"] == "order.ack"]
    assert sorted(m["aggregate_id"] for m in acks) == sorted([oid, r2["result"]["order_id"]])

    def lines():
        return ([(x.item_id, x.status) for x in _q(w, f"SELECT item_id, status FROM {S}.outbound_line "
                                                      "WHERE order_id = %(o)s AND line_no = 1", o=oid)],
                [(x.item_id, x.status) for x in _q(w, f"SELECT item_id, status FROM {S}.inbound_line "
                                                      "WHERE order_id = %(o)s", o=r2["result"]["order_id"])])
    assert lines() == ([(item_id, "open")], [(item_id, "open")])
    r3 = send("outbound_order", "upsert", "V5-B6-O", 2,
              {"warehouse_code": "W1", "erp_doc_no": "V5-B6-O", "lines": [["1", "V5NEW", "3"], ["2", "X100", "1"]]})
    assert r3["status"] == "applied"
    assert lines()[0] == [(item_id, "open")]
    w.do("cancel_order", order_id=oid, reason="koniec testu")
    with w.db.connect() as c:
        assert check(c) == {}


# ------------------------------------------------------------------ K25 (súbeh doručenia)

def test_K25_concurrent_delivery(world, monkeypatch):
    """To isté doručenie trikrát naraz = jedno order.ack; v1 a v2 novej výdajky naraz = doklad vo verzii 2
    (kto prehrá založenie, uplatní sa ako zmena; staršia verzia skončí superseded)."""
    import time
    from tests.test_concurrency_v4 import ROUNDS, _parallel
    real_emit = inbox.emit

    def slow_emit(*a, **kw):          # rozšíri okno medzi čítaním stavu správy a zápisom výsledku v _finish
        time.sleep(0.2)
        return real_emit(*a, **kw)
    monkeypatch.setattr(inbox, "emit", slow_emit)
    w = world
    send = _erp(w)
    _drain(w)
    for r in range(max(5, ROUNDS // 3)):
        doc = f"V5-K25-{r}"
        body = {"warehouse_code": "W1", "erp_doc_no": doc, "lines": [["1", "X100", "1"]]}
        res, errors = _parallel(*[lambda: send("outbound_order", "upsert", doc, 1, body)] * 3)
        assert not errors, errors
        assert {x["status"] for x in res} == {"applied"}
        acks = _q(w, f"SELECT id FROM {S}.outbox_message WHERE message_type = 'order.ack' "
                     "AND aggregate_kind = 'outbound_order' AND aggregate_id = %(o)s", o=res[0]["result"]["order_id"])
        assert len(acks) == 1, (r, acks)
        _drain(w)

        doc2 = f"V5-K25-V-{r}"
        b1 = {"warehouse_code": "W1", "erp_doc_no": doc2, "lines": [["1", "X100", "1"]]}
        b2 = {"warehouse_code": "W1", "erp_doc_no": doc2, "lines": [["1", "X100", "2"]]}
        res, errors = _parallel(lambda: send("outbound_order", "upsert", doc2, 1, b1),
                                lambda: send("outbound_order", "upsert", doc2, 2, b2))
        assert not errors, errors
        assert res[1]["status"] == "applied", res
        assert res[0]["status"] in ("applied", "superseded"), res
        o = _q(w, f"SELECT id, erp_version FROM {S}.outbound_order WHERE erp_doc_id = %(d)s", d=doc2)[0]
        assert o.erp_version == 2
        assert [x.qty_ordered for x in _q(w, f"SELECT qty_ordered FROM {S}.outbound_line WHERE order_id = %(o)s "
                                     "AND status <> 'cancelled'", o=o.id)] == [Decimal(2)]
        for d in (doc, doc2):
            w.do("cancel_order", order_id=_q(w, f"SELECT id FROM {S}.outbound_order WHERE erp_doc_id = %(d)s",
                                             d=d)[0].id, reason="koniec testu")
        _drain(w)
    with w.db.connect() as c:
        assert check(c) == {}


# ------------------------------------------------------------------ K8

def test_K8_cross_scan_swaps_only_needed_qty(world):
    """A má 10 ks rezervovaných na L, B 1 ks na M. Skladník B vezme 1 ks na L (krížový sken) — preplánuje sa
    iba 1 ks rezervácie A (výmena s B), nie celá; A nie je nedodaná a B krok zopakuje."""
    w = world
    iid = _item(w, "V5C1")
    L, M = _loc(w, "V5C1-01", 10), _loc(w, "V5C1-02", 20)
    w.received_stock("V5C1", 10, to=L)
    oa, (la,), _ = _order(w, [("1", "V5C1", 10)])
    w.received_stock("V5C1", 1, to=M)
    ob, (lb,), pb = _order(w, [("1", "V5C1", 1)])
    r = w.do("pick", task_id=_task(w, lb), qty=1, parcel_id=pb, location_id=L)
    assert (r["status"], r["code"]) == ("pending_replan", "reserved_by_other")
    res = [w.do("process_replan", ctx=w.boss_ctx, request_id=rid) for rid in r["replan_ids"]]
    assert [Decimal(x["swapped"]) for x in res] == [1]
    # A si vymenila 1 ks s B: 9 ks na L, 1 ks na M; nikto nie je nedodaný
    ln = _q(w, f"SELECT qty_allocated, qty_short FROM {S}.outbound_line WHERE id = %(l)s", l=la)[0]
    assert (ln.qty_allocated, ln.qty_short) == (10, 0)
    assert w.stock(L, iid) == (Decimal(10), Decimal(10)) and w.stock(M, iid) == (Decimal(1), Decimal(1))
    r = w.do("pick", task_id=_task(w, lb), qty=1, parcel_id=pb, location_id=L)      # B zopakuje krok
    assert r.get("status") != "pending_replan", r
    assert _q(w, f"SELECT status FROM {S}.outbound_order WHERE id = %(o)s", o=ob)[0].status == "picked"
    assert w.stock(M, iid) == (Decimal(1), Decimal(1))                                # zvyšok A čaká na M
    for oid in (ob, oa):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    with w.db.connect() as c:
        assert check(c) == {}


# ------------------------------------------------------------------ K9

def test_K9_order_stuck_in_picking_after_moot_replan(world):
    """B naskenuje miesto rezervované pre A (replan pre rezerváciu A); A potom vychysta celú rezerváciu.
    process_replan už nemá čo robiť — výdajka A má prejsť do picked; dnes ostane picking a nedá sa zabaliť."""
    w = world
    _item(w, "V5C2")
    a, b = _loc(w, "V5C2-01", 10), _loc(w, "V5C2-02", 20)
    w.received_stock("V5C2", 5, to=a)
    w.received_stock("V5C2", 5, to=b)
    oa, (la,), pa = _order(w, [("1", "V5C2", 5)])
    ob, (lb,), pb = _order(w, [("1", "V5C2", 5)])
    r = w.do("pick", task_id=_task(w, lb), qty=5, parcel_id=pb, location_id=a)
    assert r["code"] == "reserved_by_other"
    w.do("pick", task_id=_task(w, la), qty=5, parcel_id=pa, location_id=a)
    res = w.do("process_replan", ctx=w.boss_ctx, request_id=r["replan_ids"][0])
    assert res["lines"] == []
    assert _q(w, f"SELECT status FROM {S}.outbound_line WHERE id = %(l)s", l=la)[0].status == "picked"
    assert _q(w, f"SELECT status FROM {S}.outbound_order WHERE id = %(o)s", o=oa)[0].status == "picked"
    w.do("close_parcel", parcel_id=pa)
    w.do("pack_order", ctx=w.clerk_ctx, order_id=oa)
    w.do("cancel_order", order_id=ob, reason="koniec testu")
    with w.db.connect() as c:
        assert check(c) == {}


def test_K9_moot_replan_moves_order(world):
    """Požiadavka not_found na rezerváciu, ktorú skladník medzitým celú vychystal: výdajka prejde do picked
    hneď pri vychystaní a process_replan požiadavku len uzavrie."""
    from stowmesh.core import Replan, add_replan
    from stowmesh.domain import _allowed
    w = world
    iid = _item(w, "V5C9")
    a = _loc(w, "V5C9-01", 10)
    w.received_stock("V5C9", 5, to=a)
    oa, (la,), pa = _order(w, [("1", "V5C9", 5)])
    al = _q(w, f"SELECT id FROM {S}.allocation WHERE outbound_line_id = %(l)s AND status = 'open'", l=la)[0].id
    with w.db.begin() as c:
        c.allowed = _allowed(w.db, c)
        rid = add_replan(c, w.boss_ctx, Replan(w.wh, a, iid, al, "not_found"))
    w.do("pick", task_id=_task(w, la), qty=5, parcel_id=pa, location_id=a)
    assert _q(w, f"SELECT status FROM {S}.outbound_order WHERE id = %(o)s", o=oa)[0].status == "picked"
    assert w.do("process_replan", ctx=w.boss_ctx, request_id=rid)["status"] == "done"
    with w.db.connect() as c:
        assert check(c) == {}


# ------------------------------------------------------------------ K15

def test_K15_second_not_found_applies_to_new_location(world):
    """Regresia K15: prvé „Nenašiel som“ na L1 presunie rezerváciu na L2. Druhé (dvojité ťuknutie, stále na L1)
    sa odmietne (not_at_location) a neuplatní sa na L2 — rezervácia na L2 ostane, kontrola aj signál iba na L1."""
    w = world
    _item(w, "V5C4")
    L1, L2 = _loc(w, "V5C4-01", 10), _loc(w, "V5C4-02", 20)
    w.received_stock("V5C4", 2, to=L1)
    w.received_stock("V5C4", 2, to=L2)
    _, (la,), _ = _order(w, [("1", "V5C4", 2)])
    t = _task(w, la)
    r = w.do("pick_short", task_id=t, location_id=L1)
    assert Decimal(r["reallocated"]) == 2
    with pytest.raises(DomainError) as e:
        w.do("pick_short", task_id=t, location_id=L1)                  # rezervácia je už na L2
    assert e.value.code == "not_at_location" and e.value.data["location_id"] == L2
    open_qty = _q(w, f"SELECT SUM(a.qty - a.picked_qty - a.short_qty) AS q FROM {S}.allocation a "
                     f"JOIN {S}.stock s ON s.id = a.stock_id WHERE a.outbound_line_id = %(ln)s AND s.location_id = %(loc)s",
                  ln=la, loc=L2)[0].q
    assert Decimal(open_qty) == 2
    checks = {x.location_id for x in _q(w, f"SELECT location_id FROM {S}.stock_check WHERE status = 'open' "
                                           "AND reason = 'not_found'")}
    signals = {x.location_id for x in _q(w, f"SELECT location_id FROM {S}.stock_signal WHERE kind = 'not_found'")}
    assert checks == {L1} and signals == {L1}
    with w.db.connect() as c:
        assert check(c) == {}


# ------------------------------------------------------------------ K14

def test_K14_count_shortage_lost_on_race(world, monkeypatch):
    """Inventúra našla 1 ks z 4 (všetky rezervované pre A) — čaká odpis 3 ks. process_replan prečíta rezervácie
    (A), a kým zamkne výdajky, A sa zruší a B zarezervuje tie isté 4 ks. Súbeh je prevedený deterministicky:
    zrušenie A a rezervácia B bežia v iných spojeniach tesne pred prvým zámkom (to isté poradie ako dve vlákna).
    Regresný: B si čakajúci odpis nezarezervuje (dostane 1 ks) a 3 ks sa odpíšu z voľnej zásoby — od S1 to spraví už
    dorezervovanie po storne (spracuje otvorené požiadavky artikla), inak process_replan po zámkoch zistí inú množinu
    rezervácií a zopakuje sa."""
    w = world
    iid = _item(w, "V5C5")
    L = _loc(w, "V5C5-01", 10)
    w.received_stock("V5C5", 4, to=L)
    oa, _, _ = _order(w, [("1", "V5C5", 4)])
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[L])["count_id"]
    w.do("count_scan", count_id=cid, location_id=L, item_id=iid, qty=1)
    with w.deferred_replans():                                      # súbeh sa robí na ručnom process_replan (M1)
        w.do("finish_location", count_id=cid, location_id=L)
    req = _q(w, f"SELECT id, writeoff_qty FROM {S}.replan_request WHERE status = 'open' AND reason = 'count_shortage' "
                "AND location_id = %(l)s", l=L)[0]
    assert req.writeoff_qty == 3

    orig, between = outbound_mod.lock_ids, {}

    def lock_ids(c, table, ids):       # S3: požiadavka sa zamyká až po výdajkách — súbeh ide pred prvý zámok
        if table == "outbound_order" and not between:
            between["busy"] = True                       # dorezervovanie po storne volá lock_ids tiež
            between["cancel"] = w.do("cancel_order", ctx=w.clerk_ctx, order_id=oa, reason="storno")["status"]
            between["b"] = _order(w, [("1", "V5C5", 4)], release=False)[0]
        return orig(c, table, ids)
    monkeypatch.setattr(outbound_mod, "lock_ids", lock_ids)
    res = w.do("process_replan", ctx=w.boss_ctx, request_id=req.id)
    monkeypatch.undo()
    assert between["cancel"] == "cancelled"
    assert res["status"] == "done"          # S1: odpis spraví už dorezervovanie po storne, inak process_replan
    assert Decimal(res.get("written_off", 3)) == 3 and res.get("lines", []) == []
    assert _q(w, f"SELECT status FROM {S}.replan_request WHERE id = %(r)s", r=req.id)[0].status == "done"
    assert w.stock(L, iid) == (Decimal(1), Decimal(1))
    assert _q(w, f"SELECT qty_allocated FROM {S}.outbound_line WHERE order_id = %(o)s",
              o=between["b"])[0].qty_allocated == 1                 # čakajúci odpis 3 ks si B nezarezervovala
    with w.db.connect() as c:
        assert check(c) == {}
    w.do("cancel_order", order_id=between["b"], reason="koniec testu")


# ------------------------------------------------------------------ K16

def test_K16_pick_from_quarantine_location(world):
    """Rezervácia je na bežnom mieste; skladník naskenuje karanténu s tým istým artiklom — vychystanie má byť
    odmietnuté; dnes sa tovar z karantény dostane do balíka."""
    w = world
    _item(w, "V5C8")
    L = _loc(w, "V5C8-01", 10)
    Q = _loc(w, "V5C8-KAR", 90, kind="quarantine")
    w.received_stock("V5C8", 3, to=L)
    w.received_stock("V5C8", 3, to=Q)
    oa, (la,), pa = _order(w, [("1", "V5C8", 3)])
    assert {x.location_id for x in _q(w, f"SELECT s.location_id FROM {S}.allocation a JOIN {S}.stock s "
                                         "ON s.id = a.stock_id WHERE a.order_id = %(o)s", o=oa)} == {L}
    with pytest.raises(DomainError) as e:
        w.do("pick", task_id=_task(w, la), qty=3, parcel_id=pa, location_id=Q)
    assert e.value.code == "not_pickable"
    r = w.do("pick", task_id=_task(w, la), qty=3, parcel_id=pa, location_id=L)
    assert r["order_status"] == "picked"
    src = _q(w, f"SELECT m.from_location_id FROM {S}.stock s JOIN {S}.stock_movement m ON m.stock_to_id = s.id "
                "WHERE s.parcel_id = %(p)s AND m.kind = 'pick'", p=pa)
    assert [x.from_location_id for x in src] == [L]
    with w.db.connect() as c:
        assert check(c) == {}


# ------------------------------------------------------------------ K10 + K17

def test_K10_cancel_races_tag_swap(world, monkeypatch):
    """Storno výdajky X prečíta jej rezerváciu x (nálepka K1) a kým ju zamkne, skladník výdajky Y vezme tovar
    z K1 — výmena nálepiek (Z31) uzavrie x a založí x' pre X na nálepke K2, bez zámku výdajky X. Súbeh je prevedený
    deterministicky: výmena beží v inom spojení medzi čítaním a zámkom rezervácií storna. Regresný: storno po
    zámkoch zistí inú množinu rezervácií, zopakuje sa a uvoľní aj x'; bez K17 (PG FOR UPDATE) by výmena čakala
    na zámok výdajky X (kontrola FK) a test by uviazol."""
    import stowmesh.core as core_mod
    w = world
    iid = _item(w, "V5K10")
    L = _loc(w, "V5K10-01", 10)
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.item SET tag_tracked = %(t)s WHERE id = %(i)s", {"t": True, "i": iid})
    k1, k2 = w.tags(2)
    w.set("tags_enabled", 1)
    try:
        w.received_stock("V5K10", 2, to=L, tag_code=k1)
        w.received_stock("V5K10", 2, to=L, tag_code=k2)
        ox, (lx,), _ = _order(w, [("1", "V5K10", 2)])
        oy, (ly,), py = _order(w, [("1", "V5K10", 2)])
        tag_x = _q(w, f"SELECT l.code FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
                      f"JOIN {S}.location l ON l.id = s.location_id WHERE a.order_id = %(o)s", o=ox)[0].code

        orig, between = core_mod.lock_ids, {}

        def lock_ids(c, table, ids):
            if table == "allocation" and not between:
                between["pick"] = w.do("pick", task_id=_task(w, ly), qty=2, parcel_id=py, tag_code=tag_x)
            return orig(c, table, ids)
        monkeypatch.setattr(core_mod, "lock_ids", lock_ids)
        r = w.do("cancel_order", ctx=w.clerk_ctx, order_id=ox, reason="storno")
        monkeypatch.undo()
        assert between["pick"]["order_status"] == "picked"
        assert r["status"] == "cancelled"
        assert _q(w, f"SELECT id FROM {S}.allocation WHERE order_id = %(o)s AND status = 'open'", o=ox) == []
        with w.db.connect() as c:
            assert check(c) == {}
    finally:
        w.set("tags_enabled", 0)


# ------------------------------------------------------------------ K26

def test_K26_rejected_step_repeated_with_same_id(world):
    """Čítačka zopakuje odmietnutý krok s tým istým ID (výpadok siete): signály sa nezapíšu znova a opakovanie
    vráti tie isté otvorené požiadavky na preplánovanie (predtým 3× other_location_pick a replan_ids: [])."""
    w = world
    iid = _item(w, "V5K26")
    L, M, E = _loc(w, "V5K26-01", 10), _loc(w, "V5K26-02", 20), _loc(w, "V5K26-03", 30)
    w.received_stock("V5K26", 10, to=L)
    oa, _, _ = _order(w, [("1", "V5K26", 10)])
    w.received_stock("V5K26", 1, to=M)
    ob, (lb,), pb = _order(w, [("1", "V5K26", 1)])

    def signals(kind, loc):
        return _q(w, f"SELECT COUNT(*) AS n FROM {S}.stock_signal WHERE kind = %(k)s AND location_id = %(l)s "
                     "AND item_id = %(i)s", k=kind, l=loc, i=iid)[0].n

    step = uuid.uuid4()
    first = [w.step("pick", step, task_id=_task(w, lb), qty=1, parcel_id=pb, location_id=L) for _ in range(3)]
    assert [(r["status"], r["code"]) for r in first] == [("pending_replan", "reserved_by_other")] * 3
    assert first[0]["replan_ids"] and first[1]["replan_ids"] == first[2]["replan_ids"] == first[0]["replan_ids"]
    assert signals("other_location_pick", M) == 1

    # odmietnutie bez preplánovania (prázdne miesto): rovnaké ID 3× = jeden signál found_here
    step2 = uuid.uuid4()
    for _ in range(3):
        with pytest.raises(DomainError) as e:
            w.step("pick", step2, task_id=_task(w, lb), qty=1, parcel_id=pb, location_id=E)
        assert e.value.code == "insufficient_stock"
    assert signals("found_here", E) == 1
    # to isté ID s opravenými údajmi (skladník naskenoval správne miesto) nie je step_conflict
    r = w.step("pick", step2, task_id=_task(w, lb), qty=1, parcel_id=pb, location_id=M)
    assert r["order_status"] == "picked"
    for rid in first[0]["replan_ids"]:
        w.do("process_replan", ctx=w.boss_ctx, request_id=rid)
    for oid in (ob, oa):
        w.do("cancel_order", order_id=oid, reason="koniec testu")
    with w.db.connect() as c:
        assert check(c) == {}


def test_K26_mssql_snapshot_conflict_is_retryable():
    """SQL Server 3960 (konflikt zápisu pri SNAPSHOT) je to isté ako PG 40001 — transakcia sa zopakuje."""
    import pymssql
    from stowmesh.db import DatabaseError, is_retryable
    assert is_retryable(DatabaseError(pymssql.OperationalError(3960, b"Snapshot isolation transaction aborted")))
    assert not is_retryable(DatabaseError(pymssql.OperationalError(547, b"FK")))


# ------------------------------------------------------------------ K12

def test_K12_adapter_reads_only_own_erp(world, own):
    """Regresia K12: token adaptéra ERP2 nevidí doklady ERP1 (meno, adresa odberateľa), nesmie do skladových
    čítaní, inbox/process spracuje iba správy svojho ERP a process_replan adaptér nesmie."""
    from tests.test_api_erp import Erp
    w, api = own, Erp(own)
    r = api.msg(api.adapter, "outbound_order", "upsert", "V5-K12", 1, warehouse_code="W1", erp_doc_no="V5-K12",
                customer_ref="Jana Tajná", lines=[{"erp_line_id": "1", "item_code": "X100", "qty": 1}])
    oid = r.json()["result"]["order_id"]
    assert api.get(f"/v1/outbound-orders/{oid}", api.adapter).status_code == 200
    assert api.get(f"/v1/outbound-orders/{oid}", api.adapter2).status_code == 404
    assert api.get("/v1/outbound-orders", api.adapter2).json()["rows"] == []
    assert api.get("/v1/outbound-orders", api.adapter2, erp_system_id=w.erp).status_code == 403
    assert [x["order_id"] for x in api.get("/v1/outbound-orders", api.adapter).json()["rows"]] == [oid]
    assert api.get("/v1/outbound-orders", api.office).status_code == 200              # kancelária vidí všetko
    for path, params in (("/v1/stock", {}), ("/v1/movements", {"item_id": w.x}), ("/v1/work/pick", {}),
                         ("/v1/waves", {"warehouse_id": w.wh}), ("/v1/parcels/1", {}), ("/v1/shipments/1", {})):
        r = api.get(path, api.adapter, **params)
        assert (r.status_code, r.json()["error"]) == (403, "erp_adapter"), path
    assert api.get("/v1/stock", api.office).status_code == 200

    with w.db.begin() as c:                                                    # správa ERP1 ostala po páde prijatá
        c.execute(f"UPDATE {S}.inbox_message SET status = 'received', processed_at = NULL, line_results = NULL "
                  "WHERE erp_doc_id = 'V5-K12'")
    assert api.post("/v1/inbox/process", api.adapter2).json() == {"processed": []}
    assert _q(w, f"SELECT status FROM {S}.inbox_message WHERE erp_doc_id = 'V5-K12'")[0].status == "received"
    assert len(api.post("/v1/inbox/process", api.adapter).json()["processed"]) == 1

    r = api.post("/v1/commands/process_replan", api.adapter, step_id=str(uuid.uuid4()), request_id=1)
    assert (r.status_code, r.json()["error"]) == (403, "forbidden")


# ------------------------------------------------------------------ K13

def test_K13_pin_guessing_and_login_existence(world, own, monkeypatch):
    """Regresia K13: neexistujúci login sa správa rovnako ako existujúci (počíta pokusy, 429 po piatich, PBKDF2
    naprázdno); jedno zariadenie po PIN_DEVICE_FAILURES chybách naprieč loginmi zablokuje prihlásenie na ňom,
    nie loginy na iných zariadeniach; PIN kratší ako 6 znakov sa nedá nastaviť."""
    from stowmesh.api import auth
    from stowmesh.api.auth import issue_token, register_device, set_pin
    from tests.test_api import Api
    w, api = own, Api(own)
    hashed = []
    real = auth.verify_pin
    monkeypatch.setattr(auth, "verify_pin", lambda pin, stored: (hashed.append(pin), real(pin, stored))[1])

    def codes(token, login, pin="000000", n=6):
        out = [api.post("/v1/auth/login", token, login=login, pin=pin) for _ in range(n)]
        return [(r.status_code, r.json().get("error")) for r in out]

    register_device(w.db, "RF-03")
    rf3 = issue_token(w.db, "RF-03")
    expected = [(401, "bad_login")] * 5 + [(429, "pin_locked")]
    assert codes(api.rf1, "jano") == expected
    assert codes(rf3, "nikto") == expected                          # neexistujúci login: rovnaká odpoveď
    assert len(hashed) == 10                                       # PBKDF2 aj pre neexistujúci login

    for dev in ("RF-04", "RF-05"):
        register_device(w.db, dev)
    rf4, rf5 = issue_token(w.db, "RF-04"), issue_token(w.db, "RF-05")
    for k in range(auth.PIN_DEVICE_FAILURES):                       # hádanie naprieč loginmi z jedného zariadenia
        assert codes(rf4, f"hadam{k}", n=1) == [(401, "bad_login")]
    assert codes(rf4, "ucto", "567890", n=1) == [(429, "device_locked")]
    api.login(rf5, "ucto", "567890")                                # na inom zariadení sa ucto prihlási

    # vlastné úspešné prihlásenie medzi pokusmi nemaže limit zariadenia (inak neobmedzené hádanie naprieč loginmi)
    register_device(w.db, "RF-06")
    rf6 = issue_token(w.db, "RF-06")
    got, half = [], (auth.PIN_DEVICE_FAILURES - 1) // 2
    for k in range(2):
        for i in range(half):
            got += codes(rf6, f"hadamX{k}_{i}", n=1)
        api.login(rf6, "ucto", "567890")
    for i in range(auth.PIN_DEVICE_FAILURES - 2 * half + 1):
        got += codes(rf6, f"hadamX2_{i}", n=1)
    assert got == [(401, "bad_login")] * auth.PIN_DEVICE_FAILURES + [(429, "device_locked")]
    assert codes(rf6, "ucto", "567890", n=1) == [(429, "device_locked")]

    # chyby staršie ako okno PIN_LOCK_MINUTES sa nesčítajú (preklepy z minulej zmeny nezamknú čítačku)
    register_device(w.db, "RF-07")
    rf7 = issue_token(w.db, "RF-07")
    for i in range(auth.PIN_DEVICE_FAILURES - 1):
        assert codes(rf7, f"hadamY{i}", n=1) == [(401, "bad_login")]
    with w.db.begin() as c:
        c.execute(f"UPDATE {auth.S}.pin_throttle SET window_until = {auth.NOW[c.dialect]} "
                  "WHERE subject = %(s)s", {"s": auth._device_subject(c.scalar(
                      f"SELECT id FROM {auth.S}.device WHERE code = 'RF-07'"))})
    assert codes(rf7, "hadamZ", n=1) == [(401, "bad_login")]
    for _ in range(auth.PIN_DEVICE_FAILURES + 1):                   # úspešné prihlásenia zariadenie nezamknú
        api.login(rf7, "ucto", "567890")

    with pytest.raises(ValueError):
        set_pin(w.db, "jano", "1234")
    set_pin(w.db, "jano", "654321")                                 # nový PIN zruší zámok loginu
    api.login(api.rf1, "jano", "654321")


# ------------------------------------------------------------------ K11

def test_K11_step_id_bound_to_device(world, own):
    """Regresia K11: ID kroku patrí zariadeniu — rovnaký krok z iného zariadenia nedostane cudzí výsledok (kódy
    nálepiek) ani názov cudzieho príkazu; kroky správ z ERP sú vo vlastnom priestore, takže skladník nimi nemôže
    vopred obsadiť krok budúcej správy."""
    from stowmesh.domain import run
    w = own
    with w.db.begin() as c:
        dev2 = _insert(c, "device", dict(code="RF-K11", kind="scanner"))
    step = uuid.uuid4()
    mine = run(w.db, Ctx(user_id=w.worker, device_id=w.device, client_step_id=step), "print_tags",
               warehouse_id=w.wh, count=1)
    other = run(w.db, Ctx(user_id=w.boss, device_id=dev2, client_step_id=step), "print_tags",
                warehouse_id=w.wh, count=1)
    assert "replayed" not in other and other["codes"] != mine["codes"]
    again = run(w.db, Ctx(user_id=w.worker, device_id=w.device, client_step_id=step), "print_tags",
                warehouse_id=w.wh, count=1)
    assert again["replayed"] is True and again["codes"] == mine["codes"]

    send = _erp(w)
    with w.db.connect() as c:
        nxt = (c.scalar(f"SELECT MAX(id) FROM {S}.inbox_message") or 0) + 1
    taken = uuid.uuid5(inbox.STEP_NS, f"inbox:{nxt}")                # predvídateľné ID kroku budúcej správy
    run(w.db, Ctx(user_id=w.worker, device_id=w.device, client_step_id=taken), "print_tags", warehouse_id=w.wh,
        count=1)
    r = send("item", "upsert", "V5-K11", 1, {"sku": "V5-K11", "name": "K11"})
    assert (r["message_id"], r["status"]) == (nxt, "applied"), r


def test_K26_api_token_session_of_same_device_and_user(world, own):
    """Regresia K26 (zvyšok): token relácie patrí zariadeniu a používateľovi tej relácie — databáza odmietne
    token, ktorý by reláciu jedného zariadenia pripísal inému zariadeniu alebo používateľovi."""
    from stowmesh.db import IntegrityError
    w = own
    with w.db.begin() as c:
        dev2 = _insert(c, "device", dict(code="RF-K26", kind="scanner"))
        sid = _insert(c, "work_session", dict(user_id=w.worker, device_id=w.device))
        _insert(c, "api_token", dict(token_hash="a" * 64, device_id=w.device, user_id=w.worker, session_id=sid),
                returning=False)
    for dev, usr in ((dev2, w.worker), (w.device, w.boss)):
        with pytest.raises(IntegrityError):
            with w.db.begin() as c:
                _insert(c, "api_token", dict(token_hash=uuid.uuid4().hex * 2, device_id=dev, user_id=usr,
                                             session_id=sid), returning=False)


# ------------------------------------------------------------------ K23

def test_K23_count_list_and_movement_logins_by_role(world, own):
    """Regresia K23: zoznam na prepočet (/v1/work/count) prezrádza podozrivé miesta — skladník bez inventúry dostane
    403; v histórii pohybov vidí, čo sa stalo, ale nie kto (user_id, login, device_id), to vidia iba roly signálov."""
    from stowmesh.api.auth import issue_token
    from tests.test_api_reads import Reader
    w, rd = own, Reader(own)
    w.received_stock("X100", 1, to=w.a1)
    cid = w.do("create_count", warehouse_id=w.wh, location_ids=[w.a1])["count_id"]
    with w.db.begin() as c:
        u = _insert(c, "app_user", dict(login="vozik", display_name="Vozíkár"))
        _insert(c, "user_role", dict(user_id=u, role="picker"), returning=False)
    picker = issue_token(w.db, "RF-01", "vozik")

    rows = rd.rows("/v1/work/count", count_id=cid)
    assert len(rows) == 1
    for path in ("/v1/work/count", f"/v1/work/count/{rows[0]['count_location_id']}"):
        r = rd.get(path, token=picker)
        assert (r.status_code, r.json()["error"]) == (403, "forbidden"), path

    mine = rd.rows("/v1/movements", item_id=w.x)
    assert mine and all(m["login"] for m in mine)
    theirs = rd.get("/v1/movements", token=picker, item_id=w.x).json()["rows"]
    assert [m["movement_id"] for m in theirs] == [m["movement_id"] for m in mine]
    assert all((m["user_id"], m["login"], m["device_id"]) == (None, None, None) for m in theirs)


# ------------------------------------------------------------------ K24

def test_K24_api_details(world, own, caplog):
    """Regresia K24: hodnota mimo stĺpca alebo CHECK je 422 invalid_value (nie 500), zoznamy majú hornú hranicu,
    print_tags neberie zariadenie z tela, /v1/parcels/² je 422, nový PIN odhlási používateľa a neočakávaná chyba
    sa zaloguje so stack trace (nie „NoneType: None“)."""
    import logging

    from stowmesh.api.auth import set_pin
    from stowmesh.api.commands import MAX_LIST
    from tests.test_api import Api
    w, api = own, Api(own)
    jano, ucto = api.login(api.rf1, "jano", "123456"), api.login(api.rf2, "ucto", "567890")

    def order(**over):
        args = dict(warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id="V5-K24", erp_doc_no="V5-K24",
                    lines=[["1", "X100", "1"]])
        return api.cmd("create_outbound_order", ucto, **(args | over))

    for over in ({"priority": 2 ** 31}, {"erp_doc_id": "D" * 5000}, {"kind": "spot"}):
        r = order(**over)
        assert (r.status_code, r.json()["error"]) == (422, "invalid_value"), (over, r.text)
    r = order(lines=[[str(k), "X100", "1"] for k in range(MAX_LIST + 1)])
    assert (r.status_code, r.json()["error"]) == (422, "invalid_request")
    assert order().status_code == 200

    r = api.cmd("print_tags", jano, warehouse_id=w.wh, count=1, device_id=999)
    assert (r.status_code, r.json()["error"]) == (422, "invalid_request")
    assert api.cmd("print_tags", jano, warehouse_id=w.wh, count=1).status_code == 200

    for ref in ("²", "1" * 30):
        r = api.client.get(f"/v1/parcels/{ref}", headers={"Authorization": f"Bearer {jano}"})
        assert (r.status_code, r.json()["error"]) == (422, "invalid_request"), ref

    @api.client.app.get("/v1/_k24_boom")
    def boom():
        raise RuntimeError("K24 boom")
    with caplog.at_level(logging.ERROR, logger="stowmesh.api"):
        client = type(api.client)(api.client.app, raise_server_exceptions=False)
        assert client.get("/v1/_k24_boom").status_code == 500
    rec = [r for r in caplog.records if "neočakávaná chyba" in r.getMessage()]
    assert rec and rec[0].exc_info and rec[0].exc_info[0] is RuntimeError

    set_pin(w.db, "jano", "654321")
    r = api.client.get("/v1/auth/me", headers={"Authorization": f"Bearer {jano}"})
    assert (r.status_code, r.json()["error"]) == (401, "invalid_token")
    with w.db.connect() as c:
        assert c.scalar(f"SELECT COUNT(*) FROM {S}.work_session WHERE user_id = %(u)s AND ended_at IS NULL",
                        {"u": w.worker}) == 0
