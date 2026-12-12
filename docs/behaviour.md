# Behaviour and functions

What Stowmesh does, how each warehouse process works and which rules hold for all of them.
The data model behind it is in [data-model.md](data-model.md), the exchange with an ERP in
[erp-protocol.md](erp-protocol.md).

## 1. What Stowmesh is and is not

**It is** a warehouse management system for one operator, running on the operator's own server. It knows
**where every piece is**, guides the warehouse workers on handheld scanners (receiving, putaway, picking, packing,
moves, counting) and exchanges documents with any ERP through an adapter.

**It is not** an ERP. It knows no prices, taxes, invoices, accounting, purchasing or sales. ERP documents come in
as requests to the warehouse; Stowmesh sends back what physically happened. Tax and commercial rules belong to the
ERP or its adapter.

**It is universal.** Nothing is designed for one particular warehouse: picking methods, waves, routing, tags,
counting while picking, returns without a document — everything is a setting of the warehouse. With no settings,
the warehouse works the simplest way: order by order, in walk order, released by hand.

Design target: ten times the peak load of a busy mid-size warehouse (about 15 000 locations, 2 000 pick lines a
day, tens of workers) on a single server, without changes to the design.

## 2. Concepts

| Concept | Table | Meaning |
|---|---|---|
| Warehouse | `warehouse` | a building; every location and document carries its warehouse from day one |
| Zone, location | `zone`, `location` | an addressable place (shelf, receiving area, cart, shipping, quarantine, loan) with a kind and a walk sequence |
| Item | `item` | a stock-keeping unit; ERP codes are mapped explicitly, also 1:N; several barcodes |
| Lot | `lot` | what was received together; carries the FIFO date and optional attributes (batch, best before) |
| Stock | `stock` | quantity of one lot on one location or in one parcel, free or on hold |
| Movement | `stock_movement` | an immutable record of every stock change: from, to, how much, who, why, based on what |
| Outbound order | `outbound_order` | a request from the ERP to ship goods (sales order, transfer) |
| Inbound order | `inbound_order` | expected receipt (purchase, customer return, transfer) |
| Allocation | `allocation` | how much of which stock belongs to which outbound line |
| Task | `task` | work for a worker; a pick task = one outbound line, a stable id for the scanner |
| Parcel | `parcel` | a carton or tote with an SSCC and its contents |
| Tag | `location` of kind `tag` | an optional label on a box, pack or single piece, with the quantity under it |
| Wave, run | `wave`, `pick_run` | orders released together; one worker's trip through the warehouse |
| Count | `count_doc`, `count_location` | a stock count document and the locations in it |
| Message | `inbox_message`, `outbox_message` | exchange with the ERP |
| Device, session | `device`, `work_session` | who works on which device |

## 3. Processes

Each process: trigger → steps → result → rules.

### 3.1 Receiving

- **Trigger:** an inbound order from the ERP (purchase/container, customer return, transfer). An unknown item stops
  only its own line, never the whole document.
- **Steps:** the worker opens the receipt on the scanner, scans the item and enters the quantity → a movement to the
  receiving location and a lot. Several workers can receive the same document at once.
- **Differences:** over, short and unordered goods are kept per line; closing the receipt shows them and asks for
  confirmation.
- **Damaged on arrival** (Z67): the worker marks the scan as damaged (`receive` with `condition = damaged`). The
  goods may go only to a quarantine location, are put on hold (`receipt_damaged_hold`) as a lot of their own and
  count as received. The ERP gets the damaged quantity per line in `receipt.progress` and `receipt.closed`; a claim
  to the supplier or a credit note is up to the adapter — Stowmesh creates no document for it.
- **Partial receipts to the ERP.** At a configurable interval (an hour, end of shift, daily) Stowmesh sends the ERP a
  partial receipt (`receipt.progress`) with everything received since the previous part. A correction after a part
  was sent goes into the next part as a negative line. Closing the receipt sends the last part and the differences
  (`receipt.closed`).
- **Goods are sellable once the ERP confirms them.** An ERP will not sell goods it does not officially have yet, so
  stock of a received part is not allocated until the ERP confirms that part. Each part is its own lot, so the
  confirmation releases exactly its pieces even after they were moved or split. It never releases a quality hold.
- **Valuation** (landed costs spread over a partial receipt) is done by the ERP or adapter; Stowmesh knows no prices.
- A receipt open longer than N days is reported. A big receipt never blocks shipping: receiving and shipping share no
  locks and no message queue.

