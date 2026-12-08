"""Profily umelého skladu (design/09_profily.md): druh prevádzky = artikle, zóny a bloky regálov, odberatelia a ich
kanály, prepravcovia s odvozmi, vozíky a pravidlá vychystávania. tools/synth.py z profilu a veľkosti vygeneruje celý
sklad. Profil sám nič náhodné nevymýšľa — generátory artiklov a obchodných podmienok dostanú prúd náhodných čísel r
(choice, randint, random, chance, below) a vrátia hodnoty.

Generátor artikla vráti (názov, (kg od, do), (litre od, do), balenie, zóna); obchodné podmienky odberateľa
(kanál, prepravca alebo None = osobný odber, attrs alebo None).
"""
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Zone:
    code: str
    name: str
    tenths: int           # podiel lokácií v desatinách; prvá zóna dostane zvyšok
    racks: int            # regálov v uličke
    levels: int
    bay_m: float          # šírka regálu
    pitch_m: float        # rozostup uličiek
    level_h_m: float
    lift_s_per_m: float   # zdvih (paletové regály)


@dataclass(frozen=True)
class Profile:
    code: str
    title: str
    warehouse_name: str
    owner_name: str
    categories: list      # [(predpona kódu, generátor artikla, váha)]
    company_ends: list
    month_factor: list    # sezónnosť po mesiacoch
    weekday_factor: list  # pondelok … nedeľa
    zones: tuple
    overflow_zone: str | None   # kam ide prebytok z dodávky (paletové miesto); None = bez prebytku
    terms: object         # r -> (kanál, prepravca, attrs)
    carriers: dict        # prepravca -> (časy odvozov, dni 1 = pondelok, predstih uvoľnenia v minútach)
    counter_due_min: int  # osobný odber: čas odoslania = vznik + toľko minút
    cart_types: tuple     # (kód, názov, priehradky, litre, kg[, spôsob presunu])
    travel_modes: tuple   # (kód, názov, m/s); prvý je predvolený pre vozíky
    templates: tuple      # šablóny vĺn (kód, názov, spôsob uvoľnenia, prepravca)
    settings: tuple       # (nastavenie, hodnota)
    pick_rules: list
    popularity_offset: int = 1     # váha artikla 1/(poradie + offset): 1 = ostrá špička, väčšie = dlhý chvost
    lines: object = None           # (r, kanál, riadkov na výdajku) -> počet riadkov; None = spoločné rozdelenie
    qty: object = None             # (r, kanál) -> násobok balenia na riadku; None = spoločné rozdelenie
    new_release_share: float = 0.0  # podiel noviniek: prvá dodávka v deň vydania, skôr predobjednávky
    returns: float = 0.0           # podiel odoslaných výdajok, z ktorých zákazník niečo vráti (vratka z ERP)
    return_reasons: tuple = ()     # (kód, názov)
    damaged_share: float = 0.0     # podiel vrátených riadkov v stave damaged (karanténa, blokovanie)
    shelf_life: dict | None = None  # predpona kódu -> (dni od, do) trvanlivosti; dodávka dostane dátum spotreby
    short_dated: float = 0.0       # podiel dodávok so starším tovarom (skrátená trvanlivosť — neskôr prijaté expiruje skôr)
    units: tuple = ()              # celky haly (kód, názov, zóny); prázdne = bloky zón priamo v hale
    demand_scale: float = 1.0      # násobok odhadu dopytu pre objednávky u dodávateľov (výdajky s veľa riadkami)
    restricted_zones: tuple = ()   # zóny iba pre poverených skladníkov (prví dvaja); ostatní majú rozsah práce bez nich
    buildings: tuple = ()          # ďalšie budovy (kód, názov, zóny, metre autom od parkoviska haly); auto = posledný
                                   # spôsob presunu, prestup na parkoviskách


# ------------------------------------------------------------------ artikle autodielov

def _fastener(r):
    d = r.choice([5, 6, 8, 10, 12, 14, 16])
    kind = r.choice(["Hex bolt", "Socket screw", "Flange bolt", "Carriage bolt", "Hex nut", "Lock nut", "Washer"])
    finish = r.choice(["zinc", "A2 stainless", "black oxide", "8.8 plain", "10.9 plain"])
    name = f"{kind} M{d}x{r.choice([16, 20, 25, 30, 40, 50, 60, 80])} {finish}" if "nut" not in kind and \
        kind != "Washer" else f"{kind} M{d} {finish}"
    return name, (0.004, 0.06), (0.001, 0.01), r.choice([10, 25, 50, 100]), "A"


def _brake(r):
    axle = r.choice(["front", "rear"])
    name = r.choice([f"Brake pad set {axle}", f"Brake disc {r.choice([240, 256, 280, 300, 320, 345])} mm {axle}",
                     f"Brake caliper {r.choice(['left', 'right'])} {axle}", f"Brake hose {r.randint(2, 6) * 50} mm",
                     f"Brake shoe set {axle}"])
    return name, (0.3, 6.5), (0.4, 6.0), r.choice([1, 1, 2]), "A" if "hose" in name or "pad" in name else "B"


def _filter(r):
    kind = r.choice(["Oil", "Air", "Cabin", "Fuel", "Hydraulic"])
    return f"{kind} filter {r.choice('ABCDEFHKLMPRS')}{r.randint(100, 999)}", (0.1, 1.2), (0.3, 4.0), 1, "A"


