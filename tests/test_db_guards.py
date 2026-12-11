"""Čo databáza odmietne aj pri ručnom SQL mimo programu (05, časť 4, skupiny A–C) a čo pri obídení programu
odhalí kontrolór invariantov (skupina D). Ten istý zoznam na PostgreSQL aj SQL Serveri."""
import uuid
from datetime import datetime, timezone

import pytest

from stowmesh.db import DatabaseError
from stowmesh.domain import _insert
from stowmesh.invariants import check

S = "stowmesh"
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def st(world):
    """Stav: X na A-01 (10 ks, výdajka si rezervovala 6, 2 už vychystané do balíka), Y na A-02 (5 ks, 2 rezervované)."""
    w = world
    with w.db.begin() as c:
        wh2 = _insert(c, "warehouse", dict(code="W2", name="Druhý sklad"))
        zone2 = _insert(c, "zone", dict(warehouse_id=wh2, code="B", name="B"))
        loc2 = _insert(c, "location", dict(warehouse_id=wh2, zone_id=zone2, code="B-01", kind="storage"))
        zone = c.scalar(f"SELECT zone_id FROM {S}.location WHERE id = %(id)s", {"id": w.a1})
        owner = c.scalar(f"SELECT owner_id FROM {S}.item WHERE id = %(id)s", {"id": w.x})
    (tag,) = w.tags(1)
    stg = w.received_stock("X100", 2, to=w.a3, tag_code=tag)["stock_id"]
    sx = w.received_stock("X100", 10, to=w.a1)["to_stock_id"]
    sy = w.received_stock("Y200", 5, to=w.a2)["to_stock_id"]
    o = w.do("create_outbound_order", warehouse_id=w.wh, erp_system_id=w.erp, erp_doc_id="OBJ-G", erp_doc_no="OBJ-G",
             lines=[("1", "X100", 6), ("2", "Y200", 2)])
    oid, (lx, ly) = o["order_id"], [ln["line_id"] for ln in o["lines"]]
    w.do("allocate", order_id=oid)
    w.do("release", order_id=oid)
    parcel = w.do("open_parcel", order_id=oid, sscc="000000000000000777")["parcel_id"]
    with w.db.connect() as c:
        ax = c.scalar(f"SELECT id FROM {S}.allocation WHERE order_id = %(o)s AND stock_id = %(s)s", {"o": oid, "s": sx})
        ay = c.scalar(f"SELECT id FROM {S}.allocation WHERE outbound_line_id = %(l)s", {"l": ly})
    step = uuid.uuid4()
    px = w.step("pick", step, **w.at(ax), qty=2, parcel_id=parcel)["parcel_stock_id"]
    with w.db.connect() as c:
        lot_x, lot_y = (c.scalar(f"SELECT lot_id FROM {S}.stock WHERE id = %(id)s", {"id": i}) for i in (sx, sy))
        io = c.scalar(f"SELECT MIN(id) FROM {S}.inbound_order")
        tg = c.scalar(f"SELECT id FROM {S}.location WHERE code = %(c)s", {"c": tag})
        lot_tg = c.scalar(f"SELECT lot_id FROM {S}.stock WHERE id = %(id)s", {"id": stg})
        il = c.scalar(f"SELECT MIN(id) FROM {S}.inbound_line WHERE status = 'complete'")
    if w.dialect == "mssql":
        with w.db.begin() as c:
            c.execute("IF USER_ID('app_test') IS NULL CREATE USER app_test WITHOUT LOGIN")
            c.execute("ALTER ROLE stowmesh_app ADD MEMBER app_test")
    return dict(wh=w.wh, wh2=wh2, zone=zone, zone2=zone2, loc2=loc2, a1=w.a1, a3=w.a3, x=w.x, y=w.y, owner=owner,
                erp=w.erp, u=w.worker, dev=w.device, sx=sx, sy=sy, px=px, lot_x=lot_x, lot_y=lot_y, o=oid, lx=lx,
                ly=ly, ax=ax, ay=ay, parcel=parcel, step=step, io=io, doc="OBJ-G", now=NOW, tg=tg, stg=stg,
                lot_tg=lot_tg, il=il)


