# ERP protocol

Stowmesh knows nothing about any particular ERP. It speaks only its own typed messages; an **adapter** translates
them for one ERP. The adapter talks to Stowmesh only through the HTTP API ([http-api.md](http-api.md)) with a
service token bound to its ERP system, and to its ERP however that ERP allows (tables, files, web service).

```
ERP  ⇄  adapter  ⇄  POST /v1/inbox            (documents and confirmations from the ERP)
                    POST /v1/outbox/fetch|ack  (messages for the ERP)
```

## 1. Principles

- **Neutral messages.** Stowmesh does not know the ERP's document types, taxes or tables. Tax and commercial rules
  stay in the ERP; mapping stays in the adapter.
- **Master data before documents** is the adapter's job: an item must reach Stowmesh before or together with a
  document that uses it. If that fails, the line waits in state `error` (see below) instead of blocking the document.
- **Every message has the ERP document id and a version.** A change or cancellation is a new version of the same
  document, never a new document. Repeated delivery is harmless.
- **Results per line with a reason.**
- **Independent queues.** Message types are processed independently; an error in one document never stops others.
- **Outbox in the same transaction.** A message for the ERP is written in the same transaction as the warehouse
  change that caused it, so it can never be lost or sent for a change that was rolled back.

## 2. Inbox: messages from the ERP

`POST /v1/inbox` with

```json
{"doc_kind": "outbound_order", "action": "upsert", "erp_doc_id": "…", "erp_version": 3, "payload": {…}}
```

The message is stored and processed at once; the answer carries the result. The unique key
(ERP system, kind, document, version) makes repeated delivery return the stored result.

| `doc_kind` / `action` | Payload | Effect |
|---|---|---|
| `item` / `upsert` | `sku`, `name`, `uom`, `weight_kg`, `volume_l`, `barcodes`, `tag_tracked`, `is_active`, `fragile`; `erp_doc_id` = item code in the ERP | creates or updates the item; lines waiting in `error` for this code are mapped; `barcodes` is the full list: codes missing from it are removed, `[]` removes all; a barcode outside 4–64 printable characters (an empty or blank string too) or in the shape of a tag code is skipped and listed in the result as `skipped_barcodes` (the item is still applied); a list of only skipped codes leaves the item's barcodes unchanged |
| `inbound_order` / `upsert` | `warehouse_code` or `warehouse_id`, `erp_doc_no`, `kind` (`purchase`, `customer_return`, `transfer`), `lines`, `hold_on_receipt` | creates an expected receipt |
| `outbound_order` / `upsert` | `warehouse_code`, `erp_doc_no`, `kind`, `priority`, `lines`, `customer_ref`, `ship_to`, `carrier_code`, `channel`, `due_at` (ISO 8601 with time zone), `attrs` | creates an order, or applies a new version of an existing one |
| `outbound_order` / `cancel` | `reason` | cancels the order (see 5) |
| `receipt_part` / `ack` | `erp_doc_id` = part id, `erp_version` = send number | the ERP booked a partial receipt — its lot becomes allocatable |
| `receipt_part` / `nack` | `reason` | the ERP refused the part |

A line is `{"erp_line_id": "…", "item_code": "…", "qty": "12"}` (or a list of the three values).

**Outcomes:** `applied`, `superseded` (an older version than the one already applied), `rejected` (bad data —
`bad_payload`, `bad_qty`, `not_found` …) or `failed` (a transient error; processed again on the next delivery,
`POST /v1/inbox/process` retries up to 5 times, then the office deals with it).
A message whose text cannot be stored at all — a NUL, a lone surrogate or nesting deeper than 64 levels anywhere in
it — is not stored: the answer is 422 `invalid_value` (the same code the commands use). A too long `erp_doc_id` or
version is not stored either (422 `bad_payload`).

**Unknown item on a line:** the line is stored as `error` with the ERP code and message; the rest of the document
goes on. The ERP learns about it at once from `order.ack` (per-line results).

**Cancel before create:** a cancellation of an order Stowmesh has never seen is stored as a tombstone; the older
version that arrives later ends as `superseded`.

## 3. Outbox: messages for the ERP

| Type | Aggregate | When |
|---|---|---|
| `order.ack` | inbound / outbound order | after a document (or a new version) was processed — results per line, including `error` lines |
| `receipt.progress` | inbound order | a partial receipt: everything received since the previous part (corrections as negative lines); a line with goods damaged on arrival also has `damaged` — how many of `qty` were damaged (Z67) |
| `receipt.closed` | inbound order | the receipt was closed — differences against the expected quantities, `damaged` on a line where something arrived damaged; for returns also kind, origin, reason and condition per line |
| `pick.confirmed` | outbound order | the order is picked — picked and not delivered quantities per line |
| `shipment.confirmed` | outbound order | the order is packed and handed over — parcels with SSCC, weight and contents per ERP line |
| `order.cancel.result` | outbound order | a cancellation was done, or cannot be done (already shipped) |
| `order.version.rejected` | outbound order | a new version could not be applied (e.g. quantity below what is already picked), with reasons |
| `stock.issued` | stock issue | goods left without an ERP document (reason, lines) — only for owners with an ERP |

Messages carry ERP item codes, never internal ids. Messages that change the ERP's stock carry a field
`stock_effect` (ERP item code, ± quantity) — the one place where the effect of a message on ERP stock is written.

