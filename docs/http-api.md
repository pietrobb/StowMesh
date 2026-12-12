# HTTP API

The API (FastAPI, `stowmesh/api/`) is the only way clients reach Stowmesh: the scanner app, office tools and ERP
adapters. The full, generated description is at `/docs` (OpenAPI) of a running server; it lists the exact fields of
every command. This page explains the parts that the generated description does not.

```
python -m stowmesh.api serve --host 127.0.0.1 --port 8080   # behind a TLS proxy; --docs enables /docs and /openapi.json
```

## 1. Authentication

Every request carries `Authorization: Bearer <token>`. There are three kinds of tokens:

| Token | Created by | May do |
|---|---|---|
| **Device token** | `python -m stowmesh.api device RF-07 --kind scanner` (printed once) | only log a person in (`POST /v1/auth/login`) |
| **Session token** | `POST /v1/auth/login {"login": "…", "pin": "…"}` or `{"badge": "…", "pin": "…"}` (scanned personal card instead of the login) with a device token | everything the person's roles allow, on that device; expires after `STOWMESH_SESSION_HOURS` (24) |
| **Service token** | `python -m stowmesh.api service ERP-1 erp_adapter --erp ERP1` | an account without a PIN (adapter, office integration); with `--erp` it is bound to one ERP system |

- Logging in ends any open session on the device. `POST /v1/auth/logout` ends the session; `GET /v1/auth/me` says who
  you are and which commands you may call.
- `PUT /v1/auth/me/lang {"lang": "de"}` sets the language of the logged-in person (ISO 639 code, 2–3 lowercase
  letters; `null` = the language of the device). The app shows it on every device the person logs in on.
- **PIN limits:** 5 wrong PINs for one login (also a non-existent one) or 10 on one device within 15 minutes lock
  logins for 15 minutes (429 `pin_locked` / `device_locked`). A PIN has at least 6 characters; the answer and its
  timing do not reveal whether a login exists. A new PIN ends the user's sessions. Wrong PINs with a card count
  against the card owner's login; an unknown card has its own counter.
- **Personal card:** `python -m stowmesh.api badge LOGIN` gives the person a random card code to print as a barcode;
  `--code 004711` uses an existing card (e.g. the attendance card), `--clear` removes it. A new card replaces the old
  one. The card only stands in for the login, the PIN is still needed.
- `python -m stowmesh.api revoke RF-07` invalidates all tokens of a lost device.
- `python -m stowmesh.api device RF-07 --server https://wms.example.com` also prints a **connection code**
  (`stowmesh://connect?server=…&token=…`) to show as a QR code; the app scans it on first start.
- Tokens are stored only as hashes.
- **Record of the app use** (only with `STOWMESH_UI_EVENTS=1`; `GET /v1/auth/me` says `"ui_events": true`): the app
  sends `POST /v1/ui-events {"sent": ms, "events": [{"r": run, "n": seq, "t": ms, "w": session_id, "s": screen,
  "k": kind, "d": {…}}]}` with a device or session token — screens, taps, scans, back, messages shown and every
  server call with its duration, at most 500 per batch. A batch sent again is written once (`device`, `r`, `n`);
  the time is corrected by the device clock offset; the person comes from `w` if that session belongs to the device.
  With the setting off the answer is `{"enabled": false}` and the app deletes what it waited to send. The PIN and
  connection codes are never recorded. `python tools/ui_timeline.py` prints the timeline and where the work stalls.

## 2. Roles

| Role | Typical user |
|---|---|
| `picker`, `receiver`, `packer`, `counter` | warehouse workers by task; `counter` may count (counting changes stock) |
| `lender` | issues and takes back loans |
| `supervisor` | everything on the floor, waves, settings, corrections of process |
| `office` | ERP documents by hand, returns and issue reasons, releasing orders, outbox decisions |
| `admin` | opening stock, local items, warehouse model |
| `integration` | ERP adapters (service tokens) |

The map role → command is in `stowmesh/api/commands.py` (`ROLES`); `GET /v1/auth/me` returns the commands allowed
for the current user. The domain checks some roles itself as well (counting).

