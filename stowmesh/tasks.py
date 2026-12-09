"""Úlohy vychystania: stabilné ID práce, ktoré vidí čítačka.

Úloha kind='pick' = vychystať riadok výdajky. Patria k nej všetky otvorené rezervácie riadka (allocation.task_id).
Preplánovanie (Z25), výmena nálepiek (Z31), presun vlastnej rezervácie (Z17) aj „Nenašiel som“ (Z22) menia
rezervácie, úloha ostáva tá istá. Úloha sa uzavrie, keď nemá otvorenú rezerváciu: done, ak sa z nej niečo
vychystalo, inak cancelled. Keď riadok neskôr znova dostane rezerváciu (nová verzia výdajky), vznikne nová úloha.

Úlohu mení iba ten, kto drží zámok jej riadka výdajky (výdajka -> riadok -> úloha -> rezervácia …).
Výnimka je „Neskôr“ (later_at), ktoré po zápise úlohy už nič nezamyká.
"""
from . import runs
from .core import DBNOW, S, DomainError, Retry, effective, find_tag, insert, new_status, one, parse_tag, set_status

LIVE = ("open", "assigned", "in_progress")
_LIVE_SQL = "('open', 'assigned', 'in_progress')"


def line_task(c, ctx, order, line):
    """Živá úloha riadka (zamknutého volajúcim); ak nie je, založí sa. Nová úloha uvoľnenej výdajky dostane
    jazdu (runs.attach_task)."""
    tid = c.scalar(f"SELECT id FROM {S}.task WHERE outbound_line_id = %(l)s AND kind = 'pick' "
                   f"AND status IN {_LIVE_SQL}", {"l": line.id})
    if tid is None:
        tid = insert(c, "task", dict(warehouse_id=order.warehouse_id, kind="pick", item_id=line.item_id,
                                     outbound_order_id=order.id, outbound_line_id=line.id))
        new_status(c, ctx, "task", tid, "open")
        runs.attach_task(c, ctx, order, tid)
    return tid


def picked(c, ctx, task_id, q):
    """Vychystanie q z úlohy: prvé vychystanie ju pridelí skladníkovi a začne."""
    t = one(c, f"SELECT * FROM {S}.task WHERE id = %(t)s", {"t": task_id}, "Úloha")
    c.execute(f"UPDATE {S}.task SET qty_done = qty_done + %(q)s WHERE id = %(t)s", {"q": q, "t": t.id})
    if t.status in ("open", "assigned"):
        set_status(c, ctx, "task", t.id, t.status, "in_progress", extra={"assigned_to": ctx.user_id})
    runs.task_picked(c, ctx, t)


def settle(c, ctx, line_id, reason):
    """Uzavrie živú úlohu riadka, ak už nemá otvorenú rezerváciu. Vráti stav úlohy (None = riadok úlohu nemá)."""
    t = c.one(f"SELECT * FROM {S}.task WHERE outbound_line_id = %(l)s AND kind = 'pick' AND status IN {_LIVE_SQL}",
              {"l": line_id})
    if t is None:
        return None
    if c.scalar(f"SELECT COUNT(*) FROM {S}.allocation WHERE task_id = %(t)s AND status = 'open'", {"t": t.id}):
        return t.status
    runs.task_closed(c, t)
    if t.qty_done > 0:
        if t.status != "in_progress":
            set_status(c, ctx, "task", t.id, t.status, "in_progress")
        set_status(c, ctx, "task", t.id, "in_progress", "done", extra={"done_at": DBNOW})
        return "done"
    set_status(c, ctx, "task", t.id, t.status, "cancelled", reason, extra={"done_at": DBNOW})
    return "cancelled"


def task_allocation(c, task_id, *, qty=None, location_id=None, tag_code=None, skip_location_id=None, exact=False):
    """Úloha a jej otvorená rezervácia, z ktorej sa berie: na naskenovanej nálepke, potom na naskenovanej
    lokácii (aj nálepka v nej), inak prvá v poradí trasy (exact=True: inak chyba not_at_location).
    Prednosť má rezervácia, ktorej zvyšok pokryje qty.
    skip_location_id = rezervácie na tejto lokácii sa nepočítajú (tovar už na vozíku jazdy)."""
    t = one(c, f"SELECT * FROM {S}.task WHERE id = %(t)s AND kind = 'pick'", {"t": task_id}, f"Úloha {task_id}")
    if t.status not in LIVE:
        raise DomainError("task_closed", f"Úloha {t.id} je {t.status}", data={"task_id": t.id, "status": t.status})
    rows = c.all(f"""
SELECT a.*, s.location_id, le.effective_id, a.qty - a.picked_qty - a.short_qty AS rest
  FROM {S}.allocation a
  JOIN {S}.stock s ON s.id = a.stock_id
  JOIN {S}.location_effective le ON le.id = s.location_id
 WHERE a.task_id = %(t)s AND a.status = 'open'
 ORDER BY CASE WHEN le.walk_seq IS NULL THEN 1 ELSE 0 END, le.walk_seq, a.id""", {"t": t.id})
    if not rows:
        raise Retry()                   # úlohu medzi dvoma čítaniami uzavreli — znova, potom task_closed
    if skip_location_id is not None:
        rows = [r for r in rows if r.location_id != skip_location_id]
        if not rows:
            raise DomainError("nothing_to_move", f"Úloha {t.id} má všetok tovar už na vozíku")
    want_loc = want_eff = None
    if tag_code:
        tag = find_tag(c, parse_tag(c, tag_code))
        if tag is not None and tag.warehouse_id != t.warehouse_id:      # U6: nálepka iného skladu ako pri M20
            raise DomainError("wrong_location", "Naskenovaná nálepka patrí inému skladu",
                              data={"task_id": t.id, "location_id": rows[0].location_id})
        if tag is not None:
            want_loc, want_eff = tag.id, effective(c, tag.id).effective_id
    elif location_id is not None:
        eff = effective(c, location_id)
        if eff.warehouse_id != t.warehouse_id:      # M20: lokácia iného skladu — zrozumiteľne, nie chyba DB
            raise DomainError("wrong_location", "Naskenovaná lokácia patrí inému skladu",
                              data={"task_id": t.id, "location_id": rows[0].location_id})
        want_loc, want_eff = location_id, eff.effective_id
    fits = (lambda r: qty is None or r.rest >= qty)
    exact = exact and want_eff is not None  # K15: „Nenašiel som“ / „Neskôr“ platí iba pre miesto, kde skladník stojí
    for match in (lambda r: r.location_id == want_loc and fits(r), lambda r: r.location_id == want_loc,
                  lambda r: r.effective_id == want_eff and fits(r), lambda r: r.effective_id == want_eff,
                  *(() if exact else (fits,))):
        for r in rows:
            if match(r):
                return t, r
    if exact:
        raise DomainError("not_at_location", "Úloha na tomto mieste už nič nemá — pokračuj na ďalšie miesto",
                          data={"task_id": t.id, "location_id": rows[0].location_id})
    return t, rows[0]


def task_state(c, task_id):
    """Stav úlohy po kroku: čo z nej ešte ostáva vychystať."""
    t = c.one(f"SELECT status, qty_done FROM {S}.task WHERE id = %(t)s", {"t": task_id})
    left = c.scalar(f"SELECT COALESCE(SUM(qty - picked_qty - short_qty), 0) FROM {S}.allocation "
                    "WHERE task_id = %(t)s AND status = 'open'", {"t": task_id})
    return {"task_id": task_id, "task_status": t.status, "task_done": t.qty_done, "task_left": left}
