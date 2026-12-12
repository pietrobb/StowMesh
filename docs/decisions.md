# Decision and finding codes

Comments in the code, schema and tests cite short codes such as `Z31`, `B10` or `K14`. This page is the key to
them. Decisions (`Z…`) are the design changes made over time; findings (`F…`, `K…`, `M…` …) are problems found by
code reviews, each resolved by a decision or a fix and guarded by a regression test.

| Prefix | Meaning | Where to look |
|---|---|---|
| `Z` | design decision (data model and behaviour) | [section 1](#1-design-decisions-z) |
| `B` | basic rules every process keeps | [section 2](#2-basic-rules-b-d) |
| `D` | database rule | [section 2](#2-basic-rules-b-d) |
| `W`, `G`, `P` | picking model, picking stage 4 items, warehouse profile features | [section 3](#3-picking-w-g-p) |
| `O` | ERP protocol question | [section 4](#4-erp-protocol-o) |
| `F`, `C`, `L` | findings of the first external review | `tests/test_review_findings.py` |
| `N`, `V` | findings of the second review | `tests/test_review_v4.py`, `tests/test_review_v4e.py` |
| `E` | findings of the review of tagged goods and partial receipts | `tests/test_review_v4e.py` |
| `R` | findings of the requirements review and of the review of the first implementation | `tests/test_review_v4f.py`, [section 5](#5-findings) |
| `K` | findings of the code review of the core | `tests/test_review_v5.py` |
| `M` | findings of the code review of the published code | `tests/test_review_v6.py` |
| `U` | findings of the second code review of the published code | `tests/test_review_v7.py` |
| `Y` | findings of the third code review of the published code | `tests/test_review_v8.py` |
| `Q` | findings of the fourth code review of the published code | `tests/test_review_v9.py` |

A regression test is named after its finding (`test_K14_…`, `test_M3_…`) or cites it in its docstring.

## 1. Design decisions (`Z`)

| Code | Decision | Resolves |
|---|---|---|
| Z1 | Counting needs the counting role; there is no second approval. | F2 |
| Z2 | A location is in at most one open counting round at a time. | F1 |
| Z3 | A location is not blocked while it is counted; movements after the count are accounted for through a snapshot. | F10 |
| Z4 | An item not scanned is never zeroed; the location becomes "incomplete" instead. | F8, N7 |
| Z5 | A count difference changes stock at once; the ERP learns about it later. A shortage on allocated stock becomes a replan request. | F2, N2 |
| Z6 | No manual stock adjustments; outside the normal flow only counting changes stock. | F2 |
| Z7 | Only locations of the round's own warehouse are counted; counted quantities have no upper limit beyond the column range. | F4, F9 |
| Z8 | A step id is mandatory and bound to a fingerprint of the command and its arguments. | F3, N9 |
| Z9 | An unknown item stops only its own document line (`error`), not the document. | F5, N12 |
| Z10 | A move needs no reason. | — |
| Z11 | Codes are case-insensitive and normalised the same way on both databases; each code type has an allowed character set. | C1, N10 |
| Z12 | Receipts go to the ERP in parts; goods are allocatable once the ERP confirms the part. | N4 |
| Z13 | Every movement references an existing stock row. | F7, N17 |
| Z14 | A unique-key race, deadlock or serialization failure retries the whole transaction. | F6, N16 |
| Z15 | More invariant checks (received quantity = movements, line and header states, differences recorded). | F7 |
| Z16 | Locks on SQL Server in a guaranteed order; small technical fixes. | L1–L7, C2 |
| Z17 | A picker may pick from another location than planned; a foreign allocation is moved by a separate replan step. | N3 |
| Z18 | A repeated count entry is either "add" or "set"; every entry is logged. | N8 |
| Z19 | Counting mode: whole location or one item. | — |
| Z20 | If an item moved between count entries, it is recounted from scratch. | N1, R1 |
| Z21 | A surplus above a threshold is recorded on hold. | N13, N14 |
| Z22 | "Not found" instead of skipping; unverified stock is not allocated. | N7, R14 |
| Z23 | A difference caused by a counting mistake is not reported. | N11 |
| Z24 | One difference in at most one batch; "sent" is not "booked". | N11, R3 |
| Z25 | Replanning allocations is a separate transaction in the global lock order. | N2, N3, R2 |
| Z26 | Opening stock from a previous system has its own movement kind. | N5 |
| Z27 | One lock order in the whole system. | N18 |
| Z28 | Message catalogue for a generic ERP. | N15 |
| Z29 | Boxes with their own label (replaced by Z31). | — |
| Z30 | Errors are found in three layers; cycle counting runs alongside picking (signals). | — |
| Z31 | Tagged goods (a label on a box, pack or piece) are optional; allocation stays on location and item, any tag of the item may be picked. | E2, E3, E11–E14 |
| Z32 | In a counting round each tag has its own entry; a tag is in at most one open round. | E1, E10 |
| Z33 | Movement between count entries is detected by a content version, not by the balance; the snapshot subtracts pending write-offs. | V1, E4 |
| Z34 | Periodic stock reconciliation with the ERP (withdrawn by Z61). | E6, E15 |
| Z35 | Partial receipt: each part is its own lot; the ERP confirmation releases exactly the confirmed quantity. | E8, E9 |
| Z36 | What cannot be picked is recorded as short; the order does not wait. | R1 |
| Z37 | An incompletely counted item stays allocatable; a signal, not a block. | E7 |
| Z38 | A step rejected because of a pending replan may be repeated with the same step id (`pending_replan`). | E5 |
| Z39 | The scanner picks by task (one task per order line), not by allocation. | — |
| Z40 | Customer returns with reason and condition; what the ERP makes of them is up to the adapter. | — |
| Z41 | An input quantity has the precision and range of its column (`core.quantity`). | K1 |
| Z42 | A broken ERP message does not block the inbox (`rejected` vs `failed`). | K2 |
| Z43 | Reprocessing a message after a crash completes its acknowledgement. | K3 |
| Z44 | A cancellation before the document arrives is a tombstone. | K19 |
| Z45 | A new item maps waiting `error` lines. | K7 |
| Z46 | Concurrent delivery of the same message gives one result. | K25 |
| Z47 | The ERP message envelope has the range of its columns. | K2 |
| Z48 | A cross scan swaps only the quantity needed. | K8 |
| Z49 | An order does not get stuck in picking. | K9, K26 |
| Z50 | A count shortage write-off is reliable; pending write-offs are not free stock. | K14 |
| Z51 | "Not found" and "Later" apply only to the place where the picker stands. | K15 |
| Z52 | Picking only from a pickable place. | K16 |
| Z53 | Locks: verify the set after locking; `FOR NO KEY UPDATE` on PostgreSQL. | K10, K17 |
| Z54 | Small domain fixes. | K26 |
| Z55 | An ERP adapter sees only its own documents. | K12 |
| Z56 | PIN attempts are limited per login and per device. | K13 |
| Z57 | A step belongs to its device; a session token to its device and user. | K11, K26 |
| Z58 | The recount list and "who" in history only for counting roles. | K23 |
| Z59 | Small API fixes. | K24 |
| Z60 | Message envelope, lease token, send number, receipt part messages under the receipt. | K6, K18, K25 |
| Z61 | No stock reconciliation with the ERP inside the WMS; an external tool compares stock. | K4, K20–K22 |
| Z62 | A rejected message holds back later messages of the same document. | K5, K18 |
| Z63 | Issue without an ERP document (damaged, sample, own use, loss). | — |
| Z64 | Loans of tools and equipment to a person. | — |
| Z65 | Equipment that is not in the ERP. | — |
| Z66 | Barcodes from the ERP separately from the item. | — |
| Z67 | Goods damaged on arrival from a supplier are received (they count as received) into quarantine, on hold, as their own lot; the ERP gets the damaged quantity per line, and what follows (a claim, a credit note) is up to the adapter. | — |

## 2. Basic rules (`B`, `D`)

| Code | Rule |
|---|---|
| B1 | A physical action is one short transaction that changes everything belonging to it, or nothing. |
| B2 | Every writing command and every ERP message carries an id; a repeat returns the original result. |
| B3 | A transaction never waits for a person; nothing is open between scans. |
| B8 | Derived values are not stored, or are kept in one place in the same transaction. |
| B9 | Outbox: a message for the ERP is written in the same transaction as the change and sent by a separate process. |
| B10 | One lock order: order → line → task → allocation → stock (by id) → parcel; a location is never locked. |
| B15 | Nothing disappears without a trace: a cancellation is a state with a reason. |
| D3 | Rows of one table are locked in id order. |

## 3. Picking (`W`, `G`, `P`)

| Code | Meaning |
|---|---|
| W1 | Wave = a group of orders released together (continuous release also creates waves). |
| W2 | Pick rules (`pick_rule`): conditions on the order and an action (method, parameters); a change is a new rule set. |
| W3 | Run (`pick_run`) = the work of one picker, tasks in route order. |
| W4 | Task in a run: stop sequence and cart slot. |
| W5 | Cart type: slots, volume and weight limits, travel mode. |
| W6 | Shipment = orders with the same `pick_group_key` that leave together; shared parcels. |
| W7 | Order header fields from the ERP: channel, carrier, due time, `attrs`. |
| G2 | Batch collection: a stop is location × item summed over the run's orders. |
| G3 | Sorting from the cart into the orders' parcels. |
| G4 | Parts picked in parallel and merged at a merge point. |
| G5 | Shipments formed at release. |
| G6 | A shipment is shipped as a whole. |
| G7 | A shared parcel of a shipment. |
| G8 | Invariant checks for carts and runs. |
| P1 | FEFO: best-before date of a lot, expired lots are not issued, minimum remaining shelf life. |
| P2 | Pack sizes of an item (not implemented). |
| P4 | Refill: orders short of stock are allocated again when new usable stock appears. |
| P6 | Order of run parts by area (`last_parts`, e.g. frozen goods last). |

## 4. ERP protocol (`O`)

| Code | Meaning |
|---|---|
| O2 | A message rejected by the ERP blocks later messages of the same document until it is resent or resolved by hand (Z62). |

## 5. Findings

Findings are listed with the decision that resolved them in [section 1](#1-design-decisions-z). Findings without a
decision:

| Code | Finding |
|---|---|
| R2 | A cancellation or change is a new version of the same document; reads for the ERP come from one snapshot. |
| R3 | `order.ack` carries the result per line. |
| R4 | A count surplus got the newest lot of the item, even one not yet confirmed by the ERP. |
| R5 | Allocating with replanning locks the candidates together with its own stock in one statement. |
| R6 | ERP code → item mapping (`erp_item_ref`); an unknown or ambiguous code stops only the line. |
| R7 | An error in one document does not stop the others in the outbox. |
| R9 | Cancelling an order releases its allocations at once. |
| R11 | Random choices are derived from the step id, so a repeated step decides the same way. |
| R18 | Count coverage = a whole storage location finished. |
| N21 | Receiving does not put stock on hold unless the receipt asks for it. |
| M1–M24 | Code review of the published code: replan requests processed after the step and by the scheduler (M1), pending write-offs not movable (M2), one rule for where goods may go (M3, M4), ERP side effects (M5–M8, M17, M18), waves and runs (M9–M11, M19, M20, M23), API and app hardening (M12–M16, M21, M22), invariant checks (M24). |
| U1–U17 | Second code review of the published code: refilling of short orders one order per transaction, retried by the scheduler and watched by an invariant (U1), goods of an order cancelled during batch collection may wait on the cart after the run is done (U2), a lone UTF-16 surrogate in a request or ERP message is 422, not 500 (U3), any failure of one scheduler part stops only that part (U4), orders locked before stock when refilling (U8), the scheduler clock cannot be sent over HTTP (U13), the scheduler starts from `STOWMESH_TICK_SECONDS` under any ASGI server and warns when off (U14). Also: a swap merges with the place over two lots (U5), a tag of another warehouse is refused (U6), the ERP system row is locked before orders and items (U7), the tombstone of a cancelled order answers the ERP with `order.cancel.result` (U9), a bad barcode is skipped and returned in `skipped_barcodes`, the item and its documents do not wait (U10), the outbox fetch hands out only rows leased with its own token (U11), `tick_abandoned` checks the time again after the lock (U12), receipt and opening onto an existing tag check the place (U15), `test_profile_tiny` uses hourly release with order times from the scenario, the same on both databases (U16), and small API/app fixes: same 404 for a foreign and a missing order, PIN counter per user found by the database, idle limit sent by the server, small body limit before the token check, deep JSON is 400/422, `in_list` over 2 100 values, a connect code with plain `http://` only fills the fields and a blocked cleartext call has its own error text (U17). |
| Y1–Y14 | Third code review of the published code: an order line that became `open` when its item arrived from the ERP is refilled like a `short` line and watched by the same invariant (Y1), parcel tracking numbers can be sent over HTTP as `{parcel_id: number}` (Y2), a failure while refilling stops neither the scheduler tick nor a confirmed step (Y3), the scheduler processes replan requests before refilling (Y4), barcode rules in code equal the database check and a list of only bad barcodes leaves the item's barcodes untouched (Y5), JSON nested deeper than 64 levels is 422 (Y6), the body check runs off the event loop (Y7), a full connection pool during the token check is 503 with `Retry-After` (Y8), the app treats `HTTP://` like `http://` (Y9), a session stays valid at least the idle limit after each request and `create_app` reads the session and scheduler variables itself (Y10), a manual scan split over two batches writes one signal (Y11), docs of a version of a cancelled order (Y12), the same error code for an escaped and a raw lone surrogate (Y13), small fixes (Y14). |
| Q1–Q8 | Fourth code review of the published code: an item with an open replan request is not refilled until the request is processed, so a released order that lost its allocation gets the goods first (Q1); the line-state invariant skips orders in `cancel_pending` (Q2); cancelling an order refills short orders by priority right after the step (Q3); a tracking key is a plain positive whole number, two keys of one parcel and non-printable characters are 422 (Q4); a blank barcode is a bad barcode, not "no barcodes" (Q5); the same bad body gets the same answer with and without escapes, an unreadable body is 422 (Q6); lower bounds for the session length and the scheduler interval, `serve` leaves the variable to `create_app` (Q7); a body over 64 KB needs a signed-in user or an ERP token, the body check has its own thread limit (Q8). |
| S1–S6 | Fifth code review of the published code: only a replan request that competes for free goods (its allocation still open, not a swap) holds back refilling, and refilling processes such requests of items with free stock first whatever their age; the invariant excuses them only during the first 30 min of the order's `short` state (S1); the body check thread limit is per event loop (S2); releasing allocations (cancel, new version) cancels their open replan requests, which are locked after the allocations (S3); the same deep or unreadable body gets the same code with and without escapes and before the token check, a raw NUL in the body is an unreadable body, tracking numbers have one length code (S4); a new order version refills short orders by priority like a cancel (S5); the body scan uses two fast searches (S6). Also: a `None` barcode is a bad barcode, `cancel_pending` lines are checked for no allocation, environment variable errors name their source and are in Slovak. |
| T1–T6 | Sixth code review of the published code: the body depth is measured in C (strings dropped, one possessive regular expression) and `json.loads` with the Python walk runs only for a suspicious text or a body that is really too deep; a body over 1 MB is measured off the event loop, a duplicate key does not hide a deep value (T1); a new version of a released order plans with the stock it is releasing, so a replaced or moved line gets its own goods back (T2); refilling allocates only the lines of the refilled items (T3); a new order version cancels the replan requests of all released allocations in one batch by id (T4); numbers in environment variables are plain ASCII digits with an optional decimal part, `STOWMESH_POOL_SIZE` too (T5); only a JSON `Content-Type` (or none) is checked by the body guard, the error table in `http-api.md` is whole again, a failed replan is reported once per scheduler tick (T6). Accepted: after a swap partner is cancelled, the repeated step may need one more `pending_replan` round (within `maxReplans`). |
| H1–H5 | Seventh code review of the published code: only a released order (`released`, `picking`) plans its new version with the stock it is releasing; a new version of an order that is not released yet leaves that stock to a competing replan request (Q1) or a short order of higher priority (S5) (H1). Decided: a new version of a released order keeps its own goods even before a competing replan request of another released order — either way one released order ends short, and the order already being picked is not disturbed. A valid but too deep body is not parsed by the body check (H2). The body check reads `Content-Type` like FastAPI (`email.message`), so `application/json` with a Unicode space is checked too (H3). A number in an environment variable or parameter that becomes 0 only by float underflow is an error, and `serve --tick-seconds` is checked by the same rule as the variable (H4). Short CLI commands (`device`, `revoke` …) do not read `STOWMESH_POOL_SIZE`; allocation by distance does not use allocations that a new version is releasing as stops; `behaviour.md` says that other lines wait for the next scheduler tick (H5). Accepted: an escaped emoji still takes the slow text check (unchanged since before T1). |
| J1–J3 | Eighth code review of the published code: after H1 a new version of an order that is not released yet confirmed the order as `short` with its own goods free and took them back only in the refill after the step — in that gap a manual allocation of a lower priority order could take them, or a wave release dropped the order from the wave (J1); the order status went `allocated → short → allocated` and the stored inbox result said `short` (J2). Decided: such a version keeps the goods it is releasing in the same transaction for every item without a rival; a rival is an open replan request competing for the item (`CONTESTING_REPLAN`) on an allocation of another order, or another short order with an open or short line of the item that refilling would serve first (priority, due time, id — with the header of the new version). Goods of a contested item still go to the rival (H1). Allocation by distance again uses every open allocation of the order as a stop unless the caller is releasing it; a replan of one allocation looks for a replacement near the stops of its order (J3); an error about a very long number in an environment variable shows it shortened. |
| X1–X3 | Ninth code review of the published code: for a contested item the plan of the new version left out the goods being released, but allocation read the free quantity after the release — a stock row that already had some free goods was a candidate, so the order took all of its goods back and the rival stayed short for good (X1); a rival missing 1 piece got all 10 released pieces, and until the refill after the step anyone could take the other 9 (X2); every competing replan request was a rival, even one of an order ranked below (X3). Decided: for an item with rivals the new version of an order that is not released yet may take at most the free goods of the item (including the goods it releases, after pending count write-offs) minus what the rivals still need, and this limit applies to the allocation itself, not only to the plan. A rival is an order ranked before it (priority, due time, id — with the header of the new version): a released order with an allocation of the item waiting for a competing replan (its open rest is the need), or a short order with an open or short line of the item (its missing quantity is the need). The goods set aside for rivals stay free until the refill or replan after the step; serving the rivals inside the version transaction was not done (it would mix lock orders of several orders). |
| A1–A2 | Tenth code review of the published code: after X3 a competing replan request was a rival only for an order ranked before the new version, but refilling serves every competing request first whatever the rank (Q1) — a not yet released order of priority 90 took the goods a released order of priority 50 needed, which then stayed short for good (A1); a count write-off request has no allocation, so it was never a rival — the version kept its goods and the write-off then cancelled the allocation of a released order (A2). Decided: rivals follow the refilling order exactly — every competing replan request of the item on an allocation of another order (its open rest is the need) or a count write-off (its quantity minus the free goods on its location, including the goods the version releases there), then short orders ranked before the version. X3 is reverted. |