def _lamp(r):
    name = r.choice([f"Bulb {r.choice(['H1', 'H4', 'H7', 'P21W', 'W5W', 'R10W'])} 12V {r.choice([5, 10, 21, 55, 60])}W",
                     f"LED bulb {r.choice(['H7', 'W5W', 'P21W'])} 12V",
                     f"Headlamp {r.choice(['left', 'right'])}", f"Tail lamp {r.choice(['left', 'right'])}"])
    big = name.startswith(("Head", "Tail"))
    return name, (0.01, 3.5) if big else (0.01, 0.05), (0.02, 12.0) if big else (0.01, 0.05), 1 if big else 10, \
        "B" if big else "A"


def _bearing(r):
    name = r.choice([f"Ball bearing 6{r.randint(0, 3)}{r.randint(0, 9):02d}-2RS",
                     f"Wheel bearing kit {r.choice(['front', 'rear'])}",
                     f"Taper roller bearing 3{r.randint(2000, 2299)}"])
    return name, (0.05, 2.5), (0.05, 1.5), r.choice([1, 2]), "A"


def _belt(r):
    name = r.choice([f"V-belt {r.choice([10, 13, 17])}x{r.randint(60, 180) * 10}",
                     f"Ribbed belt {r.randint(3, 8)}PK{r.randint(70, 250) * 10}", "Timing belt kit"])
    return name, (0.1, 1.8), (0.2, 3.0), 1, "A"


def _ignition(r):
    name = r.choice([f"Spark plug {r.choice('BFKLR')}{r.randint(5, 9)}{r.choice(['', 'C', 'P', 'TC'])}",
                     f"Glow plug {r.choice([11, 12, 24])}V", f"Ignition coil {r.choice('ABCDE')}{r.randint(10, 99)}"])
    return name, (0.03, 0.6), (0.02, 0.6), r.choice([1, 4]), "A"


def _wiper(r):
    return f"{r.choice(['Wiper blade', 'Rear wiper blade', 'Flat wiper blade'])} {r.randint(28, 70) * 10} mm", \
        (0.1, 0.4), (0.3, 1.5), 1, "A"


def _battery(r):
    ah = r.choice([44, 52, 60, 74, 95, 110, 180])
    return f"Battery 12V {ah}Ah {ah * 7 // 10 * 10}A", (11.0, 45.0), (8.0, 40.0), 1, "B"


def _fluid(r):
    name = r.choice([f"Engine oil {r.choice(['5W-30', '5W-40', '10W-40', '0W-20'])} {r.choice([1, 4, 5])} l",
                     "Gear oil 75W-90 1 l", "Brake fluid DOT4 0.5 l", f"Coolant G{r.choice([11, 12, 13])} 5 l",
                     "Screen wash -20 C 5 l"])
    big = name.endswith(("4 l", "5 l"))
    return name, (3.5, 5.5) if big else (0.5, 1.1), (4.0, 6.0) if big else (0.5, 1.2), 1, "B" if big else "A"


def _electric(r):
    name = r.choice([f"Relay 12V {r.choice([20, 30, 40])}A", f"Fuse {r.choice([5, 7.5, 10, 15, 20, 30])}A pack 10",
                     f"Cable tie {r.choice([2.5, 3.6, 4.8])}x{r.choice([100, 200, 300])} pack 100",
                     f"Connector {r.randint(2, 8)}-pin"])
    return name, (0.005, 0.2), (0.005, 0.3), r.choice([1, 5, 10]), "A"


def _suspension(r):
    axle = r.choice(["front", "rear"])
    name = r.choice([f"Shock absorber {axle}", f"Coil spring {axle}",
                     f"Control arm {r.choice(['left', 'right'])} {axle}", f"Stabilizer link {axle}"])
    return name, (0.4, 6.0), (0.5, 12.0), 1, "B" if name.startswith(("Shock", "Coil")) else "A"


def _tyre(r):
    w, p, rim = r.choice([165, 175, 185, 195, 205, 215, 225]), r.choice([45, 50, 55, 60, 65]), r.randint(14, 19)
    return f"Tyre {w}/{p} R{rim} {r.choice(['summer', 'winter', 'all season'])}", (6.0, 12.0), (30.0, 60.0), 1, "B"


CATEGORIES = [("BLT", _fastener, 18), ("BRK", _brake, 10), ("FLT", _filter, 10), ("LMP", _lamp, 8),
              ("BRG", _bearing, 6), ("BLV", _belt, 5), ("IGN", _ignition, 5), ("WIP", _wiper, 4),
              ("BAT", _battery, 2), ("OIL", _fluid, 5), ("ELC", _electric, 10), ("SUS", _suspension, 9),
              ("TYR", _tyre, 8)]


def _parts_terms(r):
    x = r.random()
    if x < 0.55:                                   # servisy: rozvoz vlastnou dodávkou po trasách
        return "b2b", "ROUTE", {"route": f"R{1 + r.below(4)}"}
    if x < 0.9:                                    # e-shop: balíkoví prepravcovia
        return "web", "PARCEL-A" if r.chance(0.6) else "PARCEL-B", {"payment": "cod" if r.chance(0.3) else "prepaid"}
    return "counter", None, None                   # osobný odber na pulte