def classify(dialect, err):
    o = err.orig
    if dialect == "postgresql":
        if o.pgcode == "42501":
            return "immutable" if "nemenná" in str(o) else "denied"
        return {"23514": "check", "23503": "fk", "23505": "unique"}.get(o.pgcode, o.pgcode)
    num, msg = o.args[0], (o.args[1].decode(errors="replace") if len(o.args) > 1 else "")
    if num == 547:
        return "fk" if ("FOREIGN KEY" in msg or "REFERENCE" in msg) else "check"
    if num in (2601, 2627):
        return "unique"
    if num == 50001:
        return "immutable"
    if num in (229, 230, 262, 297, 1088):
        return "denied"
    return f"{num}: {msg[:200]}"


A = [  # (názov, očakávané, SQL, ako aplikácia)
    ("mnozstvo_99999999_R20", "check", "UPDATE {S}.stock SET qty = 99999999 WHERE id = %(sy)s"),
    ("zaporna_zasoba", "check", "UPDATE {S}.stock SET qty = -1 WHERE id = %(sy)s"),
    ("zostatok_pod_rezervovane", "check", "UPDATE {S}.stock SET qty = 1 WHERE id = %(sy)s"),
    ("rezervacia_nad_zostatok_V14", "check", "UPDATE {S}.stock SET allocated_qty = allocated_qty + 4 WHERE id = %(sy)s"),
    ("rezervacia_zasoby_v_baliku", "check", "UPDATE {S}.stock SET allocated_qty = 1 WHERE id = %(px)s"),
    ("rezervacia_nad_objednane", "check",
     "UPDATE {S}.outbound_line SET qty_allocated = qty_ordered + 1 WHERE id = %(ly)s"),
    ("blokovanie_rezervovanej", "check", "UPDATE {S}.stock SET hold_code = 'QC', held_at = %(now)s WHERE id = %(sy)s"),
    ("riadok_bez_vydajky_N2", "fk", "INSERT INTO {S}.outbound_line (order_id, line_no, erp_line_id, erp_item_code, "
                                    "item_id, qty_ordered) VALUES (999999, 1, 'X', 'X', %(x)s, 1)"),
    ("davka_ineho_artikla", "fk", "INSERT INTO {S}.stock (warehouse_id, item_id, lot_id, location_id, qty) "
                                  "VALUES (%(wh)s, %(y)s, %(lot_x)s, %(a3)s, 1)"),
    ("zasoba_na_lokacii_ineho_skladu", "fk", "INSERT INTO {S}.stock (warehouse_id, item_id, lot_id, location_id, qty) "
                                             "VALUES (%(wh)s, %(x)s, %(lot_x)s, %(loc2)s, 1)"),
    ("lokacia_aj_balik", "check", "INSERT INTO {S}.stock (warehouse_id, item_id, lot_id, location_id, parcel_id, qty) "
                                  "VALUES (%(wh)s, %(x)s, %(lot_x)s, %(a3)s, %(parcel)s, 1)"),
    ("duplicitna_zasoba", "unique", "INSERT INTO {S}.stock (warehouse_id, item_id, lot_id, location_id, qty) "
                                    "VALUES (%(wh)s, %(x)s, %(lot_x)s, %(a1)s, 1)"),
    ("duplicitny_doklad_ERP_V16", "unique", "INSERT INTO {S}.outbound_order (warehouse_id, erp_system_id, erp_doc_id, "
                                            "erp_doc_no, kind) VALUES (%(wh)s, %(erp)s, %(doc)s, 'X', 'sale')"),
    ("opakovany_krok_B2", "unique", "INSERT INTO {S}.client_command (step_scope, client_step_id, device_id, command, "
                                    "fingerprint, result) VALUES (%(dev)s, %(step)s, %(dev)s, 'pick', '" + "0" * 64
                                    + "', '{{}}')"),
    ("pohyb_s_cudzou_davkou", "fk", "INSERT INTO {S}.stock_movement (warehouse_id, kind, item_id, lot_id, qty, "
                                    "from_location_id, to_location_id, reason_code, stock_from_id, user_id) "
                                    "VALUES (%(wh)s, 'move', %(y)s, %(lot_x)s, 1, %(a1)s, %(a3)s, 'x', %(sx)s, %(u)s)"),
    ("pick_bez_balika_a_rezervacie", "check", "INSERT INTO {S}.stock_movement (warehouse_id, kind, item_id, lot_id, "
                                              "qty, from_location_id, stock_from_id, user_id) "
                                              "VALUES (%(wh)s, 'pick', %(x)s, %(lot_x)s, 1, %(a1)s, %(sx)s, %(u)s)"),
    ("pohyb_na_riadok_inej_davky_Z13", "fk", "INSERT INTO {S}.stock_movement (warehouse_id, kind, item_id, lot_id, "
                                             "qty, from_location_id, to_location_id, stock_from_id, user_id) "
                                             "VALUES (%(wh)s, 'move', %(x)s, %(lot_tg)s, 1, %(a1)s, %(a3)s, %(sx)s, %(u)s)"),
    ("prijem_bez_casti_Z35", "check", "INSERT INTO {S}.stock_movement (warehouse_id, kind, item_id, lot_id, qty, "
                                      "to_location_id, stock_to_id, inbound_line_id, user_id) "
                                      "VALUES (%(wh)s, 'receipt', %(x)s, %(lot_x)s, 1, %(a1)s, %(sx)s, %(il)s, %(u)s)"),
    ("nalepka_v_nalepke_Z31", "check", "INSERT INTO {S}.location (warehouse_id, code, kind, parent_id, parent_kind, "
                                       "tag_item_id) VALUES (%(wh)s, 'TG9999999990', 'tag', %(tg)s, 'tag', %(x)s)"),
    ("nalepka_s_inym_druhom_rodica", "fk", "INSERT INTO {S}.location (warehouse_id, code, kind, parent_id, parent_kind, "
                                           "tag_item_id) VALUES (%(wh)s, 'TG9999999990', 'tag', %(a1)s, 'pick', %(x)s)"),
    ("kod_nalepky_na_regali_E14", "check", "INSERT INTO {S}.location (warehouse_id, zone_id, code, kind) "
                                           "VALUES (%(wh)s, %(zone)s, 'TG9999999990', 'storage')"),
    ("kod_nalepky_ako_ciarovy_kod_E14", "check", "INSERT INTO {S}.item_barcode (item_id, barcode) "
                                                 "VALUES (%(x)s, 'TG0000000018')"),
    ("nalepka_so_zonou_E2", "check", "INSERT INTO {S}.location (warehouse_id, zone_id, code, kind, parent_id, "
                                     "parent_kind, tag_item_id) VALUES (%(wh)s, %(zone)s, 'TG9999999990', 'tag', "
                                     "%(a1)s, 'storage', %(x)s)"),
    ("cudzi_artikel_v_nalepke_E12", "fk", "INSERT INTO {S}.stock (warehouse_id, item_id, lot_id, location_id, "
                                          "tag_item_id, qty) VALUES (%(wh)s, %(y)s, %(lot_y)s, %(tg)s, %(y)s, 1)"),
    ("artikel_nalepky_nesedi_E12", "check", "INSERT INTO {S}.stock (warehouse_id, item_id, lot_id, location_id, "
                                            "tag_item_id, qty) VALUES (%(wh)s, %(y)s, %(lot_y)s, %(tg)s, %(x)s, 1)"),
    ("dve_otvorene_kola_lokacie_Z2", "unique",
     "INSERT INTO {S}.count_doc (warehouse_id, kind, status) VALUES (%(wh)s, 'adhoc', 'counting'); "
     "INSERT INTO {S}.count_location (count_id, warehouse_id, location_id, location_kind, status, started_at) "
     "SELECT MAX(id), %(wh)s, %(a1)s, 'storage', 'counting', %(now)s FROM {S}.count_doc; "
     "INSERT INTO {S}.count_location (count_id, warehouse_id, location_id, location_kind, status, started_at) "
     "SELECT MAX(id), %(wh)s, %(a1)s, 'storage', 'counting', %(now)s FROM {S}.count_doc"),
    ("kolo_lokacie_ineho_skladu_Z7", "fk",
     "INSERT INTO {S}.count_doc (warehouse_id, kind) VALUES (%(wh)s, 'adhoc'); "
     "INSERT INTO {S}.count_location (count_id, warehouse_id, location_id, location_kind) "
     "SELECT MAX(id), %(wh)s, %(loc2)s, 'storage' FROM {S}.count_doc"),
    ("potvrdena_davka_bez_casti_Z35", "check", "UPDATE {S}.lot SET receipt_part_id = NULL, erp_confirmed_at = %(now)s "
                                               "WHERE id = %(lot_x)s"),
    ("pohyb_bez_riadku_zasoby", "check", "INSERT INTO {S}.stock_movement (warehouse_id, kind, item_id, lot_id, qty, "
                                         "from_location_id, to_location_id, reason_code, user_id) "
                                         "VALUES (%(wh)s, 'move', %(x)s, %(lot_x)s, 1, %(a1)s, %(a3)s, 'x', %(u)s)"),
    ("inventurny_pohyb_bez_inventury", "check", "INSERT INTO {S}.stock_movement (warehouse_id, kind, item_id, lot_id, "
                                                "qty, to_location_id, stock_to_id, user_id) "
                                                "VALUES (%(wh)s, 'count', %(x)s, %(lot_x)s, 1, %(a1)s, %(sx)s, %(u)s)"),
    ("rezervacia_cudzieho_artikla", "fk", "INSERT INTO {S}.allocation (outbound_line_id, order_id, stock_id, item_id, "
                                          "warehouse_id, qty) VALUES (%(ly)s, %(o)s, %(sx)s, %(y)s, %(wh)s, 1)"),
    ("rezervacia_v_inom_sklade", "fk", "INSERT INTO {S}.allocation (outbound_line_id, order_id, stock_id, item_id, "
                                       "warehouse_id, qty) VALUES (%(lx)s, %(o)s, %(sx)s, %(x)s, %(wh2)s, 1)"),
    ("rezervacia_riadku_inej_vydajky", "fk", "INSERT INTO {S}.allocation (outbound_line_id, order_id, stock_id, "
                                             "item_id, warehouse_id, qty) VALUES (%(lx)s, 999999, %(sx)s, %(x)s, %(wh)s, 1)"),
    ("zmazanie_vychystanej_rezervacie", "fk", "DELETE FROM {S}.allocation WHERE id = %(ax)s"),
    ("zrusenie_bez_dovodu_B15", "check", "UPDATE {S}.outbound_order SET status = 'cancelled' WHERE id = %(o)s"),
    ("historia_zrusenia_bez_dovodu", "check", "INSERT INTO {S}.status_history (entity, entity_id, from_status, "
                                              "to_status) VALUES ('outbound_order', %(o)s, 'new', 'cancelled')"),
    ("balik_bez_casu_uzavretia_N9", "check", "UPDATE {S}.parcel SET status = 'closed' WHERE id = %(parcel)s"),
    ("sscc_s_pismenom", "check", "INSERT INTO {S}.parcel (warehouse_id, sscc, outbound_order_id) "
                                 "VALUES (%(wh)s, '12345678901234567A', %(o)s)"),
    ("riadok_vydajky_bez_artikla_N7", "check", "INSERT INTO {S}.outbound_line (order_id, line_no, erp_line_id, "
                                               "erp_item_code, qty_ordered) VALUES (%(o)s, 99, 'Q', 'X', 1)"),
    ("riadok_prijmu_bez_artikla", "check", "INSERT INTO {S}.inbound_line (order_id, line_no, erp_line_id, "
                                           "erp_item_code, qty_expected) VALUES (%(io)s, 99, 'Q', 'X', 1)"),
    ("upsert_aj_cancel_tej_istej_verzie_N13", "unique",
     "INSERT INTO {S}.inbox_message (erp_system_id, doc_kind, action, erp_doc_id, erp_version, payload) "
     "VALUES (%(erp)s, 'outbound_order', 'upsert', 'd1', 1, '{{}}'), (%(erp)s, 'outbound_order', 'cancel', 'd1', 1, '{{}}')"),
    ("kod_lokacie_male_pismena", "check", "INSERT INTO {S}.location (warehouse_id, zone_id, code, kind) "
                                          "VALUES (%(wh)s, %(zone)s, 'a-77', 'storage')"),
    ("kod_lokacie_s_medzerou", "check", "INSERT INTO {S}.location (warehouse_id, zone_id, code, kind) "
                                        "VALUES (%(wh)s, %(zone)s, 'A-09 ', 'storage')"),
    ("lokacia_so_zonou_ineho_skladu", "fk", "INSERT INTO {S}.location (warehouse_id, zone_id, code, kind) "
                                            "VALUES (%(wh)s, %(zone2)s, 'Z01', 'storage')"),
    ("mapovanie_na_neexistujuci_artikel", "fk", "INSERT INTO {S}.erp_item_ref (erp_system_id, owner_id, erp_code, "
                                                "item_id) VALUES (%(erp)s, %(owner)s, 'Q', 999999)"),
    # B: nemennosť (aj pre administrátora) a práva aplikačnej roly
    ("zmena_pohybu_B4", "immutable", "UPDATE {S}.stock_movement SET qty = 1"),
    ("zmazanie_pohybu_B4", "immutable", "DELETE FROM {S}.stock_movement"),
    ("zmena_historie_stavov", "immutable", "UPDATE {S}.status_history SET reason = 'x'"),
    ("app_truncate_pohybov", "denied", "TRUNCATE TABLE {S}.stock_movement", True),
    ("app_zmena_pohybu", "denied", "UPDATE {S}.stock_movement SET qty = 1", True),
    ("app_zmazanie_rezervacie", "denied", "DELETE FROM {S}.allocation WHERE id = %(ay)s", True),
    ("app_zapis_prechodov_stavov", "denied", "INSERT INTO {S}.status_transition (entity, from_status, to_status) "
                                             "VALUES ('x', '*', 'y')", True),
    ("app_zmena_signalu_Z30", "denied", "UPDATE {S}.stock_signal SET weight = 1", True),
    ("app_zmena_rozdielu_Z34", "denied", "DELETE FROM {S}.stock_difference", True),
    ("app_zmena_presunu_nalepky", "denied", "UPDATE {S}.tag_move SET reason = 'x'", True),
    ("app_zmena_zadania_inventury_Z18", "denied", "DELETE FROM {S}.count_entry_log", True),
]