### 3.1 Envelope

Every fetched message has:

- `schema_version` (currently 1) — raised on an incompatible change,
- `idempotency_key` — the message id; for a partial receipt `receipt_part:<id>:<send_no>`. **The ERP deduplicates
  by this key**, because delivery is at least once,
- `lease_token` — new for every fetch,
- `message_type`, `aggregate_kind`, `aggregate_id`, `seq`, `payload`, `attempts`, `created_at`.

### 3.2 Fetch, ack, nack

- `POST /v1/outbox/fetch {"limit": 50, "types": [...], "lease_s": 120}` gives the oldest due messages and leases
  them (state `sent`). If they are not confirmed within the lease, they are given out again. Two adapters never get
  the same message (PostgreSQL `FOR UPDATE SKIP LOCKED`, SQL Server `UPDLOCK, READPAST`).
- `POST /v1/outbox/ack {"messages": [{"id": 1, "lease_token": "…"}]}` — the ERP processed them. A message whose lease
  was taken over by another fetch is returned in `lease_lost` and not confirmed.
- `POST /v1/outbox/{id}/nack {"lease_token": "…", "error": "…", "retry": true}` — try later with growing back-off;
  after 10 attempts the message is `dead`. With `"retry": false` the ERP refuses the message: `rejected`.

### 3.3 Order within a document

`seq` numbers all messages of one document across types. A message is given out only when all older messages of the
same document are done, so `shipment.confirmed` never overtakes `pick.confirmed` and `receipt.closed` never
overtakes the last `receipt.progress`.

A `rejected` or `dead` message **holds back the following messages of its document** until the office decides:

- `POST /v1/outbox/{id}/requeue` — send it again (after fixing the cause in the ERP); order is kept,
- `POST /v1/outbox/{id}/resolve {"note": "…"}` — solved by hand in the ERP; the message is closed as `resolved` and
  the ERP never gets it.

A partial receipt is decided by its own commands instead: `resend_receipt_part` (the same message goes back to the
queue with a new send number and key) or `ack_receipt_part` by the office (booked by hand in the ERP).

## 4. Partial receipts

1. Scans go into the lot of the **open part** of the line.
2. When the interval elapses (`close_receipt_part`), the part is `queued` and its `receipt.progress` message is
   written; new scans go into a new part and lot.
3. The ERP confirms the part (`receipt_part/ack`, version = send number) → the part is `confirmed`, its lots get
   `erp_confirmed_at` and become allocatable wherever their pieces lie. A repeated ack changes nothing; an answer
   to an older send number is `superseded`.
4. The ERP refuses it (`receipt_part/nack` or outbox nack without retry) → `rejected`. The warehouse can still
   close the receipt, but the rejected message holds back the following messages of the receipt — later parts and
   `receipt.closed` — until the office sends the part again or confirms it was booked by hand (section 3).

## 5. New versions and cancellation of outbound orders

- `change_outbound_order` receives the whole new document. Lines are paired by `erp_line_id`: a missing line is
  cancelled, a new one is added, a changed quantity is re-allocated (a decrease releases first what is not delivered,
  then the newest allocations). The version is applied whole or not at all: a decrease below the picked quantity,
  cancelling a picked line, changing the item of a line, or any change after picking → `order.version.rejected`
  with reasons. An older or the same version changes nothing.
- `cancel_order` releases allocations at once. With no goods in parcels the order is cancelled immediately; with
  goods it waits in `cancel_pending` until they are taken back (`unpick`). A confirmed or shipped order is not
  cancelled — the ERP gets `order.cancel.result` with the reason.
- **A cancellation is final.** A later version of a cancelled order is `rejected` (inbox error `version_rejected`,
  the ERP also gets `order.version.rejected` with the reason); to deliver the
  goods after all, the ERP sends a new document id. A cancellation of an order Stowmesh has never seen (tombstone,
  section 2) also answers with `order.cancel.result` (`cancelled: true`); the tombstone belongs to the warehouse
  given in the cancel payload (`warehouse_code`), otherwise to the first warehouse.

## 6. What an adapter must do

1. Send master data before documents; send each change as a new version of the same ERP document id.
2. Post documents to `/v1/inbox`; read the per-line results (also from `order.ack`).
3. Loop: `fetch` → write each message into the ERP, deduplicating by `idempotency_key` → `ack` (or `nack`).
4. Confirm partial receipts as soon as the ERP has booked them — until then the goods cannot be allocated.
5. Decide per ERP what a customer return becomes (credit note and receipt, or only a confirmation for a person to
   act on). Stowmesh does not assume what the ERP supports.

## 7. Stock reconciliation

Stowmesh does not create correction documents in the ERP: a correction document has to be assigned to the right
accounting group, which only a person can do. A reconciliation tool outside the WMS compares stock instead:

- WMS stock: `GET /v1/stock`, `GET /v1/items/{id}/stock`,
- goods on the way: `GET /v1/outbox` — messages the ERP has not confirmed yet (`pending`, `sent`, `dead`, `rejected`)
  with their `stock_effect`. What is on the way is decided by the **state** of a message, not by its id (the ERP does
  not process messages in id order, and ids are assigned before commit).

Count differences stay in `stock_difference` as a report.
