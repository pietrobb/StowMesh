"""Umelý sklad pre testy, iné inštancie a CI — celá databáza z jedného čísla (seed) a pár parametrov.

Ako planéty v hre Elite: nič sa neukladá, všetko sa odvodí. Rovnaký seed + parametre + GENERATOR_VERSION = rovnaký
sklad na hocijakom počítači a verzii Pythonu (vlastný generátor náhodných čísel, iba sčítanie, násobenie a delenie —
žiadne log/sin, ktoré sa môžu na platformách líšiť v poslednom bite). Odtlačok scenára (digest) sa vypíše; keď test
v CI spadne, stačí seed a parametre a chyba sa zopakuje doma.

    .venv\\Scripts\\python tools\\synth.py show --size tiny --seed 1              # súhrn, ukážka mien, odtlačok
    .venv\\Scripts\\python tools\\synth.py bulk --size medium --seed 7            # hromadne do stowmesh_synth
    .venv\\Scripts\\python tools\\synth.py domain --size small --seed 3 --only pg # cez doménové príkazy
    .venv\\Scripts\\python tools\\synth.py bulk --size large --set days=400       # veľký sklad, kratšia história
    .venv\\Scripts\\python tools\\synth.py show --profile books --size small      # iný druh skladu (tools/synth_profiles.py)

Profil (tools/synth_profiles.py) = druh prevádzky: artikle, zóny, odberatelia a kanály, prepravcovia, vozíky a pravidlá
vychystávania; veľkosť = koľko toho je. Nižšie opísaný sklad je profil parts (autodiely).

Čo vznikne (všetko vymyslené, v angličtine, bez osobných údajov a cudzích licencií):
- skladníci s menami zo slabík (asi tretina s diakritikou: á, č, ö, ø …), login bez diakritiky, rôzne rýchli, na
  dvoch zmenách, občas chýbajú;
- artikle autodielov („Hex bolt M8x40 zinc“, „Brake pad set front“) s kódom a EAN-13 s predponou 20–29 (GS1 ju
  necháva na vnútorné použitie, so skutočným výrobkom sa nezhoduje);
- lokácie ako mriežka: zóna A policové regály (A07-12-3), zóna B paletové regály; odberatelia a mestá zo slabík;
- prevádzka po dňoch: objednávky s horúcimi artiklami (≈ 20 % artiklov robí väčšinu riadkov), pracovné dni vs.
  sobota, sezónnosť po mesiacoch; objednávky u dodávateľov s dodacou lehotou, čiastočné dodávky, dodávky na dva
  dni, prebytok na paletové miesto a doplnenie z neho; zrušené objednávky a nové verzie dokladu;
- výdajky s hlavičkou z ERP: kanál odberateľa (servisy b2b s rozvozom po trasách, e-shop s balíkovými
  prepravcami, osobný odber na pulte), prepravca, čas odoslania podľa odvozov a attrs; v noci po poslednom dni
  čakajú objednávky na ranné vychystanie (zásobník pre vlny, každý kanál profilu aspoň raz); predobjednávky
  ERP rezervuje hneď (ostanú short) a znova v deň vydania;
- vychystávanie (configure): priestorový model (hala s príjmom, blok regálov pre každú zónu, walk_seq z modelu),
  typy vozíkov, odvozy prepravcov, šablóny vĺn, nastavenia a pravidlá profilu — rovnaké pri bulk aj domain;
- nastrčené manká: tovar fyzicky zmizne a systém o tom nevie. Generátor si ich pamätá, takže sa dá merať, či ich
  sklad našiel (vychystanie „Nenašiel som“, otázka čítačky, prepočet, inventúra).

Dva spôsoby naplnenia z toho istého scenára:
  bulk   — história ako pri prevode z iného systému (tools/fill_builder.py): rýchle, aj milióny pohybov; záverečná
           inventúra vyrovná nastrčené manká na skutočný stav; kontrolór invariantov a zásoba = skutočný stav.
  domain — každý krok cez doménové príkazy (stowmesh.domain.run), takže každý riadok vznikne cez skutočné
           pravidlá; denný zoznam prepočtov a ich spočítanie; na konci kontrolór invariantov a koľko nastrčených
           mánk sklad našiel. Časy sú „teraz“ (doména si čas určuje sama), dni sú iba poradie krokov.
"""
import argparse
import bisect
import hashlib
import heapq
import json
import os
import re
import sys
import time
import unicodedata
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tools.synth_profiles import PROFILES  # noqa: E402 — po doplnení cesty ku koreňu repozitára

GENERATOR_VERSION = 4
M64 = (1 << 64) - 1
FRESH_DAYS = 30           # kratšia trvanlivosť = čerstvý tovar: denné objednávky, dodanie na druhý deň

PRESETS = {
    # tiny = CI a testy (sekundy aj cez doménu), small = vývoj cez doménu, medium = bežné meranie,
    # large = veľký skutočný sklad (33 600 artiklov, 14 000 lokácií, 81 000 výdajok, ~2 mil. pohybov)
    "tiny": dict(workers=4, items=60, locations=90, customers=15, suppliers=3, days=3, orders_per_day=12,
                 lines_per_order=2.5, shrink_per_day=1.0, start="2026-03-02"),
    "small": dict(workers=8, items=400, locations=500, customers=80, suppliers=6, days=10, orders_per_day=40,
                  lines_per_order=3.0, shrink_per_day=2.0, start="2026-03-02"),
    "medium": dict(workers=20, items=5000, locations=4000, customers=1500, suppliers=25, days=120,
                   orders_per_day=150, lines_per_order=4.0, shrink_per_day=3.0, start="2025-09-01"),
    "large": dict(workers=36, items=33600, locations=14000, customers=6000, suppliers=5, days=1620,
                   orders_per_day=65, lines_per_order=21.0, shrink_per_day=3.0, start="2022-06-27"),
}
INT_PARAMS = ("workers", "items", "locations", "customers", "suppliers", "days", "orders_per_day")

FLOAT_PARAMS = ("lines_per_order", "shrink_per_day")


# ------------------------------------------------------------------ náhodné čísla (splitmix64)

class Rng:
    """Nezávislý prúd pre každú oblasť (mená, artikle, prevádzka): zmena počtu objednávok nezmení mená."""

    def __init__(self, seed, *labels):
        h = hashlib.sha256(repr((GENERATOR_VERSION, seed) + labels).encode()).digest()
        self.s = int.from_bytes(h[:8], "little")

    def u64(self):
        self.s = (self.s + 0x9E3779B97F4A7C15) & M64
        z = self.s
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & M64
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & M64
        return z ^ (z >> 31)

    def random(self):
        return (self.u64() >> 11) / 9007199254740992.0

    def below(self, n):
        return (self.u64() >> 11) % n

    def randint(self, a, b):
        return a + self.below(b - a + 1)

    def choice(self, seq):
        return seq[self.below(len(seq))]

    def chance(self, p):
        return self.random() < p

    def pick(self, cum):
        """Index podľa kumulatívnych váh."""
        return min(bisect.bisect_right(cum, self.random() * cum[-1]), len(cum) - 1)


def cumulative(weights):
    out, t = [], 0.0
    for w in weights:
        t += w
        out.append(t)
    return out


def ceil(x):
    i = int(x)
    return i + (1 if x > i else 0)


# ------------------------------------------------------------------ mená (slabiky ako v Elite)

ONSETS = ["b", "d", "f", "g", "h", "k", "l", "m", "n", "p", "r", "s", "t", "v", "z", "br", "dr", "kr", "st", "tr",
          "sh", "ch", "j", "gr", "pl", "sk", "th", "w"]
VOWELS = ["a", "e", "i", "o", "u", "a", "e", "o", "ai", "ea", "io", "ou", "y"]
CODAS = ["", "", "", "n", "r", "l", "s", "k", "m", "th", "nd", "st", "x"]
ACCENT = {"a": "áàåä", "e": "éèë", "i": "íï", "o": "óöøô", "u": "úüů", "c": "č", "s": "š", "z": "ž", "n": "ňñ",
          "r": "ř", "y": "ý", "t": "ť", "d": "ď", "l": "ľł"}
ASCII = {"ø": "o", "ł": "l", "ß": "ss"}
SURNAME_ENDS = ["", "", "son", "er", "ski", "ová", "ez", "ini", "berg", "sen", "ič", "ard"]
CITY_ENDS = ["ville", "burg", "ton", "stad", "ice", "ovo", "berg", "field", "ov", "any", "heim", ""]
COUNTRIES = [("SK", 60), ("CZ", 20), ("AT", 8), ("HU", 7), ("PL", 5)]


def word(rng, syllables):
    w = "".join(rng.choice(ONSETS) + rng.choice(VOWELS) for _ in range(syllables)) + rng.choice(CODAS)
    return w[:1].upper() + w[1:]


def accented(rng, w, n):
    chars = list(w)
    spots = [i for i, ch in enumerate(chars) if ch.lower() in ACCENT and chars[i + 1:i + 2] != ["h"]]
    for _ in range(min(n, len(spots))):
        i = spots.pop(rng.below(len(spots)))
        alt = rng.choice(ACCENT[chars[i].lower()])
        chars[i] = alt.upper() if chars[i].isupper() else alt
    return "".join(chars)


def to_ascii(s):
    s = "".join(ASCII.get(ch, ch) for ch in s)
    return "".join(ch for ch in unicodedata.normalize("NFKD", s) if not unicodedata.combining(ch))


def person(rng):
    first = word(rng, rng.randint(1, 2))
    last = word(rng, rng.randint(1, 2)) + rng.choice(SURNAME_ENDS)
    if rng.chance(1 / 3):                                  # asi tretina mien s diakritikou
        first, last = accented(rng, first, rng.randint(0, 1)), accented(rng, last, rng.randint(1, 2))
    return first, last


def ean13(body12):
    s = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(body12))
    return body12 + str((10 - s % 10) % 10)


def sscc18(body17):
    s = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(body17))
    return body17 + str((10 - s % 10) % 10)




# ------------------------------------------------------------------ svet: ľudia, artikle, lokácie, odberatelia

@dataclass
class Item:
    sku: str
    name: str
    weight: Decimal
    volume: Decimal
    zone: str
    step: int                     # balenie: objednáva sa po násobkoch
    eans: list
    supplier: int
    home: str = ""
    demand: float = 0.0           # očakávané kusy za kalendárny deň
    release: date | None = None   # novinka: prvá dodávka v deň vydania, skôr iba predobjednávky
    shelf_days: int = 0           # trvanlivosť (dni); 0 = bez dátumu spotreby


@dataclass
class Worker:
    login: str
    display: str
    shift: int                    # 0 ranná 6–14, 1 poobedná 14–22
    speed: float
    roles: list


@dataclass
class World:
    params: dict
    seed: int
    workers: list
    staff: dict                   # login -> (meno, roly) aj mimo skladníkov (kancelária, ERP, migrácia)
    items: list
    locations: list               # [(kód, zóna)]
    customers: list               # [ship_to]
    lead_days: list               # dodávateľ -> dodacia lehota (pracovné dni)
    item_cum: list = field(default_factory=list)
    cust_cum: list = field(default_factory=list)
    terms: list = field(default_factory=list)   # odberateľ -> (kanál, prepravca, attrs)
    profile: object = None        # synth_profiles.Profile
    quarantine: str | None = None  # lokácia karantény pre poškodený tovar z vratiek (iba profil s vratkami)


