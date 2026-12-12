"""Hromadné naplnenie Stowmeshu históriou skladu — spoločná časť pre prevod histórie z iného systému
aj umelý sklad (synth.py).

Zdroj (Source) dodá kmeňové dáta a históriu v neutrálnom tvare (kódy, nie id); Builder z nej zostaví riadky
tabuliek: doklady, prehranie histórie v čase (zásoba po dávkach, vychystávanie FIFO z dávok na lokácii), výdajky po
prehraní a voliteľne záverečnú inventúru na cieľový stav. Riadky idú na disk po dávkach a load_db ich načíta
hromadne (COPY na PostgreSQL, bulk_copy na SQL Serveri). verify spustí kontrolór invariantov a porovná zásobu
s cieľom.

Rozhranie zdroja (atribúty a metódy, ktoré Builder volá v tomto poradí):
    warehouse (kód, názov), owner (kód, názov), erp (kód, adaptér), hold_codes [(kód, názov)], zones [(kód, názov)],
    default_zone, uom, lang, migration_login, no_pick_reason, go_live, closing, stats (Counter),
    voliteľne return_reasons [(kód, názov)]
    master()   -> items {kód: (názov, kg, litre, aktívny, vznik)}, barcodes [(kód, EAN)],
                  locations {kód: (zóna, aktívna, vznik[, druh])}, users {login: (meno, [roly])}
    inbound()  -> [{"doc", "kind", "created", "lines": {č. riadku: (kód, očakávané)},
                    "puts": [(čas, č. riadku, lokácia, kusy, login)],
                    pri vratke (kind customer_return) voliteľne "returns": {č. riadku: (dôvod, stav tovaru)}
                    a "hold": {č. riadku: kód blokovania} — blokovaný tovar sa nevydá ani nevyrovná inventúrou}]
    outbound() -> ([{"doc", "created", "shipped", "ship_to", "lines": {poradie: (kód, objednané, id riadku v ERP)},
                     "picks": [(čas, poradie, lokácia, kód, kusy, login, označenie balíka)] v časovom poradí,
                     voliteľne "cancel_reason" a hlavička "channel", "carrier_code", "due_at", "attrs"}],
                   {označenie: SSCC})
    moves()    -> [(čas, odkiaľ, kam, kód, kusy, login)]
    counts()   -> voliteľné: [(čas, lokácia, kód, rozdiel kusov (+/−), login)] — inventúry počas histórie
    target()   -> None (bez záverečnej inventúry) alebo ({(lokácia, kód): kusy}, {(lokácia, kód): dátum FIFO})
Časy sú miestne (bez časovej zóny); zapisujú sa s posunom pre Bratislavu (letný čas EÚ).
"""
import io
import json
import os
import pickle
import time
import uuid
from collections import Counter, defaultdict, deque
from datetime import date, datetime, timedelta, timezone
from datetime import time as dtime
from decimal import Decimal

from stowmesh.core import normalize_code
from stowmesh.db import MS, PG
from stowmesh.ddl import install
from stowmesh.invariants import CHECKS
from tests.dbs import SERVERS, fresh_db

Q3 = Decimal("0.001")
WH, OWNER, ERP, MIGRATION = 1, 1, 1, 1

# poradie = poradie načítania (cudzie kľúče); stĺpce = presne to, čo nesie riadok
COLS = {
    "warehouse": "id code name",
    "setting": "warehouse_id name value",
    "owner": "id code name",
    "hold_code": "code name",
    "return_reason": "code name",
    "app_user": "id login display_name lang is_active",
    "user_role": "user_id role",
    "device": "id code kind",
    "zone": "id warehouse_id code name",
    "item": "id owner_id sku name uom weight_kg volume_l tag_tracked fragile is_active updated_at",
    "item_barcode": "item_id barcode",
    "erp_system": "id code adapter owner_id",
    "erp_item_ref": "erp_system_id owner_id erp_code item_id",
    "location": "id warehouse_id zone_id code kind walk_seq is_active created_at",
    "inbound_order": "id warehouse_id erp_system_id erp_doc_id erp_doc_no erp_version kind status "
                     "discrepancies_confirmed_by discrepancies_confirmed_at created_at",
    "receipt_part": "id order_id part_no status send_no created_at queued_at confirmed_at",
    "inbound_line": "id order_id line_no erp_line_id erp_item_code item_id qty_expected qty_received status "
                    "return_reason return_condition",
    "lot": "id item_id inbound_line_id receipt_part_id erp_confirmed_at received_at fifo_date best_before attrs damaged",
    "outbound_order": "id warehouse_id erp_system_id erp_doc_id erp_doc_no erp_version kind ship_to priority status "
                      "cancel_reason picker_id created_at updated_at channel carrier_code due_at attrs",
    "outbound_line": "id order_id line_no erp_line_id erp_item_code item_id qty_ordered qty_allocated qty_picked "
                     "qty_short status cancel_reason",
    "parcel": "id warehouse_id sscc outbound_order_id status created_at closed_at shipped_at",
    "count_doc": "id warehouse_id kind status created_by created_at closed_at",
    "stock": "id warehouse_id item_id lot_id location_id parcel_id qty allocated_qty move_seq version updated_at "
             "hold_code held_at",
    "allocation": "id outbound_line_id order_id stock_id item_id warehouse_id qty picked_qty short_qty status "
                  "created_at created_by",
    "stock_movement": "id occurred_at warehouse_id kind item_id lot_id stock_from_id stock_to_id qty from_location_id "
                      "from_parcel_id to_location_id to_parcel_id outbound_line_id allocation_id inbound_line_id "
                      "receipt_part_id count_id migration_id entry_method user_id device_id client_step_id to_hold",
    "status_history": "id entity entity_id from_status to_status changed_at user_id device_id reason",
    "outbox_message": "id erp_system_id message_type aggregate_kind aggregate_id seq payload status attempts "
                      "next_attempt_at created_at",
}
COLS = {t: c.split() for t, c in COLS.items()}


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# ------------------------------------------------------------------ čas: miestny čas skladu (Bratislava)

