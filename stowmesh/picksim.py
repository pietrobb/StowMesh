"""Simulácia vychystávania nad históriou (design/08 kap. 6.6, E5).

Deň histórie = výdajky, ktorých tovar sa v ten deň (miestny čas skladu) vychystal, s miestami, odkiaľ sa naozaj
bral — pohyb z regálu (SHELF_TAKE): pick z miesta na vychystávanie alebo zber na vozík (move s riadkom výdajky);
pick z vozíka do balíka sa preskočí, inak by batch a spojenie plánovali cestu k vozíku. Plánovač je ten istý ako pri uvoľnení vlny (waves.plan): pravidlá → zásielky
→ jazdy podľa limitov → časti a poradie trasy. Pravidlá a nastavenia skladu sú vstup simulácie (None = platné);
nič sa nezapisuje — nastavenia sa podstrčia spojeniu (core.setting), zmena modelu priestoru sa zapíše iba
v transakcii simulácie a na konci sa vráti (model_input).

Uvoľnenie: výdajky sa uvoľňujú v intervaloch release_every_min od začiatku smeny (výdajka čaká na prvý interval
po svojom vzniku), 0 = všetky naraz na začiatku smeny. N skladníkov berie jazdy ako „Ďalšiu prácu“: voľný
skladník dostane uvoľnenú jazdu s najvyššou prioritou a najskorším termínom. Výdajka je v termíne, ak jej posledná
jazda skončí najneskôr v due_at. Výsledok je deterministický (rovnaký na PG aj MSSQL).
"""
import heapq
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from . import pickrules, route, waves
from .core import S, D, DomainError, PICKABLE

# tovar výdajky vzatý z regálu (alias m = stock_movement, le = location_effective miesta odkiaľ): pick rovno do
# balíka alebo zber na vozík (outbound.to_cart, kind 'move'); pick z vozíka/miesta spojenia do balíka nie
SHELF_TAKE = (f"m.kind IN ('pick', 'move') AND m.outbound_line_id IS NOT NULL "
              f"AND le.effective_kind IN ({', '.join(repr(k) for k in PICKABLE)})")


@contextmanager
def overrides(c, wh, settings):
    """Nastavenia skladu ako vstup: setting() ich na tomto spojení vráti namiesto tabuľky setting (bez zápisu)."""
    vals = {}
    for name, value in (settings or {}).items():
        if name not in waves.SETTINGS:
            raise DomainError("bad_setting", f"Nastavenie {name} neexistuje")
        try:
            vals[(wh, name)] = waves.SETTINGS[name]("" if value is None else str(value).strip())
        except (ValueError, ArithmeticError):
            raise DomainError("bad_setting", f"Nastavenie {name}: neplatná hodnota {value!r}") from None
    old = getattr(c, "setting_overrides", None)
    c.setting_overrides = {**(old or {}), **vals}
    try:
        yield
    finally:
        c.setting_overrides = old


@contextmanager
def model_input(c, wh, change):
    """Model priestoru ako vstup: zmena v tvare import_space_model ({"model": …, "scope": …} alebo ich zoznam) sa
    zapíše iba v transakcii tohto spojenia a na konci sa vráti — v databáze nič neostane. Spojenie nesmie mať
    rozrobenú prácu (vráti sa aj tá); kým simulácia beží, zmenené riadky modelu sú zamknuté."""
    if not change:
        yield
        return
    from .space import import_space_model
    try:
        for ch in (change if isinstance(change, list) else [change]):
            if not isinstance(ch, dict) or not set(ch) <= {"model", "csv", "scope"}:
                raise DomainError("bad_input", "Model ako vstup: {model alebo csv, scope}")
            import_space_model(c, None, warehouse_id=wh, model=ch.get("model"), csv=ch.get("csv"),
                               scope=ch.get("scope"))
        yield
    finally:
        c.rollback()


def rule_list(c, wh, rules=None):
    """Platné pravidlá alebo zadaná sada (rovnaký tvar ako v náhľade pravidiel)."""
    if rules is None:
        return pickrules.active(c, wh)
    return [{"id": -i, "seq": i, "name": n, "conditions": cond, "method": meth, "params": prm}
            for i, (n, cond, meth, prm) in enumerate(pickrules.normalize(c, wh, rules), 1)]


def _tz(c, wh):
    return ZoneInfo(c.scalar(f"SELECT time_zone FROM {S}.warehouse WHERE id = %(w)s", {"w": wh}))


