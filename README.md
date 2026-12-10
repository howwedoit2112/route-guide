# Route Guide (server v1)

Backend for a milk-hauling route guide: driver accounts, routes/locations/stops,
photo pipeline, offline-sync contract. FastAPI + SQLite on PC1, reachable via the
existing Cloudflare tunnel at `https://routes.trihardgaming.com`.

**Status: Tasks 1-6** — schema, auth, endpoints, maps-link resolver, photo
pipeline, and the seed importer (route `601-13` loaded). The Windows service +
NAS mirror (Task 7) and the PWA are still to come.

## Layout

```
server/
  app/
    __init__.py
    db.py        # connect() + the full schema (SCHEMA_VERSION)
    manage.py    # CLI: init-db, signup-code, create-admin, print-session
    auth.py      # scrypt hashing, sessions, throttling
    main.py      # create_app() and every endpoint
    logic.py     # route_full / sync payload / audit
    geo.py       # Google Maps link resolver (SSRF-guarded)
    photos.py    # upload -> re-encode -> thumbnails
    importer.py  # seed CSV -> API (never the DB)
  tests/
    conftest.py  # env setup before importing app; db_path + conn fixtures
    test_db.py, test_auth.py, test_routes_stops.py, test_resolver.py,
    test_photos.py, test_importer.py
scripts/
  import_seed.py # seed/stops.csv -> a running server (dry-run + commit)
docs/superpowers/{plans,specs}/
seed/            # canonical seed CSV (imported by scripts/import_seed.py)
```

## Setup

From the repo root:

```bash
uv venv server/.venv
uv pip install --python server/.venv/Scripts/python.exe \
    fastapi uvicorn httpx python-multipart pillow pytest tzdata
```

## Tests

From `server/` (the environment leaks `PYTHONPATH`; clear it):

```bash
env -u PYTHONPATH -u VIRTUAL_ENV -u PYTHONHOME .venv/Scripts/python.exe -m pytest -q
```

## Database

SQLite in WAL mode with `foreign_keys=ON` and `busy_timeout=5000`. `db.connect(path)`
creates the schema if missing (idempotent) and ensures `meta.schema_version` matches
`db.SCHEMA_VERSION` (currently `1`) — the contract for future migrations and the
Postgres promotion.

Nine app tables: `users`, `sessions`, `login_attempts`, `routes`, `locations`,
`stops`, `photos`, `audit_log`, `meta`.

Notes:

- `locations.lat`/`lon` are nullable — the address is authoritative and three seed
  rows have no coordinates. `locations.coords_source` is `pin` / `osm_approx` / NULL.
- `stops.approach` is `pull-in` / `back-in` / `drive-through` / NULL.
- `photos.client_uuid` uniqueness is a **partial** index over active rows only
  (`ux_photos_client_uuid_active ... WHERE deleted=0`), so a retry after a soft
  delete may insert fresh while active duplicates are still rejected.
- Uploaded photos are **re-encoded server-side** at JPEG q85 (EXIF stripped, so
  camera GPS never leaves the phone) — the stored "original" is not the raw bytes.

Database path: `ROUTE_GUIDE_DB`, defaulting to `server/data/route-guide.db`
(gitignored).

## CLI

From `server/`:

```bash
.venv/Scripts/python.exe -m app.manage init-db
.venv/Scripts/python.exe -m app.manage signup-code show
.venv/Scripts/python.exe -m app.manage signup-code rotate
```

`signup-code rotate` prints a new 24-character code once and stores it in `meta`.
Registration (later task) requires that code; there is no email anywhere in the flow.

Accounts and sessions:

```bash
.venv/Scripts/python.exe -m app.manage create-admin derek "Derek Thomas"   # prompts
.venv/Scripts/python.exe -m app.manage print-session derek                 # prints a token
```

`create-admin` prompts with `getpass`, which reads the console directly — piping
a password into it (`echo pw | ... create-admin`) **hangs**. For scripted use,
call the function instead: `python -c "from app.manage import create_admin;
create_admin('derek', 'Derek Thomas', password='...')"`. The temporary password
is appended to `server/FIRST-LOGINS.txt` (gitignored); delete that file after
handing passwords out.

## Seed import (route `601-13`)

`seed/stops.csv` is the canonical 9-row seed. The importer drives the **HTTP
API** (never the database) and is idempotent: it reads
`GET /api/routes/601-13/full`; a 404 creates the route, locations and stops, a
200 skips anything already present (stops by `(kind, location name)`, locations
by `(name, address)`).

Token acquisition: mint an admin token with `manage.py print-session` and pipe
it in — `--token-stdin` (or `ROUTE_GUIDE_TOKEN`) keeps it out of shell history.
A bare `--token <t>` still works but is **warned about**: it lands in history
and in process listings. The importer never prints the token.

```bash
# from the repo root, against a running server (port 9125):
cd server && .venv/Scripts/python.exe -m app.manage print-session derek | \
    (cd .. && server/.venv/Scripts/python.exe scripts/import_seed.py \
        --csv seed/stops.csv --base-url http://127.0.0.1:9125 --token-stdin --dry-run)

# then the same command without --dry-run to commit
```

`--dry-run` prints, per row, the planned action plus the composed notes,
`maps_link` and `coords_source`, and writes nothing. Mapping rules are locked:
empty CSV fields become NULL (`lat`/`lon` are never fabricated as `0.0`; a
non-numeric coordinate skips the row with a reason), `stop.seq` comes from the
CSV, and `notes` are stored as `[county: <county>] <csv notes>`.