### 3.2 Putaway and moves

- The system suggests a location: where the item already lies → putaway rules (location ranges) → a free location.
  The worker may choose another one and confirms it by scanning it.
- Every putaway and move is a movement; the lot (FIFO) travels with the stock.
- A move needs no reason (the worker may decide to move goods); when it belongs to a task it refers to it.
- One-step move (scan source and target) and two-step move through a cart (a cart is a mobile location).
- Moving allocated stock moves the allocation as well, or the move is refused — an allocation never stays on an
  empty location.

### 3.3 Allocation

- **One reservation, only in the WMS.** The ERP sees free quantity through the adapter.
- Allocation reserves concrete stock (location + lot) for an outbound line, FIFO and in walk order, or by distance
  within a tolerance of days, or FEFO with a minimum remaining shelf life (settings).
- **Never more than is free** — enforced in the database (CHECK on the balance, row lock on the stock), not only in
  the program.
- **Unverified stock is not allocated:** an item a picker reported as "not found" (3.4) is not allocated until
  someone recounts it. An item that a count merely left uncounted is still allocated; if pickers then do not find
  it, that is a signal (3.10).
- Missing goods: the line waits for goods with the missing quantity; allocation is repeated when goods arrive or
  when a cancelled or changed order releases them, in order of priority, due time and age. Open replan requests of
  the item that compete for free goods are processed first — a released order that lost its allocation comes before
  orders not yet released. A request of a released allocation is cancelled with it. Refilling right after a step
  allocates only the items that step freed or received; other waiting lines of the same order get their goods on
  the next scheduler tick (about a minute). A new version of an order that is not released yet keeps the goods it is
  releasing for items nobody competes for. Rivals are those refilling serves first: every competing replan request
  of the item whatever its order's rank (an allocation of another order waiting for a replan, or a count write-off
  that the free goods on its location do not cover), then a short order ranked before it (priority, due time, age)
  missing the item. For an item with rivals
  the new version takes at most the free goods of the item (including those it releases) minus what the rivals
  still need; the rest stays free for them. A released order's new version may reuse its own goods.
- Every allocation has an age and a holder; cancelling the order in the ERP releases allocations at once.
- Free quantity is **never copied** to the item or location card.

### 3.4 Picking

- **A line with an item Stowmesh does not know** does not block the order. The line is stored in state `error` with
  the ERP code and a message, the ERP gets it back as not served with the reason, and the rest of the order is
  allocated, picked and closed without it. When the item arrives later, waiting lines of open orders are mapped.
- A released order creates **pick tasks**: one task per outbound line, a stable id the scanner works with, even
  when the allocations behind it change.
- **One scan = one short transaction:** movement from the location into the parcel, lower stock and allocation,
  picked quantity on the line, parcel contents. All or nothing.
- Every step carries a **step id from the scanner**; sending it again (lost Wi-Fi answer, double tap) changes
  nothing and returns the original result.
- **"Not found" instead of skipping.** The worker does not have to claim a shortage outright:
  - **"Not found"** (or "found only X"): nothing is written off. The item on that location becomes **unverified** —
    it is no longer allocated, other tasks for it are replanned elsewhere and a priority recount of that item is
    created. Only a recount by an authorised person changes the stock.
  - **"Later"** (a pallet in the way, other work): the task goes to the end of the list. If several different
    people postpone the same location (configurable), a recount is created as with "not found".
  - Report: who did not find what, where and when, and what the recount showed.
- **Picking from another location:** if the worker finds the goods elsewhere (e.g. the next shelf), he scans the
  place he really takes them from and the system accepts it. If there is enough free stock there, the allocation
  moves in the same step. If the stock there is allocated to another order, the other allocation is replanned first
  (a separate step, so two workers can never deadlock each other) and the scanner repeats the step by itself.
  The original location gets a recount task.
- **Short pick:** what is not anywhere is recorded as not delivered. The order is shipped with what there is; it
  closes only when no replanning of its lines is running.
- Lines may be picked in any order: scanning the place or item of another line of the same order switches to that
  line.

### 3.5 Waves and picking methods

Picking method is a setting, not code. The last step is always the same `pick` into a customer parcel; everything
before it (cart, sorting table, hand-over between zones) is a **move in which the allocation travels with the
goods**.

