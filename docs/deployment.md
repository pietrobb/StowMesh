# Deployment

A Stowmesh installation is one database (PostgreSQL, SQL Server or MariaDB), the API server (Python) behind an HTTPS reverse
proxy, and the scanner app on the devices. Linux is the main platform; nothing is tied to Windows.

## 1. Requirements

- Python 3.12 and `pip install -r requirements.txt` (psycopg2, pymssql, PyMySQL, FastAPI, uvicorn).
- **PostgreSQL 15+** (tested on 17), **SQL Server 2017+** (tested on 2017 and 2022) or **MariaDB 10.11+** (tested on
  10.11). The schema uses nothing newer than SQL Server 2017.
- **A reverse proxy with TLS (nginx, Caddy …) in front of the API — required.** The API itself speaks plain HTTP and
  must listen only on localhost or a closed network behind the proxy. Device tokens, session tokens and PINs travel
  with every request; over plain HTTP anyone on the Wi-Fi can read them. The released app refuses `http://` unless
  the host was allowed when the APK was built (`app/README.md`).

## 2. Database

### PostgreSQL

```sql
CREATE DATABASE stowmesh;
CREATE ROLE stowmesh_api LOGIN PASSWORD '…';
```

### SQL Server

```sql
CREATE DATABASE stowmesh;
ALTER DATABASE stowmesh SET READ_COMMITTED_SNAPSHOT ON;
ALTER DATABASE stowmesh SET ALLOW_SNAPSHOT_ISOLATION ON;
```

Both settings are required: without `READ_COMMITTED_SNAPSHOT` reading blocks writing (a common cause of deadlocks),
without snapshot isolation consistent multi-query reads do not work. The installer refuses a database without them.

### MariaDB

Any empty database with InnoDB — on shared hosting the one the provider gives you (its name is the connection's
`dbname`; the schema `stowmesh` of the other databases becomes that database). The connection sets UTC, strict
SQL mode and READ COMMITTED by itself; tables use `utf8mb4_bin` whatever the database default is.

### Installing the schema

Run as the database owner, into an empty database:

```python
from stowmesh.db import Database
from stowmesh import ddl

db = Database("postgresql", host="…", port=5432, user="owner", password="…", dbname="stowmesh")   # or "mssql", "mariadb"
ddl.install(db)
db.close()
```

The schema creates two roles without login: `stowmesh_app` (what the API needs — no UPDATE/DELETE on movements
and status history, no DELETE on allocations) and `stowmesh_read` (SELECT only, for reports). Give the API's login
the application role, not ownership:

```sql
GRANT stowmesh_app TO stowmesh_api;                                   -- PostgreSQL
CREATE USER stowmesh_api FOR LOGIN stowmesh_api;                       -- SQL Server
ALTER ROLE stowmesh_app ADD MEMBER stowmesh_api;
```

On managed PostgreSQL hosting the database owner often may not create roles (no `CREATEROLE`). Install with
`ddl.install(db, roles=False)` there: the schema is created without `stowmesh_app`/`stowmesh_read` and the API
logs in as the owner. Movements and status history stay immutable through their triggers, but the owner could drop
them — use a dedicated server where you can. The MariaDB schema creates no roles at all (hosting gives one account);
the same immutability triggers apply.

Schema changes are applied by hand-written scripts for both databases; there is no migration framework.

### Backup

Backup and restore are the operator's job (`pg_dump` / native SQL Server backups). Stowmesh adds nothing special:
everything is in the one database.

## 3. First data

Only the frame of the warehouse is written with SQL, once: the warehouse, its owner, the ERP system (if there is one)
and a zone (`tools/demo.py` builds a complete demo warehouse and is a good example). Minimal start on PostgreSQL:

```sql
INSERT INTO stowmesh.warehouse (code, name, time_zone) VALUES ('WH1', 'Main warehouse', 'Europe/Vienna');
INSERT INTO stowmesh.owner (code, name) VALUES ('OWN', 'Our company');
INSERT INTO stowmesh.erp_system (code, adapter, owner_id) VALUES ('ERP1', 'my-erp', 1);
INSERT INTO stowmesh.zone (warehouse_id, code, name) VALUES (1, 'A', 'Hall A');
```

Everything else is done without SQL:

- **The first administrator** on the server command line: `python -m stowmesh.api user jane --name "Jane"
  --roles admin --new-pin` (section 4). Service accounts (the ERP adapter, role `integration`) too:
  `python -m stowmesh.api user erp-adapter --name "ERP adapter" --roles integration`, then `service` for its token.
- **People** in the office web console (`/web/users`, role `admin`): name, roles, may work, a new PIN. The scanner app
  offers the same to an administrator (Users).
- **Locations** in the console (`/web/locations`, role `locations` or `admin`): from a rack layout or a pasted list of
  codes, with a preview before anything is written; labels for them at `/web/labels`.
- **Items** come from the ERP through the adapter; a warehouse without an ERP creates them at `/web/items`.
- **Settings of the warehouse** at `/web/settings` (each with its meaning, default and history of changes): the
  place of received goods, tags, labels printed elsewhere, printers …