PARTS = Profile(
    code="parts", title="Auto parts wholesale", warehouse_name="Synthetic warehouse", owner_name="Demo Parts Ltd",
    categories=CATEGORIES,
    company_ends=["Motors", "Auto Parts", "Garage", "Car Service", "Truck & Bus", "Autocentrum", "Fleet Service",
                  "Tyres", "Moto", "Service Ltd"],
    month_factor=[0.85, 0.85, 1.05, 1.15, 1.05, 1.0, 0.9, 0.85, 1.0, 1.15, 1.2, 0.95],   # jar a jeseň = prezúvanie
    weekday_factor=[1.2, 1.1, 1.05, 1.05, 0.95, 0.35, 0.0],
    zones=(Zone("A", "Shelving", 7, 20, 5, 1.0, 3.0, 0.4, 0.0), Zone("B", "Pallet racking", 3, 15, 4, 2.7, 4.0, 1.5, 1.5)),
    overflow_zone="B",
    terms=_parts_terms,
    carriers={"ROUTE": (("08:30", "12:30", "16:30"), "123456", 45),
              "PARCEL-A": (("11:00", "16:00"), "12345", 60),
              "PARCEL-B": (("15:30",), "12345", 60)},
    counter_due_min=30,
    cart_types=(("TOTE8", "Cart with 8 totes", 8, 240, 120), ("CART4", "Trolley with 4 crates", 4, 400, 150)),
    travel_modes=(("walk", "Walking", 1.1),),
    templates=(("CONT", "Counter pickup", "continuous", None), ("ROUTE", "Van routes", "carrier", "ROUTE")),
    settings=(("pick_grouping", "pick"), ("pick_group_key", "ship_to,ship_date")),
    pick_rules=[
        {"name": "Counter pickup", "when": {"channel": "counter"}, "pick": "discrete", "wave": "CONT", "priority": 90},
        {"name": "Pallet goods", "when": {"zones_any": ["B"]}, "pick": "discrete", "split_by": "zone",
         "split_mode": "pass"},
        {"name": "Web small", "when": {"channel": "web", "lines_max": 3}, "pick": "cluster", "cart": "TOTE8"},
        {"name": "Garage route", "when": {"channel": "b2b"}, "pick": "cluster", "cart": "CART4", "grouping": "pick",
         "wave": "ROUTE"},
        {"name": "Other", "pick": "discrete"},
    ])

# dnešný sklad v dvoch budovách: paletové regály v druhej budove, medzi budovami sa ide autom (design/08 kap. 10)
CAMPUS = replace(
    PARTS, code="campus", title="Auto parts wholesale, two buildings",
    travel_modes=(("walk", "Walking", 1.1), ("car", "Van", 6.0)),
    buildings=(("BLD2", "Pallet building", ("B",), 400.0),),
    pick_rules=[{"name": "Second building", "when": {"zones_any": ["B"]}, "pick": "discrete",
                 "split_by": {"space_level": "building"}, "split_mode": "pass"}, *PARTS.pick_rules])

# ------------------------------------------------------------------ books: veľkosklad kníh

_SYL = ["ka", "lo", "mi", "ra", "ve", "to", "si", "na", "do", "re", "li", "mo", "ta", "ne", "sa", "vi", "ro", "da"]
_NOUNS = ["Garden", "River", "Winter", "House", "Secret", "Island", "Letters", "Shadow", "Voyage", "Kingdom", "Bridge",
          "Silence", "Harbour", "Orchard", "Mountain", "Lantern", "Promise", "Station"]


def _name(r):
    w = "".join(r.choice(_SYL) for _ in range(r.randint(2, 3)))
    return w[:1].upper() + w[1:]


def _novel(r):
    title = r.choice([f"The {r.choice(_NOUNS)} of {_name(r)}", f"{_name(r)}'s {r.choice(_NOUNS)}",
                      f"Beyond the {r.choice(_NOUNS)}", f"A {r.choice(_NOUNS)} in {_name(r)}"])
    hard = r.chance(0.35)
    return f"{title} ({'hardcover' if hard else 'paperback'})", (0.45, 0.9) if hard else (0.2, 0.45), \
        (0.6, 1.4) if hard else (0.3, 0.7), 1, "A"


def _kids(r):
    return f"{_name(r)} and the {r.choice(_NOUNS)} (picture book)", (0.25, 0.7), (0.5, 1.5), 1, "A"


def _cook(r):
    return f"{r.choice(['Quick', 'Family', 'Green', 'Festive', 'Simple'])} {r.choice(['Kitchen', 'Baking', 'Soups', 'Grill'])} " \
           f"Cookbook", (0.8, 1.6), (1.2, 2.4), 1, "A"


def _guide(r):
    return f"Travel guide {_name(r)}", (0.3, 0.6), (0.4, 0.9), 1, "A"


def _textbook(r):
    return f"{r.choice(['Mathematics', 'Physics', 'Chemistry', 'History', 'Biology', 'English'])} " \
           f"{r.randint(1, 9)} textbook", (0.4, 1.1), (0.6, 1.6), r.choice([1, 1, 5]), "A"


def _comic(r):
    return f"{_name(r)} vol. {r.randint(1, 30)} (comics)", (0.15, 0.35), (0.2, 0.5), 1, "A"


