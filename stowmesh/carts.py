"""Zber na vozík a triedenie pri batch (design/08 kap. 4, 4.1, 4.2).

Zber: zastávka jazdy = miesto × artikel so súčtom cez výdajky jazdy. Skladník na zastávke naskenuje miesto
(alebo nálepku) a zoberie súčet; tovar ide na vozík aj s rezerváciami jednotlivých úloh (outbound.to_cart).
Keď zoberie menej, naplnia sa úlohy v poradí jazdy a zvyšok ostane na zastávke („Nenašiel som“ pre konkrétnu
úlohu je pick_short ako dnes).

Triedenie na mieste triedenia: sken artikla z vozíka → sort_targets povie výdajku, priehradku a balík; sken
balíka → sort_item = pick z vozíka do balíka (až tu sa zvýši qty_picked a ERP dostane potvrdenie). Kus, ktorý na
vozíku chýba, je manko na vozíku: pick_short úlohy s location_id vozíka (prepočet vozíka, zvyšok sa rezervuje
inde) — rovnako ako manko na lokácii.

Celky súbežne + spojenie (kap. 4, split_mode merge): každá časť zbiera do svojej prepravky (vozík), skladník ju
odovzdá na mieste spojenia (drop_cart — jazda už nie je jeho rozrobená práca, „Ďalšia práca“ mu dá novú) a
merge_order na mieste spojenia preloží tovar výdajky zo všetkých jej prepraviek do balíka. Výdajka je hotová až
po spojení; kým niektorá časť nie je zozbieraná a odovzdaná, spojenie odmietne (parts_missing).
"""
from decimal import Decimal

from . import shipments
from .core import DBNOW, S, DomainError, effective, find_tag, lock, one, parse_tag, quantity, signal, update
from .outbound import _require_tag, cart_run, pick, to_cart

COMMANDS = ("collect_stop", "sort_item", "drop_cart", "merge_order")


def _stop_rows(c, run_id, src, item_id, cart):
    return c.all(f"""
SELECT a.*, s.location_id, a.qty - a.picked_qty - a.short_qty AS rest, t.stop_seq, t.slot_no
  FROM {S}.task t
  JOIN {S}.allocation a ON a.task_id = t.id AND a.status = 'open'
  JOIN {S}.stock s ON s.id = a.stock_id
 WHERE t.pick_run_id = %(r)s AND t.kind = 'pick' AND t.status IN ('open', 'assigned', 'in_progress')
   AND a.item_id = %(i)s AND s.location_id = %(l)s AND s.location_id <> %(cart)s
   AND a.qty > a.picked_qty + a.short_qty
 ORDER BY t.stop_seq, t.id, a.id""", {"r": run_id, "i": item_id, "l": src, "cart": cart})


def collect_stop(c, ctx, *, run_id, item_id, qty, location_id=None, tag_code=None, entry_method="scan"):
    """Zber súčtu artikla z miesta na vozík jazdy pre všetky jej úlohy na tomto mieste."""
    q = quantity(qty)
    run = cart_run(c, ctx, run_id, f"Jazda {run_id} nie je tvoja rozbehnutá jazda")
    if tag_code:
        code = parse_tag(c, tag_code)
        tag = find_tag(c, code)
        if tag is None:
            raise DomainError("unknown_tag", f"Nálepka {code} nie je v systéme")
        if tag.tag_item_id != item_id:
            raise DomainError("wrong_item", f"Nálepka {code} patrí inému artiklu")
        src = tag.id
    elif location_id is not None:
        src = location_id
    else:
        raise DomainError("location_required", "Naskenuj miesto zastávky")
    rows = _stop_rows(c, run.id, src, item_id, run.cart_location_id)
    if not rows:
        raise DomainError("nothing_here", "Jazda na tomto mieste tento artikel nezbiera",
                          data={"run_id": run.id, "location_id": src})
    _require_tag(c, rows[0], tag_code, effective(c, src))
    total = sum((r.rest for r in rows), Decimal(0))
    if q > total:
        raise DomainError("over_pick", f"Zastávka má na zber {total}, nie {q}", data={"stop_qty": str(total)})

    plan, left = [], q                      # úlohy v poradí jazdy; ostatné počkajú
    for r in rows:
        if left <= 0:
            break
        x = min(r.rest, left)
        plan.append((r, x))
        left -= x
    # zámky v poradí id výdajok (kap. 4.2), aby sa dve jazdy nezablokovali
    for oid in sorted({r.order_id for r, _ in plan}):
        lock(c, "outbound_order", oid, "Výdajka")
    moves, ask = [], None
    for r, x in sorted(plan, key=lambda p: (p[0].order_id, p[0].id)):
        out = to_cart(c, ctx, r.task_id, r, x, run.cart_location_id, entry_method)
        ask = out.get("ask")                # po poslednom presune platí stav miesta
        moves.append({"task_id": r.task_id, "order_id": r.order_id, "slot_no": r.slot_no, "qty": x,
                      "allocation_id": out["allocation_id"], "task_left": out["task_left"]})
    if entry_method == "manual":
        signal(c, ctx, run.warehouse_id, effective(c, src).effective_id, item_id, "manual_entry", note="collect_stop")
    res = {"run_id": run.id, "qty": q, "stop_left": total - q, "cart_location_id": run.cart_location_id,
           "moves": sorted(moves, key=lambda m: (m["slot_no"] or 0, m["task_id"]))}
    if ask:
        res["ask"] = ask
    return res