Existing stock is loaded once with the `opening` command (role `admin`) before go-live. At go-live switch
*Operation is live* (`live`) to *yes* at `/web/settings`; opening stock can then no longer be written, and the
setting cannot be switched back.

The spatial model (buildings, aisles, route graph) is optional: `import_space_model` takes it as JSON or CSV,
`derive_walk_seq` computes the walk sequence from it.

## 4. API server

Environment:

| Variable | Meaning |
|---|---|
| `STOWMESH_DB_DIALECT` | `postgresql`, `mssql` or `mariadb` |
| `STOWMESH_DB_HOST`, `STOWMESH_DB_PORT`, `STOWMESH_DB_USER`, `STOWMESH_DB_PASSWORD`, `STOWMESH_DB_NAME` | connection |
| `STOWMESH_LANG` | language of server messages and of the office web (`/web/`) when neither the user nor `Accept-Language` gives one (`en`); English or a catalog in `stowmesh/locale/` (`hu`, `sk`). Scanner apps before 0.2.0+37 send no `Accept-Language` and show a Slovak server message word for word, so a server whose devices still run such an app must keep `STOWMESH_LANG=sk` until they update |
| `STOWMESH_POOL_SIZE` | connections in the pool (20) |
| `STOWMESH_SESSION_HOURS` | lifetime of a login session (24); at least one minute (`0.0167`) |
| `STOWMESH_IDLE_MINUTES` | a session ends after this many minutes without a request (30); `0` = only `STOWMESH_SESSION_HOURS` |
| `STOWMESH_SQL_LOG` | `1` logs every SQL statement |
| `STOWMESH_COMMIT` | the commit of the installed code, when it was copied neither by `git archive` nor as a git checkout |
| `STOWMESH_TICK_SECONDS` | interval of the built-in scheduler (60); `0` turns it off, otherwise at least `1` |
| `STOWMESH_UI_EVENTS` | `1` records how the scanner app is used (screens, scans, taps, errors, server times) in `ui_event`; `0` (default) records nothing. Tell the people using the devices before turning it on. The app keeps events on the device only after the server said yes; until then they stay in memory and are dropped on a "no" |
| `STOWMESH_UI_EVENTS_DAYS` | Days the stored `ui_event` rows are kept (default 30). Older rows are deleted at the start of the API, at most hourly with a batch and by `python -m stowmesh.api purge-ui-events` (run it from cron when the record is switched off, devices then send nothing). Exports of the record are not covered: whoever exports keeps the same period |

```
python -m stowmesh.api user jane --name "Jane" --roles admin --new-pin   # first administrator; others in the app (Users)
python -m stowmesh.api upgrade-roles                          # database older than the code: add new user roles
python -m stowmesh.api pin jane                               # set a PIN (asked twice)
python -m stowmesh.api badge jane                             # personal card: print the code as a barcode, scan it to log in
python -m stowmesh.api device RF-07 --server https://wms.example.com   # register a scanner, print token + QR code
python -m stowmesh.api service ERP-1 erp-adapter --erp ERP1   # service token for the adapter
python -m stowmesh.api serve --host 127.0.0.1 --port 8080
```

**Which code runs.** Install the code with `git archive` (it writes the commit into `stowmesh/COMMIT`) or run it from a
git checkout; a copy made another way sets `STOWMESH_COMMIT`. `GET /v1/health` then answers the commit, so a fault seen
in operation can be matched to the code (docs/http-api.md).

Run `serve` as a service (systemd or similar) under its own user, behind the reverse proxy. The API description
(`/docs`, `/openapi.json`) is off unless `--docs` is given — keep it off on a server reachable from the internet.
A full connection pool answers 503 with `Retry-After` instead of piling up. A session token expires after
`STOWMESH_IDLE_MINUTES` (30; at most one minute more, the expiry is written at most once a minute) without a
request and after `STOWMESH_SESSION_HOURS` (24) at the latest — a shared scanner left alone does not keep working
under the previous worker's name.

`serve` also runs the scheduler: every minute, for each warehouse, it calls `wave_tick` — abandoned runs go back to
the queue, scheduled/count/carrier wave templates fire, reallocation requests that were not processed right after
the step (a crash, a deadlock) are processed, and short orders whose items are free on the shelf again are
allocated. It writes under the user `scheduler` (created on first start, no PIN, no roles — it cannot log in).
Several API processes may run it at the same time. Turn it off with `--tick-seconds 0` only if something else
calls `wave_tick` for every warehouse every minute (`POST /v1/commands/wave_tick`, role `integration` or
`office`); otherwise orders waiting for a reallocation hang and the invariant checker reports `12_replan_stale`
and `12_short_refill_stale`.

Another ASGI server (gunicorn with uvicorn workers, your own uvicorn call) builds the app with
`create_app(db)`: the scheduler then runs only if `STOWMESH_TICK_SECONDS` is set (e.g. `60`). Without it the
app logs a warning at start-up that the scheduler is not running. `create_app` reads `STOWMESH_SESSION_HOURS`
and `STOWMESH_IDLE_MINUTES` the same way; a negative, infinite, too small or too large value stops the start with
an error.

