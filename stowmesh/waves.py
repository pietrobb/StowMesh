"""Vlny, jazdy a pravidlá vychystávania (docs/behaviour.md 3.5): nastavenia skladu, pravidlá, šablóny vĺn, uvoľnenie vlny,
stavba jaziel a ich pridelenie skladníkom.

Postup: výdajky v stave allocated čakajú v zásobníku. Vlna ich uvoľní naraz (ručne, v časoch šablóny, pri počte,
podľa odvozu prepravcu, alebo priebežne, keď si skladník pýta prácu). Pri uvoľnení sa pre každú výdajku vyberie
pravidlo (pickrules), výdajky sa zlúčia do zásielok (kľúč pick_group_key, úroveň zlučovania), zabalia do jaziel
podľa limitov (priehradky, riadky, objem, hmotnosť, čas), jazda sa podľa pravidla rozdelí po zónach alebo celkoch
priestorového modelu a jej úlohy sa zoradia podľa trasy (route). Úloha ostáva riadkom výdajky s pevným ID.

Zámky: výdajky -> riadky -> úlohy -> jazdy -> vlna (podľa id).
"""
import json
import logging
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from . import pickrules, route, shipments
from .core import (DBNOW, MEASURE_MAX, NOW, S, D, Ctx, DomainError, Retry, _history, in_list, insert, lock, lock_ids,
                   new_status, one, quantity, sets, set_status, setting, update)
from .pickrules import GROUPING, chunks, db_now
from .runs import LIVE, new_run

COMMANDS = ("set_setting", "set_pick_rules", "upsert_wave_template", "set_carrier_departures", "set_work_scope",
            "upsert_cart_type", "create_wave", "release_wave", "unrelease_wave", "cancel_wave", "wave_tick",
            "take_next_run", "assign_run", "leave_run", "start_run")
INTERNAL = ("tick_abandoned", "tick_template")     # časti plánovača (wave_tick), nie sú v API

log = logging.getLogger("stowmesh.waves")

_LIVE_SQL = "('open', 'assigned', 'in_progress')"


# ------------------------------------------------------------------ nastavenia skladu

def _int_range(lo, hi=None):
    def check(v):
        x = int(v)
        if x < lo or (hi is not None and x > hi):
            raise ValueError
        return str(x)
    return check


def _dec_pos(v):
    x = D(v)
    if not x.is_finite() or x <= 0:
        raise ValueError
    return format(x.normalize(), "f")


def _choice(*opts):
    def check(v):
        if v not in opts:
            raise ValueError
        return v
    return check


def _group_key(v):
    fields = [x.strip() for x in v.split(",") if x.strip()]
    if not fields or any(f not in pickrules.GROUP_FIELDS and not (f.startswith("attrs.") and len(f) > 6)
                         for f in fields):
        raise ValueError
    return ",".join(fields)


SETTINGS = {
    "pick_count_pct": _int_range(0, 100), "pick_count_cooldown_days": _int_range(0),
    "surplus_pct": _int_range(0), "surplus_qty": _int_range(0), "low_qty_confirm": _int_range(0),
    "tags_enabled": _choice("0", "1"), "signal_half_life_days": _int_range(1), "recount_daily": _int_range(0),
    "recount_min_score": _dec_pos, "later_limit": _int_range(1), "returns_unannounced": _choice("0", "1"),
    "return_damaged_hold": lambda v: v, "receipt_damaged_hold": lambda v: v, "issue_unannounced": _choice("0", "1"),
    "loan_days": _int_range(0, 3650),
    "pick_grouping": _choice(*GROUPING), "pick_group_key": _group_key,
    "pick_release": _choice("manual", "continuous"), "pick_assign": _choice("pull", "push"),
    "pick_abandon_min": _int_range(1), "route_start": lambda v: v, "route_end": lambda v: v,
    "pick_alloc": _choice("fifo", "distance"), "pick_alloc_days": _int_range(0), "pick_min_life_days": _int_range(0),
    "pick_stop_s": _dec_pos, "pick_speed_mps": _dec_pos,
}


def _put_setting(c, wh, name, value):
    p = {"w": wh, "n": name, "v": value}
    if not c.execute(f"UPDATE {S}.setting SET value = %(v)s WHERE warehouse_id = %(w)s AND name = %(n)s", p):
        c.execute(f"INSERT INTO {S}.setting (warehouse_id, name, value) VALUES (%(w)s, %(n)s, %(v)s)", p)


def set_setting(c, ctx, *, warehouse_id, name, value):
    """Nastavenie skladu (docs/behaviour.md 6, core.DEFAULTS). Hodnota sa overí podľa druhu nastavenia;
    zúženie pick_grouping pod úroveň, ktorú používajú platné pravidlá, sa odmietne."""
    if name not in SETTINGS:
        raise DomainError("bad_setting", f"Nastavenie {name} neexistuje alebo sa nemení týmto príkazom")
    one(c, f"SELECT id FROM {S}.warehouse WHERE id = %(w)s", {"w": warehouse_id}, f"Sklad {warehouse_id}")
    raw = "" if value is None else str(value).strip()
    try:
        v = SETTINGS[name](raw)
    except (ValueError, ArithmeticError):
        raise DomainError("bad_setting", f"Nastavenie {name}: neplatná hodnota {raw!r}") from None
    if name in ("route_start", "route_end", "return_damaged_hold", "receipt_damaged_hold") and v:
        table, col = ("hold_code", "code") if name.endswith("_damaged_hold") else ("location", "code")
        extra = "" if table == "hold_code" else " AND warehouse_id = %(w)s"
        if not c.scalar(f"SELECT COUNT(*) FROM {S}.{table} WHERE {col} = %(v)s{extra}", {"v": v, "w": warehouse_id}):
            raise DomainError("bad_setting", f"Nastavenie {name}: {v} neexistuje")
    if name == "pick_grouping":
        for r in pickrules.active(c, warehouse_id):
            g = r["params"].get("grouping")
            if g and GROUPING.index(g) > GROUPING.index(v):
                raise DomainError("bad_setting", f"Pravidlo {r['name']} zlučuje na úrovni {g} — najprv ho zmeň")
    _put_setting(c, warehouse_id, name, v)
    return {"warehouse_id": warehouse_id, "name": name, "value": v}


# ------------------------------------------------------------------ pravidlá, šablóny, rozsah práce

def set_pick_rules(c, ctx, *, warehouse_id, rules, reason, valid_from=None):
    """Nová sada pravidiel vychystávania (docs/behaviour.md 3.5) — celá naraz. Platí od valid_from (predvolene hneď);
    doterajšia sada platí do valid_from. Jazdy, ktoré už vznikli, dobehnú podľa svojich pravidiel."""
    if not reason or not str(reason).strip():
        raise DomainError("reason_required", "Zmena pravidiel vyžaduje dôvod")
    one(c, f"SELECT id FROM {S}.warehouse WHERE id = %(w)s", {"w": warehouse_id}, f"Sklad {warehouse_id}")
    norm = pickrules.normalize(c, warehouse_id, rules)
    now = db_now(c)
    vf = valid_from or now
    if vf < now - timedelta(minutes=5):
        raise DomainError("bad_rules", "Pravidlá nemôžu platiť spätne", data={"errors": ["valid_from je v minulosti"]})
    p = {"w": warehouse_id, "t": vf}
    rs = c.scalar(f"SELECT COALESCE(MAX(rule_set), 0) + 1 FROM {S}.pick_rule WHERE warehouse_id = %(w)s", p)
    c.execute(f"UPDATE {S}.pick_rule SET valid_to = CASE WHEN valid_from > %(t)s THEN valid_from ELSE %(t)s END "
              "WHERE warehouse_id = %(w)s AND (valid_to IS NULL OR valid_to > %(t)s)", p)
    for seq, (name, cond, method, params) in enumerate(norm, 1):
        insert(c, "pick_rule", dict(warehouse_id=warehouse_id, rule_set=rs, seq=seq, name=name,
                                    conditions=json.dumps(cond, sort_keys=True, ensure_ascii=False),
                                    method=method, params=json.dumps(params, sort_keys=True, ensure_ascii=False),
                                    valid_from=vf, reason=str(reason).strip()[:500], created_by=ctx.user_id))
    return {"warehouse_id": warehouse_id, "rule_set": rs, "rules": len(norm), "valid_from": vf}


