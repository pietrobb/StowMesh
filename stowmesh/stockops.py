"""Zaskladnenie, presun, nálepky (tlač, označenie, presun nálepky) a počiatočný stav (4.2, 4.9, 4.12; Z10, Z26, Z31)."""
from decimal import Decimal

from .core import (PICKABLE, S, DomainError, Replan, Retry, add_replan, add_stock, effective, find_stock, find_tag,
                   goods_target, insert,
                   lock, lock_ids, lock_stock, move, one, open_writeoff, parse_tag, quantity, repoint_allocation, setting,
                   signal, tag_code, take_stock, update)

COMMANDS = ("putaway", "print_tags", "tag_move", "opening")


def _target_tag(c, code, item_id, parent_id, wh):
    """Existujúca alebo nová nálepka (prvý sken ju založí pod rodičom)."""
    code = parse_tag(c, code)
    tag = find_tag(c, code)
    if tag is None:
        parent = one(c, f"SELECT * FROM {S}.location WHERE id = %(id)s", {"id": parent_id}, "Lokácia")
        if parent.kind == "tag":
            raise DomainError("bad_location", "Nálepka nemôže byť v nálepke")
        tid = insert(c, "location", dict(warehouse_id=wh, code=code, kind="tag", parent_id=parent.id,
                                         parent_kind=parent.kind, tag_item_id=item_id))
        return one(c, f"SELECT * FROM {S}.location WHERE id = %(id)s", {"id": tid}, "Nálepka")
    if tag.tag_item_id != item_id:
        raise DomainError("wrong_item", f"Nálepka {code} patrí inému artiklu")
    goods_target(c, tag, wh)            # U15: existujúca nálepka môže byť inde ako naskenovaná lokácia
    return tag