**Many scanners — several server processes.** `serve` is one process: its threads share one Python interpreter,
so requests that compute (the move list with suggested places, picking runs) wait for each other. From about ten
scanners at once (a shift start in a warehouse with 40 workers) run several processes behind the same proxy, e.g.
four per two CPU cores:

```
pip install gunicorn
STOWMESH_TICK_SECONDS=60 gunicorn -w 4 -k uvicorn.workers.UvicornWorker --bind 127.0.0.1:8080 \
    'stowmesh.api.app:from_env()'
```

`from_env()` builds the app from the same environment as `serve` (`STOWMESH_DB_*`, `STOWMESH_POOL_SIZE`, which then
holds per process: four processes × 20 = up to 80 database connections — check the limit of the database server).
Every process runs the scheduler; that is safe (see above). Measured with the suite (`tests/test_putaway_scale.py`,
14 000 places, 2 000 rows on the ramp): 20 workers opening the move list at the same moment get it within 0.5 s
on PostgreSQL, SQL Server and MariaDB already in one process — the list computes suggestions only for its page of
30 rows, the empty places are read once for the readers of the moment, and the home tile only counts
(`GET /v1/work/putaway/count`).

Example systemd unit:

```ini
[Unit]
Description=Stowmesh API
After=network-online.target

[Service]
User=stowmesh
WorkingDirectory=/opt/stowmesh
EnvironmentFile=/etc/stowmesh/api.env
ExecStart=/opt/stowmesh/.venv/bin/python -m stowmesh.api serve --host 127.0.0.1 --port 8080
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

### Office web console

The same process serves the office web console at `/web/` (log in with login and PIN; roles `office`,
`supervisor` or `admin`). Its session cookie is marked `Secure`, so the console works only behind HTTPS; for local
development without TLS set `STOWMESH_WEB_COOKIE_SECURE=0`. Single sign-on from another system is optional:
[web-sso.md](web-sso.md).

Reports in the console: stock with value (`/web/stock`), items below their minimum (`/web/to-order`), movements of
the whole warehouse with filters (`/web/movements`), issue costs by project, category, reason or item
(`/web/issues`) and search by tag, location, item code, barcode or name (`/web/search`) with item and location detail
pages. Every list has a CSV download that Excel opens directly (semicolon, decimal comma, UTF-8 with BOM). Times are
shown in the warehouse's `time_zone`.

Outbound orders and waves (`/web/orders`, `/web/waves`): orders from the ERP are read-only; in a warehouse without an
ERP the office creates orders by hand (`/web/orders-new`, item code and quantity per line, also pasted from Excel).
Selected allocated orders of one warehouse make a wave, which can be released to the scanners at once; the wave page
follows its pick runs. Master data (`/web/items`, `/web/locations`, `/web/labels`): items of a warehouse without an
ERP are created and edited here (items from an ERP are read-only), locations are created from a rack layout or a list
of codes with a preview first, and labels for tags, items and locations are printed as PDF for A4 label sheets or a
roll label printer. Every form uses the same commands and roles as the API, and sending the same form twice does not
create anything twice.

## 5. Scanner app

The Android app is in [`app/`](../app/README.md): build, signing key, installation on rugged scanners (the app sets up
the built-in scanner by itself), connecting with the QR code, login with name and PIN. APKs are installed directly or
through device management; no app store is needed.

**Updates from inside the app.** Set `STOWMESH_APP_DIR` to a directory with `app.apk` and `app.json`
(`{"version": "0.1.0+10", "sha256": "<sha256 of app.apk>"}`). A connected app with an older version then shows an
*Update* band on the login and home screens; one tap downloads the APK from the server (`GET /v1/app/apk`, device
token is enough), checks its SHA-256 and opens the Android installer, which asks the person to confirm. The first
time, Android asks to allow installing apps from Stowmesh. To release: upload `app.apk` first, then write `app.json`;
until the SHA-256 matches, the server offers nothing. The new APK must be signed with the same key.

## 6. Demo

`tools/demo.py setup` creates a small demo warehouse in a local database (12 locations, 12 items, orders, receipts,
a count and tags, user `demo` / PIN `123456`) and printable labels; `tools/demo.py serve` runs the API and a page
with the labels and the APK for trying the app on a phone. Run it on an isolated network only: it listens on all
interfaces over plain http (`--host 127.0.0.1` limits it to this PC), and the `/demo` page needs no login and shows a
device connection code together with the known PIN.

## 7. Checking a running system

- `stowmesh.invariants.check(conn)` checks every rule the database cannot enforce (balances against movements,
  allocated quantities, state consistency, tasks, tags …) and returns the violations. Run it after any manual
  intervention in the data.
- `tools/synth.py` builds a synthetic warehouse of any size for load and behaviour tests; `tools/stress.py` runs
  concurrent workers against the domain layer.