@pytest.mark.parametrize("case", A, ids=[c[0] for c in A])
def test_database_rejects(world, st, case):
    name, kind, sql, as_app = (*case, False)[:4]
    with world.db.connect() as conn:
        if as_app:
            conn.discard()                    # EXECUTE AS ostáva v relácii — spojenie sa nevráti do zásobníka
            conn.execute("SET LOCAL ROLE stowmesh_app" if world.dialect == "postgresql"
                         else "EXECUTE AS USER = 'app_test'")
        with pytest.raises(DatabaseError) as err:
            conn.execute(sql.format(S=S), st)
    assert classify(world.dialect, err.value) == kind, str(err.value.orig)[:300]


def _as_reader(world, sql):
    """Príkaz pod účtom stowmesh_read (každý na vlastnom spojení — PG po chybe zruší celú transakciu)."""
    if world.dialect == "mssql":
        with world.db.begin() as c:
            c.execute("IF USER_ID('read_test') IS NULL CREATE USER read_test WITHOUT LOGIN")
            c.execute("ALTER ROLE stowmesh_read ADD MEMBER read_test")
    with world.db.connect() as conn:
        conn.discard()
        conn.execute("SET LOCAL ROLE stowmesh_read" if world.dialect == "postgresql"
                     else "EXECUTE AS USER = 'read_test'")
        return conn.all(sql.format(S=S))