def _times(v):
    out = []
    for t in str(v).split(","):
        t = t.strip()
        if len(t) != 5 or t[2] != ":" or not (t[:2] + t[3:]).isdigit() or int(t[:2]) > 23 or int(t[3:]) > 59:
            raise DomainError("bad_template", f"Čas {t!r} nie je HH:MM")
        out.append(t)
    return sorted(set(out))


def _days(v):
    if v is None or str(v).strip() == "":
        return None
    d = "".join(sorted(set(str(v).strip())))
    if not d or any(ch not in "1234567" for ch in d):
        raise DomainError("bad_template", "Dni sú číslice 1 (pondelok) až 7 (nedeľa)")
    return d


def upsert_wave_template(c, ctx, *, warehouse_id, code, name, release_mode, times=None, days=None, min_orders=None,
                         max_wait_min=None, lead_min=None, carrier_code=None, is_active=True):
    """Šablóna vlny (docs/behaviour.md 3.5): manual, scheduled (times „HH:MM,…“), count (min_orders a/alebo
    max_wait_min), continuous (jazda pri „Ďalšia práca“), carrier (čas odoslania z dokladu, inak odvozy prepravcu
    carrier_code — mínus lead_min)."""
    code = str(code).strip()
    if not code or len(code) > 20:
        raise DomainError("bad_template", "Kód šablóny má 1–20 znakov")
    if release_mode not in ("manual", "scheduled", "count", "continuous", "carrier"):
        raise DomainError("bad_template", f"Neznámy spôsob uvoľnenia {release_mode}")
    tm = ",".join(_times(times)) if times else None
    if release_mode == "scheduled" and not tm:
        raise DomainError("bad_template", "Uvoľnenie v čase potrebuje times")
    if release_mode == "count" and not (min_orders or max_wait_min):
        raise DomainError("bad_template", "Uvoľnenie pri počte potrebuje min_orders alebo max_wait_min")
    if release_mode == "carrier" and not carrier_code:
        raise DomainError("bad_template", "Uvoľnenie podľa odvozu potrebuje carrier_code")
    vals = dict(name=str(name).strip(), release_mode=release_mode, times=tm, days=_days(days),
                min_orders=min_orders, max_wait_min=max_wait_min, lead_min=lead_min, carrier_code=carrier_code,
                is_active=bool(is_active))
    tid = c.scalar(f"SELECT id FROM {S}.wave_template WHERE warehouse_id = %(w)s AND code = %(c)s",
                   {"w": warehouse_id, "c": code})
    if tid is None:
        tid = insert(c, "wave_template", dict(warehouse_id=warehouse_id, code=code, **vals))
    else:
        update(c, "wave_template", tid, vals)
    return {"template_id": tid, "code": code}


def set_carrier_departures(c, ctx, *, warehouse_id, carrier_code, times, days=None, lead_min=60):
    """Plán odvozov prepravcu (docs/behaviour.md 3.5): nahradí jeho doterajšie časy. Použije sa pre výdajky bez
    času odoslania z ERP (due_at) a pre šablóny vĺn podľa odvozu."""
    carrier_code = str(carrier_code).strip()
    if not carrier_code:
        raise DomainError("bad_template", "Chýba prepravca")
    c.execute(f"DELETE FROM {S}.carrier_departure WHERE warehouse_id = %(w)s AND carrier_code = %(c)s",
              {"w": warehouse_id, "c": carrier_code})
    tm = _times(times) if times else []
    for t in tm:
        insert(c, "carrier_departure", dict(warehouse_id=warehouse_id, carrier_code=carrier_code, days=_days(days),
                                            depart_time=t, lead_min=int(lead_min)), returning=False)
    return {"carrier_code": carrier_code, "departures": tm}


def set_work_scope(c, ctx, *, user_id, warehouse_id, zone_codes=None, space_codes=None):
    """Kde smie skladník brať jazdy (zóny, celky priestorového modelu); prázdne = všade."""
    one(c, f"SELECT id FROM {S}.app_user WHERE id = %(u)s", {"u": user_id}, f"Používateľ {user_id}")
    c.execute(f"DELETE FROM {S}.work_scope WHERE user_id = %(u)s AND warehouse_id = %(w)s",
              {"u": user_id, "w": warehouse_id})
    for col, table, codes in (("zone_id", "zone", zone_codes or []), ("space_id", "space", space_codes or [])):
        for code in codes:
            rid = c.scalar(f"SELECT id FROM {S}.{table} WHERE warehouse_id = %(w)s AND code = %(c)s",
                           {"w": warehouse_id, "c": code})
            if rid is None:
                raise DomainError("not_found", f"{'Zóna' if table == 'zone' else 'Celok'} {code} neexistuje")
            insert(c, "work_scope", {"user_id": user_id, "warehouse_id": warehouse_id, col: rid})
    return {"user_id": user_id, "zones": list(zone_codes or []), "spaces": list(space_codes or [])}


def upsert_cart_type(c, ctx, *, code, name, slots, max_volume_l=None, max_weight_kg=None, travel_mode=None):
    """Typ vozíka (docs/behaviour.md 3.5): počet priehradok, limity objemu a hmotnosti, spôsob presunu."""
    code = str(code).strip()
    if not code:
        raise DomainError("bad_cart", "Chýba kód typu vozíka")
    if travel_mode and not c.scalar(f"SELECT COUNT(*) FROM {S}.travel_mode WHERE code = %(m)s", {"m": travel_mode}):
        raise DomainError("not_found", f"Spôsob presunu {travel_mode} neexistuje")
    vals = dict(name=str(name).strip(), slots=int(slots), travel_mode=travel_mode,
                **{k: None if v is None else quantity(v, maximum=MEASURE_MAX, what=k)
                   for k, v in (("max_volume_l", max_volume_l), ("max_weight_kg", max_weight_kg))})
    if c.scalar(f"SELECT COUNT(*) FROM {S}.cart_type WHERE code = %(c)s", {"c": code}):
        p = {"c": code}
        c.execute(f"UPDATE {S}.cart_type SET {sets(c, vals, p)} WHERE code = %(c)s", p)
    else:
        insert(c, "cart_type", dict(code=code, **vals), returning=False)
    return {"code": code}


# ------------------------------------------------------------------ stavba jaziel

def _tasks(c, order_ids):
    """Živé úlohy vychystania výdajok s miestami ich otvorených rezervácií."""
    out = {}
    for part in chunks(order_ids):
        p = {}
        for r in c.all(f"""
SELECT t.id AS task_id, t.outbound_order_id AS order_id, t.item_id, le.effective_id AS place_id,
       le.walk_seq, le.effective_code AS place_code, le.zone_id, le.space_id,
       a.qty - a.picked_qty - a.short_qty AS qty, i.weight_kg, i.volume_l, i.fragile
  FROM {S}.task t
  JOIN {S}.allocation a ON a.task_id = t.id AND a.status = 'open'
  JOIN {S}.stock s ON s.id = a.stock_id
  JOIN {S}.location_effective le ON le.id = s.location_id
  JOIN {S}.item i ON i.id = t.item_id
 WHERE t.outbound_order_id IN ({in_list('o', part, p)}) AND t.kind = 'pick' AND t.status IN {_LIVE_SQL}
 ORDER BY t.id, CASE WHEN le.walk_seq IS NULL THEN 1 ELSE 0 END, le.walk_seq, le.effective_code, a.id""", p):
            t = out.get(r.task_id)
            if t is None:
                t = out[r.task_id] = {"task_id": r.task_id, "order_id": r.order_id, "item_id": r.item_id,
                                      "places": [], "zone_id": r.zone_id, "space_id": r.space_id,
                                      "walk_seq": r.walk_seq, "qty": Decimal(0), "weight": Decimal(0),
                                      "volume": Decimal(0), "item_kg": D(r.weight_kg or 0),
                                      "fragile": bool(r.fragile)}
            if r.place_id not in t["places"]:
                t["places"].append(r.place_id)
            t["qty"] += r.qty
            t["weight"] += r.qty * D(r.weight_kg or 0)
            t["volume"] += r.qty * D(r.volume_l or 0)
    return out