def _books_terms(r):
    if r.chance(0.6):                              # e-shop: balíky, výdajné boxy
        return "web", "PARCEL-A" if r.chance(0.7) else "PARCEL-B", {"payment": "cod" if r.chance(0.2) else "prepaid"}
    return "b2b", "BOOKVAN", {"route": f"S{1 + r.below(3)}"}   # kníhkupectvá: denný rozvoz po trasách


def _books_lines(r, channel, lpo):
    if channel == "web":                           # väčšinou jedna kniha
        return 1 if r.chance(0.7) else (2 if r.chance(0.7) else r.randint(3, 4))
    return r.randint(max(2, int(lpo)), max(3, int(lpo * 4)))      # kníhkupectvo dopĺňa regál


def _books_qty(r, channel):
    if channel == "web":
        return 1 if r.chance(0.92) else 2
    return r.randint(1, 6)


BOOKS = Profile(
    code="books", title="Book wholesale and e-shop", warehouse_name="Synthetic book warehouse",
    owner_name="Demo Books Ltd",
    categories=[("NOV", _novel, 40), ("KID", _kids, 15), ("CKB", _cook, 6), ("TRV", _guide, 6),
                ("TXT", _textbook, 13), ("COM", _comic, 20)],
    company_ends=["Books", "Bookshop", "Bookstore", "Reading Room", "Library", "Book Corner", "Press"],
    month_factor=[0.8, 0.8, 0.9, 0.9, 0.9, 0.85, 0.85, 1.05, 1.15, 1.1, 1.4, 1.6],   # škola v septembri, Vianoce
    weekday_factor=[1.15, 1.05, 1.0, 1.0, 1.05, 0.7, 0.55],                          # e-shop aj cez víkend
    zones=(Zone("A", "Book shelving", 8, 30, 6, 1.0, 2.6, 0.35, 0.0), Zone("B", "Bulk pallets", 2, 12, 4, 2.7, 4.0,
                                                                                     1.5, 1.5)),
    overflow_zone="B",
    terms=_books_terms,
    carriers={"PARCEL-A": (("12:00", "17:00"), "123456", 60),
              "PARCEL-B": (("16:00",), "12345", 60),
              "BOOKVAN": (("06:30",), "12345", 90)},
    counter_due_min=30,
    cart_types=(("TOTE12", "Cart with 12 totes", 12, 300, 120), ("TOTE6", "Cart with 6 totes", 6, 300, 120),
                ("BOOKCART", "Book trolley", 1, 500, 200)),
    travel_modes=(("walk", "Walking", 1.1),),
    templates=(("STORES", "Bookshop van", "carrier", "BOOKVAN"), ("WEB", "E-shop continuous", "continuous", None)),
    settings=(("pick_grouping", "parcel"), ("pick_group_key", "ship_to,ship_date,carrier")),
    pick_rules=[
        # jednoriadkové výdajky e-shopu: spoločný zber na vozík a triedenie do balíkov (batch, design/08 kap. 4)
        {"name": "Web single", "when": {"channel": "web", "lines_max": 1}, "pick": "batch", "cart": "BOOKCART",
         "max_orders": 20, "sort_at": "SORT-01", "grouping": "pick", "wave": "WEB"},
        # viac výdajok toho istého zákazníka v jeden deň u jedného prepravcu = jeden spoločný balík
        {"name": "Web multi", "when": {"channel": "web"}, "pick": "cluster", "cart": "TOTE6", "grouping": "parcel",
         "wave": "WEB"},
        {"name": "Bookshop", "when": {"channel": "b2b"}, "pick": "discrete", "cart": "BOOKCART", "grouping": "pick",
         "wave": "STORES"},
        {"name": "Other", "pick": "discrete", "grouping": "pick"},
    ],
    popularity_offset=8, lines=_books_lines, qty=_books_qty, new_release_share=0.06)

# ------------------------------------------------------------------ fashion: e-shop s oblečením

_COLOURS = ["black", "white", "navy", "grey", "beige", "olive", "red", "blue", "green", "brown"]
_MODELS = ["Arla", "Bodo", "Cleo", "Dara", "Elio", "Fina", "Gael", "Hedi", "Ines", "Joni", "Kito", "Lena", "Milo",
           "Nora", "Oska", "Pia"]


def _garment(kinds, sizes, kg, litres, zone):
    def make(r):
        return f"{r.choice(kinds)} {r.choice(_MODELS)} {r.choice(_COLOURS)} {r.choice(sizes)}", kg, litres, 1, zone
    return make


_TOP = _garment(["T-shirt", "Shirt", "Sweater", "Hoodie", "Blouse"], ["XS", "S", "M", "L", "XL", "XXL"],
                (0.15, 0.6), (0.5, 2.5), "A")
_BOTTOM = _garment(["Jeans", "Chinos", "Skirt", "Shorts", "Leggings"], ["28", "30", "32", "34", "36", "38"],
                   (0.2, 0.8), (0.6, 2.0), "A")
_HANGING = _garment(["Coat", "Jacket", "Dress", "Blazer", "Parka"], ["XS", "S", "M", "L", "XL"],
                    (0.5, 1.8), (3.0, 9.0), "H")
_SHOES = _garment(["Sneakers", "Boots", "Sandals", "Loafers"], ["37", "38", "39", "40", "41", "42", "43", "44", "45"],
                  (0.6, 1.6), (5.0, 9.0), "A")