@pytest.mark.parametrize("sql", ["SELECT pin_hash FROM {S}.app_user", "SELECT * FROM {S}.app_user",
                                 "SELECT badge FROM {S}.app_user",
                                 "SELECT token_hash FROM {S}.api_token", "SELECT * FROM {S}.api_token"])
def test_reader_does_not_see_secrets_Z16(world, st, sql):
    with pytest.raises(DatabaseError) as err:
        _as_reader(world, sql)
    assert classify(world.dialect, err.value) == "denied", str(err.value.orig)[:300]


def test_reader_sees_everything_else_Z16(world, st):
    assert _as_reader(world, "SELECT id, login, display_name, is_active FROM {S}.app_user")
    _as_reader(world, "SELECT id, device_id, user_id, expires_at, revoked_at FROM {S}.api_token")
    assert _as_reader(world, "SELECT id, qty FROM {S}.stock")
    with pytest.raises(DatabaseError) as err:
        _as_reader(world, "UPDATE {S}.stock SET qty = qty")
    assert classify(world.dialect, err.value) == "denied", str(err.value.orig)[:300]


def _movement_to_other_place(c, st):
    _insert(c, "stock_movement", dict(
        warehouse_id=st["wh"], kind="move", item_id=st["x"], lot_id=st["lot_x"], qty=1, from_location_id=st["a3"],
        stock_from_id=st["sx"], to_location_id=st["a3"], user_id=st["u"]), returning=False)