def _part_key(c, wh, task, split_by, m):
    """Celok, do ktorého úloha patrí pri delení jazdy (zóna alebo celok zadanej úrovne)."""
    if split_by == "zone":
        return ("zone", task["zone_id"])
    level = split_by["space_level"]
    sid = m.at_level(task["space_id"], level) if (m is not None and task["space_id"] in m.spaces) else None
    return ("space", sid)


def _last_parts(c, wh, split_by, codes):
    """Id celkov / zón z last_parts pravidla (časti, ktoré idú posledné)."""
    if not split_by or not codes:
        return set()
    p = {"w": wh}
    table = "zone" if split_by == "zone" else "space"
    return set(c.column(f"SELECT id FROM {S}.{table} WHERE warehouse_id = %(w)s "
                        f"AND code IN ({in_list('k', sorted(codes), p)})", p))


def _limits(c, rule, method):
    p = rule["params"]
    cart = c.one(f"SELECT * FROM {S}.cart_type WHERE code = %(c)s", {"c": p["cart"]}) if p.get("cart") else None
    slots = p.get("slots") or (cart.slots if cart else None)
    lim = {"slots": slots,
           "orders": p.get("max_orders") or (slots if method == "cluster" else None),
           "lines": p.get("max_lines"),
           "volume": D(p["max_volume_l"]) if p.get("max_volume_l") else (D(cart.max_volume_l) if cart and
                                                                         cart.max_volume_l else None),
           "weight": D(p["max_weight_kg"]) if p.get("max_weight_kg") else (D(cart.max_weight_kg) if cart and
                                                                           cart.max_weight_kg else None),
           "seconds": float(D(p["max_minutes"]) * 60) if p.get("max_minutes") else None,
           "cart": cart}
    if method == "cluster" and not lim["orders"]:
        lim["orders"] = 1
    if method == "batch" and not lim["orders"]:
        lim["orders"] = 20
    return lim


def _units(c, wh, orders, facts, rule):
    """Zásielky (výdajky s rovnakým kľúčom) pri zlučovaní pick a vyššom, inak každá výdajka zvlášť."""
    grouping = rule["params"].get("grouping", "none")
    if GROUPING.index(grouping) > GROUPING.index(setting(c, wh, "pick_grouping")):
        grouping = setting(c, wh, "pick_grouping")          # nastavenie skladu medzitým zúžili
    if grouping == "none":
        return [[o] for o in orders], grouping
    fields = pickrules.group_fields(c, wh)
    tz = ZoneInfo(c.scalar(f"SELECT time_zone FROM {S}.warehouse WHERE id = %(w)s", {"w": wh}))
    units = {}
    for o in orders:
        units.setdefault(pickrules.group_key(facts[o], fields, tz), []).append(o)
    return list(units.values()), grouping


def _shipments(c, ctx, wh, units, grouping, facts):
    """Zásielky uvoľnených výdajok (docs/behaviour.md 3.5); pri none výdajka zásielku nemá."""
    if grouping == "none":
        rows = [(None, u, None) for u in units]
    else:
        fields = pickrules.group_fields(c, wh)
        tz = ZoneInfo(c.scalar(f"SELECT time_zone FROM {S}.warehouse WHERE id = %(w)s", {"w": wh}))
        rows = [(pickrules.group_key(facts[u[0]], fields, tz), u, facts[u[0]].get("carrier")) for u in units]
    shipments.assign(c, ctx, wh, grouping, rows)


def _pack(c, wh, units, tasks_by_order, facts, rule, method, lim):
    """Výdajky (zásielky) do jaziel podľa limitov. Poradie: priorita, termín, poloha na trase; pri cluster a batch
    sa do rozbehnutej jazdy pridá zásielka, ktorá ju predĺži najmenej (odhad route.estimate)."""
    def info(unit):
        ts = [t for o in unit for t in tasks_by_order.get(o, [])]
        places = [pl for t in ts for pl in t["places"]]
        pr = max(facts[o]["priority"] for o in unit)
        due = min((facts[o]["due_at"] for o in unit if facts[o]["due_at"] is not None), default=None)
        ws = min((t["walk_seq"] for t in ts if t["walk_seq"] is not None), default=None)
        return {"orders": unit, "tasks": ts, "places": places, "priority": pr, "due": due,
                "walk": ws, "lines": len(ts), "volume": sum((t["volume"] for t in ts), Decimal(0)),
                "weight": sum((t["weight"] for t in ts), Decimal(0)),
                "slots": 1 if rule["_grouping"] == "parcel" else len(unit)}
    items = [info(u) for u in units]
    items.sort(key=lambda u: (-u["priority"], u["due"] is None, u["due"].timestamp() if u["due"] else 0,
                              u["walk"] is None, u["walk"] or 0, min(u["orders"])))
    if method == "discrete":
        return [[u] for u in items]
    packs, cur = [], None

    def fits(pack, u):
        n = sum(x["slots"] for x in pack) + u["slots"]
        if lim["orders"] and n > lim["orders"]:
            return False
        for k in ("lines", "volume", "weight"):
            if lim[k] is not None and sum(x[k] for x in pack) + u[k] > lim[k]:
                return False
        if lim["seconds"] is not None:
            places = [pl for x in pack for pl in x["places"]] + u["places"]
            if route.estimate(c, wh, places, rule["params"].get("travel_mode")) > lim["seconds"]:
                return False
        return True

    rest = list(items)
    while rest:
        cur = [rest.pop(0)]
        while rest:
            cands = [u for u in rest if fits(cur, u)]
            if not cands:
                break
            if len(cands) > 1 and route.model(c, wh) is not None:
                base = [pl for x in cur for pl in x["places"]]
                top = cands[:20]                        # najdôležitejšie zásielky; z nich tá s najmenšou zachádzkou
                best = min(top, key=lambda u: (route.estimate(c, wh, base + u["places"],
                                                              rule["params"].get("travel_mode")), top.index(u)))
            else:
                best = cands[0]
            cur.append(best)
            rest.remove(best)
        packs.append(cur)
    return packs


def _location_id(c, wh, code):
    if not code:
        return None
    return c.scalar(f"SELECT id FROM {S}.location WHERE warehouse_id = %(w)s AND code = %(c)s",
                    {"w": wh, "c": code})


def _order_tasks(c, wh, tasks, params, start_id=None):
    """Úlohy jazdy v poradí trasy; vráti (úlohy, sekundy, metre). start_id = miesto, kde skladník práve stojí."""
    places = [pl for t in tasks for pl in t["places"]]
    classes = {}
    seqc = params.get("sequence") or []
    heavy_kg = D(params.get("heavy_kg", 15))
    for t in tasks:
        k = 1
        if "heavy_first" in seqc and t["item_kg"] >= heavy_kg:
            k = 0
        if "fragile_last" in seqc and t["fragile"]:
            k = 2
        for pl in t["places"]:
            classes[pl] = min(classes.get(pl, k), k)
    start = start_id or _location_id(c, wh, params.get("start") or setting(c, wh, "route_start"))
    end = _location_id(c, wh, params.get("end") or setting(c, wh, "route_end"))
    order, sec, meters = route.sequence(c, wh, places, start=start, end=end,
                                        travel_mode=params.get("travel_mode"),
                                        classes=classes if seqc else None, no_return="no_return" in seqc)
    pos = {pl: i for i, pl in enumerate(order)}
    ordered = sorted(tasks, key=lambda t: (min(pos[pl] for pl in t["places"]), t["task_id"]))
    if sec is None:
        sec = float(len(set(places))) * float(setting(c, wh, "pick_stop_s"))
    return ordered, sec, meters


