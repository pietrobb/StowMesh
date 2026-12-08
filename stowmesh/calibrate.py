"""Kalibrácia modelu priestoru z časov skenov (design/08 kap. 6.5, E5).

Pick = tovar vzatý z regálu (picksim.SHELF_TAKE: aj zber na vozík, nie pick z vozíka do balíka na triedení či
spojení). Prechod = dva po sebe idúce picky toho istého skladníka v tej istej jazde (bez jazdy v tej istej výdajke) na rôznych
miestach, najviac max_gap_s od seba. Skutočné sekundy = čas prvého picku na novom mieste − čas posledného picku na
predošlom; model = cesta podľa modelu priestoru + zastávka na novom mieste (rovnaký výpočet ako pri trase jazdy).

Celkový faktor = medián (skutočné / model) všetkých prechodov — ľudia sú pomalší či rýchlejší rovnomerne. Odchýlka
skupiny = (súčet skutočných / súčet modelu) / faktor − 1. Skupiny: celok, v ktorom prechod prebehol (najmenší celok
obsahujúci obe miesta), a hrany grafu na ceste prechodu. Nadbytok hrany = priemer (skutočné − faktor × model) cez
prechody, ktoré ňou idú; návrh = sekundy hrany + nadbytok. Poradie: označené (aspoň min_hops prechodov a odchýlka
aspoň threshold) a podľa nadbytku na prechod. Hrany, ktorými idú presne tie isté prechody, sa rozlíšiť nedajú.
Nič sa nezapisuje; výsledok je deterministický.
"""
import heapq
import statistics
from datetime import date, datetime, time, timedelta

from . import picksim, route
from .core import S, DomainError

INF = float("inf")


class _Graph:
    """Celý graf s identitou hrán: najkratšia cesta (rovnaká ako route_cells) aj so zoznamom hrán."""

    def __init__(self, c, wh, m, modes):
        self.m, self.modes = m, modes
        self.out = {n: [] for n in m.nodes}
        self.edges = {}
        for e in c.all(f"SELECT id, from_node_id, to_node_id, meters, seconds, one_way, modes FROM {S}.route_edge "
                       "WHERE warehouse_id = %(w)s ORDER BY id", {"w": wh}):
            em = frozenset(x.strip() for x in e.modes.split(",") if x.strip()) if e.modes else None
            item = (route._f(e.meters), route._f(e.seconds), em, e.id)
            self.edges[e.id] = {"id": e.id, "from": m.nodes[e.from_node_id]["code"],
                                "to": m.nodes[e.to_node_id]["code"], "meters": item[0], "seconds": item[1],
                                "one_way": bool(e.one_way)}
            self.out[e.from_node_id].append((e.to_node_id, *item))
            if not e.one_way:
                self.out[e.to_node_id].append((e.from_node_id, *item))
        self._trees = {}

    def _tree(self, a):
        t = self._trees.get(a)
        if t is not None:
            return t
        dist, prev = {(a, 0): 0.0}, {}
        heap = [(0.0, a, 0)]
        while heap:
            s, n, mi = heapq.heappop(heap)
            if dist[(n, mi)] < s:
                continue
            steps = []
            tr = self.m.nodes[n]["transfer_s"]
            if tr is not None:
                steps += [(n, mj, tr, None) for mj in range(len(self.modes)) if mj != mi]
            mode = self.modes[mi]
            for v, em, es, emodes, eid in self.out[n]:
                if emodes is None or mode in emodes:
                    steps.append((v, mi, es if es is not None else (em or 0.0) / self.m.speed(mode), eid))
            for v, mj, sec, eid in steps:
                ns = s + sec
                if ns < dist.get((v, mj), INF):
                    dist[(v, mj)] = ns
                    prev[(v, mj)] = ((n, mi), eid, sec)
                    heapq.heappush(heap, (ns, v, mj))
        t = self._trees[a] = (dist, prev)
        return t

    def path(self, a, b):
        """[(hrana, sekundy na nej)] z uzla a do uzla b (začína a končí sa prvým spôsobom)."""
        dist, prev = self._tree(a)
        if (b, 0) not in dist:
            return None
        out, k = [], (b, 0)
        while k != (a, 0):
            k, eid, sec = prev[k]
            if eid is not None:
                out.append((eid, sec))
        return out[::-1]

    def hop(self, la, lb):
        """Ako route.Model.cost, navyše hrany cesty: (sekundy, [(hrana, sekundy)]) alebo None."""
        m, m0 = self.m, self.modes[0]
        best, sid = None, la["space_id"]
        if sid is not None and sid == lb["space_id"] and sid in m.spaces:
            if la["node_id"] is not None and la["node_id"] == lb["node_id"]:
                return m.cost(la, lb, self.modes)[0], []
            if la["node_id"] is None and lb["node_id"] is None:
                d = m._inner(sid, la, lb)
                if d is not None:
                    best = (d[0] / m.speed(m0) + d[1], [])
        bs = m.anchors(lb, m0)
        for na, sa, _ in (m.anchors(la, m0) if bs else []):
            for nb, sb, _ in bs:
                d = m.node_cost(na, nb, self.modes)
                if d is not None and (best is None or sa + d[0] + sb < best[0]):
                    best = (sa + d[0] + sb, (na, nb))
        if best is None or not isinstance(best[1], tuple):
            return best
        return best[0], self.path(*best[1]) or []


def _lca(m, a, b):
    if a is None or b is None or a not in m.spaces or b not in m.spaces:
        return None
    ca = set(m.ancestors(a))
    return next((s for s in m.ancestors(b) if s in ca), None)