def putaway(c, ctx, *, stock_id, qty, to_location_id=None, reason=None, task_id=None, tag_code=None,
            entry_method="scan"):
    """Presun zásoby (zaskladnenie z príjmu, presun; dôvod nepovinný — Z10). tag_code = do nálepky:
    označenie neoznačenej zásoby (E11) — rezervácie na presúvanej časti idú automaticky s ňou."""
    q = quantity(qty)
    src0 = one(c, f"SELECT * FROM {S}.stock WHERE id = %(id)s", {"id": stock_id}, f"Zásoba {stock_id}")
    if src0.location_id is None:
        raise DomainError("bad_source", "Zásoba nie je na lokácii")
    src_eff = effective(c, src0.location_id)
    if tag_code:
        parent = to_location_id if to_location_id is not None else src_eff.effective_id
        tgt_loc = _target_tag(c, tag_code, src0.item_id, parent, src0.warehouse_id)
    else:
        if to_location_id is None:
            raise DomainError("bad_location", "Chýba cieľ presunu")
        tgt_loc = one(c, f"SELECT * FROM {S}.location WHERE id = %(id)s", {"id": to_location_id}, "Lokácia")
        if tgt_loc.kind == "tag" and tgt_loc.tag_item_id != src0.item_id:
            raise DomainError("wrong_item", f"Nálepka {tgt_loc.code} patrí inému artiklu")
    if tgt_loc.id == src0.location_id:
        raise DomainError("bad_location", "Cieľ je tá istá lokácia")
    if src_eff.effective_kind == "loan":                                # Z64: iba požičanie a vrátenie
        raise DomainError("bad_location", "Na lokáciu výpožičiek a z nej sa presúva iba požičaním a vrátením")
    tgt_eff = goods_target(c, tgt_loc, src0.warehouse_id)              # M3: aj vozík a výpožičky
    tagging = tgt_loc.kind == "tag" and tgt_eff.effective_id == src_eff.effective_id

    # E11: pri označení na tej istej lokácii smie ísť aj rezervovaná časť — rezervácie sa zamknú pred zásobou
    allocs = []
    if tagging and q > src0.qty - src0.allocated_qty:
        allocs = list(lock_ids(c, "allocation", c.column(
            f"SELECT id FROM {S}.allocation WHERE stock_id = %(s)s AND status = 'open' ORDER BY id",
            {"s": src0.id})).values())
    tgt = find_stock(c, src0.lot_id, tgt_loc.id, None, src0.hold_code)
    # M2: čakajúci odpis manka (inventúra) patrí tovaru tejto lokácie — presunom by sa stratil a vznikol by tovar,
    # ktorý fyzicky neexistuje. Odpis sa uplatní na všetky riadky artikla na lokácii, preto sa zamknú všetky.
    wo = open_writeoff(c, src0.location_id, src0.item_id)
    here = c.column(f"SELECT id FROM {S}.stock WHERE location_id = %(l)s AND item_id = %(i)s",
                    {"l": src0.location_id, "i": src0.item_id}) if wo > 0 else []
    rows = lock_stock(c, [src0.id] + here + ([tgt] if tgt else []))
    src = rows[src0.id]
    free = src.qty - src.allocated_qty
    if wo > 0:
        free = min(free, max(sum(rows[i].qty - rows[i].allocated_qty for i in here) - wo, Decimal(0)))
        if q > free:
            raise DomainError("insufficient_stock", f"Na lokácii je voľných {free}, nie {q} — čaká odpis manka "
                                                    f"{wo} z inventúry", data={"available": free, "writeoff": wo})
    if q > src.qty or (q > free and not tagging):
        raise DomainError("insufficient_stock", f"Na lokácii je voľných {free}, nie {q}")
    to_id = add_stock(c, ctx, src.warehouse_id, src.item_id, src.lot_id, q, location_id=tgt_loc.id,
                      hold=src.hold_code)
    need = q - free if q > free else Decimal(0)
    moved = []
    for a in allocs:
        if need <= 0:
            break
        x = min(need, a.qty - a.picked_qty - a.short_qty)
        if x > 0:
            moved.append(repoint_allocation(c, ctx, a, to_id, x))
            need -= x
    if need > 0:                            # K26: rezervácie prečítané bez zámku sa medzitým zmenili — znova
        raise Retry()
    take_stock(c, src.id, q)
    kind = "tag" if tagging else ("putaway" if reason is None and task_id is None else "move")
    move(c, ctx, kind, src.warehouse_id, src.item_id, src.lot_id, q, from_location_id=src.location_id,
         to_location_id=tgt_loc.id, from_hold=src.hold_code, to_hold=src.hold_code,
         reason_code=(reason or None) and str(reason)[:20], task_id=task_id, stock_from_id=src.id, stock_to_id=to_id,
         entry_method=entry_method)
    if entry_method == "manual":
        signal(c, ctx, src.warehouse_id, tgt_eff.effective_id, src.item_id, "manual_entry", note="putaway")
    refilled = []
    if (src.hold_code is None and tgt_eff.effective_kind in ("storage", "pick")
            and src_eff.effective_kind not in ("storage", "pick")):        # P4: zaskladnený tovar sa dá rezervovať
        from .outbound import refill_short
        refilled = refill_short(c, ctx, src.warehouse_id, [src.item_id])
    return {"from_stock_id": src.id, "to_stock_id": to_id, "to_location_id": tgt_loc.id, "qty": q,
            "moved_allocations": moved, "refilled": refilled}


def print_tags(c, ctx, *, warehouse_id, count):
    """Z31 (recenzent 1): kódy iba z jednej číselnej rady, každá séria zapísaná — dve stanice nikdy rovnaký kód.
    Zariadenie v zázname tlače je to, z ktorého príkaz prišiel (K24), nie údaj z tela požiadavky."""
    n = int(count)
    if not 1 <= n <= 1000:
        raise DomainError("bad_qty", "Naraz 1 až 1000 nálepiek")
    nxt = "SELECT nextval('stowmesh.tag_code_seq')" if c.dialect == "postgresql" else \
        "SELECT NEXT VALUE FOR stowmesh.tag_code_seq"
    nums = sorted(int(c.scalar(nxt)) for _ in range(n))
    runs, start, prev = [], nums[0], nums[0]
    for x in nums[1:]:
        if x != prev + 1:
            runs.append((start, prev))
            start = x
        prev = x
    runs.append((start, prev))
    for a, b in runs:
        insert(c, "tag_print", dict(warehouse_id=warehouse_id, first_no=a, last_no=b, printed_by=ctx.user_id,
                                    device_id=ctx.device_id))
    return {"codes": [tag_code(x) for x in nums]}


