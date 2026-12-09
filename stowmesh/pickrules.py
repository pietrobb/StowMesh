"""Pravidlá vychystávania (docs/behaviour.md 3.5): podmienky na výdajku a akcia — spôsob zberu a jeho parametre.

Sklad má jednu platnú sadu pravidiel. Pre výdajku platí prvé pravidlo, ktorého podmienky spĺňa; pravidlo bez
podmienok je predvolené (musí byť posledné). Bez pravidiel platí DEFAULT: po výdajke, bez delenia.

Podmienky (všetky voliteľné, „a zároveň“):
  channel, carrier, customer, kind     text alebo zoznam textov (pole výdajky z ERP; carrier = carrier_code)
  attrs                                {pole: hodnota alebo zoznam} — ľubovoľné polia, ktoré dal adaptér do attrs
  lines_min/max, qty_min/max           počet živých riadkov, kusov
  volume_min/max, weight_min/max       objem (l) a hmotnosť (kg) z kmeňa artiklov
  priority_min/max                     priorita výdajky
  due_within_min                       termín odoslania je do N minút (bez termínu nesedí)
  zones_any, zones_only                rezervácie výdajky ležia aspoň v jednej / iba v týchto zónach (kódy)
  zones_min/max                        počet zón, ktorých sa výdajka dotkne
  spaces_any, spaces_only              to isté pre celky priestorového modelu (kódy celkov)
Akcia: pick (discrete | cluster | batch) a parametre z PARAMS.
"""
import json
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from .core import NOW, S, D, DomainError, in_list, setting

METHODS = ("discrete", "cluster", "batch")
GROUPING = ("none", "pick", "handling_unit", "parcel")
SPLIT_MODES = ("pass", "merge")

TEXT_COND = {"channel": "channel", "carrier": "carrier", "customer": "customer", "kind": "kind"}
NUM_COND = ("lines", "qty", "volume", "weight", "priority", "zones", "spaces")
SET_COND = ("zones_any", "zones_only", "spaces_any", "spaces_only")
CONDITIONS = (set(TEXT_COND) | {f"{n}_{e}" for n in NUM_COND for e in ("min", "max")} | set(SET_COND)
              | {"attrs", "due_within_min"})

# parameter: (typ, popis)
PARAMS = {
    "wave": (str, "šablóna vlny (kód), ktorá výdajku uvoľní"),
    "slots": (int, "počet priehradok vozíka (cluster)"),
    "cart": (str, "typ vozíka (kód)"),
    "max_orders": (int, "najviac výdajok v jazde"),
    "max_lines": (int, "najviac riadkov v jazde"),
    "max_volume_l": (Decimal, "najviac objemu v jazde (l)"),
    "max_weight_kg": (Decimal, "najviac hmotnosti v jazde (kg)"),
    "max_minutes": (Decimal, "najdlhší odhadovaný čas jazdy (min)"),
    "split_by": (object, "delenie jazdy po celkoch: 'zone' alebo {'space_level': názov úrovne}"),
    "split_mode": (str, "pass = postupne (jeden balík ide z celku do celku), merge = súbežne + spojenie"),
    "merge_at": (str, "lokácia spojenia častí (kód)"),
    "sort_at": (str, "lokácia triedenia pri batch (kód)"),
    "grouping": (str, "úroveň zlučovania zásielok (najviac nastavenie skladu pick_grouping)"),
    "priority": (int, "priorita jaziel (0–100)"),
    "travel_mode": (str, "spôsob presunu jazdy (kód)"),
    "start": (str, "lokácia začiatku jazdy (kód)"),
    "end": (str, "lokácia konca jazdy (kód)"),
    "sequence": (list, "obmedzenia poradia: heavy_first, fragile_last, no_return"),
    "last_parts": (list, "celky / zóny (kódy podľa split_by), ktorých časť ide posledná (napr. mrazené): "
                         "pri pass na konci reťaze, pri merge sa uvoľní až po odovzdaní ostatných častí"),
}
SEQUENCE = ("heavy_first", "fragile_last", "no_return")

DEFAULT = {"id": None, "seq": 0, "name": "predvolené", "conditions": {}, "method": "discrete", "params": {}}