_TZ = {1: timezone(timedelta(hours=1)), 2: timezone(timedelta(hours=2))}


def _last_sunday(y, m):
    d = date(y, m, 31)
    return d - timedelta(days=(d.weekday() + 1) % 7)


def local(dt):
    """Miestny čas → s posunom (letný čas EÚ: posledná nedeľa marca 2:00 – posledná nedeľa októbra 3:00)."""
    summer = datetime.combine(_last_sunday(dt.year, 3), dtime(2)) <= dt < datetime.combine(_last_sunday(dt.year, 10),
                                                                                         dtime(3))
    return dt.replace(tzinfo=_TZ[2 if summer else 1])


def q3(v):
    return Decimal(v).quantize(Q3)


def dstr(v):
    return format(v.normalize(), "f")


# ------------------------------------------------------------------ zápis riadkov na disk (po dávkach)

class Out:
    """Riadky tabuliek: po dávkach do súboru (pickle zachová typy pre COPY aj bulk_copy)."""

    def __init__(self, rows_dir):
        self.dir = rows_dir
        os.makedirs(rows_dir, exist_ok=True)
        for f in os.listdir(rows_dir):
            os.remove(os.path.join(rows_dir, f))
        self.buf = defaultdict(list)
        self.count = Counter()
        self.ids = Counter()

    def id(self, table):
        self.ids[table] += 1
        return self.ids[table]

    def add(self, table, *row):
        assert len(row) == len(COLS[table]), (table, row)
        b = self.buf[table]
        b.append(row)
        self.count[table] += 1
        if len(b) >= 50000:
            self._flush(table)

    def _flush(self, table):
        with open(os.path.join(self.dir, f"{table}.pkl"), "ab") as f:
            pickle.dump(self.buf[table], f, protocol=pickle.HIGHEST_PROTOCOL)
        self.buf[table] = []

    def close(self):
        for t in list(self.buf):
            if self.buf[t]:
                self._flush(t)
        with open(os.path.join(self.dir, "_counts.json"), "w") as f:
            json.dump(self.count, f, indent=1)


def read_rows(rows_dir, table):
    path = os.path.join(rows_dir, f"{table}.pkl")
    if not os.path.exists(path):
        return
    with open(path, "rb") as f:
        while True:
            try:
                yield pickle.load(f)
            except EOFError:
                return


def read_meta(rows_dir):
    with open(os.path.join(rows_dir, "_meta.pkl"), "rb") as f:
        return pickle.load(f)


# ------------------------------------------------------------------ zostavenie dát