def _replan_on_closed_allocation(c, st):
    c.execute(f"INSERT INTO {S}.replan_request (warehouse_id, location_id, item_id, allocation_id, reason, created_by) "
              f"SELECT a.warehouse_id, s.location_id, a.item_id, a.id, 'not_found', %(u)s FROM {S}.allocation a "
              f"JOIN {S}.stock s ON s.id = a.stock_id WHERE a.id = %(ax)s", st)
    c.execute(f"UPDATE {S}.allocation SET status = 'cancelled', cancel_reason = 'x' WHERE id = %(ax)s", st)


D = [  # skupina D: ručný SQL prejde, kontrolór ho do rána nájde
    ("presun_rezervacie", "1_stock_allocated", "UPDATE {S}.allocation SET stock_id = %(px)s WHERE id = %(ax)s"),
    ("priamy_zapis_rezervovaneho", "1_stock_allocated", "UPDATE {S}.stock SET allocated_qty = 0 WHERE id = %(sy)s"),
    ("priamy_zapis_vychystaneho", "2_line_sums", "UPDATE {S}.outbound_line SET qty_picked = 0 WHERE id = %(lx)s"),
    ("preskocenie_stavu", "3_last_status_outbound_order",
     "UPDATE {S}.outbound_order SET status = 'shipped' WHERE id = %(o)s"),
    ("riadok_nazad_na_open", "3_last_status_outbound_line",
     "UPDATE {S}.outbound_line SET status = 'open' WHERE id = %(ly)s"),
    ("nepovoleny_prechod_v_historii", "3_history_transition",
     "INSERT INTO {S}.status_history (entity, entity_id, from_status, to_status) "
     "VALUES ('outbound_order', %(o)s, 'picking', 'new')"),
    ("zrusena_vydajka_s_rezervaciou_R9", "4_cancelled_order_holds",
     "UPDATE {S}.outbound_order SET status = 'cancelled', cancel_reason = 'x' WHERE id = %(o)s"),
    ("odoslany_neprazdny_balik_N9", "4_closed_parcel_not_empty",
     "UPDATE {S}.parcel SET status = 'shipped', closed_at = %(now)s, shipped_at = %(now)s WHERE id = %(parcel)s"),
    ("pohyb_mimo_miesta_riadku_Z13", "8_movement_stock_place", _movement_to_other_place),
    ("prijate_mimo_pohybov_Z15", "7_received_vs_movements",
     "UPDATE {S}.inbound_line SET qty_received = qty_received + 1 WHERE id = %(il)s"),
    ("potvrdena_davka_nepotvrdenej_casti", "10_lot_confirmed_part",
     "UPDATE {S}.receipt_part SET status = 'queued', confirmed_at = NULL WHERE id = "
     "(SELECT receipt_part_id FROM {S}.lot WHERE id = %(lot_x)s)"),
    ("riadok_picked_bez_vychystania_Z15", "12_line_status_qty",
     "UPDATE {S}.outbound_line SET status = 'picked' WHERE id = %(ly)s"),
    ("zostatok_mimo_pohybov_V19", "6_stock_vs_movements", "UPDATE {S}.stock SET qty = qty + 1 WHERE id = %(sy)s"),
    ("uloha_s_cudzim_artiklom_K26", "13_task_line_item",
     "UPDATE {S}.task SET item_id = %(y)s WHERE outbound_line_id = %(lx)s"),
    ("poziadavka_na_uzavretu_rezervaciu_K26", "12_replan_closed_allocation", _replan_on_closed_allocation),
]


@pytest.mark.parametrize("case", D, ids=[c[0] for c in D])
def test_checker_finds_bypass(world, st, case):
    name, expected, action = case
    with world.db.connect() as conn:          # bez commit — na konci sa všetko vráti späť
        assert check(conn) == {}
        if callable(action):
            action(conn, st)
        else:
            conn.execute(action.format(S=S), st)
        found = check(conn)
    assert expected in found, found