def history_days(c, wh):
    """Dni (miestny čas skladu), v ktorých sa vychystávalo — od prvého po posledný."""
    r = c.one(f"SELECT MIN(m.occurred_at) AS a, MAX(m.occurred_at) AS b FROM {S}.stock_movement m "
              f"JOIN {S}.location_effective le ON le.id = m.from_location_id "
              f"WHERE m.warehouse_id = %(w)s AND {SHELF_TAKE}", {"w": wh})
    if r is None or r.a is None:
        return []
    tz = _tz(c, wh)
    a, b = r.a.astimezone(tz).date(), r.b.astimezone(tz).date()
    return [a + timedelta(days=i) for i in range((b - a).days + 1)]


def day_tasks(c, wh, day, tz=None):
    """Úlohy dňa z histórie v tvare waves._tasks (úloha = riadok výdajky, miesta = odkiaľ sa naozaj bral tovar)
    a fakty výdajok; zóny a celky faktov sú z miest histórie (rezervácie sú už uzavreté)."""
    tz = tz or _tz(c, wh)
    a = datetime.combine(day, time(0), tz)
    rows = c.all(f"""
SELECT m.outbound_line_id AS line_id, l.order_id, m.item_id, le.effective_id AS place_id, le.walk_seq,
       le.zone_id, z.code AS zone_code, le.space_id, m.qty, i.weight_kg, i.volume_l, i.fragile
  FROM {S}.stock_movement m
  JOIN {S}.outbound_line l ON l.id = m.outbound_line_id
  JOIN {S}.location_effective le ON le.id = m.from_location_id
  LEFT JOIN {S}.zone z ON z.id = le.zone_id
  JOIN {S}.item i ON i.id = m.item_id
 WHERE m.warehouse_id = %(w)s AND {SHELF_TAKE} AND m.occurred_at >= %(a)s AND m.occurred_at < %(b)s
 ORDER BY l.order_id, m.outbound_line_id, m.id""", {"w": wh, "a": a, "b": a + timedelta(days=1)})
    tasks, zones, spaces = {}, {}, {}
    for r in rows:
        t = tasks.get(r.line_id)
        if t is None:
            t = tasks[r.line_id] = {"task_id": r.line_id, "order_id": r.order_id, "item_id": r.item_id,
                                    "places": [], "zone_id": r.zone_id, "space_id": r.space_id,
                                    "walk_seq": r.walk_seq, "qty": Decimal(0), "weight": Decimal(0),
                                    "volume": Decimal(0), "item_kg": D(r.weight_kg or 0), "fragile": bool(r.fragile)}
        if r.place_id not in t["places"]:
            t["places"].append(r.place_id)
        q = D(r.qty)
        t["qty"] += q
        t["weight"] += q * D(r.weight_kg or 0)
        t["volume"] += q * D(r.volume_l or 0)
        if r.zone_code is not None:
            zones.setdefault(r.order_id, set()).add(r.zone_code)
        if r.space_id is not None:
            spaces.setdefault(r.order_id, set()).add(r.space_id)
    by_order = {}
    for t in sorted(tasks.values(), key=lambda t: t["task_id"]):
        by_order.setdefault(t["order_id"], []).append(t)
    ids = sorted(by_order)
    facts = pickrules.order_facts(c, ids) if ids else {}
    tree = pickrules.space_tree(c, wh) if spaces else {}
    for oid in ids:
        f = facts[oid]
        f["zones"] = zones.get(oid, set())
        f["spaces"] = {tree[s]["code"] for sid in spaces.get(oid, ()) for s in pickrules.ancestors(tree, sid)}
    return ids, by_order, facts


def _hhmm(v):
    h, m = (int(x) for x in str(v).split(":"))
    return time(h, m)


def _schedule(runs, pickers, start):
    """Jazdy skladníkom: voľný skladník berie uvoľnenú jazdu s najvyššou prioritou a najskorším termínom.
    runs = [{ready, priority, due_at, estimated_s, orders}]; doplní start/end/picker."""
    free = [(start, p) for p in range(pickers)]
    heapq.heapify(free)
    pending = sorted(range(len(runs)), key=lambda i: (runs[i]["ready"], i))
    key = (lambda i: (-runs[i]["priority"], runs[i]["due_at"] is None,
                      runs[i]["due_at"] or start, runs[i]["ready"], i))
    while pending:
        t, p = heapq.heappop(free)
        ready = [i for i in pending if runs[i]["ready"] <= t]
        if not ready:
            t = runs[pending[0]]["ready"]
            ready = [i for i in pending if runs[i]["ready"] <= t]
        i = min(ready, key=key)
        pending.remove(i)
        r = runs[i]
        r["start"] = max(t, r["ready"])
        r["end"] = r["start"] + timedelta(seconds=r["estimated_s"])
        r["picker"] = p
        heapq.heappush(free, (r["end"], p))