| Method | What the worker does |
|---|---|
| By order (discrete) | one order straight into its parcel — the default |
| Cluster | a cart with N slots, each slot a parcel of another order; "3 pcs into slot 2" |
| Batch + sort | collect the total of an item for all orders of the run; at the sorting place scan a piece → "into parcel X" |
| Zone, pick-and-pass | the parcel travels from zone to zone, each worker adds his part |
| Zone, pick-and-merge | each zone picks its part at the same time; parts are merged at a merge location |

- **Release:** by hand, at set times, by carrier departure, continuously ("next work" builds one run), or when N
  orders wait or the oldest waits longer than T minutes. Every release is a `wave` record.
- **Consolidation:** none, common picking, common handling unit, or common parcel — by customer, ship-to address,
  ship date or any ERP attribute.
- **Runs** respect cart limits (slots, lines, volume, weight, estimated time) and are sorted along the route.
- **Assignment:** pull (the worker takes the next run he is allowed to: zones, travel mode) or push (the supervisor
  assigns). An abandoned run returns to the pool after a set time.
- **Route:** from a spatial model of the warehouse (buildings, halls, aisles, route graph with distances and travel
  modes) in as much detail as the warehouse wants; without a model, the walk sequence of locations.

### 3.6 Packing

- A parcel with an SSCC is opened when the worker needs it, not in advance. Weight and volume are **computed** from
  contents and parcel type.
- `pack_order`: a picked order with no open parcel becomes packed and confirmed in one transaction, together with the
  `shipment.confirmed` message (parcels with SSCC, weight and contents per ERP line).

### 3.7 Shipping

- Picked and packed → **confirmed** to the ERP (per line and parcel, in the same transaction as the state change) →
  **shipped** when the carrier takes it (`ship_order` or a whole shipment with `ship_shipment`).
- Rows never move between tables; history is the same rows in state "shipped".
- Carriers: `carrier_code` and `tracking_no` only; carrier labels are outside the core for now.

### 3.8 Customer returns

- **Two inputs, one procedure:** a return announced by the ERP, or a return created in the warehouse (optional
  reference to the original invoice or order; can be switched off with `returns_unannounced = 0`).
- A return is received only with a **reason** (from a code list) and a **condition** (`sellable` / `damaged`).
  Damaged goods go only to a quarantine location and are put on hold.
- To the ERP it goes like any receipt, plus kind, origin, reason and condition per line. What the ERP makes of it
  (credit note, receipt, nothing) is up to the adapter.
- **Cancellation after picking:** an order cancelled in the ERP after picking started waits in `cancel_pending`
  until the goods are taken back from the parcel to a location (`unpick`).

### 3.9 Issues without a document and loans

- **Issue without a document** (`issue_stock`): goods leave without an ERP order — damaged, sample, own use, loss.
  A reason from a code list is required; only free stock of a confirmed lot unless a hold is named explicitly.
  The ERP gets `stock.issued`. It is not a stock correction — corrections are done only by counting.
- **Loans:** tools and equipment go to a person and come back. A borrower has a name and a unique id; a loan has a
  due date; return in parts, damaged back to quarantine, a lost loan becomes an issue. Nothing goes to the ERP —
  the stock stays ours. A `loan` location ("with borrowers") holds the goods meanwhile.
- **Local items:** equipment that the ERP does not know can be created in the warehouse for an owner without an ERP.

### 3.10 Counting

- A count document: planned → counting → closed (or cancelled). Plans: cyclic by coverage, ad hoc, from a short
  pick, from the daily recount list.
- **Counting is the only way to change stock outside receiving, moves and picking.** There are no manual stock
  adjustments. Only a user with the counting role may count; there is no second approval.
- **Surplus threshold:** a surplus above a user-set limit (percent of expected; pieces when expected is 0) is written
  but **on hold** — not allocated until it is confirmed by another recount or a person with the role.
- A location is in **at most one open count** at a time.
- **Two modes:** whole location (all items; also shows what disappeared) or one item (only that item changes; the
  location does not count as fully counted).
- **The location is not blocked while counting.** At each entry the server remembers, in the same transaction, how
  much it has on the location (a snapshot). Movements after the entry are subtracted from the counted number:
  10 counted, then 3 picked → new stock 7.
- **Counting in parts:** if the item moved between two entries of the same item (any movement, even one out and
  one in), the system cannot know whether the piece left the counted or uncounted part — the scanner asks to recount
  that item as a whole. Everything else goes on.
- **Blind count**, session kept on the server — every entry is stored at once, an interruption loses nothing.
- **Repeated entry is never silent:** the worker sees what he has counted so far and chooses "Add → 11" or
  "Correct to 6". Every entry and correction is logged; a difference where the worker added or corrected is marked
  "edited while counting".