_ACCESSORY = _garment(["Scarf", "Cap", "Belt", "Socks 3-pack", "Gloves"], ["one size"], (0.05, 0.3), (0.2, 1.0), "A")


def _fashion_terms(r):
    if r.chance(0.92):                             # zákazníci e-shopu: kuriér, výdajné boxy
        x = r.random()
        carrier = "PARCEL-A" if x < 0.5 else ("PARCEL-B" if x < 0.8 else "LOCKER")
        return "web", carrier, {"payment": "cod" if r.chance(0.25) else "prepaid"}
    return "b2b", "PARCEL-A", {"segment": "boutique"}


def _fashion_lines(r, channel, lpo):
    if channel == "web":
        return 1 if r.chance(0.6) else (2 if r.chance(0.6) else r.randint(3, 5))
    return r.randint(max(3, int(lpo * 2)), max(6, int(lpo * 6)))


def _fashion_qty(r, channel):
    if channel == "web":
        return 1 if r.chance(0.95) else 2
    return r.randint(2, 6)


FASHION = Profile(
    code="fashion", title="Fashion e-shop", warehouse_name="Synthetic fashion warehouse",
    owner_name="Demo Fashion Ltd",
    categories=[("TOP", _TOP, 35), ("BTM", _BOTTOM, 20), ("HNG", _HANGING, 15), ("SHO", _SHOES, 15),
                ("ACC", _ACCESSORY, 15)],
    company_ends=["Boutique", "Store", "Fashion", "Concept Store", "Outlet", "Studio"],
    month_factor=[1.25, 0.8, 0.9, 1.0, 1.0, 0.9, 1.15, 0.9, 1.0, 1.0, 1.45, 1.5],   # výpredaje, Black Friday, Vianoce
    weekday_factor=[1.25, 1.1, 1.0, 1.0, 0.95, 0.8, 0.9],
    zones=(Zone("A", "Folded shelving", 7, 25, 5, 1.0, 2.6, 0.4, 0.0), Zone("H", "Hanging garments", 3, 25, 2, 1.2,
                                                                                3.0, 1.0, 0.0)),
    overflow_zone=None,
    terms=_fashion_terms,
    carriers={"PARCEL-A": (("13:00", "18:00"), "123456", 60),
              "PARCEL-B": (("17:00",), "12345", 60),
              "LOCKER": (("11:00", "16:00"), "123456", 45)},
    counter_due_min=30,
    cart_types=(("TOTE16", "Cart with 16 totes", 16, 320, 100), ("TOTE6", "Cart with 6 totes", 6, 240, 100)),
    travel_modes=(("walk", "Walking", 1.1),),
    templates=(("WEB", "E-shop continuous", "continuous", None),),
    settings=(("pick_grouping", "pick"), ("pick_group_key", "ship_to,ship_date,carrier")),
    pick_rules=[
        {"name": "Single item", "when": {"channel": "web", "lines_max": 1}, "pick": "cluster", "cart": "TOTE16",
         "wave": "WEB"},
        {"name": "Web multi", "when": {"channel": "web"}, "pick": "cluster", "cart": "TOTE6", "wave": "WEB"},
        {"name": "Boutique", "when": {"channel": "b2b"}, "pick": "discrete"},
        {"name": "Other", "pick": "discrete"},
    ],
    popularity_offset=3, lines=_fashion_lines, qty=_fashion_qty,
    returns=0.25, return_reasons=(("SIZE", "Wrong size"), ("LOOK", "Not as expected"), ("LATE", "Delivered late"),
                                  ("DEFECT", "Defective")),
    damaged_share=0.1)

# ------------------------------------------------------------------ food: potraviny (šarže s dátumom spotreby)

_BRANDS = ["Alma", "Borka", "Cerro", "Delmo", "Elva", "Frisa", "Gorna", "Hala", "Ilka", "Jura", "Kova", "Luma"]


def _dry(r):
    name, kg, litres, step = r.choice([
        (f"Pasta {r.choice(['spaghetti', 'penne', 'fusilli', 'farfalle'])} 500 g", (0.5, 0.52), (0.8, 1.0), 12),
        (f"Rice {r.choice(['long grain', 'basmati', 'risotto'])} 1 kg", (1.0, 1.02), (1.2, 1.4), 10),
        (f"Flour {r.choice(['plain', 'bread', 'whole wheat'])} 1 kg", (1.0, 1.02), (1.3, 1.5), 10),
        (f"Canned {r.choice(['tomatoes', 'beans', 'corn', 'tuna', 'peas'])} 400 g", (0.42, 0.45), (0.4, 0.5), 12),
        (f"Crisps {r.choice(['salted', 'paprika', 'cheese', 'onion'])} 150 g", (0.15, 0.16), (1.5, 2.0), 20)])
    return f"{r.choice(_BRANDS)} {name}", kg, litres, step, "D"


def _drink(r):
    size = r.choice([0.5, 1.5, 2.0])
    name = f"{r.choice(_BRANDS)} {r.choice(['Mineral water', 'Orange juice', 'Apple juice', 'Cola', 'Iced tea'])} " \
           f"{size} l"
    return name, (size * 1.05, size * 1.1), (size * 1.1, size * 1.2), 6, "D"