def make_world(seed, p, prof):
    rng = Rng(seed, "people")
    used_logins, people = set(), []

    def new_person():
        first, last = person(rng)
        base = to_ascii(first[0] + last).lower()[:12]
        login, k = base, 1
        while login in used_logins:
            k += 1
            login = f"{base}{k}"
        used_logins.add(login)
        return login, f"{first} {last}"

    workers = []
    for i in range(p["workers"]):
        login, display = new_person()
        roles = ["picker", "receiver", "counter", "packer"] + (["supervisor"] if i == 0 else [])
        workers.append(Worker(login, display, i % 2, 0.7 + rng.random() * 0.7, roles))
    office, office_name = new_person()
    staff = {w.login: (w.display, w.roles) for w in workers}
    staff[office] = (office_name, ["office"])
    staff["erp"] = ("ERP interface", ["integration"])
    staff["migration"] = ("Data migration", ["admin", "integration"])

    rng = Rng(seed, "items")
    cat_cum = cumulative([w for _, _, w in prof.categories])
    items, skus, eans = [], set(), set()
    for _ in range(p["items"]):
        prefix, make, _w = prof.categories[rng.pick(cat_cum)]
        name, (w0, w1), (v0, v1), step, zone = make(rng)
        sku = f"{prefix}-{rng.randint(10000, 99999)}"
        while sku in skus:
            sku = f"{prefix}-{rng.randint(10000, 99999)}"
        skus.add(sku)
        codes = []
        for _ in range(1 if rng.chance(0.8) else 2):
            e = ean13(f"2{rng.randint(0, 9)}{rng.randint(0, 9999999999):010d}")
            if e not in eans:
                eans.add(e)
                codes.append(e)
        items.append(Item(sku, name, Decimal(str(round(w0 + rng.random() * (w1 - w0), 3))),
                          Decimal(str(round(v0 + rng.random() * (v1 - v0), 3))), zone, step, codes,
                          rng.below(p["suppliers"])))

    # lokácie po zónach profilu: mriežka ulička-regál-úroveň (A01-07-3); prvá zóna dostane zvyšok
    counts = [max(1, p["locations"] * z.tenths // 10) for z in prof.zones[1:]]
    counts.insert(0, p["locations"] - sum(counts))
    locations = []
    for z, n in zip(prof.zones, counts):
        for k in range(n):
            aisle, rest = divmod(k, z.racks * z.levels)
            rack, level = divmod(rest, z.levels)
            locations.append((f"{z.code}{aisle + 1:02d}-{rack + 1:02d}-{level + 1}", z.code))
    by_zone = {z.code: [c for c, zz in locations if zz == z.code] for z in prof.zones}
    for it in items:
        it.home = rng.choice(by_zone[it.zone])

    # dopyt: poradie popularity náhodné, váha 1/poradie (≈ 20 % artiklov robí väčšinu riadkov)
    order = list(range(len(items)))
    for i in range(len(order) - 1, 0, -1):
        j = rng.below(i + 1)
        order[i], order[j] = order[j], order[i]
    weights = [0.0] * len(items)
    for rank, idx in enumerate(order):
        weights[idx] = 1.0 / (rank + prof.popularity_offset)
    total = sum(weights)
    lines_per_day = p["orders_per_day"] * p["lines_per_order"] * sum(prof.weekday_factor) / 7
    for it, w in zip(items, weights):
        it.demand = lines_per_day * w / total * it.step * 1.5 * prof.demand_scale
    if prof.new_release_share:                         # novinky medzi obľúbenými artiklami, vydanie počas scenára
        rr = Rng(seed, "releases")
        top = order[:max(1, len(items) // 5)]
        start = datetime.strptime(p["start"], "%Y-%m-%d").date()
        for _ in range(max(1, round(len(items) * prof.new_release_share))):
            it = items[top[rr.below(len(top))]]
            it.release = start + timedelta(days=rr.randint(1, max(1, p["days"] - 1)))
    if prof.shelf_life:                                # trvanlivosť podľa kategórie, vlastný prúd
        for it in items:
            lo, hi = prof.shelf_life[it.sku.split("-")[0]]
            it.shelf_days = Rng(seed, "shelf", it.sku).randint(lo, hi)

    rng = Rng(seed, "customers")
    customers = []
    ctry_cum = cumulative([w for _, w in COUNTRIES])
    for _ in range(p["customers"]):
        city = word(rng, rng.randint(1, 2)) + rng.choice(CITY_ENDS)
        if rng.chance(1 / 3):
            city = accented(rng, city, 1)
        country = COUNTRIES[rng.pick(ctry_cum)][0]
        customers.append({"name": f"{word(rng, rng.randint(1, 2))} {rng.choice(prof.company_ends)}", "city": city,
                          "zip": f"{rng.randint(10000, 99999)}", "country": country})
    lead = [Rng(seed, "supplier", s).randint(2, 6) for s in range(p["suppliers"])]
    w = World(p, seed, workers, staff, items, locations, customers, lead, profile=prof,
              quarantine="QUAR-01" if prof.returns else None)
    w.item_cum = cumulative(weights)
    w.cust_cum = cumulative([1.0 / (k + 1) for k in range(len(customers))])
    # vlastný prúd: obchodné podmienky nemenia mená ani adresy
    w.terms = [prof.terms(Rng(seed, "terms", k)) for k in range(len(customers))]
    return w


# ------------------------------------------------------------------ priestor: model pre configure() aj časy pickov

PARK_M = 30.0              # od príjmu haly k parkovisku
PARK_TRANSFER_S = 60.0     # prestup chôdza ↔ auto na parkovisku
_LOC = re.compile(r"^([A-Z]+)(\d{2})-(\d{2})-(\d+)$")


def space_plan(w):
    """Tvar priestorového modelu umelého skladu: v každej budove (hala HALL a ďalšie z profilu) hviezda hrán od
    vstupu (HALL-DOCK, inak parkovisko budovy) k blokom zón (generate_layout) alebo k dverám celkov haly; budovy
    spája hrana autom medzi parkoviskami. Vráti {"aisles": {zóna: uličiek}, "edges": hrany modelu,
    "path": {zóna: [(uzol, metre, spôsob)] od HALL-DOCK po vstup bloku}} — z neho configure() model postaví
    a Layout počíta časy pickov, takže história a model majú rovnaký tvar."""
    prof = w.profile
    walk, car = prof.travel_modes[0][0], prof.travel_modes[-1][0]
    unit_of = {z: u for u, _, zs in prof.units for z in zs}
    bld_of = {z: b for b, _, zs, _ in prof.buildings for z in zs}
    edges, path, aisles, door_at = [], {}, {}, {}
    dist = {None: 6.0}
    root = {None: []}
    if prof.buildings:
        edges.append({"from": "HALL-DOCK", "to": "HALL-PARK", "meters": PARK_M})
    for b, _, _, meters in prof.buildings:
        edges.append({"from": "HALL-PARK", "to": f"{b}-PARK", "meters": meters, "modes": car})
        dist[b] = 6.0
        root[b] = [("HALL-PARK", PARK_M, walk), (f"{b}-PARK", meters, car)]
    for z in prof.zones:
        n = sum(1 for _, zz in w.locations if zz == z.code)
        if not n:
            continue
        aisles[z.code] = a = ceil(n / (z.racks * z.levels))
        b, unit = bld_of.get(z.code), unit_of.get(z.code)
        start = "HALL-DOCK" if b is None else f"{b}-PARK"
        d = dist[b]
        if unit is None:
            edges.append({"from": start, "to": f"{z.code}-IN", "meters": d})
            path[z.code] = root[b] + [(f"{z.code}-IN", d, walk)]
        else:
            if unit not in door_at:
                door_at[unit] = d
                edges.append({"from": start, "to": f"{unit}-DOOR", "meters": d})
            edges.append({"from": f"{unit}-DOOR", "to": f"{z.code}-IN", "meters": 2.0})
            path[z.code] = root[b] + [(f"{unit}-DOOR", door_at[unit], walk), (f"{z.code}-IN", 2.0, walk)]
        dist[b] = d + a * z.pitch_m + 4
    return {"aisles": aisles, "edges": edges, "path": path}


class Layout:
    """Čas cesty medzi lokáciami umelého skladu podľa space_plan a mriežky generate_layout (lokácia v uličke na
    y = (regál − 0,5) × šírka, výška (úroveň − 1) × výška úrovne, ulička k uličke vpredu po rozostupe). Chôdza sa
    delí tempom skladníka, auto a zdvih nie. Neznáma lokácia (príjem, karanténa) = príjem haly."""

    def __init__(self, w):
        prof = w.profile
        self.speed = {c: s for c, _, s in prof.travel_modes}
        self.walk = prof.travel_modes[0][0]
        self.zones = {z.code: z for z in prof.zones}
        self.path = space_plan(w)["path"]

    def _place(self, code):
        m = _LOC.match(code or "")
        if not m or m.group(1) not in self.path:
            return None
        z = self.zones[m.group(1)]
        return z, int(m.group(2)), (int(m.group(3)) - 0.5) * z.bay_m, (int(m.group(4)) - 1) * z.level_h_m

    def seconds(self, a, b, pace=1.0):
        pa, pb = self._place(a), self._place(b)
        v = self.speed[self.walk] * pace
        if pa == pb:
            return 0.0
        if pa and pb and pa[0] == pb[0]:
            z = pa[0]
            if pa[1] == pb[1]:
                return abs(pa[2] - pb[2]) / v + abs(pa[3] - pb[3]) * z.lift_s_per_m
            return (pa[2] + abs(pa[1] - pb[1]) * z.pitch_m + pb[2]) / v + (pa[3] + pb[3]) * z.lift_s_per_m
        s = 0.0
        for p in (pa, pb):
            if p:
                s += (p[2] + (p[1] - 1) * p[0].pitch_m) / v + p[3] * p[0].lift_s_per_m
        ca, cb = (self.path[p[0].code] if p else [] for p in (pa, pb))
        k = 0
        while k < min(len(ca), len(cb)) and ca[k] == cb[k]:
            k += 1
        for _, meters, mode in ca[k:] + cb[k:]:
            s += meters / v if mode == self.walk else meters / self.speed[mode] + 2 * PARK_TRANSFER_S
        return s


def due_at(prof, carrier, t):
    """Čas odoslania výdajky vytvorenej v čase t: najbližší odvoz prepravcu, na ktorý sa ešte stihne (predstih);
    osobný odber do counter_due_min minút."""
    if carrier is None:
        return t + timedelta(minutes=prof.counter_due_min)
    times, days, lead = prof.carriers[carrier]
    for d in range(8):
        day = t.date() + timedelta(days=d)
        if str(day.isoweekday()) not in days:
            continue
        for hm in times:
            dep = datetime.combine(day, datetime.min.time()) + timedelta(hours=int(hm[:2]), minutes=int(hm[3:]))
            if dep - timedelta(minutes=lead) >= t:
                return dep
    raise RuntimeError(f"prepravca {carrier} nemá odvoz")


# ------------------------------------------------------------------ scenár: prevádzka po dňoch

@dataclass
class Inbound:
    doc: str
    created: datetime
    supplier: int | None
    lines: dict                   # č. riadku -> (sku, očakávané)
    puts: list                    # [(čas, č. riadku, lokácia, kusy, login)]
    kind: str = "purchase"        # customer_return = vratka od zákazníka (doklad z ERP)
    returns: dict | None = None   # vratka: č. riadku -> (dôvod, stav tovaru)
    orig: str | None = None       # vratka: pôvodná výdajka
    best_before: dict = field(default_factory=dict)   # č. riadku -> dátum spotreby dodanej dávky (profil food)


@dataclass
class Order:
    doc: str
    created: datetime
    ship_to: dict
    lines: dict                   # poradie -> (sku, kusy) — konečná verzia
    first_lines: dict | None      # pôvodná verzia, ak ERP poslalo zmenu (doména: zmena po rezervácii)
    start: datetime | None        # začiatok vychystávania (None = ostane otvorená)
    picker: str | None
    picks: list                   # [(čas, poradie, lokácia, sku, kusy, login, balík)]
    shipped: datetime | None
    cancel: str | None            # None | "before" | "during"
    parcels: int
    sscc: list
    channel: str | None = None    # hlavička z ERP (docs/behaviour.md 3.5)
    carrier: str | None = None
    due_at: datetime | None = None
    attrs: dict | None = None


@dataclass
class Scenario:
    world: World
    go_live: datetime
    horizon: datetime
    inbound: list
    orders: list
    moves: list                   # [(čas, odkiaľ, kam, sku, kusy, login)]
    shrink: list                  # [(čas, lokácia, sku, kusy)] — nastrčené manká (systém o nich nevie)
    counts: list                  # [(čas, lokácia, sku, rozdiel, login)] — prepočty po „Nenašiel som“ (hromadne)
    physical: dict                # (lokácia, sku) -> skutočné kusy na konci
    stats: Counter
    digest: str = ""


class Sim:
    """Prehráva dni v čase (halda udalostí). Odobratie zo zásoby sa zapíše v okamihu začiatku vychystania a čas
    riadku je vždy neskôr, prírastky presne v ich čase — pri prehraní podľa času tak zásoba nikdy neklesne pod 0."""

    def __init__(self, world, seed):
        self.w, self.p = world, world.params
        self.rng = Rng(seed, "ops")
        self.seed = seed
        self.start = datetime.strptime(self.p["start"], "%Y-%m-%d")
        self.days = self.p["days"]
        self.horizon = self.start + timedelta(days=self.days - 1, hours=21)
        self.sys = defaultdict(int)          # (lokácia, sku) -> kusy v systéme
        self.phys = defaultdict(int)         # (lokácia, sku) -> kusy naozaj
        self.locs_of = defaultdict(list)     # sku -> lokácie (domov prvý)
        self.on_order = defaultdict(int)
        self.clock = {wk.login: self.start - timedelta(days=2) for wk in world.workers}
        self.items = {it.sku: it for it in world.items}
        self.inbound, self.orders, self.moves, self.shrink = [], [], [], []
        self.stats = Counter()
        self.po_no = self.so_no = self.sscc_no = 0
        self.heap = []                       # (čas, poradie, druh, dáta)
        self.seq = 0
        self._absent = {}
        self.by_supplier = defaultdict(list)
        for it in world.items:
            self.by_supplier[it.supplier].append(it)
        self.counts = []                     # [(čas, lokácia, sku, rozdiel, login)] prepočty po zistenom manku
        self.count_pending = set()
        self.held = defaultdict(int)         # (lokácia, sku) -> blokované kusy (poškodený tovar z vratiek)
        self.rt_no = 0
        self.fresh = any(0 < it.shelf_days < FRESH_DAYS for it in world.items)
        self.dated = defaultdict(list)       # sku -> [[dátum spotreby, kusy]] (FEFO ako jadro; prošlé sa nevydajú)
        ov = world.profile.overflow_zone
        self.pallet_places = [c for c, z in world.locations if z == ov]
        self.layout = Layout(world)
        self.remote_zones = {z for _, _, zs, _ in world.profile.buildings for z in zs}
        self.zone_of = dict(world.locations)

    # ---------- čas a zmeny
    def working(self, wk, day):
        key = (wk.login, day)
        v = self._absent.get(key)
        if v is None:
            wd = day.weekday()
            v = self._absent[key] = wd == 6 or (wd == 5 and wk.shift == 1) or \
                Rng(self.seed, "absent", wk.login, day.toordinal()).chance(0.04)
        return not v

    def window(self, wk, t):
        """Najbližší čas od t, keď je skladník na zmene, a koniec tej zmeny."""
        day = t.date()
        for _ in range(21):
            if self.working(wk, day):
                s = datetime.combine(day, datetime.min.time()) + timedelta(hours=6 + 8 * wk.shift)
                e = s + timedelta(hours=8)
                if t < e:
                    return max(t, s), e
            day += timedelta(days=1)
            t = datetime.combine(day, datetime.min.time())
        raise RuntimeError("nikto nie je v práci 3 týždne")

    def free_worker(self, t, role="picker"):
        best = None
        for wk in self.w.workers:
            if role not in wk.roles:
                continue
            s, e = self.window(wk, max(t, self.clock[wk.login]))
            if best is None or s < best[0]:
                best = (s, e, wk)
        return best

    def push(self, t, kind, data):
        self.seq += 1
        heapq.heappush(self.heap, (t, self.seq, kind, data))

    # ---------- zásoba
    def put(self, loc, sku, q):
        k = (loc, sku)
        if loc not in self.locs_of[sku]:
            if loc == self.items[sku].home:
                self.locs_of[sku].insert(0, loc)
            else:
                self.locs_of[sku].append(loc)
        self.sys[k] += q
        self.phys[k] += q

    def total(self, sku):
        return sum(self.sys[(loc, sku)] for loc in self.locs_of[sku])

    def usable(self, sku, day):
        """Zásoba na objednávanie: tovar s dátumom spotreby iba ten, ktorý ešte deň po day nebude prošlý."""
        if not self.items[sku].shelf_days:
            return self.total(sku)
        return min(self.total(sku), sum(q for bb, q in self.dated[sku] if bb > day + timedelta(days=1)))

    def take_dated(self, sku, q, day):
        """Výdaj q kusov: najprv dávka, ktorá expiruje najskôr (prošlé ostanú ležať)."""
        for lot in sorted(self.dated[sku]):
            if q <= 0:
                break
            if lot[0] >= day:
                x = min(q, lot[1])
                lot[1] -= x
                q -= x
        self.dated[sku] = [x for x in self.dated[sku] if x[1] > 0]

    # ---------- objednávky u dodávateľov: každý dodávateľ raz týždenne (svoj deň), podľa stavu v systéme
    def reorder(self, day_end, sup, fresh=False):
        """Objednávka u dodávateľa podľa stavu v systéme; fresh = denná objednávka čerstvého tovaru (krátka
        trvanlivosť, dodanie na druhý deň, zásoba na pár dní)."""
        lines = []
        cover = 3 if fresh else self.w.lead_days[sup] * 1.4 + 7 + 3   # dodacia lehota + do ďalšej objednávky + rezerva
        extra = 2 if fresh else 14
        for it in self.by_supplier[sup]:
            if fresh != (0 < it.shelf_days < FRESH_DAYS):
                continue
            have = self.usable(it.sku, day_end.date()) + self.on_order[it.sku]
            if have <= max(it.demand * cover, 2 * it.step):              # minimálna zásoba aj pri chvoste
                want = ceil(max(it.demand * (cover + extra), 4 * it.step) - have)
                q = max(it.step, ceil(want / it.step) * it.step)
                self.on_order[it.sku] += q
                lines.append((it.sku, q))
        if lines:
            self.purchase(day_end, sup, lines, lead=1 if fresh else None)

    def purchase(self, t, sup, lines, initial=False, lead=None):
        self.po_no += 1
        doc = Inbound(f"PO{t.year % 100:02d}{self.po_no:06d}", t, sup,
                      {str(n): (sku, q) for n, (sku, q) in enumerate(lines, 1)}, [])
        self.inbound.append(doc)
        if initial:
            return doc
        day = t.date() + timedelta(days=1)
        left = lead or self.w.lead_days[sup]
        while left > 0:
            if day.weekday() < 5:
                left -= 1
            if left:
                day += timedelta(days=1)
        self.push(datetime.combine(day, datetime.min.time()) + timedelta(hours=7, minutes=self.rng.below(120)),
                  "arrive", (doc, None))
        return doc

    def arrive(self, t, doc, rest):
        """Dodávka: príjem a zaskladnenie na domovskú lokáciu, veľké balenie paletových artiklov sčasti na
        voľné paletové miesto; 3 % riadkov príde menej, 2 % dodávok príde na dva dni (rest = zvyšok z prvého dňa)."""
        rng = self.rng
        s, e, wk = self.free_worker(t, "receiver")
        if s >= self.horizon:
            return
        todo = rest if rest is not None else [(n, q) for n, (_, q) in doc.lines.items()]
        late = []
        if rest is None and len(todo) > 1 and rng.chance(0.02):
            late = [x for x in todo if rng.chance(0.4)]
            if 0 < len(late) < len(todo):
                todo = [x for x in todo if x not in late]
            else:
                late = []
        tt = s
        for n, q in todo:
            sku = doc.lines[n][0]
            it = self.items[sku]
            self.on_order[sku] -= q
            if rest is None and q > 1 and rng.chance(0.03):
                q -= rng.randint(1, max(1, q // 3))
                self.stats["dodávky: riadok prišiel menej"] += 1
            places = [(it.home, q)]
            if self.pallet_places and q >= 4 * it.step and \
                    rng.chance(0.5 if it.zone == self.w.profile.overflow_zone else 0.15):   # prebytok na paletové miesto
                over = rng.choice(self.pallet_places)
                if over != it.home:
                    half = q // 2 // it.step * it.step or it.step
                    places = [(it.home, half), (over, q - half)]
            for loc, x in places:
                tt += timedelta(seconds=int(25 / wk.speed) + rng.below(20))
                doc.puts.append((tt, n, loc, x, wk.login))
                self.put(loc, sku, x)
                self.expiry(doc, n, tt)
                if n in doc.best_before:
                    self.dated[sku].append([doc.best_before[n], x])
        self.clock[wk.login] = tt + timedelta(minutes=2)
        if late:
            self.push(datetime.combine(tt.date() + timedelta(days=1), datetime.min.time()) + timedelta(hours=8),
                      "arrive", (doc, late))
            self.stats["dodávky na dva dni"] += 1

    def expiry(self, doc, n, t):
        """Dátum spotreby dodanej dávky (vlastný prúd): čerstvý tovar, alebo dodávateľ pošle starší (skrátená
        trvanlivosť) — taká dávka expiruje skôr než tovar prijatý pred ňou."""
        it = self.items[doc.lines[n][0]]
        if not it.shelf_days or n in doc.best_before:
            return
        r, life = Rng(self.seed, "expiry", doc.doc, n), it.shelf_days
        if r.chance(self.w.profile.short_dated):
            age = life // 2 + r.below(life // 4 + 1)
            self.stats["dávky so skrátenou trvanlivosťou"] += 1
        else:
            age = r.below(life // 6 + 1)
        doc.best_before[n] = t.date() + timedelta(days=life - age)
        self.stats["dávky s dátumom spotreby"] += 1

    # ---------- výdajky
    def new_order(self, t, channel=None):
        rng, w = self.rng, self.w
        prof = w.profile
        self.so_no += 1
        cust = None
        if channel is not None:                    # vynútený kanál: náhodný odberateľ toho kanála
            cands = [k for k in range(len(w.customers)) if w.terms[k][0] == channel]
            cust = cands[rng.below(len(cands))]
        if prof.lines is None:                     # spoločné rozdelenie počtu riadkov (geometrické)
            n_lines, p = 1, 1 - 1 / self.p["lines_per_order"]
            while n_lines < 6 * self.p["lines_per_order"] and rng.chance(p):
                n_lines += 1
        else:                                      # profil: tvar výdajky podľa kanála odberateľa
            if cust is None:
                cust = rng.pick(w.cust_cum)
            channel = w.terms[cust][0]
            n_lines = prof.lines(rng, channel, self.p["lines_per_order"])
        chosen = []
        for _ in range(n_lines):
            for _try in range(5):
                it = w.items[rng.pick(w.item_cum)]
                if it.sku not in chosen:
                    chosen.append(it.sku)
                    break
        lines = {}
        for seq, sku in enumerate(chosen, 1):
            if prof.qty is None:
                k = 1 if rng.chance(0.7) else (2 if rng.chance(0.7) else rng.randint(3, 4))
            else:
                k = prof.qty(rng, channel)
            lines[str(seq)] = (sku, self.items[sku].step * k)
        first = None
        if rng.chance(0.03):                       # ERP pošle novú verziu: zmena množstva alebo riadok navyše
            first = dict(lines)
            if rng.chance(0.5) or len(w.items) < 2:
                seq = rng.choice(sorted(lines))
                sku, q = lines[seq]
                lines[seq] = (sku, q + self.items[sku].step)
            else:
                it = w.items[rng.pick(w.item_cum)]
                if it.sku not in chosen:
                    lines[str(len(lines) + 1)] = (it.sku, it.step)
            if lines == first:
                first = None
        cancel = None
        if rng.chance(0.015):
            cancel = "before" if rng.chance(0.7) else "during"
        k = rng.pick(w.cust_cum) if cust is None else cust
        channel, carrier, attrs = w.terms[k]
        o = Order(f"SO{t.year % 100:02d}{self.so_no:07d}", t, w.customers[k], lines, first,
                  None, None, [], None, cancel, 1 + (len(lines) - 1) // 6, [], channel, carrier, due_at(w.profile, carrier, t),
                  attrs)
        self.stats[f"výdajky kanál {channel}"] += 1
        self.orders.append(o)
        ready = t + timedelta(minutes=5 + rng.below(40))
        rel = max((self.items[sku].release for sku, _ in lines.values()
                   if self.items[sku].release is not None and self.items[sku].release >= t.date()), default=None)
        if rel is not None:                        # predobjednávka: vychystá sa v deň vydania po príchode tovaru
            ready = max(ready, datetime.combine(rel, datetime.min.time()) + timedelta(hours=10, minutes=rng.below(60)))
            self.stats["výdajky s predobjednávkou"] += 1
        s, e, wk = self.free_worker(ready)
        if s <= self.horizon - timedelta(hours=1):
            self.push(s, "pick", o)

    def pick(self, t, o):
        rng = self.rng
        s, e, wk = self.free_worker(t)
        if s > t:                                  # skladník sa medzitým zaneprázdnil — počkaj na voľného
            if s <= self.horizon - timedelta(hours=1):
                self.push(s, "pick", o)
            return
        o.start, o.picker = t, wk.login
        if o.cancel:                               # zrušená: bez pohybov (doména si „počas“ zahrá sama)
            self.clock[wk.login] = t + timedelta(minutes=2)
            self.stats[f"výdajky zrušené ({o.cancel})"] += 1
            return
        tt, prev = t, None
        for k in range(o.parcels):
            self.sscc_no += 1
            o.sscc.append(sscc18(f"020{self.seed % 100000:05d}{self.sscc_no:09d}"))
        for i, (seq, (sku, q)) in enumerate(o.lines.items()):
            need = q
            for loc in list(self.locs_of[sku]):
                if need == 0:
                    break
                key = (loc, sku)
                if self.sys[key] <= 0:
                    continue
                take = min(need, self.phys[key])
                if self.phys[key] < min(need, self.sys[key]) and key not in self.count_pending:
                    self.stats["vychystanie: skladník nenašiel všetko → prepočet"] += 1
                    self.count_pending.add(key)
                    self.push(t + timedelta(minutes=60 + rng.below(120)), "count", key)
                if take <= 0:
                    continue
                # cesta z predošlého miesta (prvé z príjmu) + vybratie podľa množstva, tempo skladníka
                tt += timedelta(seconds=int(self.layout.seconds(prev, loc, wk.speed)
                                            + (8 + 4 * min(take // self.items[sku].step, 5)) / wk.speed)
                                + rng.below(10))
                prev = loc
                o.picks.append((tt, seq, loc, sku, take, wk.login, f"{o.doc}/{i % o.parcels}"))
                if self.zone_of.get(loc) in self.remote_zones:
                    self.stats["vychystania v ďalšej budove"] += 1
                self.sys[key] -= take
                self.phys[key] -= take
                self.take_dated(sku, take, t.date())
                need -= take
                if self.sys[key] == 0 and loc == self.items[sku].home:
                    self.replenish(tt, sku)
            if need:
                self.stats["riadky nedodané (chýba tovar)"] += 1
        self.clock[wk.login] = tt + timedelta(minutes=1)
        if not o.picks:
            o.cancel = "before"
            self.stats["výdajky bez tovaru (zrušené)"] += 1
            return
        o.shipped = tt + timedelta(minutes=30 + rng.below(120))
        prof = self.w.profile
        if prof.returns:                           # vlastný prúd: vratky nemenia zvyšok prevádzky
            rr = Rng(self.seed, "return", o.doc)
            if rr.chance(prof.returns):
                got = defaultdict(int)
                for p in o.picks:
                    got[p[3]] += p[4]
                back = [(sku, q) for sku, q in sorted(got.items()) if rr.chance(0.6)] or [sorted(got.items())[0]]
                lines = [(sku, q, rr.choice(prof.return_reasons)[0],
                          "damaged" if rr.chance(prof.damaged_share) else "sellable") for sku, q in back]
                at = o.shipped + timedelta(days=rr.randint(1, 6), minutes=rr.below(8 * 60))
                if at <= self.horizon - timedelta(hours=2):
                    self.push(at, "return", (o, lines))

    def customer_return(self, t, o, lines):
        """Vratka od zákazníka: ERP pošle doklad, keď balík príde; predajný tovar ide späť na domovskú lokáciu,
        poškodený do karantény a je blokovaný (nevydá sa)."""
        s, e, wk = self.free_worker(t, "receiver")
        if s >= self.horizon:
            return
        self.rt_no += 1
        doc = Inbound(f"RT{t.year % 100:02d}{self.rt_no:06d}", t, None,
                      {str(n): (sku, q) for n, (sku, q, _, _) in enumerate(lines, 1)}, [], kind="customer_return",
                      returns={str(n): (r, c) for n, (_, _, r, c) in enumerate(lines, 1)}, orig=o.doc)
        tt = s
        for n, (sku, q, _, cond) in enumerate(lines, 1):
            tt += timedelta(seconds=int(40 / wk.speed) + self.rng.below(20))
            if cond == "damaged":
                doc.puts.append((tt, str(n), self.w.quarantine, q, wk.login))
                self.held[(self.w.quarantine, sku)] += q
                self.stats["vratky: poškodené kusy"] += q
            else:
                home = self.items[sku].home
                doc.puts.append((tt, str(n), home, q, wk.login))
                self.put(home, sku, q)
                self.stats["vratky: kusy späť na sklad"] += q
        self.inbound.append(doc)
        self.clock[wk.login] = tt + timedelta(minutes=2)
        self.stats["vratky"] += 1

    def replenish(self, t, sku):
        """Domov sa vyprázdnil, na inej lokácii tovar je → presun (skladník presunie, čo naozaj vidí)."""
        home = self.items[sku].home
        for loc in self.locs_of[sku]:
            if loc != home and self.phys[(loc, sku)] > 0:
                self.push(t + timedelta(minutes=20 + self.rng.below(40)), "move", (loc, home, sku))
                return

    def move(self, t, src, dst, sku):
        q = self.phys[(src, sku)]
        if q <= 0 or self.sys[(src, sku)] < q:
            return
        s, e, wk = self.free_worker(t)
        self.moves.append((t, src, dst, sku, q, wk.login))
        self.sys[(src, sku)] -= q
        self.phys[(src, sku)] -= q
        self.put(dst, sku, q)
        self.stats["presuny (doplnenie)"] += 1

    def count(self, t, key):
        """Prepočet lokácie po „Nenašiel som“: systém = skutočnosť."""
        self.count_pending.discard(key)
        delta = self.phys[key] - self.sys[key]
        if delta:
            s, e, wk = self.free_worker(t, "counter")
            self.counts.append((t, key[0], key[1], delta, wk.login))
            self.sys[key] += delta
            self.stats["prepočty s rozdielom"] += 1

    def plant_shrink(self, t, day_keys):
        """Tovar fyzicky zmizne (krádež, poškodenie, zlé zaskladnenie) — systém o tom nevie."""
        cands = [k for k in day_keys if self.phys[k] > 0]
        if not cands:
            return
        k = cands[self.rng.below(len(cands))]
        q = min(self.phys[k], self.rng.randint(1, 3))
        self.phys[k] -= q
        self.shrink.append((t, k[0], k[1], q))

    # ---------- celý beh
    def run(self):
        w, rng = self.w, self.rng
        # počiatočný stav: dodávky deň pred začiatkom, zásoba na ~25 dní
        t0 = self.start - timedelta(days=1)
        by_sup = defaultdict(list)
        for it in w.items:
            if it.release is None:
                days = 4 if 0 < it.shelf_days < FRESH_DAYS else 25        # čerstvý tovar iba na pár dní
                by_sup[it.supplier].append((it.sku, max(2 * it.step, ceil(it.demand * days / it.step) * it.step)))
        crew = {wk.login: t0 + timedelta(hours=6) for wk in w.workers}
        logins = [wk.login for wk in w.workers]
        speed = {wk.login: wk.speed for wk in w.workers}
        for sup, lines in sorted(by_sup.items()):
            for k in range(0, len(lines), 200):
                doc = self.purchase(t0 - timedelta(days=1), sup, lines[k:k + 200], initial=True)
                for n, (sku, q) in doc.lines.items():
                    login = min(logins, key=lambda x: (crew[x], x))
                    crew[login] += timedelta(seconds=int(25 / speed[login]) + rng.below(10))
                    doc.puts.append((crew[login], n, self.items[sku].home, q, login))
                    self.put(self.items[sku].home, sku, q)
                    self.expiry(doc, n, crew[login])
                    if n in doc.best_before:
                        self.dated[sku].append([doc.best_before[n], q])
        for login, t in crew.items():
            self.clock[login] = max(self.clock[login], t)
        self.go_live = t0
        for it in w.items:                         # novinky: objednané vopred, prídu ráno v deň vydania
            if it.release is not None:
                q = max(2 * it.step, ceil(it.demand * 25 / it.step) * it.step)
                self.on_order[it.sku] += q
                doc = self.purchase(t0, it.supplier, [(it.sku, q)], initial=True)
                self.push(datetime.combine(it.release, datetime.min.time()) + timedelta(hours=6, minutes=rng.below(60)),
                          "arrive", (doc, None))

        for d in range(self.days):
            day = self.start + timedelta(days=d)
            factor = w.profile.weekday_factor[day.weekday()] * w.profile.month_factor[day.month - 1]
            x = self.p["orders_per_day"] * factor * (0.9 + 0.2 * rng.random())
            n = int(x) + (1 if rng.chance(x - int(x)) else 0)
            times = sorted(day + timedelta(hours=6, minutes=rng.below(14 * 60)) for _ in range(n))
            for t in times:
                self.push(t, "order", None)
            self.push(day + timedelta(hours=21, minutes=30), "day_end", d)
            day_keys = []
            while self.heap and self.heap[0][0] <= day + timedelta(hours=23, minutes=59):
                t, _, kind, data = heapq.heappop(self.heap)
                if kind == "order":
                    self.new_order(t)
                elif kind == "pick":
                    before = len(data.picks)
                    self.pick(t, data)
                    day_keys += [(p[2], p[3]) for p in data.picks[before:]]
                elif kind == "arrive":
                    self.arrive(t, *data)
                elif kind == "move":
                    self.move(t, *data)
                elif kind == "count":
                    self.count(t, data)
                elif kind == "return":
                    self.customer_return(t, *data)
                elif kind == "day_end":
                    x = self.p["shrink_per_day"]
                    for _ in range(int(x) + (1 if rng.chance(x - int(x)) else 0)):
                        self.plant_shrink(t, day_keys)
                    if d < self.days - 1 and day.weekday() < 5:
                        for sup in range(self.p["suppliers"]):
                            if sup % 5 == day.weekday():
                                self.reorder(t, sup)
                            if self.fresh:
                                self.reorder(t, sup, fresh=True)
        # noc po poslednom dni: objednávky čakajú na ranné vychystanie (zásobník pre vlny a náhľad pravidiel)
        for t in sorted(self.horizon + timedelta(minutes=1 + rng.below(8 * 60))
                        for _ in range(max(1, self.p["orders_per_day"] // 2))):
            self.new_order(t)
        # v zásobníku je každý kanál, aby náhľad preveril pravidlo každého kanála profilu
        night = [o for o in self.orders if o.created > self.horizon]
        for ch in sorted({x[0] for x in self.w.terms} - {o.channel for o in night}):
            self.new_order(self.horizon + timedelta(minutes=8 * 60 + 1 + rng.below(60)), channel=ch)
        self.stats["výdajky otvorené na konci"] = sum(1 for o in self.orders if o.start is None)
        self.stats["príjemky čakajúce na dodanie"] = sum(1 for d in self.inbound if not d.puts)
        phys = {k: v for k, v in self.phys.items() if v > 0}
        sc = Scenario(w, self.go_live, self.horizon, self.inbound, self.orders, self.moves, self.shrink, self.counts,
                      phys, self.stats)
        sc.digest = digest(sc)
        return sc


def params_for(size, overrides=()):
    p = dict(PRESETS[size])
    for kv in overrides:
        k, v = kv.split("=", 1)
        if k not in p:
            raise SystemExit(f"neznámy parameter {k} (sú: {', '.join(p)})")
        p[k] = int(v) if k in INT_PARAMS else float(v) if k in FLOAT_PARAMS else v
    return p


def generate(seed, size="tiny", overrides=(), profile="parts"):
    p = params_for(size, overrides)
    return Sim(make_world(seed, p, PROFILES[profile]), seed).run()


def digest(sc):
    """Odtlačok celého scenára (svet aj prevádzka) — rovnaký seed + parametre + verzia = rovnaký odtlačok."""
    h = hashlib.sha256()

    def up(*v):
        h.update(repr(v).encode())

    w = sc.world
    up(GENERATOR_VERSION, w.seed, sorted(w.params.items()))
    if w.profile.code != "parts":                  # autodiely = pôvodný sklad, odtlačok bez profilu
        up(w.profile.code, [(it.sku, it.release) for it in w.items])
    for wk in w.workers:
        up(wk.login, wk.display, wk.shift, wk.speed, wk.roles)
    up(sorted(w.staff.items()))
    for it in w.items:
        up(it.sku, it.name, it.weight, it.volume, it.zone, it.step, it.eans, it.supplier, it.home)
    up(w.locations, w.customers, w.lead_days, w.terms)
    for d in sc.inbound:
        up(d.doc, d.created, d.supplier, sorted(d.lines.items()), d.puts)
        if d.kind != "purchase":
            up(d.kind, sorted(d.returns.items()), d.orig)
        if d.best_before:
            up(sorted(d.best_before.items()))
    for o in sc.orders:
        up(o.doc, o.created, o.ship_to, o.lines, o.first_lines, o.start, o.picker, o.picks, o.shipped, o.cancel,
           o.sscc, o.channel, o.carrier, o.due_at, o.attrs)
    up(sc.moves, sc.shrink, sc.counts, sorted(sc.physical.items()))
    return h.hexdigest()


# ------------------------------------------------------------------ zdroj pre hromadné naplnenie (fill_builder)

class SynthSource:
    erp = ("ERP", "synthetic")
    uom = "pcs"
    lang = "en"
    migration_login = "migration"
    no_pick_reason = "Cancelled by customer"

    def __init__(self, sc):
        self.sc = sc
        prof = sc.world.profile
        self.warehouse = ("SYN", prof.warehouse_name)
        self.owner = ("DEMO", prof.owner_name)
        self.zones = [(z.code, z.name) for z in prof.zones]
        self.default_zone = prof.zones[0].code
        self.hold_codes = [("QC", "Quality check")] + ([("DAMAGED", "Damaged return")] if prof.returns else [])
        self.return_reasons = list(prof.return_reasons)
        self.go_live = sc.go_live
        self.closing = sc.horizon + timedelta(hours=8)          # po odoslaní posledných balíkov
        self.stats = Counter({f"scenár: {k}": v for k, v in sc.stats.items()})
        self.stats["scenár: nastrčené manká"] = len(sc.shrink)
        self.stats["scenár: nastrčené manká kusy"] = sum(x[3] for x in sc.shrink)

    def master(self):
        w = self.sc.world
        created = self.sc.go_live - timedelta(days=30)
        items = {it.sku: (it.name, it.weight, it.volume, True, created) for it in w.items}
        barcodes = [(it.sku, e) for it in w.items for e in it.eans]
        locations = {code: (zone, True, created) for code, zone in w.locations}
        if w.quarantine:
            locations[w.quarantine] = (w.profile.zones[0].code, True, created, "quarantine")
        return items, barcodes, locations, dict(w.staff)

    def inbound(self):
        out = []
        for d in self.sc.inbound:
            if not d.puts:
                continue
            doc = {"doc": d.doc, "kind": d.kind, "created": d.created, "lines": d.lines,
                   "puts": [(t, n, loc, Decimal(q), u) for t, n, loc, q, u in d.puts]}
            if d.best_before:                                  # dátum spotreby dávky (P1, lot.best_before)
                doc["best_before"] = dict(d.best_before)
            if d.returns:
                doc["returns"] = d.returns
                doc["hold"] = {n: "DAMAGED" for n, (_, cond) in d.returns.items() if cond == "damaged"}
            out.append(doc)
        return out

    def outbound(self):
        docs, sscc = [], {}
        for o in self.sc.orders:
            if o.start is None:
                continue                                       # otvorená na konci — hromadne iba uzavreté
            picks = sorted(o.picks)
            for k, code in enumerate(o.sscc):
                sscc[f"{o.doc}/{k}"] = code
            docs.append({"doc": o.doc, "created": o.created, "shipped": o.shipped, "ship_to": o.ship_to,
                         "channel": o.channel, "carrier_code": o.carrier, "due_at": o.due_at, "attrs": o.attrs,
                         "lines": {seq: (sku, Decimal(q), seq) for seq, (sku, q) in o.lines.items()},
                         "picks": [(t, seq, loc, sku, Decimal(q), u, lab) for t, seq, loc, sku, q, u, lab in picks]})
        return docs, sscc

    def moves(self):
        return [(t, a, b, sku, Decimal(q), u) for t, a, b, sku, q, u in self.sc.moves]

    def counts(self):
        return [(t, loc, sku, Decimal(q), u) for t, loc, sku, q, u in self.sc.counts]

    def target(self):
        return {k: Decimal(v) for k, v in self.sc.physical.items()}, {}


def rows_dir(name):
    return os.path.join(ROOT, "build", "synth", name, "rows")


def bulk(sc, name="stowmesh_synth", dialects=None, quiet=False, rows=None, then=None):
    """Hromadné naplnenie databázy name (riadky do priečinka rows, predvolene build/synth/<name>/rows);
    vráti {dialekt: (ok, nálezy), "stats": štatistiky zostavenia}; then(db) sa zavolá pred zatvorením databázy
    (výsledky v "then" po dialektoch)."""
    from stowmesh.db import MS, PG
    from tools.fill_builder import Builder, load_db, verify
    rd = rows or rows_dir(name)
    b = Builder(SynthSource(sc), rd)
    if quiet:
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            b.build()
    else:
        b.build()
    out = {}
    for dialect in dialects or (PG, MS):
        db = load_db(dialect, name, rd, quiet=quiet)
        try:
            configure(db, sc)
            out[dialect] = verify(dialect, db, b.target, "skutočný stav")
            if then is not None:
                out.setdefault("then", {})[dialect] = then(db)
        finally:
            db.close()
    out["stats"] = dict(b.stats)
    return out


# ------------------------------------------------------------------ vychystávanie: model, vozíky, odvozy, pravidlá



def _rule_places(prof):
    """Kódy miest triedenia a spojenia, na ktoré sa odvolávajú pravidlá profilu."""
    return {r[k] for r in prof.pick_rules for k in ("sort_at", "merge_at") if k in r}


def configure(db, sc):
    """Nastavenie vychystávania umelého skladu (docs/behaviour.md 3.5) doménovými príkazmi: spôsob presunu, priestorový model
    (hala s príjmom a blok regálov pre každú zónu, walk_seq z modelu), typy vozíkov, odvozy prepravcov, šablóny
    vĺn, nastavenia a pravidlá. Lokáciu príjmu DOCK-01 založí, ak chýba (hromadné naplnenie ju nemá)."""
    from stowmesh.domain import Ctx, _insert, run
    w = sc.world
    prof = w.profile
    boss = next(wk.login for wk in w.workers if "supervisor" in wk.roles)
    with db.begin() as c:
        wh = c.scalar("SELECT id FROM stowmesh.warehouse WHERE code = 'SYN'")
        uid = c.scalar("SELECT id FROM stowmesh.app_user WHERE login = %(l)s", {"l": boss})
        if not c.scalar("SELECT COUNT(*) FROM stowmesh.location WHERE warehouse_id = %(w)s AND code = 'DOCK-01'",
                        {"w": wh}):
            zone = c.scalar("SELECT id FROM stowmesh.zone WHERE warehouse_id = %(w)s AND code = %(z)s",
                            {"w": wh, "z": prof.zones[0].code})
            _insert(c, "location", dict(warehouse_id=wh, zone_id=zone, code="DOCK-01", kind="receiving", walk_seq=0),
                    returning=False)
        # miesta triedenia a spojenia z pravidiel pri expedícii, vozíky na zber (batch, spojenie): na každý typ
        # toľko vozíkov, koľko je skladníkov
        zone = c.scalar("SELECT id FROM stowmesh.zone WHERE warehouse_id = %(w)s AND code = %(z)s",
                        {"w": wh, "z": prof.zones[0].code})
        have = set(c.column("SELECT code FROM stowmesh.location WHERE warehouse_id = %(w)s", {"w": wh}))
        for code in _rule_places(prof) - have:
            _insert(c, "location", dict(warehouse_id=wh, zone_id=zone, code=code, kind="shipping", walk_seq=0),
                    returning=False)
        for ct in prof.cart_types:
            for i in range(1, 3 * len(w.workers) + 1):      # odovzdané vozíky čakajú na spojenie — viac ako ľudí
                if f"{ct[0]}-{i:02d}" not in have:
                    _insert(c, "location", dict(warehouse_id=wh, zone_id=zone, code=f"{ct[0]}-{i:02d}", kind="cart"),
                            returning=False)
    ctx = Ctx(user_id=uid)

    def do(command, **kw):
        return run(db, ctx, command, **kw)

    plan = space_plan(w)
    bld = prof.buildings                             # ďalšie budovy: areál SITE, hala a budovy na úrovni building
    spaces = [{"code": "SITE", "name": "Site", "level": "site", "inner_rule": "graph"}] if bld else []
    spaces.append({"code": "HALL", "name": "Hall", "level": "building" if bld else "hall", "inner_rule": "graph",
                   **({"parent": "SITE"} if bld else {})})
    spaces += [{"code": b, "name": name, "level": "building", "parent": "SITE", "inner_rule": "graph"}
               for b, name, _, _ in bld]
    nodes = [{"code": "HALL-DOCK", "space": "HALL", "kind": "dock", "entry": True}]
    if bld:
        nodes += [{"code": f"{b}-PARK", "space": b, "kind": "parking", "entry": True, "transfer_s": PARK_TRANSFER_S}
                  for b in ["HALL", *(b for b, _, _, _ in bld)]]
    do("import_space_model", warehouse_id=wh, model={
        "travel_modes": [{"code": c, "name": n, "speed_mps": s} for c, n, s in prof.travel_modes],
        "spaces": spaces, "nodes": nodes,
        "locations": [{"code": x, "node": "HALL-DOCK"} for x in ["DOCK-01", *sorted(_rule_places(prof))]]})
    unit_of = {z: u for u, _, zs in prof.units for z in zs}
    bld_of = {z: b for b, _, zs, _ in bld for z in zs}
    if prof.units:                                   # celky haly (chladiareň, mrazák …) s vlastnými dverami
        do("import_space_model", warehouse_id=wh, model={
            "spaces": [{"code": u, "name": name, "level": "unit", "parent": bld_of.get(zs[0], "HALL"),
                        "inner_rule": "graph"} for u, name, zs in prof.units],
            "nodes": [{"code": f"{u}-DOOR", "space": u, "kind": "door", "entry": True} for u, _, _ in prof.units]})
    for z in prof.zones:
        if z.code not in plan["aisles"]:
            continue
        parent = unit_of.get(z.code) or bld_of.get(z.code, "HALL")
        do("generate_layout", warehouse_id=wh, code=z.code, name=z.name, parent_code=parent, template={
            "aisles": plan["aisles"][z.code], "bays": z.racks, "levels": z.levels, "both_sides": False,
            "bay_m": z.bay_m, "aisle_pitch_m": z.pitch_m, "level_h_m": z.level_h_m, "lift_s_per_m": z.lift_s_per_m,
            "pattern": "{block}{aisle:02d}-{bay:02d}-{level}"})
    do("import_space_model", warehouse_id=wh, model={"edges": plan["edges"]})
    for name, value in (("route_start", "DOCK-01"), ("route_end", "DOCK-01")) + prof.settings:
        do("set_setting", warehouse_id=wh, name=name, value=value)
    do("derive_walk_seq", warehouse_id=wh)
    for code, name, slots, vol, kg, *mode in prof.cart_types:       # spôsob presunu vozíka, inak predvolený
        do("upsert_cart_type", code=code, name=name, slots=slots, max_volume_l=vol, max_weight_kg=kg,
           travel_mode=mode[0] if mode else prof.travel_modes[0][0])
    for carrier, (times, days, lead) in prof.carriers.items():
        do("set_carrier_departures", warehouse_id=wh, carrier_code=carrier, times=",".join(times), days=days,
           lead_min=lead)
    for code, name, mode, carrier in prof.templates:
        do("upsert_wave_template", warehouse_id=wh, code=code, name=name, release_mode=mode, carrier_code=carrier)
    if prof.restricted_zones:                        # napr. klietka s drahým tovarom: iba prví dvaja skladníci
        with db.connect() as c:
            uids = {r.login: r.id for r in c.all("SELECT login, id FROM stowmesh.app_user")}
        for i, wk in enumerate(w.workers):
            do("set_work_scope", user_id=uids[wk.login], warehouse_id=wh,
               zone_codes=[z.code for z in prof.zones if i < 2 or z.code not in prof.restricted_zones])
    return do("set_pick_rules", warehouse_id=wh, rules=prof.pick_rules, reason="synthetic warehouse")


# ------------------------------------------------------------------ naplnenie cez doménové príkazy

class DomainRun:
    """Prehrá scenár príkazmi domény v časovom poradí. Doména rozhoduje sama (rezervácia FIFO, preplánovanie);
    skladník „vidí“ skutočný stav = systém mínus nastrčené manká, ktoré ešte nikto nenašiel."""

    def __init__(self, db, sc, log=None):
        self.db, self.sc, self.w = db, sc, sc.world
        self.log = log or (lambda *a: None)
        self.calls = Counter()
        self.errors = Counter()
        self.missing = defaultdict(int)       # (location_id, item_id) -> kusy, ktoré systém má, ale nie sú tam
        self.found = Counter()                # ako sa nastrčené manko našlo
        self.release = {it.sku: it.release for it in sc.world.items if it.release is not None}
        self.rng = Rng(sc.world.seed, "domain")
        self.steps = Rng(sc.world.seed, "steps")

    # ---------- kmeňové dáta
    def master(self):
        from stowmesh.domain import _insert
        w = self.w
        with self.db.begin() as c:
            self.wh = _insert(c, "warehouse", dict(code="SYN", name=w.profile.warehouse_name))
            owner = _insert(c, "owner", dict(code="DEMO", name=w.profile.owner_name))
            self.erp_id = _insert(c, "erp_system", dict(code="ERP", adapter="synthetic", owner_id=owner))
            _insert(c, "hold_code", dict(code="QC", name="Quality check"), returning=False)
            zones = {z.code: _insert(c, "zone", dict(warehouse_id=self.wh, code=z.code, name=z.name))
                     for z in w.profile.zones}
            self.dock = _insert(c, "location", dict(warehouse_id=self.wh, zone_id=zones[w.profile.zones[0].code],
                                                    code="DOCK-01",
                                                    kind="receiving", walk_seq=0))
            self.loc = {}
            if w.quarantine:
                self.loc[w.quarantine] = _insert(c, "location", dict(
                    warehouse_id=self.wh, zone_id=zones[w.profile.zones[0].code], code=w.quarantine,
                    kind="quarantine"))
            for seq, (code, zone) in enumerate(sorted(w.locations), 1):
                self.loc[code] = _insert(c, "location", dict(warehouse_id=self.wh, zone_id=zones[zone], code=code,
                                                             kind="storage", walk_seq=seq * 10))
            self.item = {}
            for it in w.items:
                iid = self.item[it.sku] = _insert(c, "item", dict(owner_id=owner, sku=it.sku, name=it.name, uom="pcs",
                                                                  weight_kg=it.weight, volume_l=it.volume))
                _insert(c, "erp_item_ref", dict(erp_system_id=self.erp_id, owner_id=owner, erp_code=it.sku,
                                                item_id=iid),
                        returning=False)
                for e in it.eans:
                    _insert(c, "item_barcode", dict(item_id=iid, barcode=e), returning=False)
            self.user = {}
            for login, (display, roles) in sorted(w.staff.items()):
                uid = _insert(c, "app_user", dict(login=login, display_name=display, lang="en"))
                did = _insert(c, "device", dict(code=f"RF-{login}"[:40], kind="scanner"))
                self.user[login] = (uid, did)
                for r in roles:
                    _insert(c, "user_role", dict(user_id=uid, role=r), returning=False)
            # doména posudzuje expiráciu podľa hodín databázy (dnešok sa počas prehrávania nemení): dátum spotreby
            # sa zapíše posunutý o (dnešok − deň scenára) a s každým ďalším dňom scenára sa všetky dávky o deň
            # „zostarnú“ (pass_days) — zostatková trvanlivosť je v každej chvíli ako v scenári
            self.db_today = c.scalar("SELECT CURRENT_DATE" if c.dialect == "postgresql"
                                     else "SELECT CAST(SYSDATETIME() AS DATE)")
            self.day = self.sc.horizon.date() - timedelta(days=self.w.params["days"] - 1)
        self.boss = next(wk.login for wk in w.workers if "supervisor" in wk.roles)
        configure(self.db, self.sc)
        for code, name in w.profile.return_reasons:
            self.do(self.boss, "upsert_return_reason", device=False, code=code, name=name)

    # ---------- volanie príkazu
    def ctx(self, login, device=True):
        from stowmesh.domain import Ctx
        uid, did = self.user[login]
        return Ctx(user_id=uid, device_id=did, client_step_id=self.step_id()) if device else Ctx(user_id=uid)

    def step_id(self):
        """ID kroku z vlastného prúdu seedu — doména z neho odvodzuje náhodu (pick_count_pct), priebeh sa zopakuje."""
        return uuid.UUID(int=(self.steps.u64() << 64) | self.steps.u64())

    def do(self, login, command, device=True, **kw):
        from stowmesh.domain import run
        self.calls[command] += 1
        return run(self.db, self.ctx(login, device), command, **kw)

    def erp(self, command, **kw):
        return self.do("erp", command, device=False, **kw)

    def q(self, sql, p=None):
        with self.db.connect() as c:
            return c.all(sql, p or {})

    # ---------- príjem
    def inbound(self, d):
        from stowmesh.domain import DomainError
        if d.kind == "customer_return":
            return self.customer_return(d)
        if not d.puts:                                         # ešte nedodaná: iba doklad z ERP
            self.erp("create_inbound_order", warehouse_id=self.wh, erp_system_id=self.erp_id, erp_doc_id=d.doc,
                     erp_doc_no=d.doc, lines=[(n, sku, q) for n, (sku, q) in d.lines.items()])
            return
        o = self.erp("create_inbound_order", warehouse_id=self.wh, erp_system_id=self.erp_id, erp_doc_id=d.doc,
                     erp_doc_no=d.doc, lines=[(n, sku, q) for n, (sku, q) in d.lines.items()])
        line_id = {n: x["line_id"] for n, x in zip(d.lines, o["lines"])}
        day = None
        for t, n, loc, q, login in sorted(d.puts):
            if day is not None and t.date() != day:
                self.ack(o["order_id"])
            day = t.date()
            r = self.do(login, "receive", inbound_line_id=line_id[n], qty=q, location_id=self.dock,
                        best_before=d.best_before[n] + (self.db_today - self.day) if n in d.best_before else None)
            try:
                self.do(login, "putaway", stock_id=r["stock_id"], to_location_id=self.loc[loc], qty=q)
            except DomainError as e:
                self.errors[f"putaway:{e.code}"] += 1
        self.ack(o["order_id"])
        diff = any(sum(q for _, n2, _, q, _ in d.puts if n2 == n) != exp for n, (_, exp) in d.lines.items())
        self.do(self.boss, "close_receipt", device=False, order_id=o["order_id"], confirm_discrepancies=diff)

    def customer_return(self, d):
        """Vratka z ERP: predajný tovar na príjem a späť na domovskú lokáciu, poškodený do karantény."""
        from stowmesh.domain import DomainError
        o = self.erp("create_inbound_order", warehouse_id=self.wh, erp_system_id=self.erp_id, erp_doc_id=d.doc,
                     erp_doc_no=d.doc, kind="customer_return",
                     lines=[(n, sku, q) for n, (sku, q) in d.lines.items()])
        for t, n, loc, q, login in sorted(d.puts):
            reason, cond = d.returns[n]
            item = self.item[d.lines[n][0]]
            if cond == "damaged":
                self.do(login, "receive_return", order_id=o["order_id"], item_id=item, qty=q,
                        location_id=self.loc[loc], reason=reason, condition=cond)
                continue
            r = self.do(login, "receive_return", order_id=o["order_id"], item_id=item, qty=q,
                        location_id=self.dock, reason=reason, condition=cond)
            try:
                self.do(login, "putaway", stock_id=r["stock_id"], to_location_id=self.loc[loc], qty=q)
            except DomainError as e:
                self.errors[f"putaway:{e.code}"] += 1
        self.ack(o["order_id"])
        self.do(self.boss, "close_receipt", device=False, order_id=o["order_id"])
        self.calls["vratka"] += 1

    def ack(self, order_id):
        part = self.erp("close_receipt_part", order_id=order_id)["part_id"]
        if part:
            self.erp("ack_receipt_part", part_id=part)

    # ---------- výdajka
    def order_create(self, o):
        from tools.fill_builder import local
        first = o.first_lines or o.lines
        r = self.erp("create_outbound_order", warehouse_id=self.wh, erp_system_id=self.erp_id, erp_doc_id=o.doc,
                     erp_doc_no=o.doc, lines=[(seq, sku, q) for seq, (sku, q) in first.items()],
                     ship_to=o.ship_to, channel=o.channel, carrier_code=o.carrier, due_at=local(o.due_at),
                     attrs=o.attrs)
        o._id, o._version, o._parcels, o._preshort = r["order_id"], 1, None, False
        if any(self.release.get(sku, date.min) >= o.created.date() for sku, _ in first.values()):
            # predobjednávka: ERP rezervuje hneď; bez tovaru ostane short a v deň vydania ju dorezervuje
            # sklad sám, keď sa tovar zaskladní (dorezervovanie)
            if self.erp("allocate", order_id=o._id)["status"] == "short":
                o._preshort = True
                self.calls["predobjednávka: short"] += 1

    def version(self, o, lines):
        o._version += 1
        return self.erp("change_outbound_order", order_id=o._id, erp_version=o._version, lines=lines)

    def allocations(self, oid):
        return self.q("SELECT a.id, a.task_id, a.item_id, a.qty - a.picked_qty - a.short_qty AS rest, s.location_id "
                      "FROM stowmesh.allocation a JOIN stowmesh.stock s ON s.id = a.stock_id "
                      "WHERE a.order_id = %(o)s AND a.status = 'open' ORDER BY a.id", {"o": oid})

    def order_process(self, o):
        from stowmesh.domain import DomainError
        login = o.picker
        if o._preshort and self.q("SELECT status FROM stowmesh.outbound_order WHERE id = %(o)s",
                                  {"o": o._id})[0].status == "allocated":
            st = "allocated"                                  # dorezervoval ju sklad pri príjme, nie ERP
            self.calls["predobjednávka: dorezervovaná"] += 1
        else:
            st = self.erp("allocate", order_id=o._id)["status"]
        if o.first_lines:
            st = self.version(o, [(seq, sku, q) for seq, (sku, q) in o.lines.items()])["status"]
        if st == "short":                                     # ERP potvrdí, čo je na sklade (nová verzia)
            have = {r.erp_line_id: r.qty_allocated for r in self.q(
                "SELECT erp_line_id, qty_allocated FROM stowmesh.outbound_line WHERE order_id = %(o)s "
                "AND status <> 'cancelled'", {"o": o._id})}
            keep = [(seq, sku, have[seq]) for seq, (sku, q) in o.lines.items() if have.get(seq, 0) > 0]
            if not keep:
                self.erp("cancel_order", order_id=o._id, reason="Out of stock")
                self.calls["výdajka: zrušená (nie je tovar)"] += 1
                return
            st = self.version(o, keep)["status"]
            self.calls["výdajka: znížená na sklad"] += 1
        if o.cancel == "before":
            self.erp("cancel_order", order_id=o._id, reason="Cancelled by customer")
            return
        if st != "allocated":
            self.errors[f"order:{st}"] += 1
            return
        self.erp("release", order_id=o._id)
        sh = self.q("SELECT s.id FROM stowmesh.outbound_order o JOIN stowmesh.shipment s ON s.id = o.shipment_id "
                    "WHERE o.id = %(o)s AND s.merge_level = 'parcel'", {"o": o._id})
        if sh:                                   # zlučovanie parcel: kusy výdajky v spoločnom balíku zásielky
            code = o.sscc[0] if o.sscc else sscc18(f"021{self.rng.below(10**14):014d}")
            parcels = [self.do(login, "open_parcel", shipment_id=sh[0].id, sscc=code)["parcel_id"]]
            self.calls["spoločný balík zásielky"] += 1
        else:
            parcels = [self.do(login, "open_parcel", order_id=o._id, sscc=code)["parcel_id"] for code in o.sscc] or \
                [self.do(login, "open_parcel", order_id=o._id, sscc=sscc18(f"021{self.rng.below(10**14):014d}"))
                 ["parcel_id"]]
        picked = []                                          # (balík, artikel, kusy, lokácia) pre vrátenie
        stop_at = len(o.lines) // 2 if o.cancel == "during" else None
        k, tried = 0, set()
        for _round in range(20):
            allocs = [a for a in self.allocations(o._id) if a.id not in tried]
            if not allocs:
                break
            for a in allocs:
                tried.add(a.id)
                if stop_at is not None and k >= stop_at:
                    break
                pid = parcels[k % len(parcels)]
                k += 1
                if self.rng.chance(0.02):
                    self.do(login, "pick_later", task_id=a.task_id, location_id=a.location_id)
                self.pick_one(login, a, pid, picked)
            if stop_at is not None and k >= stop_at:
                break
        if o.cancel == "during":
            r = self.erp("cancel_order", order_id=o._id, reason="Cancelled by customer")
            if r["status"] == "cancel_pending":
                for pid, item, qty, loc in picked:
                    self.do(login, "unpick", parcel_id=pid, item_id=item, qty=qty, location_id=loc)
            return
        for pid in parcels:
            try:
                self.do(login, "close_parcel", parcel_id=pid)
            except DomainError as e:
                if e.code != "empty_parcel":
                    raise
                self.do(login, "cancel_parcel", parcel_id=pid, reason="Not needed")
        st = self.q("SELECT status FROM stowmesh.outbound_order WHERE id = %(o)s", {"o": o._id})[0].status
        if st != "picked":
            self.errors[f"pack:{st}"] += 1
            return
        self.do(login, "pack_order", device=False, order_id=o._id)
        o._parcels = parcels

    def pick_one(self, login, a, pid, picked):
        from stowmesh.domain import DomainError
        key = (a.location_id, a.item_id)
        sys_here = sum(r.qty for r in self.q("SELECT qty FROM stowmesh.stock WHERE location_id = %(l)s "
                                             "AND item_id = %(i)s", {"l": a.location_id, "i": a.item_id}))
        real = max(Decimal(0), sys_here - self.missing[key])
        take = min(a.rest, real)
        if take > 0:
            step = self.step_id()
            from stowmesh.domain import Ctx, run
            uid, did = self.user[login]
            ctx = Ctx(user_id=uid, device_id=did, client_step_id=step)
            self.calls["pick"] += 1
            try:
                out = run(self.db, ctx, "pick", task_id=a.task_id, location_id=a.location_id, qty=take,
                          parcel_id=pid)
                if out.get("status") == "pending_replan":
                    for rid in out["replan_ids"]:
                        self.do(self.boss, "process_replan", device=False, request_id=rid)
                    out = run(self.db, ctx, "pick", task_id=a.task_id, location_id=a.location_id, qty=take,
                          parcel_id=pid)
            except DomainError as e:
                self.errors[f"pick:{e.code}"] += 1
                return
            if out.get("status") == "pending_replan":
                self.errors["pick:pending_replan"] += 1
                return
            picked.append((pid, a.item_id, take, a.location_id))
            ask = out.get("ask")
            if ask:
                m = self.missing[(ask["location_id"], ask["item_id"])]
                if ask["question"] == "remaining" and m:
                    self.do(login, "answer_check", location_id=ask["location_id"], item_id=ask["item_id"],
                            question="remaining", ok=False, seen_qty=max(Decimal(0), Decimal(ask["qty"]) - m))
                    self.found["otázka čítačky (zostatok nesedí)"] += 1
                else:
                    self.do(login, "answer_check", location_id=ask["location_id"], item_id=ask["item_id"],
                            question=ask["question"], ok=True)
        if take < a.rest:                                    # zvyšok tam nie je: „Nenašiel som“
            self.do(login, "pick_short", task_id=a.task_id, location_id=a.location_id, reason="not_found")
            if self.missing[key]:
                self.found["vychystanie: Nenašiel som"] += 1

    def ship(self, o):
        if getattr(o, "_parcels", None) is None:
            return
        closed = [r.id for r in self.q("SELECT id FROM stowmesh.parcel WHERE outbound_order_id = %(o)s "
                                       "AND status = 'closed' ORDER BY id", {"o": o._id})]
        tracking = {str(p): f"TRK{o.doc[2:]}{i}" for i, p in enumerate(closed)}
        sh = self.q("SELECT s.id, s.merge_level, s.status FROM stowmesh.outbound_order o "
                    "JOIN stowmesh.shipment s ON s.id = o.shipment_id WHERE o.id = %(o)s", {"o": o._id})
        if sh and sh[0].merge_level in ("handling_unit", "parcel"):
            # zásielka odchádza celá naraz — s poslednou výdajkou, ktorá je odovzdaná do ERP
            waiting = self.q("SELECT COUNT(*) AS n FROM stowmesh.outbound_order WHERE shipment_id = %(s)s "
                             "AND status NOT IN ('confirmed', 'shipped', 'cancelled')", {"s": sh[0].id})[0].n
            if not waiting and sh[0].status == "open":
                self.do(o.picker, "ship_shipment", device=False, shipment_id=sh[0].id,
                        carrier_doc_no=f"CMR{o.doc[2:]}", tracking=tracking)
            return
        self.do(o.picker, "ship_order", device=False, order_id=o._id, tracking=tracking)

    # ---------- ranná vlna: jazdy podľa pravidiel (docs/behaviour.md 3.5)
    def work_wave(self):
        """Ranná vlna: vedúci uvoľní všetky rezervované výdajky, skladníci berú „Ďalšiu prácu“ a robia jazdy podľa
        spôsobu zberu — po výdajke a cluster rovno do balíkov, batch zber na vozík a triedenie, súbežné časti zber do
        prepravky a odovzdanie na mieste spojenia, potom spojenie; nakoniec balenie. V každom kole si najprv každý
        skladník jazdu vezme a až potom ju robí, takže posledná časť (last_parts) musí čakať na ostatné.
        Vráti počty krokov a nálezy kontrolóra (rovnaké na oboch databázach)."""
        from stowmesh.invariants import check
        st = Counter()
        ids = [r.id for r in self.q("SELECT id FROM stowmesh.outbound_order WHERE status = 'allocated' "
                                    "AND wave_id IS NULL ORDER BY id")]
        if ids:
            self.do(self.boss, "create_wave", device=False, warehouse_id=self.wh, order_ids=ids, release=True)
        pickers = [wk.login for wk in self.w.workers if "picker" in wk.roles]
        parcels, merge = {}, set()
        for _round in range(1000):
            taken = []
            for login in pickers:
                rid = self.do(login, "take_next_run", device=False, warehouse_id=self.wh).get("run_id")
                if rid:
                    taken.append((login, rid))
                    self._check_last(rid, st)
            if not taken:
                break
            st["posledná časť čaká (kolá)"] += self.q(
                "SELECT COUNT(*) AS n FROM stowmesh.pick_run WHERE status = 'open' AND merge_location_id IS NOT NULL "
                "AND after_run_id IS NOT NULL")[0].n
            for login, rid in taken:
                self.work_run(login, rid, parcels, merge, st)
        for oid in sorted(merge):
            r = self.do(self.boss, "merge_order", order_id=oid, parcel_id=self.wave_parcel(self.boss, oid, parcels))
            st["spojenie: výdajky"] += 1
            st["spojenie: kusy"] += int(r["qty"])
        for pid in sorted(set(parcels.values())):
            self.do(self.boss, "close_parcel", parcel_id=pid)
        for r in self.q("SELECT id FROM stowmesh.outbound_order WHERE status = 'picked' ORDER BY id"):
            self.do(self.boss, "pack_order", device=False, order_id=r.id)
            st["zabalené výdajky"] += 1
        st["spoločné balíky: kusy"] = int(self.q(
            "SELECT COALESCE(SUM(s.qty), 0) AS n FROM stowmesh.stock s JOIN stowmesh.parcel p ON p.id = s.parcel_id "
            "WHERE p.shipment_id IS NOT NULL")[0].n)
        st["jazdy nehotové"] = self.q("SELECT COUNT(*) AS n FROM stowmesh.pick_run "
                                      "WHERE status IN ('open', 'assigned', 'in_progress')")[0].n
        with self.db.connect() as c:
            return {"steps": dict(st), "invariants": check(c)}

    def _check_last(self, run_id, st):
        """Posledná časť (last_parts) pri spojení sa smie vziať, až keď sú ostatné časti jej výdajok odovzdané."""
        r = self.q("SELECT merge_location_id, after_run_id, part_no FROM stowmesh.pick_run WHERE id = %(r)s",
                   {"r": run_id})[0]
        if r.merge_location_id is None or r.after_run_id is None:
            return
        st["posledná časť"] += 1
        st["posledná časť pred ostatnými"] += self.q(
            "SELECT COUNT(DISTINCT p2.id) AS n FROM stowmesh.task t JOIN stowmesh.task t2 "
            "ON t2.outbound_order_id = t.outbound_order_id AND t2.pick_run_id <> t.pick_run_id "
            "JOIN stowmesh.pick_run p2 ON p2.id = t2.pick_run_id WHERE t.pick_run_id = %(r)s "
            "AND p2.part_no < %(n)s AND p2.cart_dropped_at IS NULL AND p2.status IN ('open', 'assigned', 'in_progress')",
            {"r": run_id, "n": r.part_no})[0].n

    def wave_parcel(self, login, order_id, parcels):
        """Balík výdajky v rannej vlne: spoločný balík zásielky (zlučovanie parcel), inak vlastný balík."""
        sh = self.q("SELECT s.id FROM stowmesh.outbound_order o JOIN stowmesh.shipment s ON s.id = o.shipment_id "
                    "WHERE o.id = %(o)s AND s.merge_level = 'parcel'", {"o": order_id})
        key = ("shipment", sh[0].id) if sh else ("order", order_id)
        if key not in parcels:
            sscc = sscc18(f"022{self.rng.below(10**14):014d}")
            parcels[key] = self.do(login, "open_parcel", sscc=sscc, **({"shipment_id": sh[0].id} if sh else
                                                                       {"order_id": order_id}))["parcel_id"]
        return parcels[key]

    def work_run(self, login, run_id, parcels, merge, st):
        from stowmesh.carts import sort_targets
        run = self.q("SELECT method, merge_location_id, sort_location_id FROM stowmesh.pick_run WHERE id = %(r)s",
                     {"r": run_id})[0]
        on_cart = run.method == "batch" or run.merge_location_id is not None
        if on_cart:
            cart = self.q("SELECT l.code FROM stowmesh.location l WHERE l.warehouse_id = %(w)s AND l.kind = 'cart' "
                          "AND NOT EXISTS (SELECT 1 FROM stowmesh.pick_run r WHERE r.cart_location_id = l.id "
                          "AND r.status IN ('open', 'assigned', 'in_progress')) "
                          "AND NOT EXISTS (SELECT 1 FROM stowmesh.stock s WHERE s.location_id = l.id AND s.qty > 0) "
                          "ORDER BY l.code", {"w": self.wh})[0].code
            self.do(login, "start_run", run_id=run_id, cart_code=cart)
        else:
            self.do(login, "start_run", run_id=run_id)
        stops = self.q("SELECT t.id AS task_id, t.outbound_order_id AS order_id, a.item_id, s.location_id, "
                       "a.qty - a.picked_qty - a.short_qty AS rest FROM stowmesh.task t "
                       "JOIN stowmesh.allocation a ON a.task_id = t.id AND a.status = 'open' "
                       "JOIN stowmesh.stock s ON s.id = a.stock_id WHERE t.pick_run_id = %(r)s "
                       "AND t.status IN ('open', 'assigned', 'in_progress') AND a.qty > a.picked_qty + a.short_qty "
                       "ORDER BY t.stop_seq, t.id, a.id", {"r": run_id})
        orders = sorted({s.order_id for s in stops})
        if not on_cart:                                   # po výdajke, cluster, postupné časti: rovno do balíka
            for s in stops:
                self.do(login, "pick", task_id=s.task_id, location_id=s.location_id, qty=s.rest,
                        parcel_id=self.wave_parcel(login, s.order_id, parcels))
            st[f"{run.method}: jazdy"] += 1
            return
        groups = {}
        for s in stops:
            groups[(s.location_id, s.item_id)] = groups.get((s.location_id, s.item_id), Decimal(0)) + s.rest
        for (loc, item), q in groups.items():           # zber súčtu zastávky na vozík (rezervácie idú s tovarom)
            self.do(login, "collect_stop", run_id=run_id, item_id=item, qty=q, location_id=loc)
        if run.merge_location_id is not None:             # časť: prepravku na miesto spojenia
            self.do(login, "drop_cart", run_id=run_id, location_id=run.merge_location_id)
            merge.update(orders)
            st["spojenie: časti"] += 1
            return
        st["batch: jazdy"] += 1
        st["batch: výdajky"] += len(orders)
        for item in sorted({s.item_id for s in stops}):   # triedenie: kus z vozíka do balíka výdajky
            with self.db.connect() as c:
                targets = sort_targets(c, run_id, item)
            for t in targets:
                self.do(login, "sort_item", run_id=run_id, item_id=item, qty=t["qty"],
                        parcel_id=self.wave_parcel(login, t["order_id"], parcels))
                st["batch: roztriedené kusy"] += int(Decimal(t["qty"]))

    # ---------- presun, manko, inventúra
    def move(self, src, dst, sku, q, login):
        from stowmesh.domain import DomainError
        item = self.item[sku]
        left = Decimal(q)
        for r in self.q("SELECT id, qty - allocated_qty AS free FROM stowmesh.stock WHERE location_id = %(l)s "
                        "AND item_id = %(i)s AND qty > allocated_qty ORDER BY id", {"l": self.loc[src], "i": item}):
            x = min(left, r.free - self.missing[(self.loc[src], item)])
            if x <= 0:
                continue
            try:
                self.do(login, "putaway", stock_id=r.id, to_location_id=self.loc[dst], qty=x, reason="replenish")
            except DomainError as e:
                self.errors[f"move:{e.code}"] += 1
                return
            left -= x
            if left <= 0:
                return

    def shrink(self, loc, sku, q):
        key = (self.loc[loc], self.item[sku])
        sys_here = sum(r.qty for r in self.q("SELECT qty FROM stowmesh.stock WHERE location_id = %(l)s "
                                             "AND item_id = %(i)s", {"l": key[0], "i": key[1]}))
        x = min(Decimal(q), sys_here - self.missing[key])
        if x > 0:
            self.missing[key] += x
            self.calls["nastrčené manko"] += 1

    def counts(self):
        """Denný zoznam prepočtov (signály + cyklická inventúra) a spočítanie všetkých čakajúcich kôl."""
        counter = self.boss
        self.do(counter, "recount_list", device=False, warehouse_id=self.wh, limit=max(3, len(self.w.locations) // 30))
        for cl in self.q("SELECT count_id, location_id, scope, item_id FROM stowmesh.count_location "
                         "WHERE status = 'pending' AND parent_id IS NULL ORDER BY id"):
            rows = self.q("SELECT item_id, SUM(qty) AS q FROM stowmesh.stock WHERE location_id = %(l)s AND qty > 0 "
                          "GROUP BY item_id ORDER BY item_id", {"l": cl.location_id})
            if cl.scope == "item":
                rows = [r for r in rows if r.item_id == cl.item_id]
            for r in rows:
                real = max(Decimal(0), r.q - self.missing[(cl.location_id, r.item_id)])
                self.do(counter, "count_scan", count_id=cl.count_id, location_id=cl.location_id, item_id=r.item_id,
                        qty=real)
            res = self.do(counter, "finish_location", count_id=cl.count_id, location_id=cl.location_id)
            for ch in res["changes"]:
                key = (ch["location_id"], ch["item_id"])
                if self.missing[key] and Decimal(ch["delta"]) < 0:
                    self.found["prepočet / inventúra"] += 1
                    self.missing[key] = Decimal(ch["deferred"])
        for r in self.q("SELECT id FROM stowmesh.replan_request WHERE status = 'open' ORDER BY id"):
            self.do(self.boss, "process_replan", device=False, request_id=r.id)

    # ---------- celý beh
    def pass_days(self, day):
        """Deň scenára sa posunul: dávky s dátumom spotreby zostarnú o uplynuté dni (hodiny databázy stoja)."""
        if day <= self.day:
            return
        n = (day - self.day).days
        self.day = day
        with self.db.begin() as c:
            c.execute("UPDATE stowmesh.lot SET best_before = " +
                      ("best_before - %(n)s" if c.dialect == "postgresql" else "DATEADD(day, -%(n)s, best_before)") +
                      " WHERE best_before IS NOT NULL", {"n": n})

    def run(self):
        from stowmesh.domain import DomainError
        t0 = time.time()
        self.master()
        sc = self.sc
        tl = []
        for d in sc.inbound:
            tl.append((d.puts[0][0] if d.puts else d.created, 0, "inbound", d))
        for o in sc.orders:
            tl.append((o.created, 1, "create", o))
            if o.start is not None:
                tl.append((o.start, 2, "process", o))
            if o.shipped is not None and o.shipped <= sc.horizon:
                tl.append((o.shipped, 3, "ship", o))
        for m in sc.moves:
            tl.append((m[0], 2, "move", m))
        for s in sc.shrink:
            tl.append((s[0], 4, "shrink", s))
        day = sc.horizon.date() - timedelta(days=sc.world.params["days"] - 1)
        while day <= sc.horizon.date():
            tl.append((datetime.combine(day, datetime.min.time()) + timedelta(hours=21, minutes=45), 5, "counts", None))
            day += timedelta(days=1)
        tl.sort(key=lambda e: (e[0], e[1]))
        for t, _, kind, x in tl:
            self.pass_days(t.date())
            try:
                if kind == "inbound":
                    self.inbound(x)
                elif kind == "create":
                    self.order_create(x)
                elif kind == "process":
                    self.order_process(x)
                elif kind == "ship":
                    self.ship(x)
                elif kind == "move":
                    self.move(x[1], x[2], x[3], x[4], x[5])
                elif kind == "shrink":
                    self.shrink(x[1], x[2], x[3])
                elif kind == "counts":
                    self.counts()
            except DomainError as e:
                self.errors[f"{kind}:{e.code}"] += 1
                self.log(f"{kind}: {e.code} {e}")
        self.pass_days(sc.horizon.date() + timedelta(days=1))   # ráno po scenári (_morning_preview, work_wave)
        planted = len(sc.shrink)
        left = sum(1 for v in self.missing.values() if v > 0)
        return {"seconds": round(time.time() - t0, 1), "commands": sum(self.calls.values()),
                "calls": dict(self.calls), "errors": dict(self.errors), "planted": planted,
                "found": dict(self.found), "still_missing": left}


def domain(sc, name="stowmesh_synth_domain", dialects=None, log=None, then=None):
    """Prázdna databáza name, schéma a scenár cez doménové príkazy; vráti {dialekt: výsledok + invarianty}.
    then(db, run) sa zavolá na konci, kým je databáza otvorená (výsledok v "then")."""
    from stowmesh.db import MS, PG
    from stowmesh.ddl import install
    from stowmesh.invariants import check
    from tests.dbs import fresh_db
    out = {}
    for dialect in dialects or (PG, MS):
        db = fresh_db(dialect, name)
        try:
            install(db)
            dr = DomainRun(db, sc, log)
            res = dr.run()
            with db.connect() as c:
                res["invariants"] = check(c)
            if then is not None:
                res["then"] = then(db, dr)
            out[dialect] = res
        finally:
            db.close()
    return out


# ------------------------------------------------------------------ výstup

def summary(sc):
    w = sc.world
    picks = sum(len(o.picks) for o in sc.orders)
    lines = [f"profil {w.profile.code} ({w.profile.title}), seed {w.seed}, verzia generátora {GENERATOR_VERSION}, "
             f"odtlačok {sc.digest[:16]}",
             "parametre: " + ", ".join(f"{k}={v}" for k, v in w.params.items()),
             f"skladníci {len(w.workers)}, artikle {len(w.items)}, lokácie {len(w.locations)}, "
             f"odberatelia {len(w.customers)}",
             f"príjemky {len(sc.inbound)}, výdajky {len(sc.orders)}, vychystania {picks}, presuny {len(sc.moves)}, "
             f"nastrčené manká {len(sc.shrink)} ({sum(x[3] for x in sc.shrink)} ks), prepočty {len(sc.counts)}",
             "skladníci: " + ", ".join(f"{wk.display} ({wk.login})" for wk in w.workers[:8]),
             "artikle: " + "; ".join(f"{it.sku} {it.name}" for it in w.items[:6]),
             "odberatelia: " + "; ".join(f"{c['name']}, {c['city']} {c['country']}" for c in w.customers[:4])]
    lines += [f"  {k}: {v}" for k, v in sorted(sc.stats.items())]
    return "\n".join(lines)


def main():
    from stowmesh.db import MS, PG
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, hlp in (("show", "iba vygeneruje scenár a vypíše súhrn"),
                      ("bulk", "hromadné naplnenie (história ako pri prevode z iného systému)"),
                      ("domain", "naplnenie cez doménové príkazy")):
        p = sub.add_parser(name, help=hlp)
        p.add_argument("--profile", choices=sorted(PROFILES), default="parts", help="druh skladu (tools/synth_profiles.py)")
        p.add_argument("--size", choices=sorted(PRESETS), default="tiny")
        p.add_argument("--seed", type=int, default=1)
        p.add_argument("--set", action="append", default=[], metavar="PARAM=HODNOTA",
                       help="zmena parametra veľkosti, napr. days=30 (opakovateľné)")
        if name != "show":
            p.add_argument("--db", help="meno databázy (predvolene stowmesh_synth / stowmesh_synth_domain)")
            p.add_argument("--only", choices=("pg", "mssql"), help="iba jedna databáza")
    a = ap.parse_args()
    sys.stdout.reconfigure(errors="replace")             # konzola Windows (cp1250) nepozná všetky písmená mien
    t0 = time.time()
    sc = generate(a.seed, a.size, a.set, a.profile)
    print(summary(sc))
    print(f"scenár za {time.time() - t0:.1f} s; odtlačok {sc.digest}", flush=True)
    if a.cmd == "show":
        return
    dialects = {"pg": (PG,), "mssql": (MS,)}.get(a.only)
    if a.cmd == "bulk":
        res = bulk(sc, a.db or "stowmesh_synth", dialects)
        ok = all(v[0] for k, v in res.items() if k != "stats")
    else:
        res = domain(sc, a.db or "stowmesh_synth_domain", dialects, log=print)
        for d, r in res.items():
            print(f"{d}: {json.dumps(r, ensure_ascii=False, default=str)}")
        ok = all(not r["invariants"] for r in res.values())
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
