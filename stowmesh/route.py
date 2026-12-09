"""Priestorový model a trasa (docs/behaviour.md 3.5): vzdialenosť a čas medzi lokáciami a poradie zastávok jazdy.

Model skladu = strom celkov (space), uzly (route_node) a hrany (route_edge) s metrami a/alebo sekundami, smerom
a povolenými spôsobmi presunu. Lokácia sa do grafu dostane:
  * cez svoj uzol (location.node_id) — najvyšší detail;
  * inak pravidlom vnútra svojho celku k uzlom celku (vstupom), prípadne k vstupom najbližšieho nadradeného
    celku, ktorý vstupy má: coords (súradnice, pravouhlo), sequence (walk_seq × krok, uzol má poradie v x),
    fixed (pevné metre/sekundy). Dve lokácie toho istého celku sa porovnajú aj priamo jeho pravidlom.
Najkratšia cesta (Dijkstra) beží nad stavmi (uzol, spôsob presunu): na uzle s transfer_s sa dá prestúpiť
(napr. pešo → auto na parkovisku); začína a končí sa prvým spôsobom zo zoznamu. Optimalizuje sa čas.

Sklad bez celkov model nemá — poradie je podľa walk_seq ako doteraz (docs/behaviour.md 3.5).

Výpočet je v Pythone a deterministický (rovnaké poradie na PG aj MSSQL, Linuxe aj Windows). Model sa drží
v pamäti procesu podľa verzie modelu (nastavenie route_version, každá zmena dá novú); najkratšie cesty sa
predpočítajú po celkoch podľa ich obsahu (route_cells), takže po zmene sa prepočíta iba zmenený celok.
"""
import json
import time
import uuid
from collections import OrderedDict

from .core import S, in_list, setting
from .db import PG
from .route_cells import Cells

INF = float("inf")
EXACT_MAX = 10              # do toľkých zastávok presné poradie (Held–Karp), nad to heuristika
TIME_LIMIT_S = 1.0          # časový limit heuristiky (2-opt)
_MODELS = OrderedDict()
_MAX_MODELS = 16


def _f(v):
    return None if v is None else float(v)


def _load(v):
    return v if isinstance(v, dict) else json.loads(v or "{}")


