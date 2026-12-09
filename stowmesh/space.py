"""Priestorový model skladu (docs/behaviour.md 3.5): celky, uzly, hrany, spôsoby presunu a umiestnenie lokácií.

Model sa zadáva v takom detaile, aký sklad potrebuje; trasu a vzdialenosti z neho počíta route.py.
  * upsert_travel_mode — spôsob presunu (pešo, vozík, VZV, auto …) a jeho rýchlosť;
  * import_space_model — model alebo jeho časť v JSON (rovnaký tvar vracia export_model) alebo v CSV
    (space_csv: tabuľka na časť); scope = kód celku,
    ktorého vnútro import nahradí (spresnenie jednej haly nemení zvyšok), „*“ = celý model skladu;
  * generate_layout — šablóna bloku uličiek: celok bloku, celky uličiek, uzly na koncoch uličiek, hrany
    a lokácie (nové alebo existujúce podľa vzoru kódu);
  * derive_walk_seq — poradie lokácií (walk_seq) prechodom modelu od začiatku trasy;
  * check_model — kontroly modelu (nesúvislý graf, celok bez vstupu, lokácia bez celku, neznámy spôsob presunu,
    lokácia, ku ktorej sa nedá doraziť).

Každá zmena dá modelu novú verziu (route.bump), takže výpočet trasy si model načíta znova.
"""
import json
import re
from decimal import Decimal

from . import pickrules, route
from .core import S, D, DomainError, in_list, insert, one, setting, update

COMMANDS = ("upsert_travel_mode", "import_space_model", "generate_layout", "derive_walk_seq")

RULES = ("graph", "fixed", "sequence", "coords")
NODE_KINDS = ("point", "door", "aisle_end", "aisle", "junction", "dock", "lift", "parking", "transfer")
INNER_PARAMS = {"step_m": "num", "move_m": "num", "move_s": "num", "lift_s_per_m": "num",
                "metric": ("grid", "straight")}      # pravouhlo (uličkami) alebo vzdušnou čiarou
_SPACE_CODE = re.compile(r"^[A-Z0-9_-]{1,20}$")
_MODE_CODE = re.compile(r"^[A-Za-z0-9_]{1,20}$")
_SAMPLE = 20


def _bad(msg, errors=None):
    return DomainError("bad_space", msg, data={"errors": errors or [msg]})


def _num(v, where, errors, *, positive=False):
    if v is None:
        return None
    try:
        x = D(v)
    except (ArithmeticError, ValueError, TypeError):
        x = None
    if x is None or not x.is_finite() or x < 0 or (positive and x == 0) or abs(x) >= Decimal("1e8"):
        errors.append(f"{where}: neplatné číslo {v!r}")
        return None
    return x


def _wh(c, wh):
    one(c, f"SELECT id FROM {S}.warehouse WHERE id = %(w)s", {"w": wh}, f"Sklad {wh}")


# ------------------------------------------------------------------ spôsob presunu

def upsert_travel_mode(c, ctx, *, code, name, speed_mps):
    """Spôsob presunu (docs/behaviour.md 3.5): kód, názov a priemerná rýchlosť v m/s. Zoznam si určí prevádzka."""
    code = str(code).strip()
    if not _MODE_CODE.match(code):
        raise _bad(f"Kód spôsobu presunu {code!r}: 1–20 znakov A–Z, a–z, 0–9, _")
    errors = []
    sp = _num(speed_mps, "speed_mps", errors, positive=True)
    if errors:
        raise _bad(errors[0], errors)
    if c.scalar(f"SELECT COUNT(*) FROM {S}.travel_mode WHERE code = %(c)s", {"c": code}):
        c.execute(f"UPDATE {S}.travel_mode SET name = %(n)s, speed_mps = %(s)s WHERE code = %(c)s",
                  {"c": code, "n": str(name).strip(), "s": sp})
    else:
        insert(c, "travel_mode", dict(code=code, name=str(name).strip(), speed_mps=sp), returning=False)
    for wh in c.column(f"SELECT id FROM {S}.warehouse ORDER BY id"):
        route.bump(c, wh)
    return {"code": code, "speed_mps": sp}


# ------------------------------------------------------------------ import a export

def _modes(v):
    if v is None or v == "" or v == []:
        return None
    items = v if isinstance(v, (list, tuple)) else str(v).split(",")
    return sorted({str(x).strip() for x in items if str(x).strip()})


def _check_params(p, where, errors):
    if not isinstance(p, dict):
        errors.append(f"{where}: inner_params musí byť objekt")
        return {}
    out = {}
    for k, v in p.items():
        kind = INNER_PARAMS.get(k)
        if kind is None:
            errors.append(f"{where}: neznámy parameter vnútra {k}")
        elif kind == "num":
            x = _num(v, f"{where}.{k}", errors)
            if x is not None:
                out[k] = float(x)
        elif v not in kind:
            errors.append(f"{where}.{k}: povolené {', '.join(kind)}")
        else:
            out[k] = v
    return out


def _state(c, wh):
    spaces = {r.code: dict(r) for r in c.all(f"SELECT id, code, parent_id FROM {S}.space WHERE warehouse_id = %(w)s",
                                             {"w": wh})}
    nodes = {r.code: dict(r) for r in c.all(f"SELECT id, code, space_id FROM {S}.route_node WHERE warehouse_id = %(w)s",
                                            {"w": wh})}
    return spaces, nodes