def resequence_run(c, run_id, from_location_id=None):
    """Nové poradie zvyšných zastávok jazdy od miesta, kde skladník stojí (po „Neskôr“ a po preplánovaní,
    docs/behaviour.md 3.5). Trasa sa vypočíta znova pre živé úlohy bez later_at; odložené idú na koniec v poradí
    odloženia. Vráti [task_id] v novom poradí."""
    run = c.one(f"SELECT id, warehouse_id, rule_id, travel_mode FROM {S}.pick_run WHERE id = %(r)s", {"r": run_id})
    if run is None:
        return []
    rows = c.all(f"SELECT id, outbound_order_id, later_at, stop_seq FROM {S}.task "
                 f"WHERE pick_run_id = %(r)s AND status IN {_LIVE_SQL} ORDER BY id", {"r": run_id})
    live = _tasks(c, sorted({r.outbound_order_id for r in rows})) if rows else {}
    now = [live[r.id] for r in rows if r.later_at is None and r.id in live]
    rest = sorted((r for r in rows if r.later_at is not None or r.id not in live),
                  key=lambda r: (r.later_at is None, r.later_at or 0, r.stop_seq or 0, r.id))
    params = dict(pickrules.rule_by_id(c, run.rule_id)["params"])
    if run.travel_mode:
        params["travel_mode"] = run.travel_mode
    ordered = _order_tasks(c, run.warehouse_id, now, params, start_id=from_location_id)[0] if now else []
    order = [t["task_id"] for t in ordered] + [r.id for r in rest]
    old = {r.id: r.stop_seq for r in rows}
    for i, tid in enumerate(order, 1):
        if old[tid] != i:
            c.execute(f"UPDATE {S}.task SET stop_seq = %(s)s WHERE id = %(t)s", {"s": i, "t": tid})
    return order


def build_runs(c, ctx, wave, orders):
    """Jazdy pre uvoľnené výdajky vlny (zamknuté výdajky aj riadky). Vráti [run_id]."""
    wh = wave.warehouse_id
    ids = [o.id for o in orders]
    facts = pickrules.order_facts(c, ids)
    rules = pickrules.active(c, wh)
    now = db_now(c)
    tasks = _tasks(c, ids)
    by_order = {}
    for t in sorted(tasks.values(), key=lambda t: t["task_id"]):
        by_order.setdefault(t["order_id"], []).append(t)
    groups = {}
    for oid in sorted(ids):
        r = pickrules.choose(rules, facts[oid], now)
        groups.setdefault(r["id"], (r, []))[1].append(oid)
    m = route.model(c, wh)
    created = []
    for rid in sorted(groups, key=lambda x: (x is None, x or 0)):
        rule, oids = groups[rid]
        method = rule["method"]
        params = rule["params"]
        units, grouping = _units(c, wh, oids, facts, rule)
        _shipments(c, ctx, wh, units, grouping, facts)
        rule = {**rule, "_grouping": grouping}
        lim = _limits(c, rule, method)
        for pack in _pack(c, wh, units, by_order, facts, rule, method, lim):
            created += _make_runs(c, ctx, wave, rule, method, params, pack, lim, m)
    return created


def _make_runs(c, ctx, wave, rule, method, params, pack, lim, m):
    wh = wave.warehouse_id
    slot_of, slot = {}, 0
    for u in pack:
        if rule["_grouping"] == "parcel":
            slot += 1
            for o in u["orders"]:
                slot_of[o] = slot
        else:
            for o in sorted(u["orders"]):
                slot += 1
                slot_of[o] = slot
    tasks = [t for u in pack for t in u["tasks"]]
    split_by = params.get("split_by")
    parts = {}
    for t in tasks:
        key = _part_key(c, wh, t, split_by, m) if split_by else ("all", None)
        parts.setdefault(key, []).append(t)
    pr = params.get("priority")
    priority = pr if pr is not None else max(u["priority"] for u in pack)
    due = min((u["due"] for u in pack if u["due"] is not None), default=None)
    merge = _location_id(c, wh, params.get("merge_at"))
    sort_at = _location_id(c, wh, params.get("sort_at"))
    ordered_parts = []
    for key, ts in parts.items():
        ts2, sec, meters = _order_tasks(c, wh, ts, params)
        ordered_parts.append((key, ts2, sec, meters))
    last = _last_parts(c, wh, split_by, params.get("last_parts"))
    # poradie častí: podľa trasy (prvá zastávka), časti bez celku nakoniec; last_parts (napr. mrazené) úplne na konci
    ordered_parts.sort(key=lambda p: (p[0][1] in last, p[0][1] is None, min((t["walk_seq"] or 0) for t in p[1]),
                                      p[0][1] or 0))
    merge_mode = params.get("split_mode", "pass") == "merge"
    out, prev = [], None
    for no, (key, ts, sec, meters) in enumerate(ordered_parts, 1):
        vals = dict(warehouse_id=wh, wave_id=wave.id, rule_id=rule["id"], method=method,
                    slots=max(slot_of.values()), priority=priority, due_at=due, planned_s=round(sec, 1),
                    planned_m=meters, travel_mode=params.get("travel_mode"),
                    cart_type_code=lim["cart"].code if lim["cart"] else None,
                    sort_location_id=sort_at, merge_location_id=merge)
        if split_by:
            vals["part_no"] = no
            if key[0] == "zone":
                vals["zone_id"] = key[1]
            elif key[0] == "space":
                vals["space_id"] = key[1]
            if prev is not None and (not merge_mode or key[1] in last):
                vals["after_run_id"] = prev       # pri merge čaká posledná časť na odovzdanie ostatných (take_next_run)
        rid = new_run(c, ctx, **vals)
        for i, t in enumerate(ts, 1):
            c.execute(f"UPDATE {S}.task SET pick_run_id = %(r)s, stop_seq = %(s)s, slot_no = %(n)s WHERE id = %(t)s",
                      {"r": rid, "s": i, "n": slot_of[t["order_id"]], "t": t["task_id"]})
        out.append(rid)
        prev = rid
    return out


def preview(c, wh, *, template_code=None, rules=None):
    """Náhľad bez zápisu (docs/behaviour.md 3.5): ako by platné alebo zadané pravidlá rozdelili zásobník do jaziel —
    počet jaziel, výdajok, riadkov, čas a metre trasy (rovnaké poradie zastávok ako pri stavbe jazdy).
    template_code obmedzí zásobník na výdajky tej šablóny. Pri zadaných pravidlách pribudne porovnanie
    s platnými: current (súhrn platných) a diff (zadané − platné)."""
    now = db_now(c)
    ids = c.column(f"SELECT id FROM {S}.outbound_order WHERE warehouse_id = %(w)s AND status = 'allocated' "
                   "AND wave_id IS NULL ORDER BY id", {"w": wh})
    facts = pickrules.order_facts(c, ids) if ids else {}
    m = route.model(c, wh)
    active = pickrules.active(c, wh)
    if rules is None:
        return {"warehouse_id": wh, **_preview_plan(c, wh, active, ids, facts, now, template_code, m)}
    rule_list = [{"id": -i, "seq": i, "name": n, "conditions": cond, "method": meth, "params": prm}
                 for i, (n, cond, meth, prm) in enumerate(pickrules.normalize(c, wh, rules), 1)]
    new = _preview_plan(c, wh, rule_list, ids, facts, now, template_code, m)
    cur = _preview_plan(c, wh, active, ids, facts, now, template_code, m)
    cur = {k: cur[k] for k in ("orders", "total_s", "total_m")} | {"runs": len(cur["runs"])}
    diff = {"runs": len(new["runs"]) - cur["runs"], "s": round(new["total_s"] - cur["total_s"], 1),
            "m": None if new["total_m"] is None or cur["total_m"] is None else round(new["total_m"] - cur["total_m"], 1)}
    return {"warehouse_id": wh, **new, "current": cur, "diff": diff}


def _preview_plan(c, wh, rule_list, ids, facts, now, template_code, m):
    if template_code:
        ids = [o for o in ids if pickrules.choose(rule_list, facts[o], now)["params"].get("wave") == template_code]
    tasks = _tasks(c, ids) if ids else {}
    by_order = {}
    for t in sorted(tasks.values(), key=lambda t: t["task_id"]):
        by_order.setdefault(t["order_id"], []).append(t)
    out = [{k: v for k, v in r.items() if k not in ("priority", "due_at")}
           for r in plan(c, wh, rule_list, ids, facts, now, by_order, m)]
    total_m = None if any(x["estimated_m"] is None for x in out) else round(sum(x["estimated_m"] for x in out), 1)
    return {"orders": len(ids), "runs": out, "total_s": round(sum(x["estimated_s"] for x in out), 1),
            "total_m": total_m if out else (None if m is None else 0.0)}