class Builder:
    """Kmeňové dáta → doklady → prehranie histórie (zásoba po dávkach) → záverečná inventúra → riadky tabuliek."""

    def __init__(self, src, rows_dir):
        self.src = src
        self.o = Out(rows_dir)
        self.rows_dir = rows_dir
        self.go_live = src.go_live
        self.stats = src.stats

    # ---------- kmeňové dáta

    def master(self):
        o, src = self.o, self.src
        items, barcodes, locations, users = src.master()
        wcode, wname = src.warehouse
        o.add("warehouse", WH, wcode, wname)
        o.add("setting", WH, "live", "1")
        o.add("owner", OWNER, *src.owner)
        o.add("erp_system", ERP, *src.erp, OWNER)
        for code, name in src.hold_codes:
            o.add("hold_code", code, name)
        for code, name in getattr(src, "return_reasons", ()):
            o.add("return_reason", code, name)
        self.zones = {}
        for code, name in src.zones:
            self.zones[code] = o.id("zone")
            o.add("zone", self.zones[code], WH, code, name)

        self.items = {}
        for code in sorted(items):
            iid = self.items[code] = o.id("item")
            name, w, vol, active, created = items[code]
            o.add("item", iid, OWNER, code[:40], name, src.uom, w, vol, False, False, active, local(created))
            o.add("erp_item_ref", ERP, OWNER, normalize_code(code)[:64], iid)
        for code, bc in barcodes:
            o.add("item_barcode", self.items[code], bc)

        # poradie trasy podľa kódu lokácie
        self.loc = {}
        for seq, code in enumerate(sorted(locations), 1):
            lid = self.loc[code] = o.id("location")
            zone, active, created, *kind = locations[code]               # voliteľne druh (quarantine, …)
            clean = "".join(ch if (ch.isascii() and ch.isalnum()) or ch == "-" else "-" for ch in code)[:20]
            o.add("location", lid, WH, self.zones.get(zone, self.zones[src.default_zone]), clean,
                  kind[0] if kind else "storage", seq * 10, active, local(created))

        # skladníci a čítačka na každého
        self.users = {}
        for login in sorted(users):
            uid, did = o.id("app_user"), o.id("device")
            self.users[login] = (uid, did)
            display, roles = users[login]
            o.add("app_user", uid, login[:64], display[:200], src.lang, True)
            for r in dict.fromkeys(roles):
                o.add("user_role", uid, r)
            o.add("device", did, f"RF-{login}"[:40], "scanner")
        self.device_of = {uid: did for uid, did in self.users.values()}
        self.migr = self.users[src.migration_login][0]

    def item(self, code):
        return self.items[code]

    def location(self, code):
        return self.loc[code]

    def user(self, login):
        return self.users[login]

    # ---------- príjemky: celé doklady vopred (prehranie potrebuje dávky a časti príjmu)

    def inbound(self):
        o = self.o
        docs = self.src.inbound()
        events = []
        self.lot_received = {}
        for doc in sorted(docs, key=lambda d: min(d["puts"])[0]):
            po, created, lines, plist = doc["doc"], doc["created"], doc["lines"], doc["puts"]
            plist.sort(key=lambda r: r[0])
            first, last = plist[0][0], plist[-1][0]
            if created is None or created.year < 2020 or created > first - timedelta(hours=1):
                created = first - timedelta(hours=1)
            oid = o.id("inbound_order")
            line_nums = sorted({n for _, n, _, _, _ in plist}, key=lambda n: (len(n), n))
            line_ids = {n: o.id("inbound_line") for n in line_nums}
            # časti príjmu: jedna za deň príjmu, poslaná a potvrdená ERP po poslednom zaskladnení dňa
            days = defaultdict(list)
            for r in plist:
                days[r[0].date()].append(r)
            part_ids, confirmed = {}, {}
            for no, (day, rs) in enumerate(sorted(days.items()), 1):
                pid = part_ids[day] = o.id("receipt_part")
                c0, qd = rs[0][0], rs[-1][0] + timedelta(minutes=1)
                cf = confirmed[pid] = qd + timedelta(minutes=1)
                o.add("receipt_part", pid, oid, no, "confirmed", 1, local(c0), local(qd), local(cf))
                self.hist("receipt_part", pid, [(None, "open", c0), ("open", "queued", qd), ("queued", "confirmed", cf)])
                per_line = defaultdict(Decimal)
                for _, n, _, q, _ in rs:
                    per_line[n] += q
                self.outbox("receipt.progress", "inbound_order", oid, 1 + no, qd,     # seq 1 = order.ack
                            {"erp_doc_id": po, "part_id": pid, "send_no": 1,
                             "lines": [{"erp_line_id": n, "erp_item_code": normalize_code(lines[n][0]),
                                        "qty": dstr(x)} for n, x in per_line.items()]})
            lots = {}
            received = defaultdict(Decimal)
            status = {n: "open" for n in line_nums}
            line_hist = {n: [(None, "open", created)] for n in line_nums}
            hold = doc.get("hold") or {}                 # č. riadku -> blokovanie (poškodený tovar z vratky)
            for t, n, b, q, u in plist:
                code, expected = lines[n]
                item = self.item(code)
                pid = part_ids[t.date()]
                if (n, pid) not in lots:
                    lid = lots[(n, pid)] = o.id("lot")
                    la = (doc.get("lot_attrs") or {}).get(n)     # napr. dátum spotreby dávky
                    o.add("lot", lid, item, line_ids[n], pid, local(confirmed[pid]), local(t), t.date(),
                          (doc.get("best_before") or {}).get(n), json.dumps(la, sort_keys=True) if la else "{}", False)
                    self.lot_received[lid] = t
                received[n] += q
                exp = q3(expected)
                to = "complete" if exp == 0 or received[n] >= exp else "partial"
                if to != status[n]:
                    line_hist[n].append((status[n], to, t))
                    status[n] = to
                events.append((t, 0, ("R", lots[(n, pid)], b, item, q, u, line_ids[n], pid, hold.get(n))))
            diff = False
            ret = doc.get("returns") or {}               # vratka: č. riadku -> (dôvod, stav tovaru)
            for no, n in enumerate(line_nums, 1):
                code, expected = lines[n]
                exp = min(q3(expected), Decimal(1000000))
                diff |= exp != received[n]
                o.add("inbound_line", line_ids[n], oid, no, n[:64], normalize_code(code)[:64], self.item(code), exp,
                      received[n], status[n], *(ret.get(n) or (None, None)))
                self.hist("inbound_line", line_ids[n], line_hist[n])
            closed = last + timedelta(minutes=2)
            boss = self.user(plist[-1][4])[0] if diff else None
            o.add("inbound_order", oid, WH, ERP, po[:64], po[:40], 1, doc["kind"], "closed", boss,
                  local(closed) if diff else None, local(created))
            self.hist("inbound_order", oid, [(None, "expected", created), ("expected", "receiving", first),
                                             ("receiving", "received", closed - timedelta(seconds=30)),
                                             ("received", "closed", closed)])
            self.outbox("receipt.closed", "inbound_order", oid, len(days) + 2, closed,
                        {"erp_doc_id": po, "lines": [{"erp_line_id": n, "expected": dstr(q3(lines[n][1])),
                                                      "received": dstr(received[n]), "status": status[n]}
                                                     for n in line_nums]})
        self.stats["príjemky"] = len(docs)
        return events

    # ---------- výdajky: id dokladov, riadkov a balíkov vopred; rezervácie a pohyby pri prehrávaní

    def outbound(self):
        o = self.o
        docs, sscc_of = self.src.outbound()
        used = set(sscc_of.values())
        synthetic = 0
        self.out_heads = {d["doc"]: d for d in docs}
        self.order_ids, self.line_ids, self.parcels_of = {}, {}, defaultdict(list)
        events = []
        for d in sorted(docs, key=lambda d: d["created"]):
            ps, lines = d["doc"], d["lines"]
            self.order_ids[ps] = o.id("outbound_order")
            for seq in sorted(lines, key=lambda x: (len(x), x)):
                self.line_ids[(ps, seq)] = o.id("outbound_line")
            parcel_of = {}
            for t, seq, b, code, q, u, tl in d["picks"]:           # zdroj ich dáva v časovom poradí
                if seq not in lines or lines[seq][0] != code:
                    self.stats["vychystania iného artikla ako riadok (vynechané)"] += 1
                    continue
                if tl not in parcel_of:
                    sscc = sscc_of.get(tl)
                    if sscc is None:
                        while sscc is None or sscc in used:
                            synthetic += 1
                            sscc = f"999{synthetic:015d}"
                        used.add(sscc)
                    parcel_of[tl] = o.id("parcel")
                    self.parcels_of[ps].append((parcel_of[tl], sscc))
                events.append((t, 2, ("P", ps, seq, b, self.item(code), q, u, parcel_of[tl])))
            d["picks"] = None
        self.stats["SSCC vymyslené (balík bez SSCC v zdroji)"] = synthetic
        return events

    def moves(self):
        return [(t, 1, ("M", src, dst, self.item(code), q, u)) for t, src, dst, code, q, u in self.src.moves()]

    def counts(self):
        """Inventúry počas histórie (zdroj ich dať nemusí): rozdiel na lokácii, jeden doklad za deň."""
        by_day = defaultdict(list)
        for r in getattr(self.src, "counts", list)():
            by_day[r[0].date()].append(r)
        events = []
        for day, rs in sorted(by_day.items()):
            rs.sort(key=lambda r: r[0])
            cid = self.o.id("count_doc")
            uid = self.user(rs[0][4])[0]
            t0, t1 = rs[0][0] - timedelta(minutes=1), rs[-1][0] + timedelta(minutes=1)
            self.o.add("count_doc", cid, WH, "cyclic", "closed", uid, local(t0), local(t1))
            self.hist("count_doc", cid, [(None, "planned", t0), ("planned", "counting", rs[0][0]),
                                         ("counting", "closed", t1)], user=uid)
            for t, loc, code, q, u in rs:
                events.append((t, 1, ("C", loc, self.item(code), q, u, cid)))
        return events

    # ---------- prehranie histórie v čase

    def replay(self, events):
        o = self.o
        self.stock = {}                  # id → [artikel, dávka, lokácia, balík, kusy, move_seq, rezervácie, zmena]
        self.by_key = {}                 # (lokácia, balík, dávka) → id riadku zásoby
        self.pool = defaultdict(deque)   # (lokácia, artikel) → riadky zásoby s kusmi, FIFO
        self.allocs = defaultdict(list)  # (doklad, poradie) → [(rezervácia, riadok zásoby, kusy, čas, skladník, dávka)]
        self.parcel_rows = defaultdict(list)
        self.parcel_times = {}
        self.moves_rows = []
        events.sort(key=lambda e: (e[0], e[1]))
        log(f"prehrávam {len(events)} udalostí")
        for t, _, ev in events:
            if ev[0] == "R":
                _, lot, b, item, q, u, line_id, part_id, hold = ev
                loc = self.location(b)
                sid = self.row(item, lot, loc, None, hold, t)
                self.add(sid, q, t)
                uid, did = self.user(u)
                self.move(t, "receipt", item, lot, q, None, sid, to_loc=loc, inbound_line_id=line_id,
                          receipt_part_id=part_id, user=uid, device=did, step=uuid.uuid4(), to_hold=hold)
            elif ev[0] == "M":
                _, src, dst, item, q, u = ev
                sloc, dloc = self.location(src), self.location(dst)
                uid, did = self.user(u)
                step = uuid.uuid4()
                for sid, lot, x in self.take(sloc, item, q, t):
                    to = self.row(item, lot, dloc, None)
                    self.add(to, x, t)
                    self.move(t, "move", item, lot, x, sid, to, from_loc=sloc, to_loc=dloc, user=uid, device=did,
                              step=step)
                self.stats["presuny"] += 1
            elif ev[0] == "C":
                _, b, item, q, u, cid = ev
                loc = self.location(b)
                uid, did = self.user(u)
                if q < 0:
                    for sid, lot, x in self.take(loc, item, -q, t):
                        self.move(t, "count", item, lot, x, sid, None, from_loc=loc, count_id=cid, user=uid,
                                  device=did)
                else:
                    lot = self.new_lot(item, t, t.date())
                    sid = self.row(item, lot, loc, None)
                    self.add(sid, q, t)
                    self.move(t, "count", item, lot, q, None, sid, to_loc=loc, count_id=cid, user=uid, device=did)
                self.stats["inventúra počas histórie: rozdiely"] += 1
                self.stats["inventúra počas histórie: kusy"] += int(q)
            else:
                _, ps, seq, b, item, q, u, pid = ev
                loc = self.location(b)
                uid, did = self.user(u)
                line_id = self.line_ids[(ps, seq)]
                step = uuid.uuid4()
                for sid, lot, x in self.take(loc, item, q, t):
                    aid = o.id("allocation")
                    self.stock[sid][6] += 1
                    to = self.row(item, lot, None, pid)
                    self.add(to, x, t)
                    self.allocs[(ps, seq)].append((aid, sid, x, t, uid, lot))
                    self.move(t, "pick", item, lot, x, sid, to, from_loc=loc, to_parcel=pid, outbound_line_id=line_id,
                              allocation_id=aid, user=uid, device=did, step=step)
                    if to not in self.parcel_rows[pid]:
                        self.parcel_rows[pid].append(to)
                ft = self.parcel_times.get(pid)
                self.parcel_times[pid] = (min(ft[0], t), max(ft[1], t)) if ft else (t, t)
                self.stats["vychystania"] += 1

    def row(self, item, lot, loc, parcel, hold=None, t=None):
        key = (loc, parcel, lot, hold)
        sid = self.by_key.get(key)
        if sid is None:
            sid = self.by_key[key] = self.o.id("stock")
            self.stock[sid] = [item, lot, loc, parcel, Decimal(0), 0, 0, None, hold, t if hold else None]
        return sid

    def add(self, sid, q, t):
        r = self.stock[sid]
        if r[2] is not None and r[4] == 0 and r[8] is None:     # blokovaný tovar sa nevydáva ani neinventarizuje
            self.pool[(r[2], r[0])].append(sid)
        r[4] += q
        r[5] += 1
        r[7] = t

    def take(self, loc, item, q, t):
        """FIFO z dávok na lokácii; čo chýba, pribudne počiatočným stavom k dátumu spustenia."""
        out = []
        dq = self.pool[(loc, item)]
        while q > 0 and dq:
            r = self.stock[dq[0]]
            x = min(r[4], q)
            if x > 0:
                r[4] -= x
                r[5] += 1
                r[7] = t
                q -= x
                out.append((dq[0], r[1], x))
            if r[4] == 0:
                dq.popleft()
        if q > 0:
            lot = self.new_lot(item, self.go_live, self.go_live.date())
            sid = self.row(item, lot, loc, None)
            r = self.stock[sid]
            r[5], r[7] = 2, t                          # počiatočný stav a hneď výdaj
            self.move(self.go_live, "opening", item, lot, q, None, sid, to_loc=loc, migration_id=MIGRATION,
                      user=self.migr)
            out.append((sid, lot, q))
            self.stats["počiatočný stav: riadky"] += 1
            self.stats["počiatočný stav: kusy"] += int(q)
        return out

    def new_lot(self, item, when, fifo):
        lid = self.o.id("lot")
        self.o.add("lot", lid, item, None, None, None, local(when), fifo, None, "{}", False)
        self.lot_received[lid] = when
        return lid

    def move(self, t, kind, item, lot, q, sfrom, sto, *, from_loc=None, to_loc=None, from_parcel=None,
             to_parcel=None, outbound_line_id=None, allocation_id=None, inbound_line_id=None, receipt_part_id=None,
             count_id=None, migration_id=None, user, device=None, step=None, to_hold=None):
        self.moves_rows.append((t, kind, item, lot, sfrom, sto, q, from_loc, from_parcel, to_loc, to_parcel,
                                outbound_line_id, allocation_id, inbound_line_id, receipt_part_id, count_id,
                                migration_id, user, device, step, to_hold))

    # ---------- výdajky po prehraní: rezervácie, množstvá, stavy, balíky, odoslanie

    def outbound_write(self):
        o = self.o
        for ps, oid in self.order_ids.items():
            d = self.out_heads[ps]
            created, shipped, ship_to, lines = d["created"], d["shipped"], d["ship_to"], d["lines"]
            seqs = sorted(lines, key=lambda x: (len(x), x))
            al_of = {seq: self.allocs.get((ps, seq), []) for seq in seqs}
            times = [a[3] for al in al_of.values() for a in al]
            ship_to = json.dumps(ship_to, ensure_ascii=False)
            head = (d.get("channel"), d.get("carrier_code"), local(d["due_at"]) if d.get("due_at") else None,
                    json.dumps(d["attrs"], sort_keys=True, ensure_ascii=False) if d.get("attrs") else None)
            if not times:                                  # nič sa nevychystalo → výdajka zrušená
                why = d.get("cancel_reason") or self.src.no_pick_reason
                tn = created if created.year >= 2020 else (shipped or self.src.closing)
                tc = max(shipped or tn, tn + timedelta(minutes=1))
                o.add("outbound_order", oid, WH, ERP, ps[:64], ps[:40], 1, "sale", ship_to, 50, "cancelled", why,
                      None, local(tn), local(tc), *head)
                self.hist("outbound_order", oid, [(None, "new", tn), ("new", "cancelled", tc)], reason=why)
                for no, seq in enumerate(seqs, 1):
                    code, ordered, ex = lines[seq]
                    lid = self.line_ids[(ps, seq)]
                    o.add("outbound_line", lid, oid, no, seq[:64], normalize_code(code)[:64], self.item(code),
                          max(ordered, Decimal(1)), 0, 0, 0, "cancelled", why)
                    self.hist("outbound_line", lid, [(None, "open", tn), ("open", "cancelled", tc)], reason=why)
                self.stats["výdajky zrušené (nič nevychystané)"] += 1
                continue
            first, last = min(times), max(times)
            t_new = created if created.year >= 2020 and created <= first - timedelta(minutes=10) \
                else first - timedelta(minutes=10)
            t_alloc, t_rel = t_new + timedelta(minutes=1), t_new + timedelta(minutes=2)
            t_packed, t_conf = last + timedelta(seconds=30), last + timedelta(minutes=1)
            t_ship = max(shipped or last, last + timedelta(minutes=2))
            picker = Counter(a[4] for al in al_of.values() for a in al).most_common(1)[0][0]
            pdev = self.device_of[picker]
            o.add("outbound_order", oid, WH, ERP, ps[:64], ps[:40], 1, "sale", ship_to, 50, "shipped", None, picker,
                  local(t_new), local(t_ship), *head)
            self.hist("outbound_order", oid, [(None, "new", t_new), ("new", "allocated", t_alloc),
                                              ("allocated", "released", t_rel)])
            self.hist("outbound_order", oid, [("released", "picking", first), ("picking", "picked", last),
                                              ("picked", "packed", t_packed), ("packed", "confirmed", t_conf),
                                              ("confirmed", "shipped", t_ship)], user=picker, device=pdev)
            ex_seen, out_lines = set(), []
            for no, seq in enumerate(seqs, 1):
                code, ordered, ex = lines[seq]
                al = al_of[seq]
                picked = sum((a[2] for a in al), Decimal(0))
                if ordered <= 0 and picked == 0:
                    self.stats["riadky výdajok s množstvom 0 (vynechané)"] += 1
                    continue
                ordered = min(max(ordered, picked), Decimal(1000000))
                short = ordered - picked
                status = "picked" if short == 0 else "short"
                erp_line = (ex if ex and ex not in ex_seen else seq)[:64]
                ex_seen.add(erp_line)
                lid, item = self.line_ids[(ps, seq)], self.item(code)
                o.add("outbound_line", lid, oid, no, erp_line, normalize_code(code)[:64], item, ordered, 0, picked,
                      short, status, None)
                if al:
                    self.hist("outbound_line", lid, [(None, "open", t_new), ("open", "allocated", t_alloc),
                                                     ("allocated", status, max(a[3] for a in al))])
                else:
                    self.hist("outbound_line", lid, [(None, "open", t_new), ("open", "short", t_rel)])
                for aid, sid, x, t, uid, lot in al:
                    ca = min(max(t_alloc, self.lot_received[lot]), t)
                    o.add("allocation", aid, lid, oid, sid, item, WH, x, x, 0, "done", local(ca), uid)
                    self.hist("allocation", aid, [(None, "open", ca), ("open", "done", t)], user=uid,
                              device=self.device_of[uid])
                out_lines.append({"erp_line_id": erp_line, "erp_item_code": normalize_code(code)[:64],
                                  "picked": dstr(picked),
                                  "short": dstr(short)})
            self.outbox("pick.confirmed", "outbound_order", oid, 1, last,
                        {"erp_doc_id": ps, "erp_version": 1, "lines": out_lines})
            sscc = []
            for pid, code in self.parcels_of.get(ps, ()):
                ft = self.parcel_times[pid]
                o.add("parcel", pid, WH, code, oid, "shipped", local(ft[0]), local(t_packed), local(t_ship))
                self.hist("parcel", pid, [(None, "open", ft[0]), ("open", "closed", t_packed),
                                          ("closed", "shipped", t_ship)], user=picker, device=pdev)
                sscc.append(code)
                for sid in self.parcel_rows[pid]:
                    r = self.stock[sid]
                    if r[4] > 0:
                        self.move(t_ship, "ship", r[0], r[1], r[4], sid, None, from_parcel=pid, user=picker,
                                  device=pdev)
                        r[4] = Decimal(0)
                        r[5] += 1
                        r[7] = t_ship
            self.outbox("shipment.confirmed", "outbound_order", oid, 2, t_ship, {"erp_doc_id": ps, "parcels": sscc})

    # ---------- záverečná inventúra: zásoba = cieľ zo zdroja (bez cieľa iba zapamätá výsledný stav)

    def closing(self):
        o = self.o
        current = {k: sum((self.stock[sid][4] for sid in dq), Decimal(0)) for k, dq in self.pool.items()}
        tgt = self.src.target()
        if tgt is None:
            self.target = {k: v for k, v in current.items() if v > 0}
            return
        target = {(self.location(b), self.item(p)): q for (b, p), q in tgt[0].items()}
        fifo = {(self.location(b), self.item(p)): d for (b, p), d in tgt[1].items()}
        cid = o.id("count_doc")
        t1 = self.src.closing
        t0 = t1 - timedelta(minutes=30)
        o.add("count_doc", cid, WH, "adhoc", "closed", self.migr, local(t0), local(t1))
        self.hist("count_doc", cid, [(None, "planned", t0), ("planned", "counting", t0 + timedelta(minutes=1)),
                                     ("counting", "closed", t1)], user=self.migr)
        for k in sorted(set(target) | set(current)):
            want, have = target.get(k, Decimal(0)), current.get(k, Decimal(0))
            loc, item = k
            if have > want:
                need = have - want
                for sid in self.pool[k]:                    # manko: najstaršie dávky prvé
                    r = self.stock[sid]
                    x = min(r[4], need)
                    if x <= 0:
                        continue
                    r[4] -= x
                    r[5] += 1
                    r[7] = t1
                    self.move(t1, "count", item, r[1], x, sid, None, from_loc=loc, count_id=cid, user=self.migr)
                    need -= x
                    if need == 0:
                        break
                self.stats["záverečná inventúra: manko (lokácia, artikel)"] += 1
                self.stats["záverečná inventúra: manko kusy"] += int(have - want)
            elif want > have:
                lot = self.new_lot(item, t1, (fifo.get(k) or t1).date())
                sid = self.row(item, lot, loc, None)
                self.add(sid, want - have, t1)
                self.move(t1, "count", item, lot, want - have, None, sid, to_loc=loc, count_id=cid, user=self.migr)
                self.stats["záverečná inventúra: prebytok (lokácia, artikel)"] += 1
                self.stats["záverečná inventúra: prebytok kusy"] += int(want - have)
        self.target = dict(target)
        for item, _lot, loc, _parcel, q, *_rest, hold, _held in self.stock.values():
            if hold and loc is not None and q:                 # blokovaný tovar ostane, ako bol prijatý
                self.target[(loc, item)] = self.target.get((loc, item), Decimal(0)) + q

    # ---------- spoločné

    def hist(self, entity, eid, steps, user=None, device=None, reason=None):
        for frm, to, t in steps:
            r = reason if to in ("cancelled", "rejected") else None
            self.o.add("status_history", self.o.id("status_history"), entity, eid, frm, to,
                       local(t) if t.tzinfo is None else t, user, device, r)

    def outbox(self, mtype, kind, agg, seq, t, payload):
        t = local(t) if t.tzinfo is None else t
        self.o.add("outbox_message", self.o.id("outbox_message"), ERP, mtype, kind, agg, seq,
                   json.dumps(payload, ensure_ascii=False), "acked", 1, t, t)

    def finish(self):
        o = self.o
        for sid, (item, lot, loc, parcel, q, mseq, nalloc, upd, hold, held) in self.stock.items():
            o.add("stock", sid, WH, item, lot, loc, parcel, q, 0, mseq, mseq + nalloc, local(upd), hold,
                  local(held) if held else None)
        self.moves_rows.sort(key=lambda r: r[0])           # id pohybu rastie s časom ako v prevádzke
        for r in self.moves_rows:
            t, kind, item, lot, sfrom, sto, q, floc, fpar, tloc, tpar, ol, al, il, rp, cnt, mig, user, dev, step, th = r
            o.add("stock_movement", o.id("stock_movement"), local(t), WH, kind, item, lot, sfrom, sto, q, floc, fpar,
                  tloc, tpar, ol, al, il, rp, cnt, mig, "scan", user, dev, step, th)
            self.stats[f"pohyby: {kind}"] += 1
        self.moves_rows = None

    def build(self):
        log("kmeňové dáta")
        self.master()
        events = self.inbound()
        log(f"príjemky: {self.stats['príjemky']}")
        events += self.outbound()
        log(f"výdajky: {len(self.order_ids)}, riadky: {len(self.line_ids)}")
        events += self.moves()
        events += self.counts()
        self.replay(events)
        del events
        log("výdajky po prehraní")
        self.outbound_write()
        log("záverečná inventúra")
        self.closing()
        log("zásoba a pohyby")
        self.finish()
        self.o.close()
        with open(os.path.join(self.rows_dir, "_meta.pkl"), "wb") as f:
            pickle.dump({"target": self.target}, f)
        for k, v in sorted(self.stats.items()):
            log(f"  {k}: {v}")
        log("riadkov: " + ", ".join(f"{t} {n}" for t, n in self.o.count.most_common()))
        return self