def _subtree(c, wh, root_id):
    """Id celkov pod root_id (bez neho)."""
    kids = {}
    for r in c.all(f"SELECT id, parent_id FROM {S}.space WHERE warehouse_id = %(w)s", {"w": wh}):
        kids.setdefault(r.parent_id, []).append(r.id)
    out, todo = set(), list(kids.get(root_id, []))
    while todo:
        x = todo.pop()
        if x not in out:
            out.add(x)
            todo += kids.get(x, [])
    return out


def _validate(c, wh, model):
    """Kontrola tvaru importu; vráti normalizované zoznamy alebo vyhodí bad_space so všetkými chybami naraz."""
    errors = []
    if not isinstance(model, dict):
        raise _bad("Model musí byť objekt so zoznamami spaces, nodes, edges, locations")
    unknown = set(model) - {"travel_modes", "spaces", "nodes", "edges", "locations"}
    if unknown:
        errors.append(f"neznáme časti modelu: {', '.join(sorted(unknown))}")
    shape = [f"{part} musí byť zoznam objektov"                                    # M12: zlý tvar = 422, nie 500
             for part in ("travel_modes", "spaces", "nodes", "edges", "locations")
             if model.get(part) is not None and (not isinstance(model[part], list)
                                                 or not all(isinstance(x, dict) for x in model[part]))]
    if shape:                                    # ďalšie kontroly by na zlom tvare spadli
        errors += shape
        raise _bad(f"Model má {len(errors)} chýb", errors)
    known_modes = set(c.column(f"SELECT code FROM {S}.travel_mode"))
    tms = []
    for i, t in enumerate(model.get("travel_modes") or []):
        w = f"travel_modes[{i}]"
        code = str(t.get("code", "")).strip()
        if not _MODE_CODE.match(code):
            errors.append(f"{w}: neplatný kód {code!r}")
            continue
        sp = _num(t.get("speed_mps"), f"{w}.speed_mps", errors, positive=True)
        if sp is None:
            errors.append(f"{w}: chýba speed_mps")
        tms.append((code, str(t.get("name") or code).strip(), sp))
        known_modes.add(code)
    spaces = []
    seen = set()
    for i, s in enumerate(model.get("spaces") or []):
        w = f"spaces[{i}]"
        code = str(s.get("code", "")).strip()
        if not _SPACE_CODE.match(code):
            errors.append(f"{w}: kód celku {code!r} musí mať 1–20 znakov A–Z, 0–9, _ a -")
            continue
        if code in seen:
            errors.append(f"{w}: celok {code} je v importe dvakrát")
        seen.add(code)
        rule = s.get("inner_rule", "graph")
        if rule not in RULES:
            errors.append(f"{w}: pravidlo vnútra {rule!r} (povolené {', '.join(RULES)})")
        level = str(s.get("level") or s.get("level_name") or "").strip()
        if not level or len(level) > 40:
            errors.append(f"{w}: chýba úroveň celku (level, napr. budova, hala, ulička)")
        spaces.append({"code": code, "name": str(s.get("name") or code).strip()[:200], "level_name": level,
                       "parent": (str(s["parent"]).strip() or None) if s.get("parent") is not None else None,
                       "inner_rule": rule, "inner_params": _check_params(s.get("inner_params") or {}, w, errors),
                       "stop_s": _num(s.get("stop_s"), f"{w}.stop_s", errors)})
    nodes = []
    seen = set()
    for i, n in enumerate(model.get("nodes") or []):
        w = f"nodes[{i}]"
        code = str(n.get("code", "")).strip()
        if not code or len(code) > 40:
            errors.append(f"{w}: kód uzla má 1–40 znakov")
            continue
        if code in seen:
            errors.append(f"{w}: uzol {code} je v importe dvakrát")
        seen.add(code)
        kind = n.get("kind", "point")
        if kind not in NODE_KINDS:
            errors.append(f"{w}: druh uzla {kind!r} (povolené {', '.join(NODE_KINDS)})")
        if not n.get("space"):
            errors.append(f"{w}: chýba celok (space)")
        nodes.append({"code": code, "space": str(n.get("space") or "").strip(), "kind": kind,
                      "is_entry": bool(n.get("entry", n.get("is_entry", False))),
                      "transfer_s": _num(n.get("transfer_s"), f"{w}.transfer_s", errors),
                      **{k: _coord(n.get(k), f"{w}.{k}", errors) for k in ("x", "y", "z")}})
    edges = []
    seen = set()
    for i, e in enumerate(model.get("edges") or []):
        w = f"edges[{i}]"
        a, b = str(e.get("from", "")).strip(), str(e.get("to", "")).strip()
        if not a or not b or a == b:
            errors.append(f"{w}: hrana potrebuje dva rôzne uzly from a to")
            continue
        if (a, b) in seen:
            errors.append(f"{w}: hrana {a} → {b} je v importe dvakrát")
        seen.add((a, b))
        m = _num(e.get("meters"), f"{w}.meters", errors)
        s = _num(e.get("seconds"), f"{w}.seconds", errors)
        if m is None and s is None:
            errors.append(f"{w}: hrana potrebuje meters alebo seconds")
        modes = _modes(e.get("modes"))
        for x in modes or []:
            if x not in known_modes:
                errors.append(f"{w}: spôsob presunu {x} neexistuje (upsert_travel_mode alebo travel_modes)")
        if modes and len(",".join(modes)) > 200:
            errors.append(f"{w}: zoznam spôsobov presunu je dlhý")
        edges.append({"from": a, "to": b, "meters": m, "seconds": s, "one_way": bool(e.get("one_way", False)),
                      "modes": ",".join(modes) if modes else None})
    locs = []
    for i, x in enumerate(model.get("locations") or []):
        w = f"locations[{i}]"
        code = str(x.get("code", "")).strip()
        if not code:
            errors.append(f"{w}: chýba kód lokácie")
            continue
        locs.append({"code": code, "space": (str(x["space"]).strip() or None) if x.get("space") else None,
                     "node": (str(x["node"]).strip() or None) if x.get("node") else None,
                     **{k: _coord(x.get(k), f"{w}.{k}", errors) for k in ("x", "y", "z")}})
    if errors:
        raise _bad(f"Model má {len(errors)} chýb", errors)
    return tms, spaces, nodes, edges, locs