- **Whole location: an item not scanned is never zeroed.** Before finishing, the scanner lists items the system has
  there but that were not entered; the worker enters each one, also 0. If he finishes anyway, the location is
  **incomplete**: those items stay unchanged but unverified, the location does not count for coverage and gets a new
  count.
- **A difference changes WMS stock at once** (a `count` movement) and is kept as an immutable record (item,
  location, expected, counted, who, device, time). Differences are not sent to the ERP one by one — the WMS stock
  and the message status are available to a reconciliation tool outside the WMS (see
  [erp-protocol.md](erp-protocol.md#7-stock-reconciliation)).

### 3.11 Holds

- No manual stock adjustment exists. Stock changes only by receiving, moving, picking, issuing and counting.
- Holding stock: a code (quality check, damaged, count), who, when, why; held stock is never allocated.

### 3.12 Tagged goods (optional)

- A tag marks a box, a pack or a single piece and carries the quantity under it. Tags are switched on per warehouse
  (`tags_enabled`) and per item.
- A tag is a nested location of kind `tag` under a shelf location. One tag = one item.
- **Allocation stays on the location and item, not the tag:** the worker scans any tag of that item on the location
  and takes as many pieces as he needs. If another order had that tag allocated, the allocations are swapped
  silently — for the other worker nothing changes (he goes to the same location).
- **An empty tag is inactive automatically.** Scanning an empty tag with goods under it raises a signal and a recount.
- **Moving a tag** moves its whole contents in one step; moving it to a place that is not picked from replans its
  allocations.
- **Printing:** codes come only from one central sequence; every printed series is recorded, so two printers never
  print the same code, and a code that was never printed is refused.
- **Counting:** each tag has its own entry in a count round and is in at most one open count; a tag carried away
  during counting takes its entry with it and does not make the old location incomplete.

### 3.13 Finding errors early

Errors happen in every warehouse: a wrong item, a wrong location, a wrong putaway. A count finds them late; the
system is good when it finds them early and says what to recount. Three layers:

1. **Prevent at the scan.** Picking and putaway scan both the location and the goods; a mismatch is refused at once.
   Typing a code by hand is allowed but recorded as a signal.
2. **Catch cheaply during normal work** (the worker is at the location anyway):
   - on emptying a location or tag: "is it empty now?" → "No" is a signal;
   - at a low remaining quantity (≤ N, configurable): "X left?" → mismatch is a signal;
   - "not found", repeated "later", short pick, picking from another location;
   - "found here" — goods on a location where the system does not have them;
   - scanning an empty tag with goods under it; a refused scan of another item.

   A signal never changes stock; it only raises suspicion.
3. **Suspicion score and a daily recount list.** Each (location, item) pair has a score from signals that fades
   with time (half-life). The system also looks for the **other side of the error**: a shortage on L raises
   suspicion on neighbouring locations with the same item (wrong putaway) and on items the same worker took from L
   and around at that time (wrong item). Every day a list of single-item recounts is made: highest scores plus cyclic
   counts by coverage, in the number the warehouse can handle. Counted blind.

**Counting while picking** (optional, `pick_count_pct`): after that percentage of picks the worker gets a task to
count one item on the location where he stands — the one with the highest score there, otherwise the item just
picked.

## 4. Rules for all processes

| # | Rule |
|---|---|
| B1 | **A physical action is one short transaction** that changes everything belonging to it, or nothing. |
| B2 | **Idempotency:** every writing command (scanner, office, adapter) and every ERP message carries an id. Repeating it with the same data returns the original result; the same id with different data is an error, never a silent old result. |
| B3 | **A transaction never waits for a person.** No transaction is open between two scans. |
| B4 | **A movement is immutable.** Stock is the sum of movements, with the balance kept in the same transaction. Stock rows at zero are not deleted. |
| B5 | **Audit:** every change carries user, device, session, client and server time and reason or document. |
| B6 | **One status** per header and line with allowed transitions enforced in the database, plus a history of transitions. |
| B7 | **Integrity in the database:** foreign keys, unique keys on real values, CHECK on quantities and states. |
| B8 | **Derived values are not stored** (free quantity, parcel totals, order summaries), or kept in one place in the same transaction. |
| B9 | **Outbox:** a message for the ERP is written in the same transaction as the change; a separate process delivers it. The ERP never holds warehouse locks. |
| B10 | **One lock order:** outbound order → line → (task) → allocation → stock (by id) → parcel; a replan request only after the allocations and stock the step holds, all of a step's requests in one batch by id (a swap request may be locked while holding only one of its two orders). Locations are not locked. A step that would need another order's lock asks for a replan as a separate step instead. |
| B11 | **Reading never blocks writing** (MVCC); lists read without locks. |
| B12 | **Bulk operations in batches** (≤ 200 rows per transaction). |
| B13 | **Time always with time zone and seconds**, never a bare date or text. |
| B14 | **Unambiguous event meaning:** allocation ≠ shortage ≠ write-off; one sign convention for quantities. |
| B15 | **Nothing disappears without a trace:** cancelling is a state with a reason. |

Codes are **case-insensitive**: `abc`, `ABC` and `ABC ` are the same code, on both databases. Every code type has an
allowed character set; codes are trimmed and upper-cased (ASCII only) at the input, anything else is refused.
Barcodes are kept as they are (EAN: digits only).

## 5. Non-functional requirements

| Area | Requirement |
|---|---|
| Performance | scanner step p95 < 150 ms on the server; order list < 1 s; allocation of 100 lines < 2 s |
| Concurrency | no deadlocks and no lock wait > 1 s when replaying real traffic with parallel workers, also at 10× speed |
| Availability | backup and restore of the database is the operator's job, not part of the design |
| Scanner resilience | scanners write online and see a failed write at once; a lost answer breaks nothing (B2) |
| Integrity | every stock balance is explained by movements; an invariant checker verifies the rules the database cannot |
| Operability | open source; PostgreSQL (no licences) or SQL Server; installation and updates without a vendor; built-in diagnostics of slow queries, locks and scanner errors |
| Security | roles and permissions per command; login on the device with name + PIN; audit of every change |
| Devices | Android scanners and phones (native app); scanner as intent or keyboard; camera; ZPL printing |
| Data | 10+ years of history; movements can be partitioned by month without changing the core |

## 6. Settings

Settings are per warehouse (`setting` table, command `set_setting`, read `GET /v1/settings`). Defaults:

| Setting | Default | Meaning |
|---|---|---|
| `tags_enabled` | 0 | tags are used in this warehouse |
| `surplus_pct`, `surplus_qty` | 100, 50 | a count surplus above this percent of expected (pieces at expected 0) is written on hold |
| `low_qty_confirm` | 3 | at a remaining quantity ≤ N the scanner asks "X left?" |
| `later_limit` | 3 | "later" from this many different people creates a recount |
| `signal_half_life_days` | 14 | half-life of the suspicion score |
| `recount_daily`, `recount_min_score` | 20, 1 | capacity and threshold of the daily recount list |
| `pick_count_pct` | 0 | percent of picks followed by a one-item count on the spot |
| `pick_count_cooldown_days` | 90 | a whole location is offered for counting while picking if nobody counted it for this many days |
| `returns_unannounced` | 1 | workers may create a return without an ERP document |
| `return_damaged_hold` | DAMAGED | hold code for damaged returned goods |
| `receipt_damaged_hold` | DAMAGED | hold code for goods damaged on arrival from a supplier |
| `issue_unannounced` | 1 | issues without an ERP document are allowed |
| `loan_days` | 0 | default loan period in days (0 = no due date) |
| `pick_grouping` | none | highest consolidation level: none, pick, handling_unit, parcel |
| `pick_group_key` | customer,ship_to,ship_date | what forms a shipment (order fields, `attrs.X`) |
| `pick_release` | manual | manual, or continuous ("next work" builds a run) |
| `pick_assign` | pull | pull (worker takes a run) or push (supervisor assigns) |
| `pick_abandon_min` | 30 | an idle run returns to the pool after this many minutes |
| `route_start`, `route_end` | — | location codes where a run starts and ends |
| `pick_alloc`, `pick_alloc_days` | fifo, 0 | stock selection: FIFO, or distance with a tolerance of days |
| `pick_min_life_days` | 0 | FEFO: allocate only lots with at least this many days to best-before |
| `pick_stop_s`, `pick_speed_mps` | 15, 1.0 | time per stop and walking speed until the spatial model says otherwise |
| `live` | 0 | after go-live, opening stock can no longer be written |

Pick rules (`set_pick_rules`), wave templates, carrier departures, cart types, travel modes, work scopes of workers
and the spatial model are further commands of the same kind.
