"""Umelý sklad (tools/synth.py): rovnaký seed = rovnaký sklad, vymyslené údaje majú správny tvar a scenár sa dá
naplniť hromadne aj cez doménové príkazy na oboch databázach bez nálezu kontrolóra invariantov."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from stowmesh import calibrate, picksim, route, waves
from stowmesh.core import PICKABLE
from stowmesh.db import MS, PG
from tools import synth
from tools.fill_builder import local

# Odtlačok scenára tiny so seed 1. Zmení sa iba pri zámernej zmene generátora — vtedy zvýš GENERATOR_VERSION
# a prepíš odtlačok. Rovnaký odtlačok na Windows aj Linuxe (CI) = generátor nezávisí od platformy.
TINY_SEED1 = "dec8ef8f971991737f71a585b09750a9e94f02be14ae10d108af39cb63e6a608"


@pytest.fixture(scope="module")
def tiny():
    return synth.generate(1, "tiny")


def test_same_seed_same_warehouse(tiny):
    assert tiny.digest == synth.generate(1, "tiny").digest == TINY_SEED1
    assert synth.generate(2, "tiny").digest != tiny.digest
    assert synth.generate(1, "tiny", ["days=4"]).digest != tiny.digest
    # zmena prevádzky nezmení svet (ľudia, artikle, lokácie majú vlastné prúdy náhodných čísel)
    other = synth.generate(1, "tiny", ["orders_per_day=30"])
    assert [w.display for w in other.world.workers] == [w.display for w in tiny.world.workers]
    assert [i.sku for i in other.world.items] == [i.sku for i in tiny.world.items]


def test_invented_data_shape():
    sc = synth.generate(2, "small", ["days=30"])
    w = sc.world
    logins = [x.login for x in w.workers]
    assert len(set(logins)) == len(logins) and all(x.isascii() and x.islower() for x in logins)
    people = [synth.person(synth.Rng(9, "t", k)) for k in range(300)]
    accented = sum(1 for f, s in people if not (f + s).isascii())
    assert 0.2 < accented / len(people) < 0.5                     # asi tretina mien s diakritikou
    assert len({i.sku for i in w.items}) == len(w.items)
    eans = [e for i in w.items for e in i.eans]
    assert len(set(eans)) == len(eans)
    assert all(len(e) == 13 and e[0] == "2" and synth.ean13(e[:12]) == e for e in eans)
    codes = [c for c, _ in w.locations]
    assert len(set(codes)) == len(codes) and all(len(c) <= 20 for c in codes)
    sscc = [s for o in sc.orders for s in o.sscc]
    assert len(set(sscc)) == len(sscc) and all(len(s) == 18 and synth.sscc18(s[:17]) == s for s in sscc)
    # prevádzka obsahuje aj zrušenia, nové verzie dokladu, doplnenie z paletového miesta a nastrčené manká
    assert sc.stats["výdajky zrušené (before)"] + sc.stats["výdajky zrušené (during)"] > 0
    assert any(o.first_lines for o in sc.orders) and sc.shrink and sc.moves


@pytest.mark.parametrize("dialect", (PG, MS))
def test_bulk_fill(tiny, dialect, tmp_path):
    res = synth.bulk(tiny, "sm_test_synth_bulk", (dialect,), quiet=True, rows=str(tmp_path))
    ok, found = res[dialect]
    assert ok, found
    st = res["stats"]
    assert "počiatočný stav: kusy" not in st                       # scenár je sám so sebou v súlade
    # každý nastrčený kus sa nájde: prepočtom po „Nenašiel som“ počas histórie alebo záverečnou inventúrou
    assert st.get("záverečná inventúra: manko kusy", 0) - st.get("inventúra počas histórie: kusy", 0) \
        == sum(x[3] for x in tiny.shrink)


def _morning_preview(db, dr):
    """Ráno po scenári: ERP zarezervuje nočné výdajky a vedúci si pozrie náhľad platných pravidiel
    a porovnanie s pravidlom „každá výdajka zvlášť“."""
    with db.connect() as c:
        heads = c.all("SELECT erp_doc_no, channel, carrier_code, due_at, attrs FROM stowmesh.outbound_order "
                      "ORDER BY erp_doc_no")
        new = c.column("SELECT id FROM stowmesh.outbound_order WHERE status = 'new' ORDER BY id")
    for oid in new:
        dr.erp("allocate", order_id=oid)
    with db.connect() as c:
        cur = waves.preview(c, dr.wh)
        alt = waves.preview(c, dr.wh, rules=[{"name": "One by one", "pick": "discrete"}])
        # vrátený tovar: dávky z vratiek — koľko kusov je blokovaných a koľko sa už znova vydalo
        ret = ("SELECT l.id FROM stowmesh.lot l JOIN stowmesh.inbound_line il ON il.id = l.inbound_line_id "
               "JOIN stowmesh.inbound_order io ON io.id = il.order_id WHERE io.kind = 'customer_return'")
        returns = {"held": c.scalar(f"SELECT COALESCE(SUM(qty), 0) FROM stowmesh.stock WHERE hold_code IS NOT NULL "
                                    f"AND lot_id IN ({ret})"),
                   "sellable": c.scalar(f"SELECT COALESCE(SUM(qty), 0) FROM stowmesh.stock WHERE hold_code IS NULL "
                                        f"AND location_id IS NOT NULL AND lot_id IN ({ret})")}
        back = c.all(f"SELECT s.item_id, i.sku FROM stowmesh.stock s JOIN stowmesh.item i ON i.id = s.item_id "
                     f"WHERE s.hold_code IS NULL AND s.qty > s.allocated_qty AND s.lot_id IN ({ret}) ORDER BY s.id")
        free = back and c.scalar("SELECT SUM(qty - allocated_qty) FROM stowmesh.stock WHERE item_id = %(i)s "
                                 "AND hold_code IS NULL AND location_id IS NOT NULL", {"i": back[0].item_id})
    if back:      # opätovné vydanie: výdajka na všetok voľný tovar artikla siahne aj na kusy z vratky
        o = dr.erp("create_outbound_order", warehouse_id=dr.wh, erp_system_id=dr.erp_id, erp_doc_id="REISSUE",
                   erp_doc_no="REISSUE", lines=[("1", back[0].sku, int(free))])
        dr.erp("allocate", order_id=o["order_id"])
        with db.connect() as c:
            returns["reissued"] = c.scalar(
                f"SELECT COALESCE(SUM(a.qty), 0) FROM stowmesh.allocation a JOIN stowmesh.stock s ON s.id = a.stock_id "
                f"WHERE a.order_id = %(o)s AND a.status = 'open' AND s.lot_id IN ({ret})", {"o": o["order_id"]})
    return {"heads": [(h.erp_doc_no, h.channel, h.carrier_code, h.due_at.astimezone(timezone.utc).replace(tzinfo=None),
                       json.loads(h.attrs) if h.attrs else None) for h in heads],
            "new": len(new), "cur": cur, "alt": {k: alt[k] for k in ("orders", "runs", "total_s", "total_m", "current",
                                                                      "diff")},
            "returns": {k: int(v) for k, v in returns.items()}, "fefo": _fefo(db, dr.sc),
            "scope": _work_scope(db, dr),
            # ranná vlna sa odpracuje podľa pravidiel (E4: batch, spojenie, spoločné balíky); profil s klietkou
            # má vlnu už rozdelenú medzi skladníkov v _work_scope
            "wave": None if dr.w.profile.restricted_zones else dr.work_wave(),
            "history": _history_places(db, dr)}            # až po vlne (zber na vozík je v histórii)


def _scenario_created(c, dr, day, tz):
    """U16: created_at výdajok je skutočný čas behu testu (DB now()), na PG a MSSQL iný. Pre simuláciu sa (bez commitu)
    nahradí časom zo scenára: hodina a minúta vzniku na dni simulácie, staršie dni scenára o toľko dní skôr."""
    created = {o.doc: o.created for o in dr.sc.orders}
    last = max(t.date() for t in created.values())
    for r in c.all("SELECT id, erp_doc_no FROM stowmesh.outbound_order WHERE warehouse_id = %(w)s", {"w": dr.wh}):
        t = created.get(r.erp_doc_no)
        if t is not None:
            at = datetime.combine(day - (last - t.date()), t.time(), tz)
            c.execute("UPDATE stowmesh.outbound_order SET created_at = %(t)s WHERE id = %(i)s", {"t": at, "i": r.id})


def _history_places(db, dr):
    """Simulácia na histórii po rannej vlne: simulácia aj kalibrácia berú miesto, odkiaľ sa tovar vzal z regálu — pri zbere
    na vozík (batch, spojenie) pohyb regál → vozík, nie pick z vozíka do balíka na triedení či spojení."""
    wh = dr.wh
    with db.connect() as c:
        kind = dict((r.id, r.effective_kind) for r in c.all("SELECT id, effective_kind FROM stowmesh.location_effective"))
        last = c.scalar("SELECT MAX(occurred_at) FROM stowmesh.stock_movement WHERE kind = 'pick'")
        day = last.astimezone(picksim._tz(c, wh)).date()
        carted = set(c.column(
            "SELECT DISTINCT m.outbound_line_id FROM stowmesh.stock_movement m JOIN stowmesh.location_effective le "
            "ON le.id = m.to_location_id WHERE m.kind = 'move' AND m.outbound_line_id IS NOT NULL "
            "AND le.effective_kind = 'cart'"))
        _, by_order, _ = picksim.day_tasks(c, wh, day)
        tasks = [t for ts in by_order.values() for t in ts]
        # hodinové uvoľňovanie (predvolené) podľa času vzniku zo scenára — na oboch databázach ten istý
        _scenario_created(c, dr, day, picksim._tz(c, wh))
        sim = picksim.simulate_day(c, wh, day)
        one = picksim.simulate_day(c, wh, day, rules=[{"name": "One by one", "pick": "discrete"}])
        c.rollback()
        a = picksim.datetime.combine(day, picksim.time(0), picksim._tz(c, wh))
        stops = calibrate._stops(c, wh, a, a + timedelta(days=1))
    return {"carted": len(carted), "carted_in_day": sum(1 for t in tasks if t["task_id"] in carted),
            "place_kinds": sorted({kind[p] for t in tasks for p in t["places"]}),
            "stop_kinds": sorted({kind[s["loc"]] for s in stops}), "stops": len(stops),
            "runs": sim["runs"], "lines": sim["lines"], "meters": sim["meters"], "orders": sim["orders"],
            "work_s": sim["work_s"],
            "one": {k: one[k] for k in ("orders", "runs", "lines", "meters", "work_s")}}


def _work_scope(db, dr):
    """Rozsah práce (profil s klietkou): vedúci uvoľní ranné výdajky do vlny; skladník bez klietky berie „Ďalšiu
    prácu“, kým nejaká je (vzatú jazdu vedúci prehodí na seba), a nesmie dostať jazdu s tovarom z klietky —
    tie ostanú pre povereného skladníka."""
    prof = dr.w.profile
    if not prof.restricted_zones:
        return None

    def zones(run_id):
        with db.connect() as c:
            return set(c.column(
                "SELECT DISTINCT z.code FROM stowmesh.task t JOIN stowmesh.allocation a ON a.task_id = t.id "
                "JOIN stowmesh.stock s ON s.id = a.stock_id JOIN stowmesh.location l ON l.id = s.location_id "
                "JOIN stowmesh.zone z ON z.id = l.zone_id WHERE t.pick_run_id = %(r)s AND a.status = 'open'",
                {"r": run_id}))

    with db.connect() as c:
        ids = c.column("SELECT id FROM stowmesh.outbound_order WHERE status = 'allocated' AND wave_id IS NULL "
                       "ORDER BY id")
    boss_id = dr.user[dr.boss][0]
    dr.do(dr.boss, "create_wave", device=False, warehouse_id=dr.wh, order_ids=ids, release=True)
    restricted, cleared = dr.w.workers[-1].login, dr.w.workers[1].login
    took = []
    while True:
        r = dr.do(restricted, "take_next_run", device=False, warehouse_id=dr.wh)
        if not r.get("run_id"):
            break
        took.append(zones(r["run_id"]))
        dr.do(dr.boss, "assign_run", device=False, run_id=r["run_id"], user_id=boss_id)
    k = set(prof.restricted_zones)
    with db.connect() as c:
        runs = c.all("SELECT * FROM stowmesh.pick_run WHERE status = 'open' ORDER BY id")
        left = [zones(r.id) for r in runs]
        # jazdy z klietky môžu čakať na predošlú časť (pass), preto rozsah práce priamo: poverený ich smie, druhý nie
        m = route.model(c, dr.wh)
        cage = [r for r, z in zip(runs, left) if z & k]
        allowed = {who: sum(1 for r in cage if waves._run_allowed(c, r, *waves._scope(c, dr.user[who][0], dr.wh),
                                                                  None, m))
                   for who in (restricted, cleared)}
    return {"took": len(took), "took_restricted": sum(1 for z in took if z & k), "left": len(left),
            "left_restricted": len(cage), "cleared_restricted": allowed[cleared],
            "restricted_allowed": allowed[restricted]}


def _lot_dates(db):
    with db.connect() as c:
        return c.scalar("SELECT COUNT(*) FROM stowmesh.lot WHERE best_before IS NOT NULL")


def _fefo(db, sc):
    """Rezervácie voči dátumu spotreby dávok podľa scenára (nezávisle od jadra, P1): koľko otvorených rezervácií
    leží na dávke, ktorá expiruje neskôr než voľný použiteľný tovar toho artikla na regáli, a koľko na prošlej."""
    bb = {(d.doc, n): v for d in sc.inbound for n, v in d.best_before.items()}
    if not bb:
        return None
    with db.connect() as c:
        lots = {r.id: bb.get((r.erp_doc_id, r.erp_line_id)) for r in c.all(
            "SELECT l.id, io.erp_doc_id, il.erp_line_id FROM stowmesh.lot l "
            "JOIN stowmesh.inbound_line il ON il.id = l.inbound_line_id "
            "JOIN stowmesh.inbound_order io ON io.id = il.order_id")}
        alloc = c.all("SELECT a.item_id, s.lot_id FROM stowmesh.allocation a JOIN stowmesh.stock s ON s.id = a.stock_id "
                      "WHERE a.status = 'open' ORDER BY a.id")
        free = c.all("SELECT s.item_id, s.lot_id FROM stowmesh.stock s "
                     "JOIN stowmesh.location_effective le ON le.id = s.location_id "
                     "JOIN stowmesh.lot l ON l.id = s.lot_id WHERE s.hold_code IS NULL AND s.qty > s.allocated_qty "
                     "AND le.effective_kind IN ('storage', 'pick') "
                     "AND (l.receipt_part_id IS NULL OR l.erp_confirmed_at IS NOT NULL)")
    today = sc.horizon.date() + timedelta(days=1)
    earliest = {}
    for r in free:
        if lots.get(r.lot_id) and lots[r.lot_id] >= today:
            earliest[r.item_id] = min(earliest.get(r.item_id, lots[r.lot_id]), lots[r.lot_id])
    dated = [(a.item_id, lots[a.lot_id]) for a in alloc if lots.get(a.lot_id)]
    return {"allocations": len(dated), "later_than_free": sum(1 for i, d in dated if d > earliest.get(i, d)),
            "expired": sum(1 for _, d in dated if d < today)}


def _rule_use(cur):
    """Pravidlo -> najväčší počet výdajok v jednej jazde toho pravidla (náhľad)."""
    use = {}
    for x in cur["runs"]:
        use[x["rule"]] = max(use.get(x["rule"], 0), len(x["orders"]))
    return use


# tiny s väčším zásobníkom: ráno musí byť výdajka b2b bez paletového tovaru (pravidlo „Garage route“)
DOMAIN_SET = ["orders_per_day=14"]


def test_domain_fill():
    tiny = synth.generate(1, "tiny", DOMAIN_SET)
    res = synth.domain(tiny, "sm_test_synth_domain", then=_morning_preview)
    pg, ms = res[PG], res[MS]
    for r in (pg, ms):
        assert r["invariants"] == {} and r["errors"] == {}, r
        assert r["calls"]["ship_order"] > 0 and r["calls"]["nastrčené manko"] > 0
    assert pg["calls"] == ms["calls"] and pg["found"] == ms["found"]      # rovnaký priebeh na oboch databázach
    # hlavička výdajok z ERP (kanál, prepravca, čas odoslania, attrs) je v databáze, ako ju scenár vymyslel
    want = sorted((o.doc, o.channel, o.carrier, local(o.due_at).astimezone(timezone.utc).replace(tzinfo=None), o.attrs)
                  for o in tiny.orders)
    assert pg["then"]["heads"] == ms["then"]["heads"] == want
    assert {o.channel for o in tiny.orders} == {"b2b", "web", "counter"}
    # náhľad: nočné výdajky v zásobníku, jazdy podľa pravidiel s časom aj metrami z priestorového modelu
    pv = pg["then"]
    cur, alt = pv["cur"], pv["alt"]
    assert pv["new"] >= 3 and cur["orders"] >= 3
    assert cur["runs"] and all(r["estimated_m"] > 0 and r["estimated_s"] > 0 for r in cur["runs"])
    assert {r["rule"] for r in cur["runs"]} <= {r["name"] for r in synth.PROFILES["parts"].pick_rules}
    assert cur["total_m"] == round(sum(r["estimated_m"] for r in cur["runs"]), 1)
    # porovnanie: „každá výdajka zvlášť“ = jedna jazda na výdajku; rozdiel voči platným pravidlám
    assert alt["orders"] == cur["orders"] and len(alt["runs"]) == alt["orders"]
    assert alt["current"] == {"orders": cur["orders"], "runs": len(cur["runs"]), "total_s": cur["total_s"],
                              "total_m": cur["total_m"]}
    assert alt["diff"] == {"runs": len(alt["runs"]) - len(cur["runs"]), "s": round(alt["total_s"] - cur["total_s"], 1),
                           "m": round(alt["total_m"] - cur["total_m"], 1)}
    assert pg["then"]["cur"] | {"warehouse_id": 0} == ms["then"]["cur"] | {"warehouse_id": 0}
    assert pg["then"]["alt"] == ms["then"]["alt"] and pg["then"]["wave"] == ms["then"]["wave"]
    for r in (pg, ms):
        _check_core("parts", r)


# Odtlačky tiny so seed 1 pre ostatné profily (tools/synth_profiles.py) — rovnaké na každej platforme
PROFILE_SEED1 = {
    "campus": "a016e80db9103635f63cc71210ad9e6501af210542e7e1625c89df9f4e88fac1",
    "books": "fe8bf5acf301a2abdb3d67bbd868c497c46ee9acb1c707df3533dee17d571bdc",
    "fashion": "2754ab755d0fc9a3e8d466034a9ad9d6f7a6fa1869c52d58d0a9ea2275099858",
    "food": "9be080a21b0ea72715a8651c542bc43596f8ea63dd3e7378b6c92cb956e663b1",
    "pallet": "b5a651332941d1b4b6129408505eba67dc355474163822cc1ef9816d9ce0773f",
    "electronics": "d5861b22bdd96e4a8524c5fa14440d0345b32a675360418cec1f98118a878636",
}
# zmena veľkosti tiny, aby sa osobitosť profilu stihla prejaviť (vratky prídu až po odoslaní, poškodené sú zriedkavé,
# zásobník má mať viac jednokusových výdajok, než má malý vozík priehradok)
CART_PROFILES = {"books", "food"}     # ranná vlna zbiera na vozík (batch + triedenie, súbežné časti + spojenie)
PROFILE_SET = {"fashion": ["days=6", "orders_per_day=16"], "electronics": ["days=6", "orders_per_day=14"],
               "pallet": ["days=5", "orders_per_day=18"],   # ráno 2 výdajky jednej predajne (handling_unit)
               "food": ["orders_per_day=14"],   # potraviny: prošlý tovar sa nevydá (P1), ráno musia byť 2 reštaurácie
               "books": ["days=4", "orders_per_day=14"]}   # ráno 3 jednokusové web (batch), 2× dvojica výdajok
                                                           # odberateľa u prepravcu v ten deň (spoločný balík)
# čo musí scenár profilu obsahovať, aby preveril svoje osobitosti
PROFILE_STATS = {
    "campus": ("vychystania v ďalšej budove", "výdajky kanál b2b"),
    "books": ("výdajky s predobjednávkou", "výdajky kanál web", "výdajky kanál b2b"),
    "fashion": ("vratky", "vratky: kusy späť na sklad", "vratky: poškodené kusy"),
    "food": ("dávky s dátumom spotreby", "dávky so skrátenou trvanlivosťou", "výdajky kanál horeca"),
    "pallet": ("výdajky kanál wholesale", "výdajky kanál b2b", "výdajky kanál counter"),
    "electronics": ("vratky", "vratky: poškodené kusy", "výdajky kanál b2b", "výdajky kanál counter"),
}
# čo musí jadro s profilom naozaj urobiť; pravidlo sa nesmie stratiť v záchytnom „Other“
PROFILE_CORE = {
    # pravidlo -> najmenší počet výdajok v jeho najväčšej jazde ranného náhľadu
    "rules": {
        "parts": {"Counter pickup": 1, "Garage route": 1, "Pallet goods": 1},
        "campus": {"Counter pickup": 1, "Second building": 1},
        "books": {"Web single": 2, "Bookshop": 1},                  # cluster TOTE12 s viac výdajkami, kníhkupectvá
        "fashion": {"Single item": 7, "Boutique": 1},               # TOTE16: viac výdajok, než má TOTE6 priehradok
        "food": {"Cash and carry": 1, "Restaurant": 2, "Store by unit": 1},
        "pallet": {"Own pickup": 1, "Wholesale pallets": 1, "Store cartons": 2},   # zlučovanie handling_unit
        "electronics": {"Store pickup": 1, "Business": 1, "Big goods": 1, "Web small": 2},
    },
    # pravidlo -> najmenší počet častí jeho jazdy (delenie po celkoch)
    "split_parts": {"food": {"Store by unit": 3},                        # suchý sklad, chladiareň, mrazák
                    "pallet": {"Store cartons": 2},
                    "electronics": {"Business": 3}},                    # drobné, veľké, klietka                      # podlahové miesta, potom regál VZV
    # pravidlo -> najmenšia priemerná rýchlosť jazdy (m/s aj so zastaveniami): rýchlejšie než ručný vozík = VZV
    "speed": {"pallet": {"Wholesale pallets": 1.0}},
    # počty doménových krokov, ktoré musia nastať
    "calls": {
        # predobjednávka bez tovaru ostane short; v deň vydania ju dorezervuje sklad pri príjme (P4), nie ERP
        # … a výdajky zákazníka u jedného prepravcu v jeden deň idú do spoločného balíka zásielky (parcel)
        "books": ("predobjednávka: short", "predobjednávka: dorezervovaná", "spoločný balík zásielky"),
        "fashion": ("receive_return",),
        "electronics": ("receive_return",),
        "pallet": ("ship_shipment",),                                    # zásielka handling_unit odchádza naraz
    },
    # ranná vlna odpracovaná podľa pravidiel (E4): krok -> najmenší počet
    "wave": {
        "books": {"batch: jazdy": 1, "batch: výdajky": 2, "batch: roztriedené kusy": 2,   # batch + triedenie
                  "spoločné balíky: kusy": 1},                                           # zlučovanie parcel
        # súbežné časti suchý sklad / chladiareň / mrazák a spojenie; mrazené čaká na ostatné časti (P6)
        "food": {"spojenie: časti": 3, "spojenie: výdajky": 1, "posledná časť": 1, "posledná časť čaká (kolá)": 1},
    },
}


def _check_core(profile, r):
    use = _rule_use(r["then"]["cur"])
    for rule, n in PROFILE_CORE["rules"][profile].items():
        assert use.get(rule, 0) >= n, (rule, use)
    assert all(r["calls"].get(k, 0) > 0 for k in PROFILE_CORE["calls"].get(profile, ())), r["calls"]
    wave = r["then"]["wave"]
    if wave is not None:                         # ranná vlna: všetky jazdy hotové, kontrolór bez nálezu
        assert wave["invariants"] == {} and wave["steps"]["jazdy nehotové"] == 0, wave
        assert wave["steps"].get("posledná časť pred ostatnými", 0) == 0, wave
        for k, n in PROFILE_CORE["wave"].get(profile, {}).items():
            assert wave["steps"].get(k, 0) >= n, (k, wave)
    for rule, n in PROFILE_CORE["split_parts"].get(profile, {}).items():
        assert max(x["parts"] for x in r["then"]["cur"]["runs"] if x["rule"] == rule) >= n, rule
    for rule, mps in PROFILE_CORE["speed"].get(profile, {}).items():
        assert all(x["estimated_m"] / x["estimated_s"] > mps for x in r["then"]["cur"]["runs"] if x["rule"] == rule)
    fefo = r["then"]["fefo"]
    if synth.PROFILES[profile].shelf_life:
        # P1 (FEFO): dávka so skrátenou trvanlivosťou prijatá neskôr sa rezervuje skôr než tovar, ktorý expiruje
        # neskôr; prošlá dávka sa nerezervuje
        assert fefo["allocations"] > 0 and fefo["later_than_free"] == 0 and fefo["expired"] == 0, fefo
    else:
        assert fefo is None
    scope = r["then"]["scope"]
    if synth.PROFILES[profile].restricted_zones:
        # skladník bez klietky dostal prácu, ale nikdy jazdu z klietky; tá ostala poverenému skladníkovi
        assert scope["took"] > 0 and scope["took_restricted"] == 0 and scope["left_restricted"] > 0, scope
        assert scope["cleared_restricted"] == scope["left_restricted"] and scope["restricted_allowed"] == 0, scope
    else:
        assert scope is None
    ret = r["then"]["returns"]
    if synth.PROFILES[profile].returns:
        # poškodený tovar z vratky je blokovaný, predajný je späť na sklade a znova sa vydá
        assert ret["held"] > 0 and ret["sellable"] > 0 and ret.get("reissued", 0) > 0, ret
    else:
        assert ret == {"held": 0, "sellable": 0}, ret


@pytest.mark.parametrize("profile", sorted(set(synth.PROFILES) - {"parts"}))
def test_profile_tiny(profile, tmp_path):
    sets = PROFILE_SET.get(profile, [])
    sc = synth.generate(1, "tiny", sets, profile=profile)
    assert sc.digest == synth.generate(1, "tiny", sets, profile=profile).digest == PROFILE_SEED1[profile]
    assert all(sc.stats[k] > 0 for k in PROFILE_STATS[profile]), dict(sc.stats)
    dated = sum(len(d.best_before) for d in sc.inbound)
    for dialect in (PG, MS):
        res = synth.bulk(sc, f"sm_test_{profile}_bulk", (dialect,), quiet=True, rows=str(tmp_path / dialect),
                         then=_lot_dates)
        ok, found = res[dialect]
        assert ok, found
        # dátum spotreby dávky z dodávky je v lot.best_before
        assert res["then"][dialect] == dated
    res = synth.domain(sc, f"sm_test_{profile}_domain", then=_morning_preview)
    pg, ms = res[PG], res[MS]
    for r in (pg, ms):
        assert r["invariants"] == {} and r["errors"] == {}, r
        assert r["calls"].get("ship_order", 0) + r["calls"].get("ship_shipment", 0) > 0
    assert pg["calls"] == ms["calls"] and pg["then"]["alt"] == ms["then"]["alt"]
    cur = pg["then"]["cur"]
    assert cur["runs"] and all(x["estimated_m"] > 0 for x in cur["runs"])
    assert {x["rule"] for x in cur["runs"]} <= {r["name"] for r in synth.PROFILES[profile].pick_rules}
    # osobitosti profilu musia platiť na oboch databázach a dať rovnaký výsledok
    for k in ("returns", "fefo", "scope", "wave", "history"):
        assert pg["then"][k] == ms["then"][k], k
    # deň vlny v simulácii a kalibrácii má iba miesta na regáli, aj riadky zbierané na vozík (batch, spojenie)
    h = pg["then"]["history"]
    assert set(h["place_kinds"]) <= set(PICKABLE) and set(h["stop_kinds"]) <= set(PICKABLE), h
    assert h["runs"] and h["meters"] and h["stops"], h
    assert h["carted_in_day"] == h["carted"], h
    if profile in CART_PROFILES:
        assert h["carted"] > 0, h
    # porovnanie profilu s „každá výdajka zvlášť“ na tom istom dni histórie (docs/behaviour.md 3.5)
    one = h["one"]
    assert one["orders"] == h["orders"] and one["lines"] == h["lines"] and one["runs"] == one["orders"], h
    # pravidlá profilu nie sú horšie než „každá výdajka zvlášť“; batch kníh ušetrí viac ako polovicu metrov
    assert h["runs"] <= one["runs"] and h["meters"] <= one["meters"] and h["work_s"] <= one["work_s"], h
    if profile == "books":
        assert h["meters"] * 2 < one["meters"] and h["runs"] * 2 < one["runs"], h
    assert cur | {"warehouse_id": 0} == ms["then"]["cur"] | {"warehouse_id": 0}
    for r in (pg, ms):
        _check_core(profile, r)