def _load(v):
    return v if isinstance(v, dict) else json.loads(v or "{}")


def db_now(c):
    return c.scalar(f"SELECT {NOW[c.dialect]}")


# ------------------------------------------------------------------ kontrola pri uložení

def _num(v, typ, where, errors):
    try:
        x = None if isinstance(v, bool) else D(v)
    except (TypeError, ValueError, InvalidOperation):
        x = None
    if x is None or not x.is_finite() or x < 0 or (typ is int and x != x.to_integral_value()):
        errors.append(f"{where}: {v!r} nie je nezáporné {'celé ' if typ is int else ''}číslo")
        return None
    return int(x) if typ is int else x


def _texts(v, where, errors):
    vals = v if isinstance(v, list) else [v]
    if not vals or not all(isinstance(x, (str, int)) and str(x).strip() for x in vals):
        errors.append(f"{where}: očakávam text alebo zoznam textov")
        return None
    out = [str(x).strip() for x in vals]
    return out if isinstance(v, list) else out[0]


def _codes(c, table, wh, codes, col="code"):
    if not codes:
        return set()
    p = {"w": wh}
    return set(c.column(f"SELECT {col} FROM {S}.{table} WHERE warehouse_id = %(w)s "
                        f"AND {col} IN ({in_list('k', sorted(codes), p)})", p))


def _check_conditions(c, wh, cond, where, errors):
    out = {}
    if not isinstance(cond, dict):
        errors.append(f"{where}: podmienky musia byť objekt")
        return out
    for k, v in cond.items():
        w = f"{where}.{k}"
        if k not in CONDITIONS:
            errors.append(f"{w}: neznáma podmienka (povolené: {', '.join(sorted(CONDITIONS))})")
        elif k in TEXT_COND:
            x = _texts(v, w, errors)
            if x is not None:
                out[k] = x
        elif k in SET_COND:
            x = _texts(v if isinstance(v, list) else [v], w, errors)
            if x is not None:
                table = "zone" if k.startswith("zones") else "space"
                missing = set(x) - _codes(c, table, wh, set(x))
                if missing:
                    errors.append(f"{w}: neznáme {'zóny' if table == 'zone' else 'celky'} {', '.join(sorted(missing))}")
                out[k] = x
        elif k == "attrs":
            if not isinstance(v, dict) or not v:
                errors.append(f"{w}: očakávam objekt {{pole: hodnota}}")
                continue
            out[k] = {}
            for ak, av in v.items():
                x = _texts(av, f"{w}.{ak}", errors)
                if x is not None:
                    out[k][str(ak)] = x
        else:                                       # *_min, *_max, due_within_min
            x = _num(v, int if k.startswith(("lines", "priority", "zones", "spaces", "due")) else Decimal, w, errors)
            if x is not None:
                out[k] = x
    for n in NUM_COND:
        lo, hi = out.get(f"{n}_min"), out.get(f"{n}_max")
        if lo is not None and hi is not None and lo > hi:
            errors.append(f"{where}: {n}_min je väčšie ako {n}_max")
    return out


def _check_params(c, wh, rule, where, errors):
    out = {}
    for k, v in rule.items():
        if k in ("name", "when", "pick"):
            continue
        w = f"{where}.{k}"
        if k not in PARAMS:
            errors.append(f"{w}: neznámy parameter (povolené: {', '.join(sorted(PARAMS))})")
            continue
        typ = PARAMS[k][0]
        if typ in (int, Decimal):
            x = _num(v, typ, w, errors)
            if x is not None:
                if x <= 0 and k != "priority":
                    errors.append(f"{w}: musí byť kladné")
                elif k == "priority" and x > 100:
                    errors.append(f"{w}: priorita je 0–100")
                else:
                    out[k] = int(x) if typ is int else str(x)
        elif typ is str:
            x = _texts(v, w, errors)
            if isinstance(x, list):
                errors.append(f"{w}: očakávam jeden text")
            elif x is not None:
                out[k] = x
        elif k == "split_by":
            if v == "zone":
                out[k] = "zone"
            elif isinstance(v, dict) and set(v) == {"space_level"} and isinstance(v["space_level"], str):
                out[k] = {"space_level": v["space_level"].strip()}
            else:
                errors.append(f"{w}: 'zone' alebo {{space_level: názov}}")
        elif k == "sequence":
            vals = v if isinstance(v, list) else [v]
            bad = [x for x in vals if x not in SEQUENCE]
            if bad:
                errors.append(f"{w}: neznáme obmedzenie {bad} (povolené: {', '.join(SEQUENCE)})")
            else:
                out[k] = list(vals)
        elif k == "last_parts":
            x = _texts(v if isinstance(v, list) else [v], w, errors)
            if x is not None:
                out[k] = x
    return out