def _dairy(r):
    name, kg, litres = r.choice([
        (f"Milk {r.choice(['1.5 %', '3.5 %'])} 1 l", (1.03, 1.05), (1.0, 1.1)),
        (f"Yogurt {r.choice(['plain', 'strawberry', 'vanilla', 'peach'])} 150 g", (0.15, 0.17), (0.15, 0.2)),
        (f"Cheese {r.choice(['edam', 'gouda', 'cheddar', 'mozzarella'])} 250 g", (0.25, 0.27), (0.25, 0.3)),
        ("Butter 250 g", (0.25, 0.26), (0.25, 0.28))])
    return f"{r.choice(_BRANDS)} {name}", kg, litres, r.choice([6, 10, 12]), "C"


def _deli(r):
    name = f"{r.choice(_BRANDS)} {r.choice(['Ham', 'Salami', 'Chicken breast', 'Sausages', 'Pork loin'])} " \
           f"{r.choice([150, 250, 500])} g"
    return name, (0.15, 0.55), (0.2, 0.7), r.choice([5, 10]), "C"


def _frozen(r):
    name = f"{r.choice(_BRANDS)} {r.choice(['Frozen peas', 'Fish fingers', 'Pizza', 'French fries', 'Ice cream'])} " \
           f"{r.choice([400, 750, 1000])} g"
    return name, (0.4, 1.05), (0.6, 1.8), r.choice([6, 8, 12]), "F"


def _food_terms(r):
    x = r.random()
    if x < 0.55:                                   # predajne: rozvoz po trasách v pevných časoch
        return "b2b", "FOODVAN", {"route": f"T{1 + r.below(4)}", "segment": "store"}
    if x < 0.9:                                    # reštaurácie: menšie výdajky na tej istej trase
        return "horeca", "FOODVAN", {"route": f"T{1 + r.below(4)}", "segment": "restaurant"}
    return "counter", None, None                   # cash & carry: zákazník si príde sám


def _food_lines(r, channel, lpo):
    if channel == "b2b":
        return r.randint(max(4, int(lpo * 2)), max(8, int(lpo * 6)))
    return r.randint(2, 6) if channel == "horeca" else r.randint(1, 4)


def _food_qty(r, channel):
    return r.randint(1, 4) if channel == "b2b" else r.randint(1, 2)


FOOD = Profile(
    code="food", title="Food distribution", warehouse_name="Synthetic food warehouse", owner_name="Demo Foods Ltd",
    categories=[("DRY", _dry, 35), ("BEV", _drink, 15), ("DAI", _dairy, 20), ("DEL", _deli, 15),
                ("FRZ", _frozen, 15)],
    company_ends=["Market", "Grocery", "Bistro", "Restaurant", "Food Store", "Deli", "Canteen", "Hotel"],
    month_factor=[0.9, 0.9, 0.95, 1.0, 1.05, 1.1, 1.15, 1.1, 1.0, 1.0, 1.05, 1.3],   # leto nápoje, Vianoce
    weekday_factor=[1.1, 1.0, 1.0, 1.05, 1.2, 0.6, 0.0],
    zones=(Zone("D", "Dry goods", 6, 20, 4, 1.2, 3.0, 0.5, 0.0), Zone("C", "Chilled", 2, 15, 4, 1.2, 2.8, 0.5, 0.0),
           Zone("F", "Frozen", 2, 12, 4, 1.2, 2.8, 0.5, 0.0)),
    overflow_zone=None,
    terms=_food_terms,
    carriers={"FOODVAN": (("05:30", "10:00", "14:00"), "123456", 60)},
    counter_due_min=30,
    cart_types=(("ROLL", "Roll container", 1, 800, 250), ("CRATE6", "Cart with 6 crates", 6, 240, 150)),
    travel_modes=(("walk", "Walking", 1.1),),
    templates=(("ROUTES", "Delivery routes", "carrier", "FOODVAN"), ("CONT", "Cash and carry", "continuous", None)),
    settings=(("pick_grouping", "pick"), ("pick_group_key", "ship_to,ship_date")),
    pick_rules=[
        {"name": "Cash and carry", "when": {"channel": "counter"}, "pick": "discrete", "wave": "CONT", "priority": 90},
        {"name": "Restaurant", "when": {"channel": "horeca"}, "pick": "cluster", "cart": "CRATE6", "wave": "ROUTES"},
        # predajne: suchý sklad, chladiareň a mrazák zbierajú naraz, spoja sa pri expedícii; mrazené posledné (P6)
        {"name": "Store by unit", "when": {"channel": "b2b"}, "pick": "discrete", "cart": "ROLL",
         "split_by": {"space_level": "unit"}, "split_mode": "merge", "merge_at": "MERGE-01",
         "last_parts": ["FRZR"], "wave": "ROUTES"},
        {"name": "Other", "pick": "discrete"},
    ],
    popularity_offset=2, lines=_food_lines, qty=_food_qty,
    shelf_life={"DRY": (240, 720), "BEV": (180, 365), "DAI": (8, 21), "DEL": (6, 14), "FRZ": (180, 540)},
    short_dated=0.3, demand_scale=4.0,     # predajne 5–15 riadkov po 1–4 baleniach
    units=(("DRYS", "Dry store", ("D",)), ("COLD", "Cold room", ("C",)), ("FRZR", "Freezer", ("F",))))

# ------------------------------------------------------------------ pallet: paletová distribúcia (kartóny a palety)

