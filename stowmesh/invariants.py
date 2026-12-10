"""Kontrolór invariantov (docs/data-model.md; Z13, Z15, Z31, Z35): prenosné SELECTy,
každý musí vrátiť 0 riadkov. Spúšťa sa po každom testovacom module a v prevádzke každú noc; nález = alarm."""
from .core import CONTESTING_REPLAN

S = "stowmesh"

_STATUS_ENTITIES = ("inbound_order", "inbound_line", "receipt_part", "outbound_order", "outbound_line", "allocation",
                    "parcel", "count_doc", "count_location", "task", "wave", "pick_run", "replan_request",
                    "shipment", "loan")

CHECKS = {
    "1_stock_allocated": f"""
SELECT s.id FROM {S}.stock s
  LEFT JOIN (SELECT stock_id, SUM(qty - picked_qty - short_qty) AS open_qty
               FROM {S}.allocation WHERE status = 'open' GROUP BY stock_id) a ON a.stock_id = s.id
 WHERE s.allocated_qty <> COALESCE(a.open_qty, 0)""",
    # Z36: qty_short je nedodané na riadku (nie súčet rezervácií)
    "2_line_sums": f"""
SELECT l.id FROM {S}.outbound_line l
  LEFT JOIN (SELECT outbound_line_id,
                    SUM(CASE WHEN status = 'open' THEN qty - picked_qty - short_qty ELSE 0 END) AS open_qty,
                    SUM(picked_qty) AS picked
               FROM {S}.allocation GROUP BY outbound_line_id) a ON a.outbound_line_id = l.id
 WHERE l.qty_allocated <> COALESCE(a.open_qty, 0) OR l.qty_picked <> COALESCE(a.picked, 0)""",
    "3_history_transition": f"""
SELECT h.id FROM {S}.status_history h
 WHERE NOT EXISTS (SELECT 1 FROM {S}.status_transition t
                    WHERE t.entity = h.entity AND t.from_status = COALESCE(h.from_status, '*')
                      AND t.to_status = h.to_status)""",
    **{f"3_last_status_{e}": f"""
SELECT x.id FROM {S}.{e} x
 WHERE x.status <> COALESCE((SELECT h.to_status FROM {S}.status_history h
                              WHERE h.id = (SELECT MAX(h2.id) FROM {S}.status_history h2
                                             WHERE h2.entity = '{e}' AND h2.entity_id = x.id)), '?')"""
       for e in _STATUS_ENTITIES},
    "4_cancelled_order_holds": f"""
SELECT o.id FROM {S}.outbound_order o
 WHERE (o.status IN ('cancelled', 'cancel_pending')
        AND EXISTS (SELECT 1 FROM {S}.allocation a WHERE a.order_id = o.id AND a.status = 'open'))
    OR (o.status = 'cancelled'
        AND (EXISTS (SELECT 1 FROM {S}.stock s JOIN {S}.parcel p ON p.id = s.parcel_id
                      WHERE p.outbound_order_id = o.id AND s.qty > 0)
          OR EXISTS (SELECT 1 FROM {S}.stock s WHERE s.outbound_order_id = o.id AND s.qty > 0)
          OR EXISTS (SELECT 1 FROM {S}.outbound_line l WHERE l.order_id = o.id AND l.status <> 'cancelled')))""",
    # odoslaná / zrušená výdajka nemá živý balík; odovzdaná do ERP nemá otvorený balík
    "4_finished_order_parcels": f"""
SELECT o.id FROM {S}.outbound_order o
 WHERE o.status IN ('confirmed', 'shipped', 'cancelled')
   AND (EXISTS (SELECT 1 FROM {S}.parcel p WHERE p.outbound_order_id = o.id
                  AND (p.status = 'open' OR (p.status = 'closed' AND o.status <> 'confirmed')))
     OR EXISTS (SELECT 1 FROM {S}.stock s JOIN {S}.parcel p ON p.id = s.parcel_id
                 WHERE s.outbound_order_id = o.id AND s.qty > 0
                   AND (p.status = 'open' OR (p.status = 'closed' AND o.status <> 'confirmed'))))""",
    "4_closed_parcel_not_empty": f"""
SELECT p.id FROM {S}.parcel p
 WHERE p.status IN ('shipped', 'cancelled')
   AND EXISTS (SELECT 1 FROM {S}.stock s WHERE s.parcel_id = p.id AND s.qty > 0)""",
    # 6 a 7: súčty jedným prechodom pohybov (nie poddotaz na riadok) — v prevádzke milióny pohybov
    "6_stock_vs_movements": f"""
SELECT s.id FROM {S}.stock s
  LEFT JOIN (SELECT stock_to_id, SUM(qty) AS q FROM {S}.stock_movement
              WHERE stock_to_id IS NOT NULL GROUP BY stock_to_id) t ON t.stock_to_id = s.id
  LEFT JOIN (SELECT stock_from_id, SUM(qty) AS q FROM {S}.stock_movement
              WHERE stock_from_id IS NOT NULL GROUP BY stock_from_id) f ON f.stock_from_id = s.id
 WHERE s.qty <> COALESCE(t.q, 0) - COALESCE(f.q, 0)""",
    # Z15: prijaté = príjem − oprava príjmu
    "7_received_vs_movements": f"""
SELECT l.id FROM {S}.inbound_line l
  LEFT JOIN (SELECT inbound_line_id, SUM(CASE WHEN kind = 'receipt' THEN qty ELSE -qty END) AS q
               FROM {S}.stock_movement
              WHERE inbound_line_id IS NOT NULL AND kind IN ('receipt', 'unreceive')
              GROUP BY inbound_line_id) m ON m.inbound_line_id = l.id
 WHERE l.qty_received <> COALESCE(m.q, 0)""",
    # Z13: pohyb na lokácii/nálepke zodpovedá riadku zásoby, na ktorý odkazuje
    "8_movement_stock_place": f"""
SELECT m.id FROM {S}.stock_movement m JOIN {S}.stock s ON s.id = m.stock_from_id
 WHERE (m.from_location_id IS NOT NULL AND (s.location_id IS NULL OR s.location_id <> m.from_location_id))
    OR (m.from_parcel_id IS NOT NULL AND (s.parcel_id IS NULL OR s.parcel_id <> m.from_parcel_id))
    OR s.warehouse_id <> m.warehouse_id
UNION ALL
SELECT m.id FROM {S}.stock_movement m JOIN {S}.stock s ON s.id = m.stock_to_id
 WHERE (m.to_location_id IS NOT NULL AND (s.location_id IS NULL OR s.location_id <> m.to_location_id))
    OR (m.to_parcel_id IS NOT NULL AND (s.parcel_id IS NULL OR s.parcel_id <> m.to_parcel_id))
    OR s.warehouse_id <> m.warehouse_id""",
    # Z31/E12: zásoba v nálepke nesie jej artikel (FK to overí, iba ak je tag_item_id vyplnené)
    "9_tag_stock_item": f"""
SELECT s.id FROM {S}.stock s JOIN {S}.location l ON l.id = s.location_id
 WHERE l.kind = 'tag' AND (s.tag_item_id IS NULL OR s.item_id <> l.tag_item_id)""",
    # Z35: potvrdená dávka patrí potvrdenej časti
    "10_lot_confirmed_part": f"""
SELECT lt.id FROM {S}.lot lt JOIN {S}.receipt_part p ON p.id = lt.receipt_part_id
 WHERE lt.erp_confirmed_at IS NOT NULL AND p.status <> 'confirmed'""",
    # Z15: stav riadku výdajky zodpovedá množstvám. Q2: výdajka cancel_pending má rezervácie uvoľnené a riadky
    # čakajú na zrušenie (keď sa tovar z balíkov vráti) — tie sa nekontrolujú podľa stavu, iba (S4) že nemajú nič
    # rezervované a vychystané nepresahuje objednané.
    "12_line_status_qty": f"""
SELECT l.id FROM {S}.outbound_line l JOIN {S}.outbound_order o ON o.id = l.order_id
 WHERE (o.status <> 'cancel_pending' AND ((l.status = 'picked' AND (l.qty_picked + l.qty_short <> l.qty_ordered OR l.qty_allocated <> 0 OR l.qty_short <> 0))
    OR (l.status = 'allocated' AND l.qty_allocated + l.qty_picked + l.qty_short <> l.qty_ordered)
    OR (l.status = 'open' AND (l.qty_allocated <> 0 OR l.qty_picked <> 0))))
    OR (o.status = 'cancel_pending' AND (l.qty_allocated <> 0 OR l.qty_picked > l.qty_ordered))""",
    # K9: výdajka vo vychystávaní má ešte niečo otvorené (inak mala prejsť do picked)
    "12_order_stuck_picking": f"""
SELECT o.id FROM {S}.outbound_order o
 WHERE o.status IN ('released', 'picking')
   AND NOT EXISTS (SELECT 1 FROM {S}.outbound_line l WHERE l.order_id = o.id
                     AND (l.status IN ('open', 'allocated') OR l.qty_allocated > 0))
   AND NOT EXISTS (SELECT 1 FROM {S}.replan_request r JOIN {S}.allocation a ON a.id = r.allocation_id
                    WHERE a.order_id = o.id AND r.status = 'open' AND a.status = 'open')""",
    # K26: otvorená požiadavka na preplánovanie rezervácie, ktorá už nie je otvorená (nikto ju nespracuje)
    "12_replan_closed_allocation": f"""
SELECT r.id FROM {S}.replan_request r JOIN {S}.allocation a ON a.id = r.allocation_id
 WHERE r.status = 'open' AND a.status <> 'open'""",
    # M5: riadok otvoreného dokladu s neznámym kódom (error), ktorý už má jednoznačnú väzbu — nik ho nepremapoval
    **{f"12_error_line_mapped_{t}": f"""
SELECT l.id FROM {S}.{t}_line l JOIN {S}.{t}_order o ON o.id = l.order_id
 WHERE l.status = 'error' AND o.status IN ({states})
   AND (SELECT COUNT(*) FROM {S}.erp_item_ref r
         WHERE r.erp_system_id = o.erp_system_id AND r.erp_code = l.erp_item_code) = 1"""
       for t, states in (("inbound", "'expected', 'receiving', 'received'"), ("outbound", "'new', 'allocated', 'short'"))},
    # M24: nerezervovaný tovar na vozíku bez živej jazdy (na vozík ide tovar iba zberom jazdy s rezerváciou).
    # Povolené sú stavy toku: storno počas zberu (posledná jazda vozíka zrušená, alebo U2: hotová, keď sa zrušila
    # iba časť jej výdajok — tovar čaká na vrátenie na regál; start_run neprijme neprázdny vozík) a manko na
    # vozíku (prepočet vozíka ešte nie je hotový).
    "15_cart_free_goods": f"""
SELECT s.id FROM {S}.stock s JOIN {S}.location l ON l.id = s.location_id
 WHERE l.kind = 'cart' AND s.qty > s.allocated_qty
   AND NOT EXISTS (SELECT 1 FROM {S}.pick_run r WHERE r.cart_location_id = l.id
                    AND r.status IN ('open', 'assigned', 'in_progress'))
   AND NOT EXISTS (SELECT 1 FROM {S}.pick_run r WHERE r.cart_location_id = l.id AND r.status IN ('cancelled', 'done')
                    AND r.id = (SELECT MAX(r2.id) FROM {S}.pick_run r2 WHERE r2.cart_location_id = l.id))
   AND NOT EXISTS (SELECT 1 FROM {S}.count_location cl WHERE cl.location_id = l.id
                    AND cl.status IN ('pending', 'counting'))""",
    # M24: zásielka patrí iba uvoľnenej výdajke (vrátená vlna ju uvoľní)
    "16_shipment_unreleased_order": f"""
SELECT o.id FROM {S}.outbound_order o
 WHERE o.shipment_id IS NOT NULL AND o.status IN ('new', 'allocated', 'short')""",
    # M24: výdaj = pohyby výdaja; do ERP správa stock.issued práve vtedy, keď má výdaj systém ERP
    "18_issue_moves": f"""
SELECT i.id FROM {S}.stock_issue i
 WHERE NOT EXISTS (SELECT 1 FROM {S}.stock_movement m WHERE m.issue_id = i.id AND m.kind = 'issue')""",
    "18_issue_message": f"""
SELECT i.id FROM {S}.stock_issue i
 WHERE CASE WHEN i.erp_system_id IS NULL THEN 0 ELSE 1 END
    <> (SELECT COUNT(*) FROM {S}.outbox_message m
         WHERE m.aggregate_kind = 'stock_issue' AND m.aggregate_id = i.id AND m.message_type = 'stock.issued')""",
    # M1: každá požiadavka na preplánovanie má spracovateľa (hneď po kroku, inak plánovač do 2 min) — otvorená
    # dlhšie ako 30 min znamená, že ju nikto nespracúva (výdajka by potichu visela)
    "12_replan_stale": {
        "postgresql": f"SELECT r.id FROM {S}.replan_request r WHERE r.status = 'open' "
                      "AND r.created_at < now() - interval '30 minutes'",
        "mssql": f"SELECT r.id FROM {S}.replan_request r WHERE r.status = 'open' "
                 "AND r.created_at < DATEADD(minute, -30, SYSDATETIMEOFFSET())"},
    # U1: neuvoľnená výdajka short, hoci jej artikel leží voľný a rezervovateľný dlhšie ako 30 min — dorezervovanie
    # po kroku sa stratilo a plánovač (wave_tick) ho nedorobil. Dávky s dátumom spotreby sa nekontrolujú
    # (minimálna trvanlivosť je nastavenie skladu), ani miesta s otvoreným odpisom alebo „Nenašiel som“.
    # Y14: zásoba uvoľnená uzavretím kontroly „Nenašiel som“ čaká 30 min od uzavretia. Lokácia znova aktivovaná
    # mimo domény (nemá čas zmeny) sa môže ohlásiť skôr — do najbližšieho ticku plánovača.
    # Q1: artikel s otvorenou požiadavkou na preplánovanie čaká na ňu (visiacu požiadavku hlási 12_replan_stale).
    # S1: iba požiadavka, ktorá o tovar súperí, a iba prvých 30 min stavu short výdajky — plánovač ich spracuje
    # pred dorezervovaním bez ohľadu na vek, stály prúd mladých požiadaviek teda výdajku dlhšie nedrží.
    "12_short_refill_stale": {d: f"""
SELECT DISTINCT o.id FROM {S}.outbound_order o
  JOIN {S}.outbound_line l ON l.order_id = o.id AND l.status IN ('open', 'short')
  JOIN {S}.stock st ON st.item_id = l.item_id AND st.warehouse_id = o.warehouse_id
  JOIN {S}.lot lt ON lt.id = st.lot_id
  JOIN {S}.location_effective le ON le.id = st.location_id
 WHERE o.status = 'short' AND st.hold_code IS NULL AND st.qty > st.allocated_qty
   AND le.effective_kind IN ('storage', 'pick') AND le.is_active = 1
   AND (lt.receipt_part_id IS NULL OR lt.erp_confirmed_at IS NOT NULL) AND lt.best_before IS NULL
   AND st.updated_at < {limit} AND (lt.erp_confirmed_at IS NULL OR lt.erp_confirmed_at < {limit})
   AND NOT EXISTS (SELECT 1 FROM {S}.stock_check sc WHERE sc.location_id = le.effective_id
                     AND sc.item_id = st.item_id AND sc.status = 'open' AND sc.reason = 'not_found')
   AND NOT EXISTS (SELECT 1 FROM {S}.stock_check sc WHERE sc.location_id = le.effective_id
                     AND sc.item_id = st.item_id AND sc.closed_at >= {limit})
   AND NOT (EXISTS (SELECT 1 FROM {S}.replan_request r WHERE r.warehouse_id = o.warehouse_id
                      AND r.item_id = st.item_id AND {CONTESTING_REPLAN})
            AND EXISTS (SELECT 1 FROM {S}.status_history h WHERE h.entity = 'outbound_order' AND h.entity_id = o.id
                          AND h.to_status = 'short' AND h.changed_at >= {limit}))"""
        for d, limit in (("postgresql", "now() - interval '30 minutes'"),
                         ("mssql", "DATEADD(minute, -30, SYSDATETIMEOFFSET())"))},
    # Z39: otvorená rezervácia patrí živej úlohe svojho riadka; živá úloha má otvorenú rezerváciu
    "13_open_allocation_task": f"""
SELECT a.id FROM {S}.allocation a LEFT JOIN {S}.task t ON t.id = a.task_id
 WHERE a.status = 'open'
   AND (t.id IS NULL OR t.kind <> 'pick' OR t.outbound_line_id <> a.outbound_line_id
        OR t.status NOT IN ('open', 'assigned', 'in_progress'))""",
    "13_live_task_allocation": f"""
SELECT t.id FROM {S}.task t
 WHERE t.kind = 'pick' AND t.status IN ('open', 'assigned', 'in_progress')
   AND NOT EXISTS (SELECT 1 FROM {S}.allocation a WHERE a.task_id = t.id AND a.status = 'open')""",
    # K26: úloha vychystania nesie artikel a výdajku svojho riadka
    "13_task_line_item": f"""
SELECT t.id FROM {S}.task t JOIN {S}.outbound_line l ON l.id = t.outbound_line_id
 WHERE t.kind = 'pick' AND (t.item_id IS NULL OR t.item_id <> l.item_id OR t.outbound_order_id <> l.order_id)""",
    "13_task_qty_done": f"""
SELECT t.id FROM {S}.task t
  LEFT JOIN (SELECT task_id, SUM(picked_qty) AS q FROM {S}.allocation
              WHERE task_id IS NOT NULL GROUP BY task_id) a ON a.task_id = t.id
 WHERE t.kind = 'pick' AND t.qty_done <> COALESCE(a.q, 0)""",
    # docs/behaviour.md 3.5: živá úloha uvoľnenej výdajky je v živej jazde jej vlny; jazda je živá, kým má živú úlohu;
    # skončená vlna nemá živú jazdu ani výdajku vo vychystávaní
    "14_released_task_run": f"""
SELECT t.id FROM {S}.task t JOIN {S}.outbound_order o ON o.id = t.outbound_order_id
 WHERE t.kind = 'pick' AND t.status IN ('open', 'assigned', 'in_progress') AND o.status IN ('released', 'picking')
   AND o.wave_id IS NOT NULL
   AND NOT EXISTS (SELECT 1 FROM {S}.pick_run r WHERE r.id = t.pick_run_id AND r.wave_id = o.wave_id
                     AND r.status IN ('open', 'assigned', 'in_progress'))""",
    "14_run_live_tasks": f"""
SELECT r.id FROM {S}.pick_run r
 WHERE (r.status IN ('open', 'assigned', 'in_progress') AND NOT EXISTS (
          SELECT 1 FROM {S}.task t WHERE t.pick_run_id = r.id AND t.status IN ('open', 'assigned', 'in_progress')))
    OR (r.status IN ('done', 'cancelled') AND EXISTS (
          SELECT 1 FROM {S}.task t WHERE t.pick_run_id = r.id AND t.status IN ('open', 'assigned', 'in_progress')))""",
    "14_wave_finished": f"""
SELECT w.id FROM {S}.wave w
 WHERE w.status IN ('done', 'cancelled')
   AND (EXISTS (SELECT 1 FROM {S}.pick_run r WHERE r.wave_id = w.id AND r.status IN ('open', 'assigned', 'in_progress'))
     OR EXISTS (SELECT 1 FROM {S}.outbound_order o WHERE o.wave_id = w.id AND o.status IN ('released', 'picking')))""",
    # docs/behaviour.md 3.5: kus v spoločnom balíku zásielky nesie výdajku tej zásielky; vo vlastnom balíku výdajku nenesie
    "15_shared_parcel_stock": f"""
SELECT s.id FROM {S}.stock s JOIN {S}.parcel p ON p.id = s.parcel_id
  LEFT JOIN {S}.outbound_order o ON o.id = s.outbound_order_id
 WHERE (p.shipment_id IS NULL AND s.outbound_order_id IS NOT NULL)
    OR (p.shipment_id IS NOT NULL AND (o.id IS NULL OR o.shipment_id IS NULL OR o.shipment_id <> p.shipment_id))""",
    # zásielka je otvorená, kým má živú výdajku; odoslaná má aspoň jednu odoslanú a žiadny živý balík;
    # výdajka zásielky, ktorá odchádza celá naraz, je odoslaná iba s ňou
    "15_shipment_state": f"""
SELECT sh.id FROM {S}.shipment sh
 WHERE (sh.status = 'open' AND NOT EXISTS (SELECT 1 FROM {S}.outbound_order o WHERE o.shipment_id = sh.id
                                             AND o.status NOT IN ('shipped', 'cancelled')))
    OR (sh.status <> 'open' AND EXISTS (SELECT 1 FROM {S}.outbound_order o WHERE o.shipment_id = sh.id
                                          AND o.status NOT IN ('shipped', 'cancelled')))
    OR (sh.status = 'shipped' AND NOT EXISTS (SELECT 1 FROM {S}.outbound_order o WHERE o.shipment_id = sh.id
                                                AND o.status = 'shipped'))
    OR (sh.status = 'cancelled' AND EXISTS (SELECT 1 FROM {S}.outbound_order o WHERE o.shipment_id = sh.id
                                              AND o.status = 'shipped'))
    OR (sh.status <> 'open' AND EXISTS (SELECT 1 FROM {S}.parcel p WHERE p.shipment_id = sh.id
                                          AND p.status IN ('open', 'closed')))
    OR (sh.status <> 'shipped' AND sh.merge_level IN ('handling_unit', 'parcel')
        AND EXISTS (SELECT 1 FROM {S}.outbound_order o WHERE o.shipment_id = sh.id AND o.status = 'shipped'))""",
    # docs/behaviour.md 3.5: rezervovaný tovar na vozíku patrí živej jazde s týmto vozíkom (po jej skončení na vozíku
    # rezervovaný tovar neostane); vozík má najviac jednu živú jazdu
    "16_cart_allocated_run": f"""
SELECT a.id FROM {S}.allocation a
  JOIN {S}.stock s ON s.id = a.stock_id
  JOIN {S}.location_effective le ON le.id = s.location_id
  LEFT JOIN {S}.task t ON t.id = a.task_id
  LEFT JOIN {S}.pick_run r ON r.id = t.pick_run_id
 WHERE a.status = 'open' AND le.effective_kind = 'cart'
   AND (r.id IS NULL OR r.cart_location_id IS NULL OR r.cart_location_id <> le.effective_id
        OR r.status NOT IN ('open', 'assigned', 'in_progress'))""",
    "16_cart_one_live_run": f"""
SELECT r.cart_location_id FROM {S}.pick_run r
 WHERE r.cart_location_id IS NOT NULL AND r.status IN ('open', 'assigned', 'in_progress')
 GROUP BY r.cart_location_id HAVING COUNT(*) > 1""",
    # Z63: výdaj má pohyby; výdaj vlastníka s ERP má práve jednu správu stock.issued, bez ERP žiadnu
    "17_issue_movements": f"""
SELECT i.id FROM {S}.stock_issue i
 WHERE NOT EXISTS (SELECT 1 FROM {S}.stock_movement m WHERE m.issue_id = i.id)""",
    "17_issue_message": f"""
SELECT i.id FROM {S}.stock_issue i
  LEFT JOIN (SELECT aggregate_id, COUNT(*) AS n FROM {S}.outbox_message
              WHERE aggregate_kind = 'stock_issue' AND message_type = 'stock.issued'
              GROUP BY aggregate_id) m ON m.aggregate_id = i.id
 WHERE COALESCE(m.n, 0) <> CASE WHEN i.erp_system_id IS NULL THEN 0 ELSE 1 END""",
    # Z64: zásoba na lokáciách výpožičiek = nevrátené z otvorených výpožičiek (za sklad a artikel)
    "18_loan_stock": f"""
SELECT COALESCE(s.item_id, l.item_id) FROM
  (SELECT st.warehouse_id, st.item_id, SUM(st.qty) AS q FROM {S}.stock st
     JOIN {S}.location x ON x.id = st.location_id
    WHERE x.kind = 'loan' GROUP BY st.warehouse_id, st.item_id) s
  FULL OUTER JOIN
  (SELECT warehouse_id, item_id, SUM(qty - returned_qty - lost_qty) AS q FROM {S}.loan
    WHERE status = 'open' GROUP BY warehouse_id, item_id) l
    ON l.warehouse_id = s.warehouse_id AND l.item_id = s.item_id
 WHERE COALESCE(s.q, 0) <> COALESCE(l.q, 0)""",
    # Z64: na lokáciu výpožičiek a z nej iba požičanie, vrátenie a strata (výdaj s výpožičkou)
    "18_loan_location_moves": f"""
SELECT m.id FROM {S}.stock_movement m JOIN {S}.location x ON x.id = m.to_location_id
 WHERE x.kind = 'loan' AND m.kind <> 'lend'
UNION ALL
SELECT m.id FROM {S}.stock_movement m JOIN {S}.location x ON x.id = m.from_location_id
 WHERE x.kind = 'loan' AND NOT (m.kind = 'lend_return' OR (m.kind = 'issue' AND m.loan_id IS NOT NULL))""",
    # Z64: požičané, vrátené a stratené výpožičky = súčty jej pohybov
    "18_loan_movements": f"""
SELECT l.id FROM {S}.loan l
  LEFT JOIN (SELECT loan_id, SUM(CASE WHEN kind = 'lend' THEN qty ELSE 0 END) AS lent,
                    SUM(CASE WHEN kind = 'lend_return' THEN qty ELSE 0 END) AS back,
                    SUM(CASE WHEN kind = 'issue' THEN qty ELSE 0 END) AS lost
               FROM {S}.stock_movement WHERE loan_id IS NOT NULL GROUP BY loan_id) m ON m.loan_id = l.id
 WHERE l.qty <> COALESCE(m.lent, 0) OR l.returned_qty <> COALESCE(m.back, 0) OR l.lost_qty <> COALESCE(m.lost, 0)""",
    # Z32: nálepka v kole patrí kolu rodiča tej istej inventúry
    "11_tag_round_parent": f"""
SELECT cl.id FROM {S}.count_location cl JOIN {S}.count_location p ON p.id = cl.parent_id
 WHERE p.count_id <> cl.count_id OR p.parent_id IS NOT NULL""",
}


def check(conn):
    """Vráti {názov kontroly: [id, …]} iba pre porušené invarianty."""
    out = {}
    for name, sql in CHECKS.items():
        ids = conn.column(sql[conn.dialect] if isinstance(sql, dict) else sql)
        if ids:
            out[name] = ids
    return out