class Model:
    def __init__(self, c, wh):
        self.wh = wh
        self.speeds = {r.code: float(r.speed_mps) for r in c.all(f"SELECT code, speed_mps FROM {S}.travel_mode")}
        self.default_speed = float(setting(c, wh, "pick_speed_mps"))
        self.default_stop = float(setting(c, wh, "pick_stop_s"))
        self.spaces = {r.id: {**r, "params": _load(r.inner_params)} for r in c.all(
            f"SELECT id, code, parent_id, level_name, inner_rule, inner_params, stop_s FROM {S}.space "
            "WHERE warehouse_id = %(w)s", {"w": wh})}
        self.nodes = {r.id: dict(r) for r in c.all(
            f"SELECT id, space_id, code, kind, is_entry, transfer_s, x, y, z FROM {S}.route_node "
            "WHERE warehouse_id = %(w)s", {"w": wh})}
        for n in self.nodes.values():
            n["is_entry"] = bool(n["is_entry"])
            for k in ("x", "y", "z", "transfer_s"):
                n[k] = _f(n[k])
        self.adj = {n: [] for n in self.nodes}
        arcs = []
        for e in c.all(f"SELECT from_node_id, to_node_id, meters, seconds, one_way, modes FROM {S}.route_edge "
                       "WHERE warehouse_id = %(w)s ORDER BY id", {"w": wh}):
            modes = frozenset(x.strip() for x in e.modes.split(",") if x.strip()) if e.modes else None
            item = (_f(e.meters), _f(e.seconds), modes)
            self.adj[e.from_node_id].append((e.to_node_id, *item))
            arcs.append((e.from_node_id, e.to_node_id, *item))
            if not e.one_way:
                self.adj[e.to_node_id].append((e.from_node_id, *item))
                arcs.append((e.to_node_id, e.from_node_id, *item))
        self.cells = Cells({s: r["parent_id"] for s, r in self.spaces.items()},
                           {n: r["space_id"] for n, r in self.nodes.items()},
                           {n: r["transfer_s"] for n, r in self.nodes.items()}, arcs, self.speed)
        self.nodes_in, self.entries = {}, {}
        for nid in sorted(self.nodes):
            n = self.nodes[nid]
            self.nodes_in.setdefault(n["space_id"], []).append(nid)
            if n["is_entry"]:
                self.entries.setdefault(n["space_id"], []).append(nid)
        self.children = {}
        for sid in sorted(self.spaces):
            self.children.setdefault(self.spaces[sid]["parent_id"], []).append(sid)

    # ---------------------------------------------------------------- strom
    def ancestors(self, sid):
        out = []
        while sid is not None and sid not in out:
            out.append(sid)
            sid = self.spaces[sid]["parent_id"]
        return out

    def top(self, sid):
        a = self.ancestors(sid)
        return a[-1] if a else None

    def at_level(self, sid, level):
        for x in self.ancestors(sid):
            if self.spaces[x]["level_name"] == level:
                return x
        return None

    def stop_s(self, sid):
        for x in self.ancestors(sid):
            if self.spaces[x]["stop_s"] is not None:
                return float(self.spaces[x]["stop_s"])
        return self.default_stop

    def speed(self, mode):
        return self.speeds.get(mode, self.default_speed)

    # ---------------------------------------------------------------- vnútro celku
    def _inner(self, sid, a, b):
        """(metre, sekundy navyše) medzi bodmi a, b vnútri celku sid podľa jeho pravidla; None = nevie."""
        sp = self.spaces[sid]
        rule, p = sp["inner_rule"], sp["params"]
        lift = float(p.get("lift_s_per_m", 0))
        dz = abs((a.get("z") or 0) - (b.get("z") or 0)) * lift
        if rule == "coords":
            if None in (a.get("x"), a.get("y"), b.get("x"), b.get("y")):
                return None
            dx, dy = abs(a["x"] - b["x"]), abs(a["y"] - b["y"])
            m = (dx * dx + dy * dy) ** 0.5 if p.get("metric") == "straight" else dx + dy
            return m, dz
        if rule == "sequence":
            pa, pb = a.get("pos"), b.get("pos")
            if pa is None or pb is None:
                return None
            return abs(pa - pb) * float(p.get("step_m", 1.0)), dz
        if rule == "fixed":
            return float(p.get("move_m", 0)), float(p.get("move_s", 0)) + dz
        return None                                            # graph: lokácia potrebuje svoj uzol

    def _node_point(self, nid, rule):
        n = self.nodes[nid]
        return {"x": n["x"], "y": n["y"], "z": n["z"], "pos": n["x"] if rule == "sequence" else None}

    def anchors(self, loc, mode):
        """Kde lokácia vstupuje do grafu: [(uzol, sekundy, metre)]."""
        if loc["node_id"] is not None:
            return [(loc["node_id"], 0.0, 0.0)]
        sid = loc["space_id"]
        if sid is None or sid not in self.spaces:
            return []
        rule = self.spaces[sid]["inner_rule"]
        targets = list(self.nodes_in.get(sid, []))
        for anc in self.ancestors(sid)[1:]:
            if targets and any(self.nodes[t]["is_entry"] for t in targets):
                break
            targets += self.entries.get(anc, [])
        out = []
        for t in targets:
            d = self._inner(sid, loc, self._node_point(t, rule))
            if d is not None:
                out.append((t, d[0] / self.speed(mode) + d[1], d[0]))
        return out

    # ---------------------------------------------------------------- graf
    def node_cost(self, a, b, modes):
        """(sekundy, metre) z uzla a do uzla b (route_cells: predpočet po celkoch); None = nedá sa doraziť."""
        return self.cells.path(a, b, tuple(modes))

    def cost(self, a, b, modes):
        """(sekundy, metre) z lokácie a do lokácie b (riadky z locations()); None = nedá sa doraziť."""
        if a["effective_id"] == b["effective_id"]:
            return 0.0, 0.0
        m0 = modes[0]
        best = None
        sid = a["space_id"]
        if sid is not None and sid == b["space_id"] and sid in self.spaces:
            if a["node_id"] is not None and a["node_id"] == b["node_id"]:
                lift = float(self.spaces[sid]["params"].get("lift_s_per_m", 0))
                return abs((a["z"] or 0) - (b["z"] or 0)) * lift, 0.0
            if a["node_id"] is None and b["node_id"] is None:
                d = self._inner(sid, a, b)
                if d is not None:
                    best = (d[0] / self.speed(m0) + d[1], d[0])
        bs = self.anchors(b, m0)
        if not bs:
            return best
        for na, sa, ma in self.anchors(a, m0):
            for nb, sb, mb in bs:
                d = self.node_cost(na, nb, modes)
                if d is None:
                    continue
                total = (sa + d[0] + sb, ma + d[1] + mb)
                if best is None or total[0] < best[0]:
                    best = total
        return best


def model(c, wh):
    """Model skladu alebo None, ak sklad celky nemá."""
    version = setting(c, wh, "route_version")
    db = c.scalar("SELECT current_database()" if c.dialect == PG else "SELECT DB_NAME()")
    ov = getattr(c, "setting_overrides", None)
    key = (c.dialect, db, wh, version, tuple(sorted((k, v) for (w, k), v in ov.items() if w == wh)) if ov else ())
    m = _MODELS.get(key)
    if m is None:
        m = Model(c, wh)
        _MODELS[key] = m
        if len(_MODELS) > _MAX_MODELS:
            _MODELS.popitem(last=False)
    else:
        _MODELS.move_to_end(key)
    return m if m.spaces else None


