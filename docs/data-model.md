# Data model

The schema is two hand-written files, [`design/schema.pg.sql`](../design/schema.pg.sql) (PostgreSQL 17) and
[`design/schema.mssql.sql`](../design/schema.mssql.sql) (SQL Server 2017 and newer). They are installed exactly as
written (`stowmesh/ddl.py`); `tests/test_schema_parity.py` installs both and compares their catalogs — tables,
columns, keys, constraints, indexes and collations.

All tables live in the schema `stowmesh` (62 tables). Names are English, `snake_case`, singular.

**Where the rules live.** The database holds what can be written portably: primary, foreign and unique keys, CHECK
constraints, immutability of movements and status history, and permissions. Everything else — allocated quantities,
status transitions, lock order — is kept by the **domain layer** (`stowmesh/domain.py` and the modules it calls),
the single place through which data is written. An **invariant checker** (`stowmesh/invariants.py`) verifies the
rules the database cannot enforce, also after hand-written SQL that bypassed the program.

No ORM: SQL is written directly through a thin layer (`stowmesh/db.py`, psycopg2 and pymssql, parameters
`%(name)s`). The few dialect differences (`now()`, row locks, returning ids) are visible in one place.
`STOWMESH_SQL_LOG=1` logs every statement.

## 1. Areas and entities

### 1.1 Master data

- **`warehouse`, `zone`, `location`.** The warehouse is part of every location key from day one. A location has a
  kind (`storage`, `pick`, `receiving`, `shipping`, `cart`, `quarantine`, `loan`, `tag`) and a walk sequence
  `walk_seq`. Composite foreign keys make sure a zone belongs to the same warehouse. Location codes have a CHECK on
  their character set (binary collation on SQL Server, so only upper case passes).
- **`space`, `route_node`, `route_edge`, `travel_mode`** — the optional spatial model: a hierarchy of spaces
  (building, hall, floor, aisle …), a route graph with distances and travel modes. Without it the walk sequence is
  used.
- **`owner`, `item`, `item_barcode`.** An item belongs to an owner (one by default; several for third-party
  logistics). An item may have many barcodes. Derived totals (on hand, allocated, free) are **not** in the item —
  the view `item_stock` computes them.
- **Code lists:** `hold_code` (reasons for holding stock), `return_reason`, `issue_reason`, `parcel_type`,
  `cart_type`, `putaway_rule` (location ranges for putaway).