def simulate_day(c, wh, day, *, rules=None, settings=None, model=None, pickers=1, shift_start="06:00",
                 release_every_min=60):
    """Jeden deň histórie s danými pravidlami, nastaveniami a modelom priestoru (model_input): jazdy, riadky, metre,
    sekundy práce, koniec práce pri N skladníkoch a výdajky v termíne. day = date alebo 'YYYY-MM-DD'."""
    with model_input(c, wh, model):
        return _simulate_day(c, wh, day, rules, settings, pickers, shift_start, release_every_min)


def _simulate_day(c, wh, day, rules, settings, pickers, shift_start, release_every_min):
    if isinstance(day, str):
        day = date.fromisoformat(day)
    if int(pickers) < 1 or int(release_every_min) < 0:
        raise DomainError("bad_input", "pickers ≥ 1 a release_every_min ≥ 0")
    tz = _tz(c, wh)
    shift = datetime.combine(day, _hhmm(shift_start), tz)
    with overrides(c, wh, settings):
        rl = rule_list(c, wh, rules)
        ids, by_order, facts = day_tasks(c, wh, day, tz)
        m = route.model(c, wh)
        slots = {}
        for oid in ids:
            created = facts[oid]["created_at"]
            ready = shift
            if release_every_min and created is not None and created > shift:
                step = timedelta(minutes=int(release_every_min))
                ready = shift + step * -(-(created - shift) // step)
            slots.setdefault(ready, []).append(oid)
        runs = []
        for ready in sorted(slots):
            for r in waves.plan(c, wh, rl, slots[ready], facts, ready, by_order, m):
                runs.append({**r, "ready": ready})
    _schedule(runs, int(pickers), shift)
    finish = {}
    for r in runs:
        for o in r["orders"]:
            finish[o] = max(finish.get(o, r["end"]), r["end"])
    due = {o: facts[o]["due_at"] for o in ids}
    late = sorted(o for o in ids if due[o] is not None and finish[o] > due[o])
    meters = None if any(r["estimated_m"] is None for r in runs) else round(sum(r["estimated_m"] for r in runs), 1)
    loc = (lambda t: t.astimezone(tz).strftime("%H:%M"))
    return {"day": day.isoformat(), "orders": len(ids), "lines": sum(r["lines"] for r in runs), "runs": len(runs),
            "meters": meters, "work_s": round(sum(r["estimated_s"] for r in runs), 1), "pickers": int(pickers),
            "start": loc(shift), "end": loc(max((r["end"] for r in runs), default=shift)),
            "on_time": sum(1 for o in ids if due[o] is not None and finish[o] <= due[o]), "late": len(late),
            "no_due": sum(1 for o in ids if due[o] is None),
            "late_orders": [facts[o]["erp_doc_no"] for o in late],
            "by_rule": _by_rule(runs)}


def _by_rule(runs):
    out = {}
    for r in runs:
        x = out.setdefault(r["rule"], {"runs": 0, "lines": 0, "work_s": 0.0})
        x["runs"] += 1
        x["lines"] += r["lines"]
        x["work_s"] = round(x["work_s"] + r["estimated_s"], 1)
    return out


def simulate(c, wh, days=None, *, model=None, **kw):
    """Viac dní (None = všetky dni histórie): výsledky po dňoch a súčet; model priestoru sa podstrčí raz pre všetky."""
    with model_input(c, wh, model):
        days = history_days(c, wh) if days is None else days
        out = [simulate_day(c, wh, d, **kw) for d in days]
    out = [d for d in out if d["orders"]]
    total = {k: sum(d[k] for d in out) for k in ("orders", "lines", "runs", "on_time", "late", "no_due")}
    total["work_s"] = round(sum(d["work_s"] for d in out), 1)
    total["meters"] = None if any(d["meters"] is None for d in out) else round(sum(d["meters"] for d in out), 1)
    return {"warehouse_id": wh, "days": out, "total": total}