def bump(c, wh):
    """Zmena modelu skladu: nová verzia (vyrovnávacia pamäť sa nepoužije). Verzia je náhodná, nie počítadlo:
    model načítaný v transakcii, ktorá sa potom vrátila, by inak platil pre inú zmenu s rovnakým číslom."""
    v = uuid.uuid4().hex
    p = {"w": wh, "n": "route_version", "v": v}
    if not c.execute(f"UPDATE {S}.setting SET value = %(v)s WHERE warehouse_id = %(w)s AND name = %(n)s", p):
        c.execute(f"INSERT INTO {S}.setting (warehouse_id, name, value) VALUES (%(w)s, %(n)s, %(v)s)", p)
    return v


def locations(c, ids):
    """Údaje lokácií pre trasu (nálepka = jej lokácia regálu)."""
    out = {}
    ids = sorted(set(ids))
    for i in range(0, len(ids), 900):
        p = {}
        for r in c.all(f"""
SELECT l.id, le.effective_id, el.code, el.walk_seq, el.space_id, el.node_id, el.x, el.y, el.z, el.zone_id
  FROM {S}.location l
  JOIN {S}.location_effective le ON le.id = l.id
  JOIN {S}.location el ON el.id = le.effective_id
 WHERE l.id IN ({in_list('l', ids[i:i + 900], p)})""", p):
            out[r.id] = {"id": r.id, "effective_id": r.effective_id, "code": r.code, "walk_seq": r.walk_seq,
                         "space_id": r.space_id, "node_id": r.node_id, "x": _f(r.x), "y": _f(r.y), "z": _f(r.z),
                         "zone_id": r.zone_id, "pos": _f(r.walk_seq)}
    return out


def modes_of(m, travel_mode):
    """Zoznam spôsobov presunu jazdy (prvý = ním sa začína a končí, ostatné cez prestup); bez zadania všetky
    spôsoby skladu od najpomalšieho (začína sa pešo), alebo 'walk', ak sklad žiadne nemá."""
    if travel_mode:
        return tuple(x.strip() for x in str(travel_mode).split(",") if x.strip())
    return tuple(sorted(m.speeds, key=lambda k: (m.speeds[k], k))) if m and m.speeds else ("walk",)


# ------------------------------------------------------------------ poradie zastávok

def _walk_key(loc):
    return (loc["walk_seq"] is None, loc["walk_seq"] or 0, loc["code"], loc["id"])


def _path_cost(order, d, s, e):
    if not order:
        return 0.0
    total = d[s][order[0]] if s is not None else 0.0
    for a, b in zip(order, order[1:]):
        total += d[a][b]
    if e is not None:
        total += d[order[-1]][e]
    return total


def _held_karp(idx, d, s, e):
    n = len(idx)
    dp = {}
    for j in range(n):
        dp[(1 << j, j)] = (d[s][idx[j]] if s is not None else 0.0, None)
    for mask in range(1, 1 << n):
        for j in range(n):
            cur = dp.get((mask, j))
            if cur is None:
                continue
            for k in range(n):
                if mask & (1 << k):
                    continue
                nm = mask | (1 << k)
                v = cur[0] + d[idx[j]][idx[k]]
                old = dp.get((nm, k))
                if old is None or v < old[0]:
                    dp[(nm, k)] = (v, j)
    full = (1 << n) - 1
    best, bj = INF, 0
    for j in range(n):
        v = dp[(full, j)][0] + (d[idx[j]][e] if e is not None else 0.0)
        if v < best:
            best, bj = v, j
    out, mask, j = [], full, bj
    while j is not None:
        out.append(idx[j])
        prev = dp[(mask, j)][1]
        mask &= ~(1 << j)
        j = prev
    return out[::-1]


def _heuristic(idx, d, s, e, deadline):
    rest = list(idx)
    order, cur = [], s
    if cur is None:
        order.append(rest.pop(0))
        cur = order[0]
    while rest:
        nxt = min(rest, key=lambda k: (d[cur][k], k))
        rest.remove(nxt)
        order.append(nxt)
        cur = nxt
    improved = True
    while improved and time.monotonic() < deadline:
        improved = False
        base = _path_cost(order, d, s, e)
        for i in range(len(order) - 1):
            for j in range(i + 1, len(order)):
                cand = order[:i] + order[i:j + 1][::-1] + order[j + 1:]
                c2 = _path_cost(cand, d, s, e)
                if c2 < base - 1e-9:
                    order, base, improved = cand, c2, True
            if time.monotonic() >= deadline:
                break
    return order


