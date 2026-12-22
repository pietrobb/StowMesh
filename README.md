# Stowmesh

An open-source warehouse management system (WMS). It keeps track of stock by location, lot, tag and parcel, guides
warehouse workers on Android scanners, and exchanges documents with any ERP through an adapter. The same code runs on
**PostgreSQL**, **Microsoft SQL Server** and **MariaDB**.

Licensed under the [Apache License 2.0](LICENSE): anyone may use, change and deploy it, including commercially.
The goal is that a warehouse running Stowmesh never depends on a single person or vendor.

## What it does

- **Receiving** with partial receipts to the ERP — goods become sellable as soon as the ERP confirms their part.
- **Putaway and moves**, one-step or through a cart, with location suggestions.
- **Allocation** that can never exceed free stock (enforced in the database), FIFO, by distance or FEFO.
- **Picking** by order, cluster, batch with sorting, or by zones (pick-and-pass, pick-and-merge); waves, runs and
  routes from an optional spatial model of the warehouse. "Not found" and "Later" instead of skipping, picking from
  another place, short picks — every scan is one short, idempotent transaction.
- **Packing and shipping** with SSCC parcels and shipments.
- **Counting** without blocking the location, blind, with an explicit "add" or "correct" on a repeated entry and no
  silent zeroing of items that were not scanned. Counting is the only way to change stock — there are no manual
  adjustments.
- **Early error detection:** signals from normal work, a fading suspicion score per location and item, and a daily
  recount list.
- **Customer returns** (announced by the ERP or created in the warehouse), **issues without a document**, **loans**
  of tools and equipment, optional **tags** (labels with a quantity) on boxes, packs or pieces.
- **ERP-neutral messaging:** an inbox and an outbox with typed messages, leases, idempotency keys and per-document
  ordering. An adapter translates them for one ERP.
- **HTTP API** with device tokens, PIN login and a role → command map, and an **Android scanner app** (Flutter) that
  works with built-in scanners, keyboard-mode scanners and the camera.

## Status

The core (data model, domain rules, concurrency), the HTTP API and the scanner app are done and tested; they are not
yet in production use. There is no office UI yet — documents come from the ERP, configuration is done with commands and
SQL. No ERP adapter is published yet.

Code, comments and server messages are in English. A server message is an English template with a stable error code;
it is translated to the caller's language (`Accept-Language`, or the language of the logged-in person) from a catalog
in `stowmesh/locale/` (Slovak and Hungarian; `stowmesh/i18n.py`), and untranslated text falls back to English. The
scanner app has its own translations (`app/lib/l10n/`, 14 languages, English is the reference). The office web pages
under `/web/` use the same catalogs.

## Documentation

[`docs/`](docs/README.md): behaviour and processes, data model, ERP protocol, HTTP API, deployment.
The scanner app: [`app/README.md`](app/README.md).

## Design in short

- **Plain SQL, no ORM.** `stowmesh/db.py` is a thin layer over psycopg2, pymssql and PyMySQL with `%(name)s` parameters,
  a connection pool and retry of deadlocks. `STOWMESH_SQL_LOG=1` logs every statement.
- **Three hand-written schemas**, `design/schema.pg.sql`, `design/schema.mssql.sql` and `design/schema.mariadb.sql`.
  `tests/test_schema_parity.py` checks that they match. Supported: PostgreSQL 15+, SQL Server 2017+, MariaDB 10.11+
  (MySQL is not supported). CI runs the full suite on SQL Server 2022 and its SQL Server part on a real 2017 server
  (`.github/workflows/mssql2017.yml`, version and collation in the log). MariaDB has no database roles, so the application enforces permissions there; triggers
  keep the movement history immutable on all three.
- **Rules live in the domain layer** (Python). The database enforces keys, uniqueness, checks, immutability of
  movements and permissions; an invariant checker verifies the rest. SQL Server must run with
  `READ_COMMITTED_SNAPSHOT ON` and `ALLOW_SNAPSHOT_ISOLATION ON`.
- **One scan = one named command** (`receive`, `putaway`, `pick`, `count_scan`, `ship_order`, ...) in one
  transaction. Each stock change is one immutable row in `stock_movement`. Every command carries a step id; repeating
  it returns the stored result.