def plan(c, wh, rule_list, ids, facts, now, by_order, m):
    """Jazdy bez zápisu (náhľad, simulácia picksim): pravidlá → zásielky → jazdy podľa limitov → časti a poradie
    trasy, rovnako ako build_runs. by_order = {výdajka: [úlohy v tvare _tasks]}. Vráti zoznam jaziel."""
    groups = {}
    for oid in ids:
        r = pickrules.choose(rule_list, facts[oid], now)
        groups.setdefault(r["id"], (r, []))[1].append(oid)
    out = []
    for rid in sorted(groups, key=lambda x: (x is None, x or 0)):
        rule, oids = groups[rid]
        units, grouping = _units(c, wh, oids, facts, rule)
        rr = {**rule, "_grouping": grouping}
        lim = _limits(c, rr, rule["method"])
        split_by = rule["params"].get("split_by")
        for pack in _pack(c, wh, units, by_order, facts, rr, rule["method"], lim):
            ts = [t for u in pack for t in u["tasks"]]
            parts = {}
            for t in ts:
                parts.setdefault(_part_key(c, wh, t, split_by, m) if split_by else None, []).append(t)
            sec = meters = 0.0
            for pts in parts.values():
                _, s, mm = _order_tasks(c, wh, pts, rule["params"])
                sec += s
                meters = None if mm is None or meters is None else meters + mm
            pr = rule["params"].get("priority")
            out.append({"rule": rule["name"], "method": rule["method"], "wave": rule["params"].get("wave"),
                        "orders": sorted(o for u in pack for o in u["orders"]), "lines": len(ts),
                        "parts": len(parts), "estimated_s": round(sec, 1),
                        "estimated_m": None if meters is None else round(meters, 1),
                        "priority": pr if pr is not None else max(u["priority"] for u in pack),
                        "due_at": min((u["due"] for u in pack if u["due"] is not None), default=None)})
    return out


# ------------------------------------------------------------------ vlny

def _pool(c, wh, template=None, rules=None, now=None):
    """Výdajky v zásobníku (allocated, bez vlny), ktoré pravidlá posielajú do šablóny (None = bez šablóny)."""
    ids = c.column(f"SELECT id FROM {S}.outbound_order WHERE warehouse_id = %(w)s AND status = 'allocated' "
                   "AND wave_id IS NULL ORDER BY id", {"w": wh})
    if not ids:
        return [], {}
    facts = pickrules.order_facts(c, ids)
    rules = pickrules.active(c, wh) if rules is None else rules
    now = now or db_now(c)
    code = template.code if template is not None else None
    out = [o for o in ids if pickrules.choose(rules, facts[o], now)["params"].get("wave") == code]
    return out, facts


def _new_wave(c, ctx, wh, order_ids, *, template=None, mode="manual", cutoff=None, pool=False):
    """pool=True: výdajky boli vybrané zo zásobníka bez zámku — keď sa niektorá medzitým zmenila (vzal ju iný
    skladník, zrušili ju), transakcia sa zopakuje s novým zásobníkom (M10), nie chyba."""
    orders = lock_ids(c, "outbound_order", order_ids)
    bad = [o.erp_doc_no for o in orders.values() if o.warehouse_id != wh or o.status != "allocated"
           or o.wave_id is not None]
    if pool and (bad or len(orders) != len(set(order_ids))):
        raise Retry()
    if bad or len(orders) != len(set(order_ids)):
        raise DomainError("bad_state", "Do vlny patria iba rezervované výdajky skladu bez inej vlny: "
                          + ", ".join(sorted(bad)) if bad else "Niektorá výdajka neexistuje")
    wid = insert(c, "wave", dict(warehouse_id=wh, template_id=template.id if template is not None else None,
                                 release_mode=mode, created_by=ctx.user_id, cutoff_at=cutoff))
    new_status(c, ctx, "wave", wid, "open")
    for part in chunks(sorted(orders)):
        p = {"w": wid}
        c.execute(f"UPDATE {S}.outbound_order SET wave_id = %(w)s WHERE id IN ({in_list('o', part, p)})", p)
    return wid, orders


def _release(c, ctx, wave_id, orders):
    """Uvoľní otvorenú vlnu (výdajky zamknuté volajúcim): výdajky released, jazdy, vlna released."""
    ok = [o for o in sorted(orders.values(), key=lambda o: o.id) if o.status == "allocated"]
    for o in orders.values():
        if o.status != "allocated":
            c.execute(f"UPDATE {S}.outbound_order SET wave_id = NULL WHERE id = %(o)s", {"o": o.id})
    if not ok:
        raise DomainError("empty_wave", "Vo vlne nie je žiadna rezervovaná výdajka")
    lines = []
    for part in chunks([o.id for o in ok]):
        p = {}
        lines += c.column(f"SELECT id FROM {S}.outbound_line WHERE order_id IN ({in_list('o', part, p)})", p)
    lock_ids(c, "outbound_line", lines)
    w = lock(c, "wave", wave_id, "Vlna")
    if w.status != "open":
        raise DomainError("bad_state", f"Vlna {w.wave_no} je {w.status}")
    for o in ok:
        set_status(c, ctx, "outbound_order", o.id, "allocated", "released")
    created = build_runs(c, ctx, w, ok)
    set_status(c, ctx, "wave", w.id, "open", "released", extra={"released_at": DBNOW, "released_by": ctx.user_id})
    return {"wave_id": w.id, "wave_no": w.wave_no, "status": "released", "orders": [o.id for o in ok],
            "skipped": sorted(o.id for o in orders.values() if o.status != "allocated"), "runs": created}


def release_orders(c, ctx, wh, order_ids, *, template=None, mode="manual", cutoff=None, pool=False):
    wid, orders = _new_wave(c, ctx, wh, order_ids, template=template, mode=mode, cutoff=cutoff, pool=pool)
    return _release(c, ctx, wid, orders)


def _template(c, wh, code):
    t = c.one(f"SELECT * FROM {S}.wave_template WHERE warehouse_id = %(w)s AND code = %(c)s", {"w": wh, "c": code})
    if t is None:
        raise DomainError("not_found", f"Šablóna vlny {code} neexistuje")
    return t


def create_wave(c, ctx, *, warehouse_id, order_ids=None, template_code=None, release=False):
    """Vlna z vybraných výdajok, alebo zo všetkých výdajok zásobníka, ktoré pravidlá posielajú do šablóny.
    release=True ju hneď uvoľní."""
    tpl = _template(c, warehouse_id, template_code) if template_code else None
    from_pool = order_ids is None
    if from_pool:
        if tpl is None:
            raise DomainError("bad_wave", "Zadaj výdajky alebo šablónu vlny")
        order_ids, _ = _pool(c, warehouse_id, tpl)
    if not order_ids:
        raise DomainError("empty_wave", "Žiadna výdajka na vlnu")
    wid, orders = _new_wave(c, ctx, warehouse_id, order_ids, template=tpl, mode="manual", pool=from_pool)
    if release:
        return _release(c, ctx, wid, orders)
    return {"wave_id": wid, "status": "open", "orders": sorted(orders)}


def _wave_orders(c, wave_id):
    one(c, f"SELECT id FROM {S}.wave WHERE id = %(w)s", {"w": wave_id}, f"Vlna {wave_id}")
    return lock_ids(c, "outbound_order", c.column(f"SELECT id FROM {S}.outbound_order WHERE wave_id = %(w)s",
                                                  {"w": wave_id}))


def release_wave(c, ctx, *, wave_id):
    """Uvoľní otvorenú vlnu: rezervované výdajky idú do práce, ostatné z vlny vypadnú (skipped)."""
    return _release(c, ctx, wave_id, _wave_orders(c, wave_id))