def _coord(v, where, errors):
    if v is None:
        return None
    try:
        x = D(v)
    except (ArithmeticError, ValueError, TypeError):
        x = None
    if x is None or not x.is_finite() or abs(x) >= Decimal("1e8"):
        errors.append(f"{where}: neplatná súradnica {v!r}")
        return None
    return x


def _delete_spaces(c, wh, ids):
    if not ids:
        return
    p = {}
    lst = in_list("s", sorted(ids), p)
    used = c.column(f"SELECT DISTINCT s.code FROM {S}.space s WHERE s.id IN ({lst}) AND ("
                    f"EXISTS (SELECT 1 FROM {S}.location l WHERE l.space_id = s.id) OR "
                    f"EXISTS (SELECT 1 FROM {S}.pick_run r WHERE r.space_id = s.id) OR "
                    f"EXISTS (SELECT 1 FROM {S}.work_scope ws WHERE ws.space_id = s.id)) ORDER BY s.code", p)
    if used:
        raise _bad(f"Celky {', '.join(used[:_SAMPLE])} nie sú v importe, ale používajú ich lokácie, jazdy alebo "
                   "rozsah práce — uveď ich v importe alebo najprv presuň lokácie")
    remaining = set(ids)
    while remaining:                                   # najprv listy stromu
        p = {}
        lst = in_list("s", sorted(remaining), p)
        leaves = c.column(f"SELECT id FROM {S}.space s WHERE s.id IN ({lst}) AND NOT EXISTS "
                          f"(SELECT 1 FROM {S}.space ch WHERE ch.parent_id = s.id)", p)
        if not leaves:
            raise _bad("Celky na zmazanie majú podriadené celky mimo importu")
        p = {}
        c.execute(f"DELETE FROM {S}.space WHERE id IN ({in_list('s', leaves, p)})", p)
        remaining -= set(leaves)


def _delete_nodes(c, ids):
    for part in route_chunks(sorted(ids)):
        p = {}
        lst = in_list("n", part, p)
        c.execute(f"UPDATE {S}.location SET node_id = NULL WHERE node_id IN ({lst})", p)
        c.execute(f"DELETE FROM {S}.route_edge WHERE from_node_id IN ({lst}) OR to_node_id IN ({lst})", p)
        c.execute(f"DELETE FROM {S}.route_node WHERE id IN ({lst})", p)


def route_chunks(ids, n=900):
    return [ids[i:i + n] for i in range(0, len(ids), n)]