A token bound to an ERP system sees only the message exchange and the documents of its own ERP; warehouse reads
(stock, locations, movements, work) are 403 `erp_adapter` for it.

## 3. Commands

Every writing operation is `POST /v1/commands/<name>` with a JSON body:

```json
{"step_id": "8d0c…-uuid", "client_time": "2026-12-08T10:15:00+01:00", "task_id": 41, "qty": "2", "parcel_id": 7}
```

- **`step_id` is required** (a UUID made by the client for this step). Repeating the request with the same data
  returns the original result with `"replayed": true`; the same `step_id` with other data is 409 `step_conflict`.
  Step ids are scoped to the device — the same id from another device is a different step.
- An unknown field is an error; nothing is silently ignored.
- **202 `pending_replan`:** the step hit an allocation of another order (picking from a place reserved for someone
  else). The scanner calls `process_replan` and repeats the step with the **same** `step_id`; only a final result
  (done or a permanent error) is stored for good.
- Quantities are decimal strings or numbers with at most 3 decimal places.

Commands by area (the generated description has the fields and roles of each):

| Area | Commands |
|---|---|
| Master data | `upsert_item`, `add_item_barcodes`, `upsert_local_item`, `set_setting` |
| ERP documents | `create_inbound_order`, `create_outbound_order`, `change_outbound_order`, `cancel_order`, `ack_receipt_part`, `reject_receipt_part`, `resend_receipt_part` |
| Receiving | `receive`, `correct_receipt`, `close_receipt_part`, `close_receipt` |
| Returns | `create_return`, `receive_return`, `cancel_return`, `upsert_return_reason` |
| Stock | `putaway`, `tag_move`, `print_tags`, `opening` |
| Issues and loans | `issue_stock`, `upsert_issue_reason`, `upsert_borrower`, `lend`, `return_loan`, `change_loan`, `lose_loan` |
| Picking | `allocate`, `release`, `open_parcel`, `pick`, `pick_short`, `pick_later`, `process_replan`, `answer_check`, `move_allocated`, `collect_stop`, `sort_item`, `drop_cart`, `merge_order` |
| Shipping | `close_parcel`, `reopen_parcel`, `cancel_parcel`, `pack_order`, `ship_order`, `ship_shipment`, `unpick` |
| Counting and signals | `create_count`, `count_scan`, `finish_location`, `recount_list`, `report_signal`, `found_here` |
| Waves and runs | `set_pick_rules`, `upsert_wave_template`, `set_carrier_departures`, `upsert_cart_type`, `set_work_scope`, `create_wave`, `release_wave`, `unrelease_wave`, `cancel_wave`, `wave_tick`, `take_next_run`, `start_run`, `leave_run`, `assign_run` |
| Spatial model | `upsert_travel_mode`, `import_space_model`, `generate_layout`, `derive_walk_seq` |

`ship_order` and `ship_shipment` take optional parcel tracking numbers as `"tracking": {"<parcel_id>": "<number>"}`:
the key is the parcel id written as a positive whole number (no sign, spaces or leading zeros), the number has
1–64 printable characters. A parcel of another order is 409, a bad shape 422 (`invalid_value`). A key repeated in
the JSON object itself (`{"5": "A", "5": "B"}`) is not detected — the JSON parser keeps the last value.

`receive` takes an optional `condition`: `sellable` (default) or `damaged` (Z67). Damaged goods go only to a quarantine
location (otherwise 409 `quarantine_required`); with the `tag_code` of an existing tag it is the place where that tag
lies that must be a quarantine, not the scanned `location_id`. They are put on hold with `receipt_damaged_hold` and the answer has
`condition` and `hold`. Another value is 409 `bad_condition`, as in `receive_return`.

## 4. Reads

All reads are `GET`, need a session (or service) token and never lock anything. Lists are paged with `after_id` /
`before_id` and `limit`.