- **`setting`** — per-warehouse settings (see [behaviour.md](behaviour.md#6-settings)).

### 1.2 ERP and adapters

- **`erp_system`** — every connected ERP. Documents carry `erp_system_id` + `erp_doc_id` (the stable document id in
  the ERP) + `erp_version`. The unique key `(erp_system_id, erp_doc_id)` means **a change of a document is a new
  version of the same row, not a new document**.
- **`erp_item_ref`** — explicit mapping of an ERP code to an item, also 1:N. An unknown or ambiguous code stops only
  its line (state `error` with a message); the other lines go on.
- **`inbox_message`** — received messages with document kind and action (`upsert`, `cancel`, `ack`, `nack`); the
  unique key (system, kind, document, version) makes repeated delivery harmless. Results per line in
  `line_results`.
- **`outbox_message`** — outgoing messages, written **in the same transaction** as the change (B9). `seq` numbers
  all messages of one document across types, so `shipment.confirmed` never overtakes `pick.confirmed`.

### 1.3 Receiving

- **`inbound_order`** (purchase, customer return, transfer) and **`inbound_line`**. A line keeps the ERP item code
  also when the item is unknown — then it is in state `error` and the other lines go on (a CHECK forbids a line
  without an item in any other state). Unordered goods found at receiving = a line without an ERP line id and with
  expected quantity 0.
- **`receipt_part`** — a partial receipt sent to the ERP: `open → queued → confirmed | rejected`, `rejected → queued`
  (sent again with a new send number).
- **`lot`** — what came together, with a FIFO date, optional `best_before` and free attributes (`attrs`). Each
  receipt part is its own lot; `erp_confirmed_at` is set when the ERP confirms the part, and **only confirmed lots
  are allocated** (opening stock needs no confirmation). Goods damaged on arrival are a lot of their own
  (`damaged`), always on hold in quarantine (Z67).

### 1.4 Stock and movements (the core)

- **`stock`** — one row = quantity of one lot **on a location or in a parcel** (CHECK: exactly one), optionally on
  hold. `qty` and `allocated_qty` are the **only place of the balance**:
  - `CHECK (allocated_qty <= qty)` — never more allocated than there is,
  - `CHECK (allocated_qty = 0 OR hold_code IS NULL)` — held stock is never allocated,
  - `CHECK (allocated_qty = 0 OR location_id IS NOT NULL)` — only stock on a location can be allocated,
  - `qty` from 0 to 1 000 000,
  - composite foreign keys: the lot belongs to the same item, the location or parcel to the same warehouse,
  - unique `(location_id, parcel_id, lot_id, hold_code)` — no duplicate stock rows (PostgreSQL
    `NULLS NOT DISTINCT`, SQL Server treats NULLs as equal natively),
  - `move_seq` grows with every change of `qty` — counting uses it to see whether an item moved between two entries.
- **`stock_movement`** — an **immutable** record of every stock change. Triggers on both databases refuse UPDATE
  and DELETE (PostgreSQL also TRUNCATE) and the application role has no right to them. Quantity is always positive;
  direction is given by `from_*` / `to_*`. `stock_from_id` / `stock_to_id` point to the exact stock rows; the checker
  verifies that each balance equals the sum of its movements. A movement carries the document it is based on
  (allocation, outbound or inbound line, task, count, issue, loan), the reason, user, device, session, scanner step
  id and client time. CHECK per kind: a pick must have a source location, a target parcel and an allocation; a
  receipt has an inbound line; a count movement has a count; opening stock has a migration id. The primary key is
  `(id, occurred_at)`, so the table can be partitioned by month — partitioning is an operational script, not part
  of the schema.
- Stock rows at zero **stay** (allocations and movements refer to them).

### 1.5 Outbound

- **`outbound_order`** — one `status` column with allowed transitions (section 2); ship-to address as a JSON object
  with an ISO country code; `picker_id` = who took the order; `cancel_reason` required when cancelled (CHECK);
  `attrs` for ERP fields used by pick rules (carrier, channel, route …).
- **`outbound_line`** — `qty_ordered`, `qty_allocated`, `qty_picked`, `qty_short` directly on the line;
  CHECK `qty_allocated + qty_picked + qty_short <= qty_ordered`.
- **`allocation`** — reservation of concrete stock for a line, with `picked_qty`, `short_qty`, state
  `open → done | cancelled` and `expires_at`. It also carries `order_id`, `item_id` and `warehouse_id`, so composite
  foreign keys guarantee "same item, order and warehouse" — no trigger needed. An allocation is never deleted and
  never moved to other stock: it is closed and a new one is created (verified by the checker).
- **`task`** — work for a worker. A pick task = one outbound line (at most one live task per line); all open
  allocations of the line carry its `task_id`, and a new allocation (replan, tag swap, pick elsewhere) inherits it.
  "Later" sets `later_at`. A task without an open allocation is closed.
- **`replan_request`** — a step that found an allocation without cover (count shortage, pick from someone else's
  allocation, "not found") does not change it itself; it writes a request that a separate transaction processes in
  the global lock order.
- **`parcel_type`, `parcel`** — a parcel with an SSCC (18 digits, unique); its contents are `stock` rows with
  `parcel_id`. Weight and piece count are computed by the view `parcel_summary`.
- **`wave`, `wave_template`, `carrier_departure`, `pick_rule`, `pick_run`, `work_scope`, `shipment`** — waves,
  release templates, carrier departure times, pick rules (versioned sets), runs for one worker, zones a worker may
  pick, and shipments (orders and parcels leaving together).

### 1.6 Counting and signals

- **`count_doc`** (document with states), **`count_location`** (a location in one round — scope `full` or `item`;
  tags have their own row under the parent location), **`count_entry`** (current total per item),
  **`count_entry_log`** (every entry: mode add/set/recount, from what to what, snapshot of expected quantity and
  version, who, device, time).
  - A unique filtered index `(location_id) WHERE status = 'counting'` keeps a location in at most one open count.
  - **`stock_difference`** — immutable record of each count difference (expected, counted, ±, who, device, time,
    "edited while counting"). It is a report; nothing is sent per difference.
  - The view `location_last_count` gives count coverage (whole-location rounds in state `done`).
- **`stock_check`** — an open check on (location, item): `not_found` blocks allocation until a recount,
  `incomplete_count` only raises a signal.
- **`stock_signal`** — immutable signals from normal work (short pick, not found, later repeated, empty denied,
  low quantity mismatch, found here, inactive tag scan, wrong item scan, other location pick, manual entry, count
  difference). The suspicion score is computed by a query, not stored.

### 1.7 Tags

- A tag is a `location` of kind `tag` with `parent_id` (the shelf) and `tag_item_id`. A composite foreign key
  `(parent_id, parent_kind)` forbids a tag inside a tag; `stock.tag_item_id` makes sure only that item lies in it.
  The view `location_effective` gives a tag the zone and walk sequence of its parent.
- **`tag_print`** — every printed series (from–to, who, when, device); codes come only from `tag_code_seq`.
- **`tag_move`** — immutable record of moving a tag (from, to, who, step, task or count).

### 1.8 Issues and loans

- **`stock_issue`** — an issue without an ERP document (number `VY<id>`, reason, recipient); its movements have kind
  `issue`.
- **`borrower`, `loan`** — who holds what, how many, returned, lost, due date; movements `lend` and `lend_return`.

### 1.9 People, devices, audit

- **`app_user`, `user_role`, `device`, `work_session`, `api_token`, `pin_throttle`** — one open session per device;
  tokens are stored only as hashes; failed PIN counters per login and per device. `app_user.badge` is the code of
  the person's card, scanned at login instead of typing the login (the PIN stays).
- **`client_command`** — idempotency of steps. The key is (`step_scope`, `client_step_id`): a scanner step lives in
  the scope of its device, an ERP message step in the scope of the inbox. The domain inserts it as the first
  statement of the transaction; a repeated step hits the key, the transaction rolls back and the stored result is
  returned. A fingerprint of the command and its normalised arguments is stored — the same id with other arguments is
  a `step_conflict`. A step refused because of a pending replan is stored with `final = false` and may be repeated.
- **`status_history`** — who, from which device and session, when and why changed the status of any document.
  Immutable (trigger + permissions); a transition to `cancelled` / `rejected` without a reason is refused.
- **`event_log`** — operational log for diagnostics (logins, scan errors, slow queries).
- **Permissions:** the application runs as role `stowmesh_app`, which does not own the schema: no UPDATE/DELETE on
  movements and status history, no DELETE on allocations, no writes to `status_transition`. Reports use
  `stowmesh_read` (SELECT only; PIN and token hashes and card codes are hidden from it).

## 2. State machines

Allowed transitions are data in `status_transition`; the application cannot change them. Every transition:

1. checks that the pair (from, to) is allowed; to `cancelled` / `rejected` only with a reason,
2. `UPDATE … SET status = :to WHERE id = :id AND status = :from` — if not exactly one row changed, someone else
   changed the status meanwhile and the command is refused,
3. writes `status_history`.

The checker verifies that every pair in the history is allowed and that the last state in the history equals the
current one.

```mermaid
stateDiagram-v2
    [*] --> new : message from ERP
    new --> allocated
    new --> short : goods missing
    short --> allocated : goods arrived
    allocated --> short
    allocated --> released : wave / release
    released --> allocated : taken back from wave
    released --> picking : worker took it
    picking --> picked
    picked --> packed
    packed --> confirmed : confirmed to ERP (outbox)
    confirmed --> shipped : carrier took it
    new --> cancelled
    short --> cancelled
    allocated --> cancelled
    released --> cancelled
    picking --> cancel_pending : cancelled in ERP after start
    picked --> cancel_pending
    packed --> cancel_pending
    cancel_pending --> cancelled : goods returned to a location
```

| Entity | Transitions |
|---|---|
| `outbound_line` | `open ⇄ allocated ⇄ short`, `allocated → picked`, `short → picked`, `error → open`, any → `cancelled` |
| `inbound_order` | `expected → receiving ⇄ received → closed`, `expected → cancelled` |
| `inbound_line` | `open ⇄ partial ⇄ complete`, `error → open`, `open / error → cancelled` |
| `receipt_part` | `open → queued → confirmed`, `queued → rejected → queued`, `rejected → confirmed` |
| `allocation` | `open → done \| cancelled` |
| `task` | `open ⇄ assigned → in_progress → done`, `open → in_progress`, any live → `cancelled` |
| `parcel` | `open ⇄ closed → shipped`, `open / closed → cancelled` |
| `wave` | `open ⇄ released → picking → done`, `released → done`, `open / released → cancelled` |
| `pick_run` | `open ⇄ assigned`, `open / assigned ⇄ in_progress → done`, any live → `cancelled` |
| `shipment` | `open → shipped \| cancelled` |
| `count_doc` | `planned → counting → closed`, `planned / counting → cancelled` |
| `count_location` | `pending → counting → done \| incomplete`, `pending / counting → cancelled` |
| `replan_request` | `open → done \| cancelled` |
| `loan` | `open → closed` |

## 3. One pick step in one transaction

The lock order is the same everywhere, within a table by `id`:

**outbound order → outbound line → (task of the line) → allocation → stock on the location → stock in the parcel →
parcel**

Write lock: PostgreSQL `SELECT … FOR NO KEY UPDATE`, SQL Server `SELECT … FROM t WITH (UPDLOCK, ROWLOCK)`. Without
the hint SQL Server with `READ_COMMITTED_SNAPSHOT` would only read a snapshot and lock nothing. Locking a set of rows
reads them, locks them by id and checks that the set did not change; otherwise the transaction is retried.

The `pick` command, as sent to PostgreSQL (SQL Server differs only in the lock syntax):

```sql
BEGIN;
INSERT INTO stowmesh.client_command (step_scope, client_step_id, command, fingerprint, …)
VALUES (…);                                                -- key violation = repeated step → ROLLBACK, stored result
SELECT * FROM stowmesh.outbound_order WHERE id = :order FOR NO KEY UPDATE;   -- released / picking
SELECT * FROM stowmesh.outbound_line  WHERE id = :line  FOR NO KEY UPDATE;
SELECT * FROM stowmesh.allocation     WHERE id = :alloc FOR NO KEY UPDATE;   -- open, remainder ≥ :q
SELECT * FROM stowmesh.stock          WHERE id IN (:stock) ORDER BY id FOR NO KEY UPDATE;
UPDATE stowmesh.allocation SET picked_qty = picked_qty + :q
 WHERE id = :alloc AND status = 'open' AND picked_qty + short_qty + :q <= qty;    -- 0 rows = refuse
UPDATE stowmesh.outbound_line SET qty_allocated = qty_allocated - :q, qty_picked = qty_picked + :q WHERE id = :line;
UPDATE stowmesh.stock SET qty = qty - :q, allocated_qty = allocated_qty - :q, move_seq = move_seq + 1
 WHERE id = :stock AND allocated_qty >= :q;
-- stock row in the parcel: UPDATE qty = qty + :q, or INSERT a new row
SELECT * FROM stowmesh.parcel WHERE id = :parcel FOR NO KEY UPDATE;          -- parcel last; must still be open
INSERT INTO stowmesh.stock_movement (kind, …) VALUES ('pick', …);
-- whole order picked: picking → picked + status_history + outbox 'pick.confirmed'
UPDATE stowmesh.client_command SET result = :result WHERE …;
COMMIT;
```

Quantity updates are **relative with a guard** (`picked_qty + :q … <= qty`, `allocated_qty >= :q`): if a lock ever
failed to take effect, the scan is refused — a piece is never lost or counted twice. Test: 8 concurrent scans of one
piece each on the same allocation → exactly 8 picked, on both databases.

The item row is not locked: two workers picking the same item for different orders do not wait for each other unless
they take from the same stock row. The order lock serialises only scans of the same order.

Deadlocks, serialisation failures and unique-key races are retried as a **whole transaction** on a new connection,
including `client_command`, with a limit on attempts (PostgreSQL aborts the whole transaction after an error,
SQL Server only the statement).

## 4. Indexes

Besides primary and unique keys (those are rules, not optimisation) the schema has only indexes for known queries,
the same on both databases and each justified next to it in `schema.pg.sql`. Most are **partial / filtered** — they
cover only live rows (`WHERE status IN (…live states…)`, `WHERE qty > 0`, `WHERE status = 'open'`), so they stay
small while history grows. SQL Server does not allow `NOT IN` in an index filter, so live states are listed
explicitly in both.

There are deliberately no indexes on foreign keys that are never searched or deleted through (e.g.
`stock_movement.device_id`).

## 5. Decisions

| # | Decision | Alternative | Why |
|---|---|---|---|
| M1 | PostgreSQL and SQL Server | one database | PostgreSQL as the open-source choice, SQL Server where the rest of the company runs on it; each further database is another test suite |
| M2 | Balance in `stock` + immutable `stock_movement` in the same transaction | stock only as a sum of movements | fast reads and CHECK on the balance; movements stay the truth for audit and checks |
| M3 | Allocated / picked quantities and transitions kept by the domain layer; CHECK on totals in the database; checker for the rest | triggers | set-based triggers cannot be written portably for both databases; the domain is the single writer and permissions forbid other paths |
| M4 | States as text + CHECK + transition table | `ENUM` | portable; a new state is a new transition row; readable in the data |
| M5 | Stock in a parcel is a `stock` row with `parcel_id` | a separate parcel contents table | picking, moving and shipping are the same movement; parcel contents can never drift from stock |
| M6 | `bigint` identity keys, ERP identity in a unique key | ERP id as primary key | several ERPs at once; an ERP id can be any text |
| M7 | Movements with PK `(id, occurred_at)`; monthly partitioning as an operational script | partitions in the schema | partitioning is written completely differently on the two databases; the core stays portable |
| M8 | No ORM, SQL written directly | an ORM | you know exactly what is sent; an ORM was found to silently drop a row lock on SQL Server |
| M9 | A tag is a nested location, not a new layer of stock | separate tag table | stock, allocations, movements, snapshots and counting work unchanged |

## 6. Deliberately outside the model

- Prices, taxes, customers and suppliers as entities — only references from the ERP (`customer_ref`,
  `supplier_ref`).
- Replenishment (min/max per location) — the task kind `replenish` exists, settings come when it is switched on.
- Carriers — only `carrier_code` and `tracking_no`.
- Serial numbers — only `lot.attrs`.
- Database backup — the operator's job.
