# Route Guide (server v1)

Backend for a milk-hauling route guide: driver accounts, routes/locations/stops,
photo pipeline, offline-sync contract. FastAPI + SQLite on PC1, reachable via the
existing Cloudflare tunnel at `https://routes.trihardgaming.com`.

**Status: Task 1 only** — project skeleton, SQLite schema, and the signup-code CLI.
Auth, endpoints, importer, service loop, and tunnel ingress arrive in later tasks.

## Layout

```
server/
  app/
    __init__.py
    db.py        # connect() + the full schema (SCHEMA_VERSION)
    manage.py    # CLI: init-db, signup-code show|rotate
  tests/
    conftest.py  # env setup before importing app; db_path + conn fixtures
    test_db.py
docs/superpowers/{plans,specs}/
seed/            # canonical seed CSV (imported in a later task)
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