def _cart_rows(c, run, item_id, order_id=None, shipment_id=None):
    p = {"r": run.id, "i": item_id, "cart": run.cart_location_id}
    and_order = ""
    if order_id is not None:
        and_order, p["o"] = "AND t.outbound_order_id = %(o)s", order_id
    elif shipment_id is not None:
        and_order, p["sh"] = (f"AND t.outbound_order_id IN (SELECT id FROM {S}.outbound_order "
                              "WHERE shipment_id = %(sh)s)"), shipment_id
    return c.all(f"""
SELECT a.id, a.task_id, a.order_id, a.qty - a.picked_qty - a.short_qty AS rest, t.slot_no
  FROM {S}.task t
  JOIN {S}.allocation a ON a.task_id = t.id AND a.status = 'open'
  JOIN {S}.stock s ON s.id = a.stock_id
 WHERE t.pick_run_id = %(r)s AND t.kind = 'pick' AND t.status IN ('open', 'assigned', 'in_progress')
   AND a.item_id = %(i)s AND s.location_id = %(cart)s AND a.qty > a.picked_qty + a.short_qty {and_order}
 ORDER BY t.slot_no, t.id, a.id""", p)


def _sort_run(c, run_id):
    run = one(c, f"SELECT * FROM {S}.pick_run WHERE id = %(r)s", {"r": run_id}, f"Jazda {run_id}")
    if run.status not in ("assigned", "in_progress"):
        raise DomainError("bad_state", f"Jazda {run_id} je {run.status}")
    if run.cart_location_id is None:
        raise DomainError("cart_required", f"Jazda {run_id} nemá vozík")
    return run


def sort_targets(c, run_id, item_id):
    """Kam patrí artikel z vozíka jazdy: výdajky s priehradkou, množstvom a otvorenými balíkmi (poradie priehradok).
    Množstvá sú text (ako v odpovediach príkazov), aby sa dali poslať aj v chybe."""
    run = one(c, f"SELECT * FROM {S}.pick_run WHERE id = %(r)s", {"r": run_id}, f"Jazda {run_id}")
    if run.cart_location_id is None:
        return []
    out = {}
    for r in _cart_rows(c, run, item_id):
        t = out.setdefault(r.order_id, {"order_id": r.order_id, "slot_no": r.slot_no, "qty": Decimal(0)})
        t["qty"] += r.rest
    for t in out.values():
        t["qty"] = str(t["qty"])
        t["parcels"] = c.column(f"SELECT p.id FROM {S}.parcel p JOIN {S}.outbound_order o ON o.id = %(o)s "
                                "WHERE p.status = 'open' AND (p.outbound_order_id = o.id OR p.shipment_id = o.shipment_id) "
                                "ORDER BY p.id", {"o": t["order_id"]})
    return list(out.values())


def sort_item(c, ctx, *, run_id, item_id, parcel_id, qty=1, entry_method="scan"):
    """Triedenie: kus artikla z vozíka jazdy do balíka výdajky (pick z vozíka). Balík musí patriť výdajke jazdy,
    ktorá tento artikel na vozíku ešte má; inak chyba wrong_parcel so zoznamom, kam artikel patrí."""
    q = quantity(qty)
    run = _sort_run(c, run_id)
    p = one(c, f"SELECT outbound_order_id, shipment_id, status FROM {S}.parcel WHERE id = %(p)s", {"p": parcel_id},
            f"Balík {parcel_id}")
    rows = _cart_rows(c, run, item_id, p.outbound_order_id, p.shipment_id) if p.status == "open" else []
    if not rows:
        raise DomainError("wrong_parcel", "Tento artikel do tohto balíka nepatrí",
                          data={"targets": sort_targets(c, run_id, item_id)})
    total = sum((r.rest for r in rows), Decimal(0))
    if q > total:
        raise DomainError("over_pick", f"Výdajka má na vozíku na triedenie {total}, nie {q}",
                          data={"order_qty": str(total)})
    left, out = q, None
    for r in rows:                          # jeden riadok výdajky stačí takmer vždy; dva riadky toho istého artikla
        if left <= 0:
            break
        x = min(r.rest, left)
        out = pick(c, ctx, task_id=r.task_id, qty=x, parcel_id=parcel_id, location_id=run.cart_location_id,
                   entry_method=entry_method)
        left -= x
    return {"run_id": run.id, "item_id": item_id, "order_id": rows[0].order_id, "slot_no": rows[0].slot_no,
            "parcel_id": parcel_id, "qty": q, "order_left": total - q, "order_status": out["order_status"]}