def tag_move(c, ctx, *, tag_code, to_location_id, reason=None, count_location_id=None):
    """Presun celej nálepky: mení iba jej rodiča; zásoba ani rezervácie sa nemenia (Z29, Z31).
    Na lokáciu, z ktorej sa nevychystáva, je presun povolený a rezervácie sa preplánujú (E2)."""
    code = parse_tag(c, tag_code)
    t0 = find_tag(c, code)
    if t0 is None:
        raise DomainError("not_found", f"Nálepka {code} nie je v systéme")
    tag = lock(c, "location", t0.id, "Nálepka")
    dest = one(c, f"SELECT * FROM {S}.location WHERE id = %(id)s", {"id": to_location_id}, "Lokácia")
    if dest.kind == "tag":
        raise DomainError("bad_location", f"Nálepku nemožno presunúť na {dest.code}")
    goods_target(c, dest, tag.warehouse_id)
    if dest.id == tag.parent_id:
        return {"tag_id": tag.id, "moved": False}
    frm = tag.parent_id
    update(c, "location", tag.id, {"parent_id": dest.id, "parent_kind": dest.kind})
    insert(c, "tag_move", dict(warehouse_id=tag.warehouse_id, tag_id=tag.id, from_parent_id=frm, to_parent_id=dest.id,
                               count_location_id=count_location_id, reason=reason, user_id=ctx.user_id,
                               device_id=ctx.device_id, session_id=ctx.session_id,
                               client_step_id=ctx.client_step_id))
    replans = []
    if dest.kind not in PICKABLE:
        for a in c.all(f"SELECT a.id, a.item_id FROM {S}.allocation a JOIN {S}.stock s ON s.id = a.stock_id "
                       "WHERE s.location_id = %(t)s AND a.status = 'open' ORDER BY a.id", {"t": tag.id}):
            rid = add_replan(c, ctx, Replan(tag.warehouse_id, tag.id, a.item_id, a.id, "tag_moved"))
            if rid:
                replans.append(rid)
    refilled = []
    if dest.kind in PICKABLE and tag.parent_kind not in PICKABLE:     # M11: z príjmu na regál ako putaway (P4)
        items = c.column(f"SELECT DISTINCT item_id FROM {S}.stock WHERE location_id = %(t)s AND hold_code IS NULL "
                         "AND qty > allocated_qty", {"t": tag.id})
        if items:
            from .outbound import refill_short
            refilled = refill_short(c, ctx, tag.warehouse_id, items)
    return {"tag_id": tag.id, "moved": True, "from": frm, "to": dest.id, "replans": replans, "refilled": refilled}


def opening(c, ctx, *, location_id, item_id, qty, migration_id, tag_code=None, best_before=None):
    """Z26: počiatočný stav pri prevode z pôvodného systému — iba pred zapnutím prevádzky; nevytvára rozdiel ani správu.
    best_before = dátum spotreby prevádzanej dávky (P1)."""
    q = quantity(qty)
    loc = one(c, f"SELECT * FROM {S}.location WHERE id = %(id)s", {"id": location_id}, "Lokácia")
    goods_target(c, loc, loc.warehouse_id)       # M3: nie výpožičky (požičia sa až potom) ani vozík
    if setting(c, loc.warehouse_id, "live") == "1":
        raise DomainError("live", "Prevádzka je zapnutá — počiatočný stav sa už nedá zapisovať")
    target = loc
    if tag_code:
        target = _target_tag(c, tag_code, item_id, loc.id, loc.warehouse_id)
    lot_id = insert(c, "lot", dict(item_id=item_id, best_before=best_before))
    sid = add_stock(c, ctx, loc.warehouse_id, item_id, lot_id, q, location_id=target.id)
    move(c, ctx, "opening", loc.warehouse_id, item_id, lot_id, q, to_location_id=target.id, stock_to_id=sid,
         migration_id=migration_id)
    return {"stock_id": sid, "lot_id": lot_id, "location_id": target.id}