def import_space_model(c, ctx, *, warehouse_id, model=None, csv=None, scope=None):
    """Import priestorového modelu (docs/behaviour.md 3.5) v tvare export_model: spaces (code, name, level, parent,
    inner_rule, inner_params, stop_s), nodes (code, space, kind, entry, transfer_s, x, y, z), edges (from, to,
    meters, seconds, one_way, modes), locations (code, space, node, x, y, z), voliteľne travel_modes.
    Celky, uzly a hrany sa zakladajú alebo menia podľa kódu. scope = kód celku: všetko pod ním, čo import
    neuvádza, sa zmaže (spresnenie vnútra jednej haly); „*“ = celý model skladu. Vráti počty a nálezy kontroly.
    csv = ten istý model ako {časť: text CSV} (space_csv) namiesto model."""
    wh = warehouse_id
    _wh(c, wh)
    if (model is None) == (csv is None):
        raise _bad("Zadaj model (JSON) alebo csv (časti modelu v CSV), nie oboje")
    if csv is not None:
        from .space_csv import from_csv
        model = from_csv(csv)
    tms, spaces, nodes, edges, locs = _validate(c, wh, model)
    for code, name, sp in tms:
        if c.scalar(f"SELECT COUNT(*) FROM {S}.travel_mode WHERE code = %(c)s", {"c": code}):
            c.execute(f"UPDATE {S}.travel_mode SET name = %(n)s, speed_mps = %(s)s WHERE code = %(c)s",
                      {"c": code, "n": name, "s": sp})
        else:
            insert(c, "travel_mode", dict(code=code, name=name, speed_mps=sp), returning=False)
    cur_spaces, cur_nodes = _state(c, wh)
    if scope and scope != "*":
        if scope not in cur_spaces and scope not in {s["code"] for s in spaces}:
            raise _bad(f"Celok {scope} (scope) neexistuje")
    # celky: najprv založiť bez rodiča, potom nastaviť rodičov (poradie v importe nehrá rolu)
    ids = {k: v["id"] for k, v in cur_spaces.items()}
    for s in spaces:
        vals = dict(name=s["name"], level_name=s["level_name"], inner_rule=s["inner_rule"],
                    inner_params=json.dumps(s["inner_params"], sort_keys=True), stop_s=s["stop_s"])
        if s["code"] in ids:
            update(c, "space", ids[s["code"]], vals)
        else:
            ids[s["code"]] = insert(c, "space", dict(warehouse_id=wh, code=s["code"], **vals))
    by_id = {v: k for k, v in ids.items()}
    parents = {k: by_id.get(v["parent_id"]) for k, v in cur_spaces.items()}
    errors = []
    for s in spaces:
        if s["parent"] is not None and s["parent"] not in ids:
            errors.append(f"celok {s['code']}: nadradený celok {s['parent']} neexistuje")
        parents[s["code"]] = s["parent"]
    for code in sorted(parents):                         # cyklus v strome
        seen, x = set(), code
        while x is not None and x not in seen:
            seen.add(x)
            x = parents.get(x)
        if x is not None:
            errors.append(f"celok {code}: strom celkov má cyklus")
            break
    if errors:
        raise _bad(f"Model má {len(errors)} chýb", errors)
    for s in spaces:
        update(c, "space", ids[s["code"]], {"parent_id": ids[s["parent"]] if s["parent"] else None})
    if scope:
        scope_id = None if scope == "*" else ids[scope]
        sub = (set(ids.values()) if scope == "*" else _subtree(c, wh, scope_id))
    # uzly
    nids = {k: v["id"] for k, v in cur_nodes.items()}
    for n in nodes:
        if n["space"] not in ids:
            errors.append(f"uzol {n['code']}: celok {n['space']} neexistuje")
            continue
        vals = dict(space_id=ids[n["space"]], kind=n["kind"], is_entry=n["is_entry"], transfer_s=n["transfer_s"],
                    x=n["x"], y=n["y"], z=n["z"])
        if n["code"] in nids:
            update(c, "route_node", nids[n["code"]], vals)
        else:
            nids[n["code"]] = insert(c, "route_node", dict(warehouse_id=wh, code=n["code"], **vals))
    for e in edges:
        for k in ("from", "to"):
            if e[k] not in nids:
                errors.append(f"hrana {e['from']} → {e['to']}: uzol {e[k]} neexistuje")
    if errors:
        raise _bad(f"Model má {len(errors)} chýb", errors)
    # nahradenie vnútra celku scope: čo import pod ním neuvádza, zmizne
    if scope:
        keep_nodes = {nids[n["code"]] for n in nodes}
        keep_spaces = {ids[s["code"]] for s in spaces}
        p = {"w": wh}
        in_scope_nodes = {r.id for r in c.all(f"SELECT id, space_id FROM {S}.route_node WHERE warehouse_id = %(w)s",
                                              p) if r.space_id in sub or r.space_id == scope_id}
        _delete_nodes(c, in_scope_nodes - keep_nodes)
        keep_edges = {(nids[e["from"]], nids[e["to"]]) for e in edges}
        for r in c.all(f"SELECT id, from_node_id, to_node_id FROM {S}.route_edge WHERE warehouse_id = %(w)s", p):
            inside = r.from_node_id in in_scope_nodes and r.to_node_id in in_scope_nodes
            if inside and (r.from_node_id, r.to_node_id) not in keep_edges and \
                    (r.to_node_id, r.from_node_id) not in keep_edges:
                c.execute(f"DELETE FROM {S}.route_edge WHERE id = %(i)s", {"i": r.id})
        _delete_spaces(c, wh, sub - keep_spaces)
    # hrany
    added = changed = 0
    for e in edges:
        a, b = nids[e["from"]], nids[e["to"]]
        vals = dict(meters=e["meters"], seconds=e["seconds"], one_way=e["one_way"], modes=e["modes"])
        eid = c.scalar(f"SELECT id FROM {S}.route_edge WHERE from_node_id = %(a)s AND to_node_id = %(b)s",
                       {"a": a, "b": b})
        if eid is None and not e["one_way"]:
            eid = c.scalar(f"SELECT id FROM {S}.route_edge WHERE from_node_id = %(b)s AND to_node_id = %(a)s "
                           "AND one_way = %(f)s", {"a": a, "b": b, "f": False})
        if eid is None:
            insert(c, "route_edge", dict(warehouse_id=wh, from_node_id=a, to_node_id=b, **vals), returning=False)
            added += 1
        else:
            update(c, "route_edge", eid, vals)
            changed += 1
    # lokácie
    placed, missing = 0, []
    node_space = {}
    if locs:
        for r in c.all(f"SELECT id, space_id FROM {S}.route_node WHERE warehouse_id = %(w)s", {"w": wh}):
            node_space[r.id] = r.space_id
    for x in locs:
        loc = c.one(f"SELECT id, kind FROM {S}.location WHERE warehouse_id = %(w)s AND code = %(c)s",
                    {"w": wh, "c": x["code"]})
        if loc is None:
            missing.append(x["code"])
            continue
        if loc.kind == "tag":
            errors.append(f"lokácia {x['code']}: nálepka má miesto svojej lokácie regálu")
            continue
        node_id = nids.get(x["node"]) if x["node"] else None
        if x["node"] and node_id is None:
            errors.append(f"lokácia {x['code']}: uzol {x['node']} neexistuje")
            continue
        sid = ids.get(x["space"]) if x["space"] else (node_space.get(node_id) if node_id else None)
        if x["space"] and sid is None:
            errors.append(f"lokácia {x['code']}: celok {x['space']} neexistuje")
            continue
        update(c, "location", loc.id, dict(space_id=sid, node_id=node_id, x=x["x"], y=x["y"], z=x["z"]))
        placed += 1
    if errors:
        raise _bad(f"Model má {len(errors)} chýb", errors)
    route.bump(c, wh)
    return {"warehouse_id": wh, "spaces": len(spaces), "nodes": len(nodes), "edges_added": added,
            "edges_changed": changed, "locations": placed, "locations_missing": missing[:_SAMPLE],
            "findings": check_model(c, wh)}