# ------------------------------------------------------------------ načítanie do databázy

def _pg_text(v):
    if v is None:
        return r"\N"
    if v is True:
        return "t"
    if v is False:
        return "f"
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, str):
        return v.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")
    return str(v)


def _ms_value(v):
    if isinstance(v, uuid.UUID):
        return str(v)
    if isinstance(v, date) and not isinstance(v, datetime):
        return datetime.combine(v, dtime())             # bulk_copy pozná iba datetime (stĺpec DATE ho oreže)
    if isinstance(v, datetime) and v.tzinfo is not None:
        return v.astimezone(timezone.utc)                # bulk_copy posun zahodí: miestny čas by sa uložil ako UTC
    return v


def load_db(dialect, name, rows_dir, quiet=False):
    """Nová databáza name, schéma a hromadné načítanie riadkov z rows_dir."""
    db = fresh_db(dialect, name)
    if dialect == MS:
        with SERVERS[MS].connect(autocommit=True) as c:
            c.execute(f"ALTER DATABASE {name} SET RECOVERY SIMPLE")
    return load_into(db, rows_dir, quiet)


def load_into(db, rows_dir, quiet=False):
    """Schéma a hromadné načítanie riadkov do existujúcej prázdnej databázy (stačí vlastník databázy)."""
    t0 = time.time()
    dialect = db.dialect
    install(db)
    raw = db.raw_connect()
    cur = raw.cursor()
    ordinals = {}
    if dialect == MS:
        cur.execute("SELECT t.name, c.name, c.column_id FROM sys.columns c JOIN sys.tables t ON t.object_id = c.object_id "
                    "WHERE SCHEMA_NAME(t.schema_id) = 'stowmesh'")
        for t, c, i in cur.fetchall():
            ordinals[(t, c)] = i
    for table, cols in COLS.items():
        t1 = time.time()
        n = 0
        for chunk in read_rows(rows_dir, table):
            if dialect == PG:
                buf = io.StringIO()
                for r in chunk:
                    buf.write("\t".join(_pg_text(v) for v in r))
                    buf.write("\n")
                buf.seek(0)
                cur.copy_expert(f"COPY stowmesh.{table} ({', '.join(cols)}) FROM STDIN", buf)
            else:
                raw.bulk_copy(f"stowmesh.{table}", ([_ms_value(v) for v in r] for r in chunk),
                              column_ids=[ordinals[(table, c)] for c in cols], batch_size=10000, tablock=True,
                              check_constraints=True)
            n += len(chunk)
        raw.commit()
        if n and not quiet:
            log(f"  {dialect} {table}: {n} riadkov ({time.time() - t1:.0f} s)")
    # počítadlá id za načítanými riadkami
    if dialect == PG:
        cur.execute("SELECT table_name FROM information_schema.columns WHERE table_schema = 'stowmesh' "
                    "AND column_name = 'id' AND is_identity = 'YES'")
        for (t,) in cur.fetchall():
            cur.execute(f"SELECT setval(pg_get_serial_sequence('stowmesh.{t}', 'id'), COALESCE(MAX(id), 1), "
                        f"MAX(id) IS NOT NULL) FROM stowmesh.{t}")
        raw.commit()
        raw.autocommit = True
        cur.execute("VACUUM ANALYZE")
    else:
        cur.execute("SELECT OBJECT_NAME(object_id) FROM sys.identity_columns "
                    "WHERE OBJECT_SCHEMA_NAME(object_id) = 'stowmesh'")
        for (t,) in cur.fetchall():
            cur.execute(f"DBCC CHECKIDENT ('stowmesh.{t}')")
        raw.commit()
        cur.execute("SELECT OBJECT_NAME(parent_object_id) FROM sys.check_constraints WHERE is_not_trusted = 1 "
                    "UNION SELECT OBJECT_NAME(parent_object_id) FROM sys.foreign_keys WHERE is_not_trusted = 1")
        untrusted = sorted({t for (t,) in cur.fetchall()})
        for t in untrusted:
            if not quiet:
                log(f"  {dialect} {t}: overenie obmedzení (WITH CHECK)")
            cur.execute(f"ALTER TABLE stowmesh.{t} WITH CHECK CHECK CONSTRAINT ALL")
        raw.commit()
        for t in COLS:                                    # sp_updatestats smie iba sysadmin / dbo, nie db_owner
            cur.execute(f"UPDATE STATISTICS stowmesh.{t}")
        raw.commit()
        cur.execute("SELECT file_id FROM sys.database_files WHERE type = 1")
        log_file = cur.fetchone()[0]
        raw.commit()
    raw.close()
    if dialect == MS:                                     # log narástol pri hromadnom načítaní; mimo transakcie
        with db.connect(autocommit=True) as c:
            c.execute(f"DBCC SHRINKFILE ({log_file}, 256)")
    if not quiet:
        log(f"{dialect}: načítané za {time.time() - t0:.0f} s")
    return db