def _solve(idx, d, s, e, deadline):
    if len(idx) <= 1:
        return list(idx)
    if len(idx) <= EXACT_MAX:
        return _held_karp(idx, d, s, e)
    return _heuristic(idx, d, s, e, deadline)


def _solve_tree(m, locs, idx, d, s, e, deadline, depth=0):
    """Nad EXACT_MAX zastávok sa celky neopúšťajú zbytočne (docs/behaviour.md 3.5): heuristika určí poradie celkov
    na danej úrovni stromu (podľa prvej návštevy), každý celok sa potom prejde celý a rovnako sa ide hlbšie."""
    if len(idx) <= EXACT_MAX:
        return _solve(idx, d, s, e, deadline)
    rough = _heuristic(idx, d, s, e, deadline)

    def key(i):
        sid = locs[i]["space_id"]
        path = m.ancestors(sid)[::-1] if sid in m.spaces else []
        return path[depth] if len(path) > depth else None
    groups = {}
    for i in rough:
        groups.setdefault(key(i), []).append(i)
    if len(groups) == 1:
        if next(iter(groups)) is None:
            return rough
        return _solve_tree(m, locs, idx, d, s, e, deadline, depth + 1)
    order, cur = [], s
    for gi, g in enumerate(groups.values()):
        last = gi == len(groups) - 1
        part = _solve_tree(m, locs, g, d, cur, e if last else None, deadline, depth + 1)
        order += part
        cur = part[-1]
    return order


def sequence(c, wh, location_ids, *, start=None, end=None, travel_mode=None, classes=None, no_return=False):
    """Poradie zastávok (lokácie) jazdy: (zoradené lokácie, sekundy cesty alebo None, metre alebo None).
    classes: {lokácia: poradie triedy} (ťažké najprv = 0, bežné = 1, krehké nakoniec = 2).
    no_return: do celku najvyššej úrovne sa jazda nevracia."""
    ids = list(dict.fromkeys(location_ids))
    m = model(c, wh)
    locs = locations(c, ids + [x for x in (start, end) if x is not None])
    base = sorted(ids, key=lambda i: _walk_key(locs[i]))
    if m is None or not ids:
        if classes:
            base.sort(key=lambda i: classes.get(i, 1))
        return base, None, None
    modes = modes_of(m, travel_mode)
    pts = base + [x for x in (start, end) if x is not None]
    d, dm = {}, {}
    for a in pts:
        d[a], dm[a] = {}, {}
        for b in pts:
            r = m.cost(locs[a], locs[b], modes) if a != b else (0.0, 0.0)
            d[a][b], dm[a][b] = (r[0], r[1]) if r is not None else (1e7, 0.0)
    deadline = time.monotonic() + TIME_LIMIT_S
    groups = [base]
    if classes:
        keys = sorted({classes.get(i, 1) for i in base})
        groups = [[i for i in base if classes.get(i, 1) == k] for k in keys]
    order, cur = [], start
    for gi, g in enumerate(groups):
        last = gi == len(groups) - 1
        part = _solve_tree(m, locs, g, d, cur, end if last else None, deadline)
        if no_return:
            tops = list(dict.fromkeys(m.top(locs[i]["space_id"]) for i in part))
            part2, cur2 = [], cur
            for ti, t in enumerate(tops):
                sub = [i for i in part if m.top(locs[i]["space_id"]) == t]
                sub = _solve_tree(m, locs, sub, d, cur2, end if (last and ti == len(tops) - 1) else None, deadline)
                part2 += sub
                cur2 = sub[-1]
            part = part2
        order += part
        cur = order[-1] if order else cur
    seconds = _path_cost(order, d, start, end)
    meters = _path_cost(order, dm, start, end)
    stops = sum(m.stop_s(locs[i]["space_id"]) if locs[i]["space_id"] in m.spaces else m.default_stop
                for i in order)
    return order, round(seconds + stops, 1), round(meters, 1)


def estimate(c, wh, location_ids, travel_mode=None):
    """Rýchly odhad času jazdy (s) cez zastávky: najbližší sused, bez vylepšenia — pri plnení jazdy."""
    ids = list(dict.fromkeys(location_ids))
    m = model(c, wh)
    stop = float(setting(c, wh, "pick_stop_s"))
    if m is None or not ids:
        return len(ids) * stop
    locs = locations(c, ids)
    modes = modes_of(m, travel_mode)
    rest = sorted(ids, key=lambda i: _walk_key(locs[i]))
    cur, total = rest.pop(0), 0.0
    while rest:
        best = min(rest, key=lambda k: ((m.cost(locs[cur], locs[k], modes) or (1e7,))[0], k))
        total += (m.cost(locs[cur], locs[best], modes) or (1e7,))[0]
        rest.remove(best)
        cur = best
    return total + sum(m.stop_s(locs[i]["space_id"]) if locs[i]["space_id"] in m.spaces else stop for i in ids)