def _check_refs(c, wh, params, method, where, errors):
    """Odkazy pravidla na kmeňové dáta skladu a súvislosti parametrov."""
    if "grouping" in params:
        g = params["grouping"]
        if g not in GROUPING:
            errors.append(f"{where}.grouping: {g} (povolené: {', '.join(GROUPING)})")
        elif GROUPING.index(g) > GROUPING.index(setting(c, wh, "pick_grouping")):
            errors.append(f"{where}.grouping: {g} je viac, ako dovoľuje nastavenie skladu pick_grouping "
                          f"({setting(c, wh, 'pick_grouping')})")
    if "split_mode" in params and params["split_mode"] not in SPLIT_MODES:
        errors.append(f"{where}.split_mode: {params['split_mode']} (povolené: {', '.join(SPLIT_MODES)})")
    if "split_mode" in params and "split_by" not in params:
        errors.append(f"{where}.split_mode bez split_by")
    if params.get("split_mode") == "merge" and "merge_at" not in params:
        errors.append(f"{where}: súbežné delenie (merge) potrebuje miesto spojenia merge_at")
    if "merge_at" in params and params.get("split_mode") != "merge":
        errors.append(f"{where}.merge_at: iba pri split_mode merge")
    if method == "batch" and "sort_at" not in params:
        errors.append(f"{where}: batch potrebuje miesto triedenia sort_at")
    if "sort_at" in params and method != "batch":
        errors.append(f"{where}.sort_at: iba pri batch")
    if "slots" in params and method != "cluster":
        errors.append(f"{where}.slots: priehradky má iba cluster")
    if method == "batch" and params.get("grouping") == "parcel":
        errors.append(f"{where}: batch triedi do balíkov výdajok — spoločný balík zásielky (parcel) použi s cluster")
    if "last_parts" in params:
        if "split_by" not in params:
            errors.append(f"{where}.last_parts bez split_by")
        else:
            table = "zone" if params["split_by"] == "zone" else "space"
            unknown = set(params["last_parts"]) - _codes(c, table, wh, set(params["last_parts"]))
            if unknown:
                errors.append(f"{where}.last_parts: neznáme {'zóny' if table == 'zone' else 'celky'} "
                              f"{', '.join(sorted(unknown))}")
    locs = {params[k] for k in ("merge_at", "sort_at", "start", "end") if k in params}
    missing = locs - _codes(c, "location", wh, locs)
    if missing:
        errors.append(f"{where}: neznáme lokácie {', '.join(sorted(missing))}")
    if "wave" in params and not _codes(c, "wave_template", wh, {params["wave"]}):
        errors.append(f"{where}.wave: šablóna vlny {params['wave']} neexistuje")
    if "cart" in params and not c.scalar(f"SELECT COUNT(*) FROM {S}.cart_type WHERE code = %(c)s",
                                         {"c": params["cart"]}):
        errors.append(f"{where}.cart: typ vozíka {params['cart']} neexistuje")
    if "travel_mode" in params and not c.scalar(f"SELECT COUNT(*) FROM {S}.travel_mode WHERE code = %(c)s",
                                                {"c": params["travel_mode"]}):
        errors.append(f"{where}.travel_mode: spôsob presunu {params['travel_mode']} neexistuje")
    level = params.get("split_by", {}).get("space_level") if isinstance(params.get("split_by"), dict) else None
    if level and not c.scalar(f"SELECT COUNT(*) FROM {S}.space WHERE warehouse_id = %(w)s AND level_name = %(l)s",
                              {"w": wh, "l": level}):
        errors.append(f"{where}.split_by: úroveň celkov {level} v priestorovom modeli nie je")