def export_model(c, wh):
    """Celý model skladu v tvare pre import_space_model (deterministické poradie)."""
    sp = c.all(f"SELECT s.code, s.name, s.level_name, p.code AS parent, s.inner_rule, s.inner_params, s.stop_s "
               f"FROM {S}.space s LEFT JOIN {S}.space p ON p.id = s.parent_id WHERE s.warehouse_id = %(w)s "
               "ORDER BY s.code", {"w": wh})
    nodes = c.all(f"SELECT n.code, s.code AS space, n.kind, n.is_entry, n.transfer_s, n.x, n.y, n.z "
                  f"FROM {S}.route_node n JOIN {S}.space s ON s.id = n.space_id WHERE n.warehouse_id = %(w)s "
                  "ORDER BY n.code", {"w": wh})
    edges = c.all(f"SELECT a.code AS fc, b.code AS tc, e.meters, e.seconds, e.one_way, e.modes "
                  f"FROM {S}.route_edge e JOIN {S}.route_node a ON a.id = e.from_node_id "
                  f"JOIN {S}.route_node b ON b.id = e.to_node_id WHERE e.warehouse_id = %(w)s ORDER BY a.code, b.code",
                  {"w": wh})
    locs = c.all(f"SELECT l.code, s.code AS space, n.code AS node, l.x, l.y, l.z FROM {S}.location l "
                 f"JOIN {S}.space s ON s.id = l.space_id LEFT JOIN {S}.route_node n ON n.id = l.node_id "
                 "WHERE l.warehouse_id = %(w)s ORDER BY l.code", {"w": wh})
    tms = c.all(f"SELECT code, name, speed_mps FROM {S}.travel_mode ORDER BY code")

    def num(v):
        return None if v is None else float(v)

    def drop_none(d):
        return {k: v for k, v in d.items() if v is not None}
    return {
        "travel_modes": [{"code": t.code, "name": t.name, "speed_mps": num(t.speed_mps)} for t in tms],
        "spaces": [drop_none({"code": s.code, "name": s.name, "level": s.level_name, "parent": s.parent,
                              "inner_rule": s.inner_rule,
                              "inner_params": route._load(s.inner_params) or None, "stop_s": num(s.stop_s)})
                   for s in sp],
        "nodes": [drop_none({"code": n.code, "space": n.space, "kind": n.kind, "entry": bool(n.is_entry) or None,
                             "transfer_s": num(n.transfer_s), "x": num(n.x), "y": num(n.y), "z": num(n.z)})
                  for n in nodes],
        "edges": [drop_none({"from": e.fc, "to": e.tc, "meters": num(e.meters), "seconds": num(e.seconds),
                             "one_way": bool(e.one_way) or None,
                             "modes": e.modes.split(",") if e.modes else None}) for e in edges],
        "locations": [drop_none({"code": x.code, "space": x.space, "node": x.node, "x": num(x.x), "y": num(x.y),
                                 "z": num(x.z)}) for x in locs],
    }


# ------------------------------------------------------------------ šablóna bloku uličiek

_PATTERN = re.compile(r"\{(block|aisle|bay|level|side)(?::0?\d{0,2}d?)?\}")
TEMPLATE = {"aisles": int, "bays": int, "levels": int, "bay_m": "num", "aisle_pitch_m": "num", "aisle_m": "num",
            "level_h_m": "num", "lift_s_per_m": "num", "both_sides": bool, "traversal": ("serpentine", "return"),
            "level": str, "aisle_level": str, "pattern": str, "zone_code": str, "create_locations": bool,
            "kind": ("storage", "pick"), "walk_start": int, "walk_step": int, "x": "num", "y": "num"}