def unrelease_wave(c, ctx, *, wave_id):
    """Vráti uvoľnenú vlnu, kým z nej nikto nič nevychystal: jazdy sa zrušia, výdajky sú znova rezervované."""
    orders = _wave_orders(c, wave_id)
    lines = []
    for part in chunks(sorted(orders)):
        p = {}
        lines += c.column(f"SELECT id FROM {S}.outbound_line WHERE order_id IN ({in_list('o', part, p)})", p)
    lock_ids(c, "outbound_line", lines)
    w = lock(c, "wave", wave_id, "Vlna")
    if w.status != "released":
        raise DomainError("bad_state", f"Vrátiť sa dá uvoľnená vlna (je {w.status})")
    p = {"w": wave_id}
    if c.scalar(f"SELECT COUNT(*) FROM {S}.pick_run WHERE wave_id = %(w)s AND status NOT IN ('open', 'cancelled')", p) \
            or any(o.status != "released" for o in orders.values()):
        raise DomainError("wave_started", "Z vlny sa už vychystáva — vrátiť sa nedá")
    run_ids = c.column(f"SELECT id FROM {S}.pick_run WHERE wave_id = %(w)s AND status = 'open' ORDER BY id", p)
    c.execute(f"UPDATE {S}.task SET pick_run_id = NULL, stop_seq = NULL, slot_no = NULL "
              f"WHERE pick_run_id IN (SELECT id FROM {S}.pick_run WHERE wave_id = %(w)s)", p)
    for rid in run_ids:
        set_status(c, ctx, "pick_run", rid, "open", "cancelled", "vlna vrátená", extra={"done_at": DBNOW})
    for o in sorted(orders.values(), key=lambda o: o.id):
        set_status(c, ctx, "outbound_order", o.id, "released", "allocated", extra={"shipment_id": None})
    for sid in sorted({o.shipment_id for o in orders.values() if o.shipment_id is not None}):
        shipments.settle(c, ctx, sid)       # M23: vrátená výdajka už zásielku (ship_shipment ostatných) nedrží
    set_status(c, ctx, "wave", wave_id, "released", "open", extra={"released_at": None, "released_by": None})
    return {"wave_id": wave_id, "status": "open", "runs_cancelled": len(run_ids)}


def cancel_wave(c, ctx, *, wave_id, reason):
    """Zruší otvorenú (neuvoľnenú) vlnu; výdajky sa vrátia do zásobníka."""
    orders = _wave_orders(c, wave_id)
    w = lock(c, "wave", wave_id, "Vlna")
    if w.status != "open":
        raise DomainError("bad_state", f"Zrušiť sa dá otvorená vlna (je {w.status}) — uvoľnenú najprv vráť")
    for part in chunks(sorted(orders)):
        p = {}
        c.execute(f"UPDATE {S}.outbound_order SET wave_id = NULL WHERE id IN ({in_list('o', part, p)})", p)
    set_status(c, ctx, "wave", wave_id, "open", "cancelled", reason)
    return {"wave_id": wave_id, "status": "cancelled"}


# ------------------------------------------------------------------ plánovač (časy, počet, odvozy, opustené jazdy)

def _local(c, wh, now):
    tz = ZoneInfo(c.scalar(f"SELECT time_zone FROM {S}.warehouse WHERE id = %(w)s", {"w": wh}))
    return now.astimezone(tz), tz


def _slot_times(day, times, tz):
    out = []
    for t in times:
        hh, mm = int(t[:2]), int(t[3:])
        out.append(datetime(day.year, day.month, day.day, hh, mm, tzinfo=tz))
    return out


def _departures(c, wh, carrier, local_now, tz, lead_override=None):
    """Odvozy prepravcu dnes a zajtra: [(čas uvoľnenia, čas odvozu)]."""
    out = []
    rows = c.all(f"SELECT days, depart_time, lead_min FROM {S}.carrier_departure WHERE warehouse_id = %(w)s "
                 "AND carrier_code = %(c)s ORDER BY depart_time", {"w": wh, "c": carrier})
    for delta in (0, 1):
        day = (local_now + timedelta(days=delta)).date()
        for r in rows:
            if r.days and str(day.isoweekday()) not in r.days:
                continue
            dep = _slot_times(day, [r.depart_time], tz)[0]
            lead = lead_override if lead_override is not None else r.lead_min
            out.append((dep - timedelta(minutes=lead), dep))
    return out


def _carrier_due(c, wh, t, rules, now, local, tz):
    """Šablóna podľa odvozu (docs/behaviour.md 3.5): čas odoslania z dokladu (due_at) má prednosť — výdajka ide do
    práce rezervu (lead_min šablóny, inak 60 min) pred ním; výdajky bez času idú s najbližším odvozom z plánu
    prepravcu (carrier_departure), každý odvoz raz. Vráti [(termín vlny, výdajky)]."""
    pool, facts = _pool(c, wh, t, rules, now)
    pool = [o for o in pool if facts[o]["carrier"] == t.carrier_code]
    lead = timedelta(minutes=t.lead_min if t.lead_min is not None else 60)
    by_due, planned = {}, []
    for o in pool:
        due = facts[o]["due_at"]
        if due is None:
            planned.append(o)
        elif due - lead <= now:
            by_due.setdefault(due, []).append(o)
    out = sorted(by_due.items())
    slot = [(rel, dep) for rel, dep in _departures(c, wh, t.carrier_code, local, tz, t.lead_min)
            if rel <= local < dep]
    if slot and (t.last_fired_at is None or t.last_fired_at < slot[0][0]):
        update(c, "wave_template", t.id, {"last_fired_at": slot[0][0]})
        if planned:
            out.append((slot[0][1], planned))
    return out


REPLAN_SWEEP_MIN = 2         # plánovač vezme požiadavku na preplánovanie, ktorú nik nespracoval do 2 min (M1)


def refill_ready_items(c, wh):
    """U1: artikle, ktoré chýbajú neuvoľneným výdajkám short a majú rezervovateľnú zásobu (bez zámku)."""
    from .outbound import _candidates
    items = c.column(f"SELECT DISTINCT l.item_id FROM {S}.outbound_line l JOIN {S}.outbound_order o "
                     f"ON o.id = l.order_id WHERE o.warehouse_id = %(w)s AND o.status = 'short' "
                     f"AND l.status IN ('open', 'short') ORDER BY l.item_id", {"w": wh})
    ready = set()
    for k in range(0, len(items), 1000):              # SQL Server: najviac 2 100 parametrov v príkaze
        ready |= set(_candidates(c, wh, items[k:k + 1000]))
    return sorted(ready)


def wave_tick(db, ctx, *, warehouse_id, now=None):
    """Plánovač (každú minútu ho volá stowmesh/scheduler.py v procese API), v tomto poradí: opustené jazdy späť
    do zásobníka, nespracované požiadavky na preplánovanie, dorezervovanie, uvoľnenie vĺn šablón v čase, pri počte
    a podľa odvozov prepravcov. Každá časť je vlastná transakcia — chyba jednej ostatné nezastaví a je vo
    výsledku (errors).
    U1: výdajky short, pre ktorých artikle je rezervovateľná zásoba, dorezervuje (dorezervovanie po kroku sa mohlo
    stratiť pádom medzi transakciami, alebo zásobu uvoľnilo storno inej výdajky).
    now = čas pre skúšku (inak čas databázy)."""
    from .domain import refill_items, run
    wh = warehouse_id
    side = Ctx(user_id=ctx.user_id)
    out = {"abandoned": [], "released": [], "replans": [], "refilled": [], "errors": []}

    def part(name, **kw):
        try:
            return run(db, side, name, **kw)
        except Exception as e:  # noqa: BLE001 — U4: aj chyba databázy či kódu zastaví iba túto časť
            if not isinstance(e, DomainError):
                log.exception("plánovač: sklad %s, %s %s", wh, name, kw)
            out["errors"].append({"step": name, "id": kw.get("template_id") or kw.get("request_id"),
                                  "code": getattr(e, "code", "internal"), "message": str(e)})
            return None

    res = part("tick_abandoned", warehouse_id=wh, now=now)
    if res:
        out["abandoned"] = res["abandoned"]
    with db.connect() as c:
        templates = c.column(f"SELECT id FROM {S}.wave_template WHERE warehouse_id = %(w)s AND is_active = %(a)s "
                             "AND release_mode IN ('scheduled', 'count', 'carrier') ORDER BY id", {"w": wh, "a": True})
        since = ("now() - make_interval(mins => %(m)s)" if c.dialect == "postgresql"
                 else "DATEADD(minute, -%(m)s, SYSDATETIMEOFFSET())")
        replans = c.column(f"SELECT id FROM {S}.replan_request WHERE warehouse_id = %(w)s AND status = 'open' "
                           f"AND created_at < {since} ORDER BY id", {"w": wh, "m": REPLAN_SWEEP_MIN})
    # Y4: najprv preplánovanie — uvoľnená výdajka, ktorej chýba rezervácia, má prednosť pred dorezervovaním
    # neuvoľnených výdajok (inak by voľný tovar vzala výdajka s nižšou prioritou a uvoľnená skončila s mankom)
    for rid in replans:
        if part("process_replan", request_id=rid) is not None:
            out["replans"].append(rid)
    try:                                  # Y3: dorezervovanie je tiež len časť — chyba nezastaví šablóny
        with db.connect() as c:
            ready = refill_ready_items(c, wh)
        out["refilled"] = refill_items(db, side, wh, ready, out["errors"])
    except Exception as e:  # noqa: BLE001
        log.exception("plánovač: sklad %s, dorezervovanie", wh)
        out["errors"].append({"step": "refill", "id": wh, "code": getattr(e, "code", "internal"), "message": str(e)})
    for tid in templates:
        res = part("tick_template", warehouse_id=wh, template_id=tid, now=now)
        if res:
            out["released"] += res["released"]
    return out