def normalize(c, wh, rules):
    """Skontroluje sadu pravidiel; vráti [(name, conditions, method, params)] alebo DomainError so všetkými chybami."""
    errors = []
    if not isinstance(rules, list):
        raise DomainError("bad_rules", "Pravidlá musia byť zoznam", data={"errors": ["nie je zoznam"]})
    out = []
    for i, r in enumerate(rules, 1):
        where = f"pravidlo {i}"
        if not isinstance(r, dict):
            errors.append(f"{where}: musí byť objekt")
            continue
        name = str(r.get("name") or "").strip()
        if not name:
            errors.append(f"{where}: chýba name")
        elif len(name) > 100:
            errors.append(f"{where}: name má najviac 100 znakov")
        where = f"pravidlo {i} ({name})" if name else where
        method = r.get("pick", "discrete")
        if method not in METHODS:
            errors.append(f"{where}.pick: {method} (povolené: {', '.join(METHODS)})")
        cond = _check_conditions(c, wh, r.get("when") or {}, f"{where}.when", errors)
        params = _check_params(c, wh, r, where, errors)
        _check_refs(c, wh, params, method, where, errors)
        out.append((name, cond, method, params))
    defaults = [i for i, (_, cond, _, _) in enumerate(out, 1) if not cond]
    if defaults and defaults[0] != len(out):
        errors.append(f"pravidlo {defaults[0]} nemá podmienky (predvolené) — pravidlá za ním by sa nikdy nepoužili")
    if errors:
        raise DomainError("bad_rules", f"Pravidlá majú chyby ({len(errors)})", data={"errors": errors})
    return out


# ------------------------------------------------------------------ platné pravidlá a výber

def active(c, wh, at=None):
    """Platná sada pravidiel skladu v čase at (None = teraz), zoradená podľa seq."""
    at = at or db_now(c)
    rows = c.all(f"SELECT id, seq, name, conditions, method, params FROM {S}.pick_rule "
                 "WHERE warehouse_id = %(w)s AND valid_from <= %(t)s AND (valid_to IS NULL OR valid_to > %(t)s) "
                 "ORDER BY rule_set DESC, seq", {"w": wh, "t": at})
    if not rows:
        return []
    return [{**r, "conditions": _load(r.conditions), "params": _load(r.params)} for r in rows
            if r.id is not None]


def rule_by_id(c, rule_id):
    if rule_id is None:
        return dict(DEFAULT)
    r = c.one(f"SELECT id, seq, name, conditions, method, params FROM {S}.pick_rule WHERE id = %(i)s", {"i": rule_id})
    return {**r, "conditions": _load(r.conditions), "params": _load(r.params)}


def _in(v, want):
    return v in want if isinstance(want, list) else v == want


def matches(cond, f, now):
    for k, want in cond.items():
        if k in TEXT_COND:
            if f.get(TEXT_COND[k]) is None or not _in(str(f[TEXT_COND[k]]), want):
                return False
        elif k == "attrs":
            attrs = f.get("attrs") or {}
            for ak, av in want.items():
                if ak not in attrs or attrs[ak] is None or not _in(str(attrs[ak]), av):
                    return False
        elif k == "due_within_min":
            if f.get("due_at") is None or f["due_at"] > now + timedelta(minutes=int(want)):
                return False
        elif k in SET_COND:
            have = f["zones"] if k.startswith("zones") else f["spaces"]
            if k.endswith("_any") and not have & set(want):
                return False
            if k.endswith("_only") and (not have or not have <= set(want)):
                return False
        else:
            name, end = k.rsplit("_", 1)
            v = len(f[name]) if name in ("zones", "spaces") else f[name]
            if (end == "min" and v < D(want)) or (end == "max" and v > D(want)):
                return False
    return True


def choose(rules, f, now):
    for r in rules:
        if matches(r["conditions"], f, now):
            return r
    return dict(DEFAULT)


# ------------------------------------------------------------------ fakty o výdajke

def chunks(ids, n=900):
    ids = list(ids)
    for i in range(0, len(ids), n):
        yield ids[i:i + n]