def _template(t):
    errors = []
    if not isinstance(t, dict):
        raise _bad("Šablóna musí byť objekt")
    for k in t:
        if k not in TEMPLATE:
            errors.append(f"neznámy parameter šablóny {k}")
    out = {"aisles": 1, "bays": 1, "levels": 1, "bay_m": 1.0, "aisle_pitch_m": 3.0, "aisle_m": None,
           "level_h_m": 1.0, "lift_s_per_m": 0.0, "both_sides": True, "traversal": "serpentine", "level": "blok",
           "aisle_level": "ulička", "pattern": "{block}-{aisle:02d}{side}-{bay:02d}-{level}", "zone_code": None,
           "create_locations": False, "kind": "storage", "walk_start": None, "walk_step": 10, "x": 0.0, "y": 0.0}
    for k, v in t.items():
        kind = TEMPLATE.get(k)
        if kind is None:
            continue
        if kind is int:
            if not isinstance(v, int) or isinstance(v, bool) or not 1 <= v <= 999:
                errors.append(f"{k}: celé číslo 1–999")
                continue
        elif kind == "num":
            if v is None and k == "aisle_m":
                continue
            try:
                v = float(D(v))
            except (ArithmeticError, ValueError, TypeError):
                errors.append(f"{k}: číslo")
                continue
            if v < 0 and k not in ("x", "y"):
                errors.append(f"{k}: nezáporné číslo")
                continue
        elif kind is bool:
            v = bool(v)
        elif kind is str:
            v = str(v).strip()
        elif v not in kind:
            errors.append(f"{k}: povolené {', '.join(kind)}")
            continue
        out[k] = v
    leftover = _PATTERN.sub("", out["pattern"])
    if "{" in leftover or "}" in leftover:
        errors.append("pattern: povolené sú iba {block}, {aisle}, {bay}, {level}, {side} (napr. {bay:02d})")
    if out["create_locations"] and not out["zone_code"]:
        errors.append("create_locations potrebuje zone_code")
    if out["aisles"] * out["bays"] * out["levels"] * (2 if out["both_sides"] else 1) > 50000:
        errors.append("šablóna by vytvorila viac ako 50 000 lokácií")
    if errors:
        raise _bad(f"Šablóna má {len(errors)} chýb", errors)
    return out


def _fmt(pattern, **vals):
    def sub(m):
        spec = m.group(0)[1:-1]
        name, _, fmt = spec.partition(":")
        return format(vals[name], fmt) if fmt else str(vals[name])
    return _PATTERN.sub(sub, pattern)


def generate_layout(c, ctx, *, warehouse_id, code, name=None, parent_code=None, template=None):
    """Blok uličiek zo šablóny (docs/behaviour.md 3.5): celok bloku (graf), celok každej uličky (súradnice), uzly na
    koncoch uličiek (vstupy), hrany pozdĺž uličky a medzi uličkami (vpredu; pri traversal = serpentine aj vzadu)
    a vstup bloku {code}-IN. Lokácie podľa vzoru kódu: existujúce sa umiestnia, s create_locations sa chýbajúce
    založia v zóne zone_code. walk_start nastaví aj walk_seq (hadovito). Opakované volanie blok prepíše."""
    wh = warehouse_id
    _wh(c, wh)
    t = _template(template or {})
    code = str(code).strip()
    if not _SPACE_CODE.match(code) or len(code) > 16:
        raise _bad("Kód bloku má 1–16 znakov A–Z, 0–9, _ a -")
    length = t["aisle_m"] if t["aisle_m"] is not None else t["bays"] * t["bay_m"]
    spaces = [{"code": code, "name": name or code, "level": t["level"], "parent": parent_code, "inner_rule": "graph"}]
    nodes = [{"code": f"{code}-IN", "space": code, "kind": "door", "entry": True, "x": t["x"], "y": t["y"]}]
    edges = []
    locs = []
    serp = t["traversal"] == "serpentine"
    sides = ("L", "R") if t["both_sides"] else ("",)
    for a in range(1, t["aisles"] + 1):
        ac = f"{code}-{a:02d}"
        spaces.append({"code": ac, "name": f"{name or code} {a}", "level": t["aisle_level"], "parent": code,
                       "inner_rule": "coords", "inner_params": {"lift_s_per_m": t["lift_s_per_m"]}
                       if t["lift_s_per_m"] else {}})
        nodes.append({"code": f"{ac}-F", "space": ac, "kind": "aisle_end", "entry": True, "x": 0, "y": 0})
        nodes.append({"code": f"{ac}-B", "space": ac, "kind": "aisle_end", "entry": serp, "x": 0, "y": length})
        edges.append({"from": f"{ac}-F", "to": f"{ac}-B", "meters": length})
        if a == 1:
            edges.append({"from": f"{code}-IN", "to": f"{ac}-F", "meters": 0})
        else:
            prev = f"{code}-{a - 1:02d}"
            edges.append({"from": f"{prev}-F", "to": f"{ac}-F", "meters": t["aisle_pitch_m"]})
            if serp:
                edges.append({"from": f"{prev}-B", "to": f"{ac}-B", "meters": t["aisle_pitch_m"]})
        bays = range(1, t["bays"] + 1)
        if serp and a % 2 == 0:
            bays = reversed(bays)
        for b in bays:
            for lv in range(1, t["levels"] + 1):
                for sd in sides:
                    locs.append({"code": _fmt(t["pattern"], block=code, aisle=a, bay=b, level=lv, side=sd),
                                 "space": ac, "x": 0, "y": (b - 0.5) * t["bay_m"],
                                 "z": (lv - 1) * t["level_h_m"]})
    if len({x["code"] for x in locs}) != len(locs):
        raise _bad("Vzor kódu dáva rovnaké kódy rôznym lokáciám — doplň {aisle}, {bay}, {level} alebo {side}")
    created = 0
    if t["create_locations"]:
        zone = c.scalar(f"SELECT id FROM {S}.zone WHERE warehouse_id = %(w)s AND code = %(z)s",
                        {"w": wh, "z": t["zone_code"]})
        if zone is None:
            raise DomainError("not_found", f"Zóna {t['zone_code']} neexistuje")
        for x in locs:
            if not c.scalar(f"SELECT COUNT(*) FROM {S}.location WHERE warehouse_id = %(w)s AND code = %(c)s",
                            {"w": wh, "c": x["code"]}):
                insert(c, "location", dict(warehouse_id=wh, zone_id=zone, code=x["code"], kind=t["kind"]),
                       returning=False)
                created += 1
    res = import_space_model(c, ctx, warehouse_id=wh, scope=None,
                             model={"spaces": spaces, "nodes": nodes, "edges": edges, "locations": locs})
    if t["walk_start"] is not None:
        for i, x in enumerate(locs):
            c.execute(f"UPDATE {S}.location SET walk_seq = %(s)s WHERE warehouse_id = %(w)s AND code = %(c)s",
                      {"s": t["walk_start"] + i * t["walk_step"], "w": wh, "c": x["code"]})
    return {"code": code, "aisles": t["aisles"], "locations": len(locs), "created": created,
            "placed": res["locations"], "missing": res["locations_missing"], "findings": res["findings"]}


