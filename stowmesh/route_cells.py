"""Najkratšie cesty po úrovniach skladu (docs/behaviour.md 3.5).

Hranica celku = uzly jeho podstromu, ktorých sa dotýka hrana vedúca von z celku. Pre každý celok sa predpočíta
tabuľka najkratších ciest hranica–hranica (stav = uzol + spôsob presunu) iba po hranách vnútri celku; počíta sa
nad vlastnými uzlami celku a tabuľkami jeho podcelkov. Tabuľka sa drží podľa odtlačku obsahu podstromu (uzly,
hrany, hranica, odtlačky podcelkov) a rýchlostí spôsobov presunu, nie podľa verzie modelu — po zmene modelu sa
prepočíta iba zmenený celok a celky nad ním (tie už len nad hotovými tabuľkami podcelkov).

Cesta medzi dvoma uzlami sa hľadá v grafe, kde sú celky na ceste od koreňa k obom uzlom otvorené (ich uzly
a hrany) a ostatné celky nahradené svojimi tabuľkami. Výsledok je rovnaký ako Dijkstra nad celým grafom.
"""
import hashlib
import heapq
from collections import OrderedDict, deque

INF = float("inf")
_TABLES = OrderedDict()
_MAX_TABLES = 20000
computed = deque(maxlen=1000)   # celky, ktorých tabuľka sa naposledy počítala (testy: nič zbytočne)


class Cells:
    def __init__(self, parent, node_space, transfer, arcs, speed):
        """parent {celok: nadradený alebo None}, node_space {uzol: celok alebo None}, transfer {uzol: s alebo
        None}, arcs [(z, do, metre, sekundy, spôsoby alebo None)] orientované, speed(spôsob) v m/s."""
        self.parent, self.node_space, self.transfer, self.speed = parent, node_space, transfer, speed
        self._chains, self._digests, self._paths = {}, {}, OrderedDict()
        self.children, self.own = {}, {}
        for s in sorted(parent):
            self.children.setdefault(parent[s], []).append(s)
        for n in sorted(node_space):
            self.own.setdefault(node_space[n], []).append(n)
        self.out = {n: [] for n in node_space}
        self.own_arcs, self.boundary = {}, {}
        for u, v, mtr, sec, modes in arcs:
            o = self.lca(node_space[u], node_space[v])
            self.out[u].append((v, mtr, sec, modes, o))
            self.own_arcs.setdefault(o, []).append((u, v, mtr, sec, tuple(sorted(modes)) if modes else None))
            for n in (u, v):
                for s in self.chain(node_space[n]):
                    if s == o:
                        break
                    self.boundary.setdefault(s, set()).add(n)

    def chain(self, s):
        """Celok a jeho nadradené až po najvyšší (bez koreňa None)."""
        ch = self._chains.get(s)
        if ch is None:
            ch, x = [], s
            while x is not None and x not in ch:
                ch.append(x)
                x = self.parent.get(x)
            self._chains[s] = ch
        return ch

    def lca(self, a, b):
        ca = set(self.chain(a))
        for s in self.chain(b):
            if s in ca:
                return s
        return None

    def digest(self, s):
        h = self._digests.get(s)
        if h is None:
            data = (s, [(n, self.transfer[n]) for n in self.own.get(s, ())],
                    sorted(self.own_arcs.get(s, ()), key=repr), sorted(self.boundary.get(s, ())),
                    [self.digest(c) for c in self.children.get(s, ())])
            h = self._digests[s] = hashlib.sha1(repr(data).encode()).hexdigest()
        return h

    def _cell(self, n, open_):
        """Zatvorený celok, ktorého tabuľkou sa z uzla n pokračuje (None = uzol leží v otvorenom celku)."""
        prev = None
        for s in self.chain(self.node_space[n]):
            if s in open_:
                return prev
            prev = s
        return prev

    def _run(self, start, open_, modes):
        dist = {start: (0.0, 0.0)}
        heap = [(0.0, 0.0, start[0], start[1])]
        while heap:
            s, mtr, n, mi = heapq.heappop(heap)
            if dist[(n, mi)][0] < s:
                continue
            steps = []
            tr = self.transfer[n]
            if tr is not None:
                steps += [(n, mj, tr, 0.0) for mj in range(len(modes)) if mj != mi]
            m = modes[mi]
            for v, em, es, emodes, o in self.out[n]:
                if o not in open_ or (emodes is not None and m not in emodes):
                    continue
                steps.append((v, mi, es if es is not None else (em or 0.0) / self.speed(m), em or 0.0))
            c = self._cell(n, open_)
            if c is not None:
                steps += [(v, mj, cs, cm) for (v, mj), (cs, cm) in self.table(c, modes).get((n, mi), {}).items()]
            for v, mj, sec, em in steps:
                ns = s + sec
                if ns < dist.get((v, mj), (INF,))[0]:
                    dist[(v, mj)] = (ns, mtr + em)
                    heapq.heappush(heap, (ns, mtr + em, v, mj))
        return dist

    def table(self, c, modes):
        """Najkratšie cesty hranica–hranica vnútri celku c: {(uzol, i): {(uzol, j): (sekundy, metre)}}."""
        key = (self.digest(c), tuple((m, self.speed(m)) for m in modes))
        t = _TABLES.get(key)
        if t is not None:
            _TABLES.move_to_end(key)
            return t
        b = self.boundary.get(c, set())
        t = {}
        for n in sorted(b):
            for mi in range(len(modes)):
                d = self._run((n, mi), {c}, modes)
                t[(n, mi)] = {k: v for k, v in d.items() if k[0] in b and k != (n, mi)}
        _TABLES[key] = t
        computed.append(c)
        if len(_TABLES) > _MAX_TABLES:
            _TABLES.popitem(last=False)
        return t

    def path(self, a, b, modes):
        """(sekundy, metre) z uzla a do uzla b, začína a končí sa prvým spôsobom; None = nedá sa doraziť."""
        open_ = frozenset({None, *self.chain(self.node_space[a]), *self.chain(self.node_space[b])})
        key = (a, open_, modes)
        dist = self._paths.get(key)
        if dist is None:
            dist = self._paths[key] = self._run((a, 0), open_, modes)
            if len(self._paths) > 4000:
                self._paths.popitem(last=False)
        else:
            self._paths.move_to_end(key)
        return dist.get((b, 0))