def order_facts(c, order_ids):
    """Fakty pre podmienky pravidiel a kľúč zásielky: hlavička z ERP, súčty živých riadkov, zóny a celky rezervácií."""
    out, trees = {}, {}
    for part in chunks(sorted(set(order_ids))):
        p = {}
        ids = in_list("o", part, p)
        for r in c.all(f"""
SELECT o.id, o.warehouse_id, o.kind, o.customer_ref, o.ship_to, o.carrier_code, o.channel, o.attrs, o.priority,
       o.due_at, o.created_at, o.erp_doc_no
  FROM {S}.outbound_order o WHERE o.id IN ({ids})""", p):
            out[r.id] = {"id": r.id, "warehouse_id": r.warehouse_id, "kind": r.kind, "customer": r.customer_ref,
                         "ship_to": _load(r.ship_to) if r.ship_to is not None else None, "carrier": r.carrier_code,
                         "channel": r.channel, "attrs": _load(r.attrs) if r.attrs is not None else {},
                         "priority": r.priority, "due_at": r.due_at, "created_at": r.created_at,
                         "erp_doc_no": r.erp_doc_no, "lines": 0, "qty": Decimal(0), "volume": Decimal(0),
                         "weight": Decimal(0), "zones": set(), "spaces": set()}
        for r in c.all(f"""
SELECT l.order_id, COUNT(*) AS n, SUM(l.qty_ordered - l.qty_short) AS q,
       SUM((l.qty_ordered - l.qty_short) * COALESCE(i.volume_l, 0)) AS vol,
       SUM((l.qty_ordered - l.qty_short) * COALESCE(i.weight_kg, 0)) AS kg
  FROM {S}.outbound_line l JOIN {S}.item i ON i.id = l.item_id
 WHERE l.order_id IN ({ids}) AND l.status NOT IN ('cancelled', 'error')
 GROUP BY l.order_id""", p):
            f = out[r.order_id]
            f.update(lines=r.n, qty=D(r.q), volume=D(r.vol), weight=D(r.kg))
        for r in c.all(f"""
SELECT DISTINCT a.order_id, a.warehouse_id, z.code AS zone, le.space_id
  FROM {S}.allocation a
  JOIN {S}.stock s ON s.id = a.stock_id
  JOIN {S}.location_effective le ON le.id = s.location_id
  LEFT JOIN {S}.zone z ON z.id = le.zone_id
 WHERE a.order_id IN ({ids}) AND a.status = 'open'""", p):
            if r.zone is not None:
                out[r.order_id]["zones"].add(r.zone)
            if r.space_id is not None:
                tree = trees.get(r.warehouse_id) or trees.setdefault(r.warehouse_id, space_tree(c, r.warehouse_id))
                out[r.order_id]["spaces"] |= {tree[s]["code"] for s in ancestors(tree, r.space_id)}
    return out


def space_tree(c, wh):
    """Celky skladu {id: {code, parent_id, level_name}}."""
    return {r.id: dict(r) for r in c.all(f"SELECT id, code, parent_id, level_name FROM {S}.space "
                                         "WHERE warehouse_id = %(w)s", {"w": wh})}


def ancestors(tree, space_id):
    """Celok a všetky nadradené (od najmenšieho)."""
    out, seen = [], set()
    while space_id is not None and space_id not in seen:
        seen.add(space_id)
        out.append(space_id)
        space_id = tree[space_id]["parent_id"]
    return out


def group_key(f, fields, tz):
    """Kľúč zásielky z polí výdajky (pick_group_key). Chýbajúce pole = výdajka sa nezlučuje (vlastný kľúč)."""
    key = []
    for name in fields:
        if name == "ship_date":
            t = f["due_at"] or f["created_at"]
            v = t.astimezone(tz).date().isoformat() if t is not None else None
        elif name == "ship_to":
            v = json.dumps(f["ship_to"], sort_keys=True, ensure_ascii=False) if f["ship_to"] else None
        elif name.startswith("attrs."):
            v = (f["attrs"] or {}).get(name[6:])
        else:
            v = f.get(name)
        if v is None or v == "":
            return ("order", f["id"])
        key.append(str(v))
    return tuple(key)


GROUP_FIELDS = ("customer", "ship_to", "ship_date", "carrier", "channel", "kind")


def group_fields(c, wh):
    fields = [x.strip() for x in setting(c, wh, "pick_group_key").split(",") if x.strip()]
    return fields