# ------------------------------------------------------------------ poradie lokácií z modelu

def _loc_rows(c, wh):
    rows = c.all(f"SELECT id FROM {S}.location WHERE warehouse_id = %(w)s AND kind <> 'tag' AND is_active = %(t)s "
                 "AND space_id IS NOT NULL", {"w": wh, "t": True})
    return route.locations(c, [r.id for r in rows])


def _to_node(m, loc, nid, modes):
    best = None
    for na, sa, _ in m.anchors(loc, modes[0]):
        d = m.node_cost(na, nid, modes)
        if d is not None and (best is None or sa + d[0] < best):
            best = sa + d[0]
    return best


def derive_walk_seq(c, ctx, *, warehouse_id, start_code=None, step=10):
    """Poradie lokácií walk_seq z modelu (docs/behaviour.md 3.5): prechod stromom celkov od začiatku trasy
    (start_code, inak nastavenie route_start, inak prvá lokácia podľa doterajšieho poradia); na každej úrovni sa
    ide k najbližšiemu ďalšiemu celku alebo lokácii. Lokácie bez celku ostanú, ako sú."""
    wh = warehouse_id
    _wh(c, wh)
    m = route.model(c, wh)
    if m is None:
        raise _bad("Sklad nemá priestorový model — walk_seq sa zadáva ručne")
    step = int(step)
    if step < 1:
        raise _bad("step musí byť aspoň 1")
    modes = route.modes_of(m, None)
    locs = _loc_rows(c, wh)
    by_space = {}
    for loc in sorted(locs.values(), key=route._walk_key):
        by_space.setdefault(loc["space_id"], []).append(loc)
    has = {}

    def count(sid):
        if sid not in has:
            has[sid] = len(by_space.get(sid, [])) + sum(count(ch) for ch in m.children.get(sid, []))
        return has[sid]

    def first(sid):
        own = by_space.get(sid, [])
        cands = own[:1] + [first(ch) for ch in m.children.get(sid, []) if count(ch)]
        return min(cands, key=route._walk_key)

    def cost_space(cur, sid):
        ents = [n for n in m.entries.get(sid, [])]
        if ents:
            ds = [d for d in (_to_node(m, cur, n, modes) for n in ents) if d is not None]
            if ds:
                return min(ds)
        r = m.cost(cur, first(sid), modes)
        return r[0] if r else route.INF

    def walk(sid, cur):
        items = [("l", x) for x in by_space.get(sid, [])] + \
                [("s", ch) for ch in m.children.get(sid, []) if count(ch)]
        out = []
        while items:
            if cur is None:
                pick = min(items, key=lambda it: route._walk_key(it[1] if it[0] == "l" else first(it[1])))
            else:
                def key(it):
                    if it[0] == "l":
                        r = m.cost(cur, it[1], modes)
                        d = r[0] if r else route.INF
                    else:
                        d = cost_space(cur, it[1])
                    return (d, route._walk_key(it[1] if it[0] == "l" else first(it[1])))
                pick = min(items, key=key)
            items.remove(pick)
            if pick[0] == "l":
                out.append(pick[1])
                cur = pick[1]
            else:
                sub = walk(pick[1], cur)
                out += sub
                cur = sub[-1] if sub else cur
        return out

    start = start_code or setting(c, wh, "route_start")
    cur = None
    if start:
        sid = c.scalar(f"SELECT id FROM {S}.location WHERE warehouse_id = %(w)s AND code = %(c)s",
                       {"w": wh, "c": start})
        if sid is None:
            raise DomainError("not_found", f"Lokácia {start} neexistuje")
        cur = route.locations(c, [sid])[sid]
    order = []
    roots = [r for r in m.children.get(None, []) if count(r)]
    while roots:
        if cur is None:
            nxt = min(roots, key=lambda r: route._walk_key(first(r)))
        else:
            nxt = min(roots, key=lambda r: (cost_space(cur, r), route._walk_key(first(r))))
        roots.remove(nxt)
        sub = walk(nxt, cur)
        order += sub
        cur = sub[-1] if sub else cur
    for i, loc in enumerate(order, 1):
        c.execute(f"UPDATE {S}.location SET walk_seq = %(s)s WHERE id = %(i)s", {"s": i * step, "i": loc["id"]})
    return {"warehouse_id": wh, "locations": len(order), "first": order[0]["code"] if order else None,
            "last": order[-1]["code"] if order else None}