| Path | What |
|---|---|
| `/v1/items?code=`, `/v1/items/{id}/stock` | item by code or barcode; stock summary per warehouse |
| `/v1/locations?code=` | location or tag by code (after a scan) |
| `/v1/stock` | stock rows (item, location, tag, lot, parcel) |
| `/v1/movements` | history of an item or a location |
| `/v1/signals`, `/v1/signals/scores` | signals and suspicion scores |
| `/v1/inbound-orders`, `/v1/inbound-orders/{id}` | receipts with lines and parts |
| `/v1/outbound-orders`, `/v1/outbound-orders/{id}` | orders with lines, allocations and parcels |
| `/v1/parcels/{id or SSCC}`, `/v1/shipments/{id}` | parcel with contents; shipment |
| `/v1/return-reasons`, `/v1/issue-reasons`, `/v1/issues`, `/v1/borrowers`, `/v1/loans?overdue=true` | code lists, issues, loans |
| `/v1/work/pick`, `/v1/work/tasks/{id}` | what to pick (places of open tasks in walk order); one task and its current places |
| `/v1/work/putaway`, `/v1/work/count`, `/v1/work/count/{id}` | what to put away; what to count |
| `/v1/work/run`, `/v1/work/merge`, `/v1/runs`, `/v1/runs/{id}`, `/v1/runs/{id}/sort` | my run, merging, runs, sorting from a cart |
| `/v1/waves`, `/v1/waves/{id}`, `POST /v1/waves/preview` | waves; how the rules would split the pool into runs |
| `/v1/pick-rules`, `/v1/wave-templates`, `/v1/settings` | configuration |
| `/v1/space/model`, `/v1/space/check`, `/v1/space/route` | spatial model, its checks, a route between places |

The recount list and counting work are visible only to `counter` and `supervisor`; who did a movement (`user_id`,
`login`, `device_id`) only to roles that see signals.

## 5. ERP exchange

`POST /v1/inbox`, `GET /v1/inbox`, `GET /v1/inbox/{id}`, `POST /v1/inbox/process`, `POST /v1/outbox/fetch`,
`POST /v1/outbox/ack`, `POST /v1/outbox/{id}/nack`, `POST /v1/outbox/{id}/requeue`, `POST /v1/outbox/{id}/resolve`,
`GET /v1/outbox` — see [erp-protocol.md](erp-protocol.md).

## 6. Errors

Every error answer is `{"error": "<code>", "message": "<text>"}`, sometimes with `data` or `fields`. The code is
for machines (the app shows its own text by code), the message for people.

| HTTP | When |
|---|---|
| 401 | missing or invalid token; wrong login or PIN (`bad_login`) |
| 403 | role or token does not allow it (`forbidden`, `login_required`, `erp_adapter` …) |
| 404 | `not_found` |
| 409 | the warehouse state does not allow it: document state, conflict, not enough stock, `step_conflict` … |
| 413 | `too_large` — the body is over 16 MB; a body over 64 KB also needs a signed-in user or an ERP token (otherwise 401/403) |
| 422 | invalid input: `invalid_request` (with `fields`; also a body that is not JSON in UTF-8, e.g. UTF-16), `bad_qty`, `invalid_value` (refused by a database constraint, a NUL or lone surrogate, JSON nested deeper than 64 levels) … |
| 429 | `pin_locked`, `device_locked` |
| 503 | `overloaded` — the connection pool is full; retry after `Retry-After` |
| 500 | `internal` — no details; logged with a stack trace |

The text of a JSON body (NUL, lone surrogates, nesting depth) is checked before the token when the body is at most
64 KB: such a body gets 422 even without a valid token. A larger body is read only after the token is checked, so
without a valid token it gets 401 (or 403 for a device token without a signed-in user). The same input gets the
same code whether its text is escaped (`\u00e9`) or not; a body that is not valid JSON but whose quotes and
brackets pair up and nest deeper than 64 levels may get `invalid_value` instead of `invalid_request`. A body sent
with another `Content-Type` than JSON (`application/json`, `application/*+json` or none; read like FastAPI does,
so surrounding whitespace of any kind and letter case do not matter) is not checked; the endpoint refuses it as
`invalid_request`.

Messages and OpenAPI summaries are currently in Slovak; the codes are stable and language-neutral.
