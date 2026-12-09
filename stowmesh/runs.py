"""Jazdy vychystávania a ich vlny (docs/behaviour.md 3.5): väzba úloh na jazdy, stav jazdy a vlny.

Úloha (riadok výdajky) ostáva jednotkou práce s pevným ID; jazda úlohy iba zoskupí, zoradí a pridelí. Kroky
vychystania (pick, pick_short, …) o jazde nič nevedia — tasks.py si iba poznamená, ktorej jazdy sa krok dotkol,
a stav jazdy a vlny sa prepočíta na konci kroku (flush, volá domain.run pred commitom).

Poradie zámkov: výdajka -> riadok -> úloha -> jazda -> vlna. Flush beží, keď už krok nič iné nezamyká, a zamyká
jazdy a potom vlny podľa id — jazda a vlna sú v poradí zámkov posledné.
"""
from .core import DBNOW, S, insert, lock, new_status, set_status, update

LIVE = ("open", "assigned", "in_progress")
_LIVE_SQL = "('open', 'assigned', 'in_progress')"


def reset(c):
    c.run_events = {}
    c.wave_events = set()


def _events(c):
    if getattr(c, "run_events", None) is None:
        reset(c)
    return c.run_events


def task_picked(c, ctx, task):
    """Z úlohy sa vychystalo: jazda je rozrobená, skladník pri nej bol teraz."""
    if task.pick_run_id is not None:
        _events(c).setdefault(task.pick_run_id, {})["seen"] = ctx.user_id


def task_closed(c, task):
    if task.pick_run_id is not None:
        _events(c).setdefault(task.pick_run_id, {})["check"] = True


def order_moved(c, order):
    """Výdajka zmenila stav — vlna sa možno skončila."""
    if order.wave_id is not None:
        _events(c)
        c.wave_events.add(order.wave_id)


def new_run(c, ctx, **vals):
    rid = insert(c, "pick_run", vals)
    new_status(c, ctx, "pick_run", rid, "open")
    return rid


def attach_task(c, ctx, order, task_id):
    """Nová úloha uvoľnenej výdajky (nová verzia, preplánovanie) patrí do živej jazdy tej istej výdajky;
    ak taká nie je, vznikne pre ňu nová jazda po výdajke v tej istej vlne."""
    if order.wave_id is None or order.status not in ("released", "picking"):
        return None
    rid = slot = None
    rows = c.all(f"SELECT t.pick_run_id, t.slot_no FROM {S}.task t JOIN {S}.pick_run r ON r.id = t.pick_run_id "
                 f"WHERE t.outbound_order_id = %(o)s AND r.status IN {_LIVE_SQL} ORDER BY r.id DESC", {"o": order.id})
    if rows:
        r = lock(c, "pick_run", rows[0].pick_run_id, "Jazda")
        if r.status in LIVE:
            rid, slot = r.id, rows[0].slot_no
    if rid is None:
        rid, slot = new_run(c, ctx, warehouse_id=order.warehouse_id, wave_id=order.wave_id, method="discrete",
                            slots=1, priority=order.priority, due_at=order.due_at), 1
    stop = c.scalar(f"SELECT COALESCE(MAX(stop_seq), 0) + 1 FROM {S}.task WHERE pick_run_id = %(r)s", {"r": rid})
    update(c, "task", task_id, {"pick_run_id": rid, "stop_seq": stop, "slot_no": slot})
    return rid


def _close_if_empty(c, ctx, r):
    p = {"r": r.id}
    if c.scalar(f"SELECT COUNT(*) FROM {S}.task WHERE pick_run_id = %(r)s AND status IN {_LIVE_SQL}", p):
        return r.status
    if c.scalar(f"SELECT COUNT(*) FROM {S}.task WHERE pick_run_id = %(r)s AND status = 'done'", p):
        set_status(c, ctx, "pick_run", r.id, r.status, "done", extra={"done_at": DBNOW})
        return "done"
    set_status(c, ctx, "pick_run", r.id, r.status, "cancelled", "úlohy jazdy zrušené", extra={"done_at": DBNOW})
    return "cancelled"


def refresh_wave(c, ctx, wave_id):
    """Vlna je rozrobená po prvom kroku vychystania a hotová, keď nemá živú jazdu ani výdajku vo vychystávaní."""
    w = c.one(f"SELECT status FROM {S}.wave WHERE id = %(w)s", {"w": wave_id})
    if w is None or w.status not in ("released", "picking"):
        return
    w = lock(c, "wave", wave_id, "Vlna")
    if w.status not in ("released", "picking"):
        return
    p = {"w": wave_id}
    status = w.status
    if status == "released" and c.scalar(
            f"SELECT COUNT(*) FROM {S}.pick_run WHERE wave_id = %(w)s AND started_at IS NOT NULL", p):
        set_status(c, ctx, "wave", wave_id, "released", "picking")
        status = "picking"
    if c.scalar(f"SELECT COUNT(*) FROM {S}.pick_run WHERE wave_id = %(w)s AND status IN {_LIVE_SQL}", p):
        return
    if c.scalar(f"SELECT COUNT(*) FROM {S}.outbound_order WHERE wave_id = %(w)s AND status IN ('released', 'picking')",
                p):
        return
    if status == "picking" or c.scalar(f"SELECT COUNT(*) FROM {S}.pick_run WHERE wave_id = %(w)s "
                                       "AND status = 'done'", p):
        set_status(c, ctx, "wave", wave_id, status, "done", extra={"done_at": DBNOW})
    else:
        set_status(c, ctx, "wave", wave_id, status, "cancelled", "výdajky vlny zrušené", extra={"done_at": DBNOW})


def flush(c, ctx):
    """Koniec kroku: stav dotknutých jaziel (rozrobená, hotová) a ich vĺn."""
    events = _events(c)
    waves = set(c.wave_events)
    for rid in sorted(events):
        ev = events[rid]
        r = lock(c, "pick_run", rid, "Jazda")
        waves.add(r.wave_id)
        status = r.status
        if status in LIVE and ev.get("seen"):
            vals = {"last_seen_at": DBNOW}
            if status in ("open", "assigned"):
                vals["assigned_to"] = r.assigned_to or ev["seen"]
                if r.started_at is None:
                    vals["started_at"] = DBNOW
                set_status(c, ctx, "pick_run", rid, status, "in_progress", extra=vals)
                status = "in_progress"
            else:
                update(c, "pick_run", rid, vals)
        if status in LIVE and ev.get("check"):
            _close_if_empty(c, ctx, Run(r, status))
    for wid in sorted(waves):
        refresh_wave(c, ctx, wid)
    reset(c)


class Run(dict):
    """Riadok jazdy so zmeneným stavom (po prechode v tom istom kroku)."""

    def __init__(self, row, status):
        super().__init__(row)
        self["status"] = status

    def __getattr__(self, name):
        return self[name]