wave_tick.outer = True       # run() ho volá bez vlastnej transakcie


def tick_abandoned(c, ctx, *, warehouse_id, now=None):
    """Opustené jazdy späť do zásobníka. Jazda s odovzdaným vozíkom nie (M9): jej zvyšok čaká na spojenie,
    iný skladník by ju nedokončil."""
    wh = warehouse_id
    now = now or db_now(c)
    out = {"abandoned": []}
    limit = now - timedelta(minutes=int(setting(c, wh, "pick_abandon_min")))
    for r in c.all(f"SELECT id, status FROM {S}.pick_run WHERE warehouse_id = %(w)s "
                   "AND status IN ('assigned', 'in_progress') AND cart_dropped_at IS NULL "
                   "AND COALESCE(last_seen_at, created_at) < %(t)s ORDER BY id", {"w": wh, "t": limit}):
        run = lock(c, "pick_run", r.id, "Jazda")
        seen = run.last_seen_at or run.created_at
        if run.status in ("assigned", "in_progress") and run.cart_dropped_at is None and seen < limit:   # U12
            set_status(c, ctx, "pick_run", run.id, run.status, "open", extra={"assigned_to": None})
            out["abandoned"].append(run.id)
    return out


def tick_template(c, ctx, *, warehouse_id, template_id, now=None):
    """Jedna šablóna plánovača: uvoľnenie vlny v čase, pri počte alebo podľa odvozu prepravcu."""
    wh = warehouse_id
    now = now or db_now(c)
    out = {"released": []}
    t = lock(c, "wave_template", template_id, "Šablóna vlny")
    if not t.is_active or t.warehouse_id != wh or t.release_mode not in ("scheduled", "count", "carrier"):
        return out
    local, tz = _local(c, wh, now)
    if t.days and str(local.isoweekday()) not in t.days:
        return out
    rules = pickrules.active(c, wh, now)
    fire, cutoff = None, None
    if t.release_mode == "scheduled":
        slots = [s for s in _slot_times(local.date(), t.times.split(","), tz) if s <= local]
        if slots and (t.last_fired_at is None or t.last_fired_at < slots[-1]):
            fire = slots[-1]
    elif t.release_mode == "carrier":
        for cut, ids in _carrier_due(c, wh, t, rules, now, local, tz):
            res = release_orders(c, ctx, wh, ids, template=t, mode="carrier", cutoff=cut, pool=True)
            if res:
                out["released"].append({"template": t.code, "wave_id": res["wave_id"],
                                        "orders": len(res["orders"]), "runs": len(res["runs"])})
        return out
    pool, facts = _pool(c, wh, t, rules, now)
    if t.release_mode == "count" and pool:
        oldest = min(facts[o]["created_at"] for o in pool)
        if (t.min_orders and len(pool) >= t.min_orders) or \
                (t.max_wait_min and oldest <= now - timedelta(minutes=t.max_wait_min)):
            fire = now
    if fire is None:
        return out
    update(c, "wave_template", t.id, {"last_fired_at": fire})
    if pool:
        res = release_orders(c, ctx, wh, pool, template=t, mode=t.release_mode, cutoff=cutoff, pool=True)
        if res:
            out["released"].append({"template": t.code, "wave_id": res["wave_id"], "orders": len(res["orders"]),
                                    "runs": len(res["runs"])})
    return out


# ------------------------------------------------------------------ pridelenie jaziel

def _scope(c, user_id, wh):
    rows = c.all(f"SELECT zone_id, space_id FROM {S}.work_scope WHERE user_id = %(u)s AND warehouse_id = %(w)s",
                 {"u": user_id, "w": wh})
    return {r.zone_id for r in rows if r.zone_id is not None}, {r.space_id for r in rows if r.space_id is not None}


def _run_allowed(c, run, zones, spaces, travel_mode, m):
    if travel_mode and run.travel_mode and travel_mode not in [x.strip() for x in run.travel_mode.split(",")]:
        return False
    if not zones and not spaces:
        return True
    places = c.all(f"""
SELECT DISTINCT le.zone_id, le.space_id
  FROM {S}.task t JOIN {S}.allocation a ON a.task_id = t.id AND a.status = 'open'
  JOIN {S}.stock s ON s.id = a.stock_id JOIN {S}.location_effective le ON le.id = s.location_id
 WHERE t.pick_run_id = %(r)s""", {"r": run.id})
    for pl in places:
        ok = pl.zone_id in zones
        if not ok and spaces and m is not None and pl.space_id in m.spaces:
            ok = bool(set(m.ancestors(pl.space_id)) & spaces)
        if not ok:
            return False
    return True


def _claim(c, ctx, run_id, user_id):
    """open -> assigned pre používateľa; False, ak ju medzitým vzal niekto iný."""
    n = c.execute(f"UPDATE {S}.pick_run SET status = 'assigned', assigned_to = %(u)s, last_seen_at = {NOW[c.dialect]} "
                  "WHERE id = %(r)s AND status = 'open'", {"u": user_id, "r": run_id})
    if n != 1:
        return False
    _history(c, ctx, "pick_run", run_id, "open", "assigned")
    return True


def _view(c, run_id):
    r = c.one(f"SELECT id, wave_id, method, status, slots, part_no, zone_id, space_id, planned_s, planned_m "
              f"FROM {S}.pick_run WHERE id = %(r)s", {"r": run_id})
    left = c.scalar(f"SELECT COUNT(*) FROM {S}.task WHERE pick_run_id = %(r)s AND status IN {_LIVE_SQL}",
                    {"r": run_id})
    return {"run_id": r.id, "wave_id": r.wave_id, "method": r.method, "status": r.status, "slots": r.slots,
            "part_no": r.part_no, "tasks_left": left, "planned_s": r.planned_s, "planned_m": r.planned_m}


def _continuous(c, ctx, wh, user_id, travel_mode):
    """Priebežné uvoľnenie: z výdajok zásobníka bez šablóny (alebo so šablónou continuous) postaví jednu jazdu."""
    conts = c.all(f"SELECT * FROM {S}.wave_template WHERE warehouse_id = %(w)s AND release_mode = 'continuous' "
                  "AND is_active = %(a)s ORDER BY id", {"w": wh, "a": True})
    pools = []
    if setting(c, wh, "pick_release") == "continuous":
        pools.append((None, _pool(c, wh)))
    for t in conts:
        pools.append((t, _pool(c, wh, t)))
    now = db_now(c)
    rules = pickrules.active(c, wh)
    for tpl, (pool, facts) in pools:
        if not pool:
            continue
        # jedna jazda: pravidlo najdôležitejšej výdajky, výdajky toho istého pravidla do limitov jazdy
        pool.sort(key=lambda o: (-facts[o]["priority"], facts[o]["due_at"] is None,
                                 facts[o]["due_at"] or now, o))
        rule = pickrules.choose(rules, facts[pool[0]], now)
        same = [o for o in pool if pickrules.choose(rules, facts[o], now)["id"] == rule["id"]]
        units, grouping = _units(c, wh, same, facts, rule)
        rr = {**rule, "_grouping": grouping}
        lim = _limits(c, rr, rule["method"])
        tasks = _tasks(c, same)
        by_order = {}
        for t in sorted(tasks.values(), key=lambda t: t["task_id"]):
            by_order.setdefault(t["order_id"], []).append(t)
        packs = _pack(c, wh, units, by_order, facts, rr, rule["method"], lim)
        chosen = sorted(o for u in packs[0] for o in u["orders"])
        res = release_orders(c, ctx, wh, chosen, template=tpl, mode="continuous", pool=True)
        return res["runs"]
    return []