def _off_cart(c, run_id, cart):
    return c.column(f"""
SELECT DISTINCT t.id FROM {S}.task t
  JOIN {S}.allocation a ON a.task_id = t.id AND a.status = 'open'
  JOIN {S}.stock s ON s.id = a.stock_id
 WHERE t.pick_run_id = %(r)s AND t.status IN ('open', 'assigned', 'in_progress')
   AND a.qty > a.picked_qty + a.short_qty AND s.location_id <> %(cart)s
 ORDER BY t.id""", {"r": run_id, "cart": cart})


def drop_cart(c, ctx, *, run_id, location_id):
    """Skladník odovzdá zozbieranú prepravku/vozík na mieste spojenia (alebo triedenia) — naskenuje to miesto.
    Všetko z regálov musí byť na vozíku (alebo skrátené „Nenašiel som“)."""
    run = lock(c, "pick_run", run_id, "Jazda")
    cart_run(c, ctx, run.id, f"Jazda {run_id} nie je tvoja rozbehnutá jazda")
    place = run.merge_location_id or run.sort_location_id
    if place is None:
        raise DomainError("bad_state", f"Jazda {run_id} nemá miesto spojenia ani triedenia")
    if location_id != place and effective(c, location_id).effective_id != place:
        raise DomainError("wrong_location", "Vozík patrí na iné miesto", data={"location_id": place})
    left = _off_cart(c, run.id, run.cart_location_id)
    if left:
        raise DomainError("not_collected", "Jazda má ešte tovar na regáloch", data={"tasks": left})
    update(c, "pick_run", run.id, {"cart_dropped_at": DBNOW, "last_seen_at": DBNOW})
    return {"run_id": run.id, "cart_location_id": run.cart_location_id, "location_id": place}


def merge_order(c, ctx, *, order_id, parcel_id, entry_method="scan"):
    """Spojenie častí výdajky na mieste spojenia: všetok jej tovar z prepraviek jaziel do balíka (pick z vozíka).
    Každá časť musí byť zozbieraná a vozík odovzdaný (alebo ho drží ten, kto spája)."""
    p = shipments.parcel_for(c, parcel_id, order_id)[0]
    if p.status != "open":
        raise DomainError("bad_parcel", "Balík nie je otvorený balík tejto výdajky")
    rows = c.all(f"""
SELECT a.id, a.task_id, a.qty - a.picked_qty - a.short_qty AS rest, s.location_id, r.id AS run_id,
       r.cart_location_id, r.cart_dropped_at, r.assigned_to
  FROM {S}.task t
  JOIN {S}.allocation a ON a.task_id = t.id AND a.status = 'open'
  JOIN {S}.stock s ON s.id = a.stock_id
  LEFT JOIN {S}.pick_run r ON r.id = t.pick_run_id
 WHERE t.outbound_order_id = %(o)s AND t.kind = 'pick' AND t.status IN ('open', 'assigned', 'in_progress')
   AND a.qty > a.picked_qty + a.short_qty
 ORDER BY a.id""", {"o": order_id})
    if not rows:
        raise DomainError("nothing_to_merge", "Výdajka nemá čo spojiť")
    missing = sorted({r.run_id or 0 for r in rows
                      if r.cart_location_id is None or r.location_id != r.cart_location_id
                      or (r.cart_dropped_at is None and r.assigned_to != ctx.user_id)})
    if missing:
        raise DomainError("parts_missing", "Niektorá časť výdajky ešte nie je na mieste spojenia",
                          data={"runs": missing})
    total, out = 0, None
    for r in rows:
        out = pick(c, ctx, task_id=r.task_id, qty=r.rest, parcel_id=parcel_id, location_id=r.cart_location_id,
                   entry_method=entry_method)
        total += r.rest
    return {"order_id": order_id, "parcel_id": parcel_id, "qty": total, "order_status": out["order_status"],
            "runs": sorted({r.run_id for r in rows})}