| Path | Contents |
|---|---|
| `stowmesh/` | Domain: `domain.py` (command entry point), `receipt.py`, `stockops.py`, `outbound.py`, `tasks.py`, `dispatch.py`, `orders.py`, `counting.py`, `signals.py`, `returns.py`, `issues.py`, `loans.py`, `waves.py`, `space.py`, `inbox.py`, `outbox.py`, `invariants.py` |
| `stowmesh/api/` | HTTP API (FastAPI): `auth.py` tokens and PIN, `commands.py` role → command map, reads, `erp.py` inbox/outbox |
| `app/` | Android scanner app (Flutter) |
| `design/` | Database schemas for PostgreSQL, SQL Server and MariaDB |
| `docs/` | Specification |
| `tests/` | Pytest suite, run against all three databases |
| `tools/` | Synthetic warehouse, demo warehouse, load test, pick simulation |

## Running the tests

With Docker only (Python, PostgreSQL 17, SQL Server 2022 and MariaDB 10.11 in containers):

```
docker compose -f tools/linux/docker-compose.yml up --attach tests --abort-on-container-exit --exit-code-from tests
docker compose -f tools/linux/docker-compose.yml down -v
```

Locally, with the databases in Docker and Python in a virtual environment:

```
docker run -d --name stowmesh-pg -e POSTGRES_PASSWORD=stowmesh -p 127.0.0.1:55432:5432 postgres:17-alpine
docker run -d --name stowmesh-mssql -e ACCEPT_EULA=Y -e MSSQL_SA_PASSWORD=Stowmesh_Test_2026 -e MSSQL_PID=Developer \
    -p 127.0.0.1:51433:1433 mcr.microsoft.com/mssql/server:2022-latest
docker run -d --name stowmesh-mariadb -e MARIADB_ROOT_PASSWORD=stowmesh -p 127.0.0.1:53306:3306 mariadb:10.11 \
    --character-set-server=utf8mb4 --collation-server=utf8mb4_bin
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest tests -q
```

On Windows, `tools\test_dbs.cmd` starts all three containers. Connection settings can be overridden with
`STOWMESH_PG_HOST/PORT/PASSWORD`, `STOWMESH_MSSQL_HOST/PORT/PASSWORD` and `STOWMESH_MARIADB_HOST/PORT/PASSWORD`
(defaults in `tests/dbs.py`;
the passwords are for local test containers only). `STOWMESH_ROUNDS` sets the number of rounds of the
concurrency tests. The scanner app has its own tests: `flutter test` in `app/`.

GitHub Actions (`.github/workflows/tests.yml`) runs the same suite on PostgreSQL, SQL Server and MariaDB for every push,
plus a tiny synthetic warehouse through the domain commands with the run number as its seed.

## Trying it

```
python tools/demo.py setup    # demo warehouse in the local test database, printable labels in build/demo/
python tools/demo.py serve    # API on port 8080, labels and the APK on http://<this PC>:8080/demo
```

Log in to the app as `demo` with PIN `123456`. The demo is for an **isolated network only**: it listens on all
interfaces over plain http, and the `/demo` page needs no login and shows a device connection code next to a known
PIN. See [`docs/deployment.md`](docs/deployment.md) for a real installation.

## Synthetic warehouse

`tools/synth.py` builds a complete, fictional warehouse from a seed and a size, like the planets in the game
Elite: nothing is stored, everything is derived. The same seed and parameters give the same warehouse on any
machine and Python version, so a failing CI run can be reproduced from its seed.

```
python tools/synth.py show --size tiny --seed 1          # summary, sample names, fingerprint
python tools/synth.py bulk --size medium --seed 7        # bulk load into database stowmesh_synth
python tools/synth.py domain --size small --seed 3       # every step through the domain commands
python tools/synth.py bulk --size large --set days=400   # large warehouse, shorter history
```

Sizes are `tiny`, `small`, `medium` and `large` (about 34 000 items, 14 000 locations and 2 million movements);
any parameter can be changed with `--set`. Generated data: workers with syllable-based names (about a third with
diacritics), auto parts with EAN-13 codes from the internal-use range 20–29, a grid of locations, made-up
customers and towns, daily orders with seasonality and best sellers, supplier deliveries, cancellations, new
order versions, and hidden shrinkage that the system does not know about. The generator remembers the shrinkage,
so you can measure whether the warehouse found it.

`bulk` loads millions of rows quickly and then runs the invariant checker; `domain` drives every step through the
real rules. Both end with the invariant checker.

## License

Apache License 2.0, see [LICENSE](LICENSE) and [NOTICE](NOTICE).