# ------------------------------------------------------------------ kontroly modelu

def check_model(c, wh):
    """Nálezy v modeli skladu (docs/behaviour.md 3.5): [{"check", "count", "sample"}]; prázdny zoznam = v poriadku."""
    m = route.Model(c, wh)                       # vždy čerstvý (kontrola po zmene v tej istej transakcii)
    if not m.spaces:
        return []
    out = []

    def add(check, items):
        items = sorted(items)
        if items:
            out.append({"check": check, "count": len(items), "sample": items[:_SAMPLE]})
    add("location_without_space", c.column(
        f"SELECT code FROM {S}.location WHERE warehouse_id = %(w)s AND kind <> 'tag' AND is_active = %(t)s "
        "AND space_id IS NULL", {"w": wh, "t": True}))
    known = set(m.speeds)
    bad_modes = set()
    for r in c.all(f"SELECT modes FROM {S}.route_edge WHERE warehouse_id = %(w)s AND modes IS NOT NULL", {"w": wh}):
        bad_modes |= {x for x in r.modes.split(",") if x and x not in known}
    add("unknown_travel_mode", bad_modes)
    add("space_without_entry", [m.spaces[s]["code"] for s, ns in m.nodes_in.items()
                                if m.spaces[s]["parent_id"] is not None and not m.entries.get(s)])
    # súvislosť grafu (bez ohľadu na smer)
    undirected = {n: set() for n in m.nodes}
    for a, lst in m.adj.items():
        for b, *_ in lst:
            undirected[a].add(b)
            undirected[b].add(a)
    comps, seen = [], set()
    for n in sorted(m.nodes):
        if n in seen:
            continue
        comp, todo = set(), [n]
        while todo:
            x = todo.pop()
            if x not in comp:
                comp.add(x)
                todo += undirected[x] - comp
        seen |= comp
        comps.append(comp)
    if len(comps) > 1:
        comps.sort(key=lambda s: (-len(s), min(s)))
        add("disconnected_nodes", [m.nodes[x]["code"] for comp in comps[1:] for x in comp])
    # lokácie, ku ktorým sa nedá doraziť (vnútro celku ich nevie umiestniť k uzlu)
    modes = route.modes_of(m, None)
    locs = _loc_rows(c, wh)
    if m.nodes:
        add("unreachable_location", [x["code"] for x in locs.values() if not m.anchors(x, modes[0])])
    # záporná cena (dáta zapísané mimo importu): najkratšie cesty by nemali zmysel; nula je v poriadku (spoločný bod)
    neg = {f"{m.nodes[a]['code']}->{m.nodes[b]['code']}" for a, lst in m.adj.items()
           for b, em, es, _ in lst if (em or 0) < 0 or (es or 0) < 0}
    for sp in m.spaces.values():
        p = sp["params"] or {}
        if (sp["stop_s"] is not None and sp["stop_s"] < 0) or any(
                isinstance(p.get(k), (int, float)) and p[k] < 0 for k in INNER_PARAMS if INNER_PARAMS[k] == "num"):
            neg.add(sp["code"])
    neg |= {f"{k} ({v})" for k, v in m.speeds.items() if v <= 0}
    add("negative_cost", neg)
    # spôsob presunu (predvolený aj z platných pravidiel), ktorým sa k lokácii nedá dostať a vrátiť
    if m.nodes and comps:
        docks = [n for n in m.nodes if m.nodes[n]["kind"] == "dock"] or [min(comps[0])]
        chosen = {modes} | {route.modes_of(m, r["params"]["travel_mode"]) for r in pickrules.active(c, wh)
                            if r["params"].get("travel_mode")}
        bad = set()
        for ms in sorted(chosen):
            there, back = _reach(m, docks, ms, False), _reach(m, docks, ms, True)
            for x in locs.values():
                a = [n for n, *_ in m.anchors(x, ms[0])]
                if a and not (any(n in there for n in a) and any(n in back for n in a)):
                    bad.add(f"{x['code']} ({','.join(ms)})")
        add("mode_cannot_reach", bad)
    return out


def _reach(m, starts, modes, reverse):
    """Uzly dosiahnuteľné zo starts (reverse: z ktorých sa do starts dá dostať) iba spôsobmi modes; začína a končí
    sa prvým, ostatné len cez uzol s prestupom."""
    edges = {n: [] for n in m.nodes}
    for a, lst in m.adj.items():
        for b, _, _, em in lst:
            if reverse:
                edges[b].append((a, em))
            else:
                edges[a].append((b, em))
    seen, todo = set(), [(n, 0) for n in starts]
    while todo:
        n, mi = todo.pop()
        if (n, mi) in seen:
            continue
        seen.add((n, mi))
        if m.nodes[n]["transfer_s"] is not None:
            todo += [(n, mj) for mj in range(len(modes)) if mj != mi]
        todo += [(b, mi) for b, em in edges[n] if em is None or modes[mi] in em]
    return {n for n, mi in seen if mi == 0}