def _carton(kinds, kg, litres, steps):
    def make(r):
        name, size = r.choice(kinds)
        return f"{r.choice(_BRANDS)} {name} {size}", kg, litres, r.choice(steps), "G"
    return make


_DRINKS = _carton([("Mineral water", "1.5 l"), ("Lemonade", "2 l"), ("Beer", "0.5 l"), ("Juice", "1 l")],
                  (1.0, 2.2), (1.0, 2.2), [6, 12, 24])
_HOUSE = _carton([("Detergent", "3 l"), ("Dish soap", "1 l"), ("Floor cleaner", "1 l"), ("Softener", "2 l")],
                 (1.0, 3.3), (1.0, 3.3), [4, 6, 12])
_PAPER = _carton([("Toilet paper", "8 rolls"), ("Kitchen towels", "4 rolls"), ("Tissues", "10 packs")],
                 (0.6, 1.2), (6.0, 14.0), [6, 8])
_CANS = _carton([("Canned tomatoes", "400 g"), ("Canned beans", "400 g"), ("Tuna", "160 g"), ("Corn", "340 g")],
                (0.2, 0.45), (0.2, 0.5), [12, 24, 48])


def _sack(r):
    name = r.choice(["Cat litter 10 kg", "Charcoal 5 kg", "Garden soil 50 l", "Wood pellets 15 kg", "Road salt 25 kg"])
    return f"{r.choice(_BRANDS)} {name}", (5.0, 25.0), (8.0, 50.0), 1, "R"      # vrece, celá paleta z regálu VZV


def _pallet_terms(r):
    x = r.random()
    if x < 0.65:                                   # predajne: nakládka na trasu, kartóny
        return "b2b", "TRUCK", {"route": f"L{1 + r.below(3)}", "segment": "store"}
    if x < 0.9:                                    # veľkoobchody: celé palety na tej istej nakládke
        return "wholesale", "TRUCK", {"route": f"L{1 + r.below(3)}", "segment": "wholesale"}
    return "counter", None, None                   # odber vlastnou dodávkou


def _pallet_lines(r, channel, lpo):
    if channel == "b2b":
        return r.randint(2, max(8, int(lpo * 3)))
    return r.randint(1, 4) if channel == "wholesale" else r.randint(1, 3)


def _pallet_qty(r, channel):
    if channel == "wholesale":                     # celá paleta = 20 alebo 40 kartónov (balenie artikla chýba, P2)
        return r.choice([20, 40]) if r.chance(0.6) else r.randint(5, 15)
    return r.randint(1, 10) if channel == "b2b" else r.randint(1, 5)


PALLET = Profile(
    code="pallet", title="Pallet distribution", warehouse_name="Synthetic distribution centre",
    owner_name="Demo Distribution Ltd",
    categories=[("BEV", _DRINKS, 30), ("HHC", _HOUSE, 20), ("PAP", _PAPER, 15), ("CAN", _CANS, 20), ("SAK", _sack, 15)],
    company_ends=["Wholesale", "Cash & Carry", "Supermarket", "Market", "Trading", "Stores"],
    month_factor=[0.85, 0.85, 0.95, 1.05, 1.1, 1.15, 1.2, 1.1, 1.0, 0.95, 1.0, 1.2],
    weekday_factor=[1.15, 1.05, 1.05, 1.05, 1.1, 0.2, 0.0],
    zones=(Zone("G", "Ground pick faces", 4, 20, 1, 2.7, 4.0, 1.0, 0.0),
           Zone("R", "High bay racking", 6, 20, 6, 2.7, 4.0, 1.8, 1.5)),
    overflow_zone="R",
    terms=_pallet_terms,
    carriers={"TRUCK": (("06:00", "13:00"), "12345", 90)},
    counter_due_min=60,
    cart_types=(("PJ", "Hand pallet truck", 1, 1500, 1000), ("VZV", "Reach truck", 1, 1500, 1200, "forklift")),
    travel_modes=(("pallet_truck", "Hand pallet truck", 1.0), ("forklift", "Reach truck", 1.8)),
    templates=(("LOADS", "Truck loading", "carrier", "TRUCK"), ("CONT", "Own pickup", "continuous", None)),
    settings=(("pick_grouping", "handling_unit"), ("pick_group_key", "ship_to,ship_date,carrier")),
    pick_rules=[
        {"name": "Own pickup", "when": {"channel": "counter"}, "pick": "discrete", "wave": "CONT", "priority": 90},
        {"name": "Wholesale pallets", "when": {"channel": "wholesale"}, "pick": "discrete", "cart": "VZV",
         "travel_mode": "forklift", "wave": "LOADS"},
        {"name": "Store cartons", "when": {"channel": "b2b"}, "pick": "discrete", "cart": "PJ", "split_by": "zone",
         "split_mode": "pass", "grouping": "handling_unit", "wave": "LOADS"},
        {"name": "Other", "pick": "discrete"},
    ],
    popularity_offset=2, lines=_pallet_lines, qty=_pallet_qty, demand_scale=8.0)

# ------------------------------------------------------------------ electronics: elektronika (drobné, veľké, klietka)

def _gadget(kinds, kg, litres, zone):
    def make(r):
        return f"{r.choice(_BRANDS)} {r.choice(kinds)} {r.choice('ABCDEFKMSX')}{r.randint(10, 990)}", kg, litres, 1, zone
    return make