def _stops(c, wh, a, b):
    """Zastávky dňa: po sebe idúce picky skladníka na tom istom mieste v tej istej jazde zlúčené do jednej."""
    rows = c.all(f"""
SELECT m.id, m.occurred_at, m.user_id, m.from_location_id AS loc, le.effective_id AS place, l.order_id,
       t.pick_run_id
  FROM {S}.stock_movement m
  JOIN {S}.outbound_line l ON l.id = m.outbound_line_id
  JOIN {S}.location_effective le ON le.id = m.from_location_id
  LEFT JOIN {S}.task t ON t.id = m.task_id
 WHERE m.warehouse_id = %(w)s AND {picksim.SHELF_TAKE} AND m.occurred_at >= %(a)s AND m.occurred_at < %(b)s
 ORDER BY m.user_id, m.occurred_at, m.id""", {"w": wh, "a": a, "b": b})
    out = []
    for r in rows:
        trip = ("run", r.pick_run_id) if r.pick_run_id is not None else ("order", r.order_id)
        last = out[-1] if out else None
        if last and last["user_id"] == r.user_id and last["trip"] == trip and last["place"] == r.place:
            last["last_at"], last["last_id"] = r.occurred_at, r.id
            continue
        out.append({"user_id": r.user_id, "trip": trip, "place": r.place, "loc": r.loc, "first_at": r.occurred_at,
                    "last_at": r.occurred_at, "first_id": r.id, "last_id": r.id})
    return out


def _group(acc, key, actual, model):
    g = acc.setdefault(key, [0, 0.0, 0.0])
    g[0] += 1
    g[1] += actual
    g[2] += model


def calibrate(c, wh, days=None, *, travel_mode=None, max_gap_s=600, min_hops=3, threshold=0.25, pairs=False):
    """Prechody medzi pickmi dní histórie (None = všetky) vs. model priestoru: celkový faktor, odchýlka po celkoch
    a po hranách; pairs=True pridá jednotlivé prechody."""
    m = route.model(c, wh)
    if m is None:
        raise DomainError("no_model", "Sklad nemá model priestoru (celky), niet čo kalibrovať")
    days = picksim.history_days(c, wh) if days is None else [date.fromisoformat(d) if isinstance(d, str) else d
                                                             for d in days]
    tz = picksim._tz(c, wh)
    modes = route.modes_of(m, travel_mode)
    g = _Graph(c, wh, m, modes)
    hops, skipped = [], {"gap": 0, "no_path": 0, "zero_model": 0}
    for day in days:
        a = datetime.combine(day, time(0), tz)
        stops = _stops(c, wh, a, a + timedelta(days=1))
        locs = route.locations(c, [s["loc"] for s in stops])
        for p, q in zip(stops, stops[1:]):
            if p["user_id"] != q["user_id"] or p["trip"] != q["trip"]:
                continue
            actual = (q["first_at"] - p["last_at"]).total_seconds()
            if actual > max_gap_s:
                skipped["gap"] += 1
                continue
            la, lb = locs[p["loc"]], locs[q["loc"]]
            h = g.hop(la, lb)
            if h is None:
                skipped["no_path"] += 1
                continue
            stop = m.stop_s(lb["space_id"]) if lb["space_id"] in m.spaces else m.default_stop
            model = h[0] + stop
            if model <= 0:
                skipped["zero_model"] += 1
                continue
            hops.append({"user_id": p["user_id"], "from_movement": p["last_id"], "to_movement": q["first_id"],
                         "from": la["code"], "to": lb["code"], "actual_s": round(actual, 1),
                         "model_s": round(model, 1), "space": _lca(m, la["space_id"], lb["space_id"]),
                         "edges": h[1]})
    factor = round(statistics.median(h["actual_s"] / h["model_s"] for h in hops), 3) if hops else None
    by_space, by_edge = {}, {}
    for h in hops:
        _group(by_space, h["space"], h["actual_s"], h["model_s"])
        for eid, _ in h["edges"]:
            _group(by_edge, eid, h["actual_s"], h["model_s"])
    edge_s = {}
    for h in hops:
        for eid, sec in h["edges"]:
            edge_s.setdefault(eid, sec)

    def rows(acc, describe):
        out = []
        for key, (n, act, mod) in acc.items():
            ratio = act / mod
            dev = ratio / factor - 1 if factor else 0.0
            excess = act - (factor or 1) * mod
            out.append({**describe(key), "hops": n, "actual_s": round(act, 1), "model_s": round(mod, 1),
                        "ratio": round(ratio, 3), "deviation": round(dev, 3), "excess_s": round(excess, 1),
                        "excess_per_hop_s": round(excess / n, 1),
                        "flag": n >= min_hops and abs(dev) >= threshold})
        out.sort(key=lambda r: (not r["flag"], -abs(r["excess_per_hop_s"]), -r["hops"], str(r.get("code")),
                                r.get("id") or 0))
        return out

    def space(sid):
        if sid is None:
            return {"space_id": None, "code": None, "level": None}
        return {"space_id": sid, "code": m.spaces[sid]["code"], "level": m.spaces[sid]["level_name"]}

    def edge(eid):
        e = g.edges[eid]
        return {**e, "model_edge_s": round(edge_s[eid], 1)}

    edges = rows(by_edge, edge)
    for e in edges:
        e["suggest_s"] = round(max(0.0, e["model_edge_s"] + e["excess_per_hop_s"]), 1)
    out = {"warehouse_id": wh, "days": len(days), "hops": len(hops), "skipped": skipped, "factor": factor,
           "spaces": rows(by_space, space), "edges": edges}
    if pairs:
        out["pairs"] = [{**h, "edges": [eid for eid, _ in h["edges"]]} for h in hops]
    return out