def _my_warehouse(c, user_id):
    """Sklad čítačky, ktorá ho neposlala: jediný sklad z rozsahu práce, inak jediný sklad v systéme."""
    whs = c.column(f"SELECT DISTINCT warehouse_id FROM {S}.work_scope WHERE user_id = %(u)s", {"u": user_id})
    if len(whs) != 1:
        whs = c.column(f"SELECT id FROM {S}.warehouse", {})
    if len(whs) != 1:
        raise DomainError("warehouse_required", "Zadaj sklad (warehouse_id) alebo nastav rozsah práce skladníka")
    return whs[0]


def take_next_run(c, ctx, *, warehouse_id=None, travel_mode=None):
    """„Ďalšia práca“ (pull): moja rozrobená jazda, inak najdôležitejšia voľná jazda, ktorú smiem (zóny/celky,
    spôsob presunu, predchádzajúca časť hotová). Pri priebežnom uvoľnení sa jazda postaví zo zásobníka.
    Bez skladu sa vezme sklad skladníka (_my_warehouse)."""
    wh = warehouse_id if warehouse_id is not None else _my_warehouse(c, ctx.user_id)
    mine = c.all(f"SELECT id FROM {S}.pick_run WHERE warehouse_id = %(w)s AND assigned_to = %(u)s "
                 "AND status IN ('assigned', 'in_progress') AND cart_dropped_at IS NULL "
                 "ORDER BY CASE WHEN status = 'in_progress' THEN 0 "
                 "ELSE 1 END, id", {"w": wh, "u": ctx.user_id})
    if mine:
        return {**_view(c, mine[0].id), "taken": False}
    if setting(c, wh, "pick_assign") == "push":
        return {"run_id": None, "reason": "push"}
    zones, spaces = _scope(c, ctx.user_id, wh)
    m = route.model(c, wh)
    for attempt in range(2):
        cands = c.all(f"""
SELECT r.* FROM {S}.pick_run r
  JOIN {S}.wave w ON w.id = r.wave_id
  LEFT JOIN {S}.pick_run pr ON pr.id = r.after_run_id
 WHERE r.warehouse_id = %(w)s AND r.status = 'open' AND r.cart_dropped_at IS NULL
   AND (pr.id IS NULL OR pr.status IN ('done', 'cancelled')
        OR (r.merge_location_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM {S}.task t
              JOIN {S}.task t2 ON t2.outbound_order_id = t.outbound_order_id AND t2.pick_run_id <> t.pick_run_id
              JOIN {S}.pick_run p2 ON p2.id = t2.pick_run_id
             WHERE t.pick_run_id = r.id AND p2.part_no < r.part_no AND p2.status IN {_LIVE_SQL}
               AND p2.cart_dropped_at IS NULL)))
 ORDER BY r.priority DESC, CASE WHEN r.due_at IS NULL THEN 1 ELSE 0 END, r.due_at, w.released_at, r.id""",
                      {"w": wh})
        for r in cands[:200]:
            if _run_allowed(c, r, zones, spaces, travel_mode, m) and _claim(c, ctx, r.id, ctx.user_id):
                return {**_view(c, r.id), "taken": True}
        if attempt == 0 and not _continuous(c, ctx, wh, ctx.user_id, travel_mode):
            break
    return {"run_id": None, "reason": "empty"}


def assign_run(c, ctx, *, run_id, user_id):
    """Vedúci pridelí jazdu menovite (push); rozrobenú jazdu prevezme iný skladník."""
    r = lock(c, "pick_run", run_id, "Jazda")
    if r.status not in LIVE:
        raise DomainError("bad_state", f"Jazda {run_id} je {r.status}")
    if r.cart_dropped_at is not None:           # M9: zvyšok čaká na spojenie, nový skladník by ho nedokončil
        raise DomainError("bad_state", f"Jazda {run_id} už odovzdala vozík — čaká na spojenie")
    one(c, f"SELECT id FROM {S}.app_user WHERE id = %(u)s AND is_active = %(a)s", {"u": user_id, "a": True},
        f"Používateľ {user_id}")
    if r.status == "open":
        set_status(c, ctx, "pick_run", r.id, "open", "assigned", extra={"assigned_to": user_id,
                                                                         "last_seen_at": DBNOW})
    else:
        update(c, "pick_run", r.id, {"assigned_to": user_id, "last_seen_at": DBNOW})
    return {"run_id": r.id, "assigned_to": user_id}


def leave_run(c, ctx, *, run_id):
    """Skladník jazdu pustí (hotové úlohy ostávajú hotové), vráti sa do zásobníka."""
    r = lock(c, "pick_run", run_id, "Jazda")
    if r.status not in ("assigned", "in_progress") or r.assigned_to != ctx.user_id:
        raise DomainError("bad_state", f"Jazda {run_id} nie je tvoja rozrobená jazda")
    if r.cart_dropped_at is not None:           # M9
        raise DomainError("bad_state", f"Jazda {run_id} už odovzdala vozík — čaká na spojenie")
    set_status(c, ctx, "pick_run", r.id, r.status, "open", extra={"assigned_to": None})
    return {"run_id": r.id, "status": "open"}


def start_run(c, ctx, *, run_id, cart_code=None):
    """Začiatok jazdy: skladník naskenuje vozík (lokácia druhu cart). Pri zbere na vozík (batch, spojenie) je vozík
    povinný; vozík s typom musí sedieť s typom jazdy."""
    r = lock(c, "pick_run", run_id, "Jazda")
    if r.status not in ("assigned", "in_progress") or r.assigned_to != ctx.user_id:
        raise DomainError("bad_state", f"Jazda {run_id} nie je tvoja")
    vals = {"last_seen_at": DBNOW}
    if cart_code:
        cart = c.one(f"SELECT id, kind, cart_type_code FROM {S}.location WHERE warehouse_id = %(w)s AND code = %(c)s",
                     {"w": r.warehouse_id, "c": str(cart_code).strip().upper()})
        if cart is None or cart.kind != "cart":
            raise DomainError("bad_cart", f"{cart_code} nie je vozík")
        if r.cart_type_code and cart.cart_type_code and cart.cart_type_code != r.cart_type_code:
            raise DomainError("bad_cart", f"Jazda potrebuje vozík typu {r.cart_type_code}")
        lock(c, "location", cart.id, "Vozík")      # dve jazdy naraz o ten istý vozík: druhá počká a uvidí prvú
        busy = c.scalar(f"SELECT COUNT(*) FROM {S}.pick_run WHERE cart_location_id = %(l)s AND id <> %(r)s "
                        f"AND status IN {_LIVE_SQL}", {"l": cart.id, "r": r.id})
        if busy:
            raise DomainError("cart_busy", f"Vozík {cart_code} má iná rozbehnutá jazda")
        if r.cart_location_id is not None and r.cart_location_id != cart.id:
            loaded = c.scalar(f"""
SELECT COUNT(*) FROM {S}.task t JOIN {S}.allocation a ON a.task_id = t.id AND a.status = 'open'
  JOIN {S}.stock s ON s.id = a.stock_id JOIN {S}.location_effective le ON le.id = s.location_id
 WHERE t.pick_run_id = %(r)s AND le.effective_id = %(cart)s""", {"r": r.id, "cart": r.cart_location_id})
            if loaded:
                raise DomainError("cart_has_goods", "Jazda má tovar na svojom vozíku — pokračuj s ním",
                                  data={"cart_location_id": r.cart_location_id})
        if cart.id != r.cart_location_id:
            left = c.all(f"SELECT s.item_id, SUM(s.qty) AS qty FROM {S}.stock s "
                         f"JOIN {S}.location_effective le ON le.id = s.location_id "
                         "WHERE le.effective_id = %(l)s AND s.qty > 0 GROUP BY s.item_id ORDER BY s.item_id",
                         {"l": cart.id})
            if left:
                raise DomainError("cart_not_empty", f"Na vozíku {cart_code} je tovar — vráť ho na regál",
                                  data={"items": [{"item_id": x.item_id, "qty": str(x.qty)} for x in left]})
        vals["cart_location_id"] = cart.id
    elif r.method == "batch" or r.merge_location_id is not None:
        raise DomainError("cart_required", "Zber na vozík: naskenuj vozík")
    update(c, "pick_run", r.id, vals)
    return _view(c, r.id)