def verify(dialect, db, target, label="cieľ"):
    """Kontrolór invariantov a zásoba na lokáciách = cieľ {(lokácia, artikel): kusy}. Vráti (ok, nálezy)."""
    t0 = time.time()
    with db.connect() as c:
        bad, slow = {}, []
        for name, sql in CHECKS.items():
            t1 = time.time()
            ids = c.column(sql[c.dialect] if isinstance(sql, dict) else sql)
            if ids:
                bad[name] = ids[:10]
            slow.append((time.time() - t1, name))
        rows = c.all("SELECT s.location_id, s.item_id, SUM(s.qty) AS q FROM stowmesh.stock s "
                     "WHERE s.location_id IS NOT NULL GROUP BY s.location_id, s.item_id HAVING SUM(s.qty) > 0")
        size = c.scalar("SELECT pg_size_pretty(pg_database_size(current_database()))" if dialect == PG else
                        "SELECT CAST(SUM(FILEPROPERTY(name, 'SpaceUsed')) * 8 / 1024 AS VARCHAR(20)) + ' MB' "
                        "FROM sys.database_files WHERE type = 0")
    have = {(r.location_id, r.item_id): Decimal(r.q) for r in rows}
    want = {k: v for k, v in target.items() if v > 0}
    diff = {k for k in set(have) | set(want) if have.get(k, 0) != want.get(k, 0)}
    log(f"{dialect}: najpomalšie kontroly: " + ", ".join(f"{n} {t:.0f} s" for t, n in sorted(slow)[::-1][:4]))
    log(f"{dialect}: invarianty {'OK' if not bad else bad}; zásoba vs {label}: {len(want)} (lokácia, artikel), "
        f"rozdielov {len(diff)}; veľkosť {size} ({time.time() - t0:.0f} s)")
    return not bad and not diff, {"invariants": bad, "stock_diff": sorted(diff)[:10]}