_CABLE = _gadget(["USB-C cable 1 m", "HDMI cable 2 m", "Charger 65 W", "Power bank", "Memory card 128 GB",
                  "Phone case"], (0.03, 0.4), (0.05, 0.6), "S")
_PERIPH = _gadget(["Mouse", "Keyboard", "Headphones", "Webcam", "Speaker", "Router"], (0.1, 1.2), (0.4, 4.0), "S")
_PHONE = _gadget(["Smartphone", "Tablet", "Smartwatch", "E-reader"], (0.05, 0.7), (0.2, 1.5), "K")
_LAPTOP = _gadget(["Laptop 14\"", "Laptop 16\"", "Game console", "Camera"], (0.6, 3.0), (2.0, 9.0), "K")
_MONITOR = _gadget(["Monitor 24\"", "Monitor 27\"", "Monitor 32\"", "Printer"], (3.0, 9.0), (20.0, 70.0), "L")
_TV = _gadget(["TV 43\"", "TV 55\"", "TV 65\"", "TV 75\""], (8.0, 40.0), (60.0, 300.0), "L")
_APPL = _gadget(["Kettle", "Vacuum cleaner", "Coffee machine", "Microwave", "Air fryer"], (1.0, 15.0), (5.0, 60.0), "L")


def _electronics_terms(r):
    x = r.random()
    if x < 0.75:                                   # e-shop: viac prepravcov, výdajné boxy, nákladná doprava
        y = r.random()
        carrier = "PARCEL-A" if y < 0.45 else "PARCEL-B" if y < 0.7 else "LOCKER" if y < 0.85 else "FREIGHT"
        return "web", carrier, {"payment": "cod" if r.chance(0.2) else "prepaid"}
    if x < 0.9:                                    # firmy
        return "b2b", "PARCEL-A", {"segment": "company"}
    return "counter", None, None                   # osobný odber v predajni


def _electronics_lines(r, channel, lpo):
    if channel == "web":
        return 1 if r.chance(0.7) else r.randint(2, 3)
    return r.randint(2, max(6, int(lpo * 3))) if channel == "b2b" else r.randint(1, 2)


def _electronics_qty(r, channel):
    return r.randint(1, 10) if channel == "b2b" else 1


ELECTRONICS = Profile(
    code="electronics", title="Electronics e-shop", warehouse_name="Synthetic electronics warehouse",
    owner_name="Demo Electronics Ltd",
    categories=[("CBL", _CABLE, 30), ("PER", _PERIPH, 20), ("PHN", _PHONE, 12), ("LAP", _LAPTOP, 8),
                ("MON", _MONITOR, 10), ("TV", _TV, 8), ("APL", _APPL, 12)],
    company_ends=["Electronics", "IT Services", "Office", "Systems", "Tech", "Media"],
    month_factor=[0.9, 0.8, 0.85, 0.85, 0.9, 0.9, 0.85, 0.9, 1.0, 1.05, 1.5, 1.6],   # Black Friday, Vianoce
    weekday_factor=[1.2, 1.1, 1.0, 1.0, 1.0, 0.8, 0.9],
    zones=(Zone("S", "Small goods shelving", 5, 25, 5, 1.0, 2.6, 0.4, 0.0),
           Zone("L", "Large goods", 3, 12, 3, 2.7, 4.0, 1.5, 1.5), Zone("K", "Secure cage", 2, 10, 5, 1.0, 2.4, 0.4, 0.0)),
    overflow_zone=None,
    terms=_electronics_terms,
    carriers={"PARCEL-A": (("12:00", "17:00"), "123456", 60), "PARCEL-B": (("16:00",), "12345", 60),
              "LOCKER": (("10:00", "15:00"), "123456", 45), "FREIGHT": (("14:00",), "12345", 120)},
    counter_due_min=30,
    cart_types=(("TOTE8", "Cart with 8 totes", 8, 240, 80), ("BIG", "Platform trolley", 1, 600, 250)),
    travel_modes=(("walk", "Walking", 1.1),),
    templates=(("WEB", "E-shop continuous", "continuous", None), ("FREIGHT", "Freight pickup", "carrier", "FREIGHT")),
    settings=(("pick_grouping", "pick"), ("pick_group_key", "ship_to,ship_date,carrier")),
    pick_rules=[
        {"name": "Store pickup", "when": {"channel": "counter"}, "pick": "discrete", "wave": "WEB", "priority": 90},
        {"name": "Business", "when": {"channel": "b2b"}, "pick": "discrete", "cart": "BIG", "split_by": "zone"},
        {"name": "Big goods", "when": {"zones_any": ["L"]}, "pick": "discrete", "cart": "BIG", "split_by": "zone"},
        {"name": "Web small", "when": {"channel": "web"}, "pick": "cluster", "cart": "TOTE8", "split_by": "zone",
         "wave": "WEB"},
        {"name": "Other", "pick": "discrete"},
    ],
    popularity_offset=3, lines=_electronics_lines, qty=_electronics_qty, demand_scale=1.5,
    returns=0.1, return_reasons=(("DOA", "Dead on arrival"), ("CHANGE", "Changed mind"), ("WRONG", "Wrong item")),
    damaged_share=0.3, restricted_zones=("K",))

PROFILES = {p.code: p for p in (PARTS, CAMPUS, BOOKS, FASHION, FOOD, PALLET, ELECTRONICS)}
