# Route Guide Server v1 — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stand up the Route Guide backend on PC1 — driver accounts, routes/locations/stops seeded with the real 601-13 round, Google Maps link resolver, photo pipeline, offline-sync contract, and a nightly NAS mirror — reachable at `https://routes.trihardgaming.com` through the existing Cloudflare tunnel with zero open ports.

**Architecture:** One FastAPI app bound to loopback :9125 serving a JSON API (the PWA client is a separate later plan, served from the same app's static mount). SQLite (WAL, FK on) at `server/data/route-guide.db` for the test phase; NAS Postgres promotion is a later phase. Auth, sync, service, and mirror patterns follow the `selfhosted-app-backend` skill (the FuelLog proven stack).

**Tech Stack:** Python 3.14 (uv venv), FastAPI, uvicorn, httpx, python-multipart, Pillow, pytest, tzdata; stdlib sqlite3; Windows service pattern per `selfhosted-app-backend`; tunnel per `cloudflare-tunnel-rig`.

**Spec:** `docs/superpowers/specs/2026-12-09-route-guide-design.md`

## Global Constraints

- Bind **127.0.0.1:9125** only; public access via Cloudflare tunnel only — no open ports, no change to the NAS lockdown.
- scrypt **N=2^15, r=8, p=1**, 16-byte salt, 32-byte derived key; store n/r/p per user row; compare with `hmac.compare_digest`.
- Bearer tokens: `secrets.token_urlsafe(32)`; store **sha256 only**; 30-day sliding expiry; logout deletes the row.
- Throttle: **5 failures / 15 min** per username (login) and per IP (register).
- Registration requires the signup code in `meta`; CLI prints/rotates it. **No email in any flow.**
- Roles: `admin` | `driver`; `require_admin` dependency on all content-mutating endpoints.
- Client server address is a compile-time constant: `https://routes.trihardgaming.com` (matters for the client plan; server just serves).
- `locations.lat`/`lon` are **NULLABLE** — address is authoritative; 3 of today's 9 seed rows have no coords (yard, Conrad, Shuler). Never fabricate coords.
- Route full-payload order: **yard stop first → pickups by seq ASC → delivery last** (kind-driven, not seq-driven).
- Bulk imports go through the **HTTP API**, never DB files. Idempotency: photos via `client_uuid` UNIQUE; the seed importer via deterministic lookup (route code + kind + location name).
- Photos: reject non-images (415) and >10 MB (413); thumbnails ≤400 px JPEG q80; originals kept; `convert("RGB")` before saving anything non-RGB (CMYK phones exist).
- Windows: clear `PYTHONPATH`/`PYTHONHOME`/`VIRTUAL_ENV` in every launcher; quote `--forwarded-allow-ips "127.0.0.1"`; install `tzdata` in the venv.
- Verified sources only: PyPI packages listed in Tech Stack. Nothing else.
- v1 data lives on PC1 local disk; debounced background mirror to `\\192.168.50.28\AI\route-guide\` (Derek's two-place rule). Mirror failures are swallowed and recorded, never fail a user write. `ROUTE_GUIDE_MIRROR=off` in tests.
- Test runs (from `server/`): `env -u PYTHONPATH -u VIRTUAL_ENV -u PYTHONHOME .venv/Scripts/python.exe -m pytest -q`

## Review Focus

1. **Unresolvable Maps links** (expired share, consent page, 404) — resolver returns `{kind:"error", reason}` cleanly; the stop stays creatable with manual address/coords. → Task 4 error test.
2. **Seed rows without coords** (yard, Conrad, Shuler today) — schema, import, and payloads accept NULL lat/lon; nothing invents a position. → Task 1 + Task 6 tests.
3. **Two drivers offline-uploading photos of the same farm** — `client_uuid` UNIQUE makes retries idempotent; no duplicate rows, no lost uploads. → Task 5 test.
4. **Giant or exotic photo over cellular** — 10 MB limit → 413; CMYK/progressive JPEG → converts, doesn't crash thumbnailing. → Task 5 tests.
5. **PC1 reboot / service crash / NAS down** — restart loop revives the service in ~5 s; DB on disk survives; mirror failure never fails a write and is visible on `/api/health`. → Task 7 verification.

---

### Task 1: Project skeleton, SQLite schema, signup-code CLI

**Files:**
- Create: `server/app/__init__.py`, `server/app/db.py`, `server/app/manage.py`, `server/tests/conftest.py`, `server/tests/test_db.py`, `.gitignore`, `README.md`

**Interfaces:**
- Consumes: —
- Produces:
  - `db.connect(path: str) -> sqlite3.Connection` — WAL on, `PRAGMA foreign_keys=ON`, `row_factory=sqlite3.Row`, creates full schema if missing (idempotent).
  - `db.SCHEMA_VERSION: int`
  - `manage.py` verbs: `init-db`, `signup-code show`, `signup-code rotate` (random 24-char `secrets.token_urlsafe(18)`, stored in `meta` key `signup_code`, printed once on rotate).

**Schema (exact columns):**
- `users(id INTEGER PK, username TEXT UNIQUE NOT NULL COLLATE NOCASE, display_name TEXT, role TEXT NOT NULL CHECK(role IN('admin','driver')), pw_hash BLOB, pw_salt BLOB, pw_n INTEGER, pw_r INTEGER, pw_p INTEGER, created_at TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1)`
- `sessions(id INTEGER PK, user_id INTEGER NOT NULL REFERENCES users(id), token_sha256 TEXT UNIQUE NOT NULL, expires_at TEXT NOT NULL, created_at TEXT NOT NULL)`
- `login_attempts(id INTEGER PK, subject TEXT NOT NULL, kind TEXT NOT NULL, ts TEXT NOT NULL)`
- `routes(id INTEGER PK, code TEXT UNIQUE NOT NULL, name TEXT NOT NULL, created_by INTEGER, created_at TEXT NOT NULL)`
- `locations(id INTEGER PK, kind TEXT NOT NULL CHECK(kind IN('farm','yard','plant')), name TEXT NOT NULL, address TEXT, lat REAL, lon REAL, maps_link TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)`
- `stops(id INTEGER PK, route_id INTEGER NOT NULL REFERENCES routes(id), seq INTEGER NOT NULL, kind TEXT NOT NULL CHECK(kind IN('yard','pickup','delivery')), location_id INTEGER NOT NULL REFERENCES locations(id), directions_text TEXT, notes TEXT, updated_at TEXT NOT NULL, deleted INTEGER NOT NULL DEFAULT 0)`
- `photos(id INTEGER PK, stop_id INTEGER NOT NULL REFERENCES stops(id), uploaded_by INTEGER NOT NULL REFERENCES users(id), path TEXT NOT NULL, thumb_path TEXT, caption TEXT, client_uuid TEXT UNIQUE NOT NULL, created_at TEXT NOT NULL, deleted INTEGER NOT NULL DEFAULT 0)`
- `audit_log(id INTEGER PK, table_name TEXT NOT NULL, row_id INTEGER NOT NULL, field TEXT NOT NULL, old_value TEXT, new_value TEXT, actor TEXT NOT NULL, ts TEXT NOT NULL)`
- `meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)`

**Steps:**
- [ ] **Step 1:** `git init` at project root; write `.gitignore`: `.venv/ __pycache__/ *.pyc server/data/ FIRST-LOGINS.txt .pytest_cache/`
- [ ] **Step 2:** `uv venv server/.venv` then `uv pip install --python server/.venv/Scripts/python.exe fastapi uvicorn httpx python-multipart pillow pytest tzdata`
- [ ] **Step 3: Write failing tests** `server/tests/test_db.py`:
  ```python
  def test_connect_creates_schema_idempotent(tmp_path): # connect twice; second call no error; all 9 tables in sqlite_master
  def test_lat_lon_nullable(tmp_path):                  # location with lat=None lon=None inserts fine
  def test_fk_enforced(tmp_path):                       # stop with bogus route_id raises IntegrityError
  def test_stop_kind_check(tmp_path):                   # kind='sideways' raises IntegrityError
  def test_photo_client_uuid_unique(tmp_path):          # two photos same client_uuid -> IntegrityError
  ```
- [ ] **Step 4:** Run tests → FAIL (no module `app.db`).
- [ ] **Step 5:** Implement `db.py` with `connect()` + the exact schema above.
- [ ] **Step 6:** Run tests → PASS.
- [ ] **Step 7:** Implement `manage.py` (`init-db`, `signup-code show|rotate`); `conftest.py` sets `ROUTE_GUIDE_DB`, `ROUTE_GUIDE_PHOTOS`, `ROUTE_GUIDE_MIRROR=off` env vars **before importing `app`** (fixture `db_path` → tmp file).
- [ ] **Step 8: Commit** — `git add -A && git commit -m "feat: schema, db helper, signup-code CLI"`

---

### Task 2: Auth — register gate, login, sessions, throttle, roles

**Files:**
- Create: `server/app/auth.py`, `server/app/main.py`, `server/tests/test_auth.py`
- Modify: `server/app/manage.py` (add `create-admin <username> <display_name>` and `print-session <username>`)

**Interfaces:**
- Consumes: `db.connect`
- Produces:
  - `auth.hash_password(password: str) -> tuple[bytes, bytes, int, int, int]` (hash, salt, n, r, p)
  - `auth.verify_password(password: str, user_row) -> bool`
  - `auth.create_session(conn, user_id: int) -> str` (returns raw token; stores sha256; 30-day expiry) — used by manage.py, importer, and login
  - `auth.current_user(token) -> row|None`; FastAPI deps `require_user`, `require_admin` (raise 401/403)
  - `main.create_app(db_path: str) -> FastAPI` (app factory; tests build on it)
  - `GET /api/health` → `{"ok": true, "mirror": <meta value or null>}`

**Endpoints:**
- `POST /api/register {username, password, display_name, signup_code}` → 201 `{user:{id,username,display_name,role}}` | 400 `{error:"bad_signup_code"|"missing_fields"}` | 409 duplicate | 429 throttle. New users get `role='driver'`.
- `POST /api/login {username, password}` → 200 `{token, user:{id,username,display_name,role}}` | 401 | 429
- `POST /api/logout` (bearer) → 200 (deletes session row)
- `GET /api/me` (bearer) → `{id,username,display_name,role}`

**Steps:**
- [ ] **Step 1: Write failing tests** `server/tests/test_auth.py`:
  ```python
  def test_register_requires_signup_code(client):        # no/wrong code -> 400 bad_signup_code
  def test_register_creates_driver(client, admin):       # with code -> 201, role=='driver'
  def test_register_duplicate_username_409(client, admin):
  def test_login_success_returns_token(client, admin):   # 200, token usable on /api/me
  def test_login_wrong_password_401(client, admin):
  def test_login_throttle_after_5_failures(client, admin): # 6th -> 429
  def test_logout_revokes_token(client, admin):          # /api/me with old token -> 401
  def test_expired_session_rejected(client, admin):      # backdate expires_at -> 401
  def test_driver_gets_403_on_admin_endpoint(client):    # driver token -> POST /api/routes 403
  def test_health_open(client):                          # /api/health 200 no auth
  ```
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement `auth.py` (scrypt per Global Constraints; `login_attempts` throttle: delete rows older than 15 min, count, block at ≥5) and `main.py` (factory + routers + health). Sliding expiry: on each authenticated request, if token age > 15 days, extend `expires_at` +30 d.
- [ ] **Step 4:** Extend `manage.py`: `create-admin` (interactive password once; writes temp password file `FIRST-LOGINS.txt` per FuelLog pattern, gitignored), `print-session <username>` (mints via `auth.create_session`, prints token).
- [ ] **Step 5:** Run tests → PASS. **Step 6: Commit** — `feat: auth, sessions, throttle, roles, admin CLI`

---

### Task 3: Routes / locations / stops CRUD, audit, sync payload

**Files:**
- Create: `server/app/logic.py`, `server/tests/test_routes_stops.py`
- Modify: `server/app/main.py` (add routers)

**Interfaces:**
- Consumes: `db.connect`, `auth.require_user/require_admin`, Task 2 endpoints
- Produces:
  - `logic.audit(conn, table_name, row_id, field, old, new, actor)`
  - `logic.route_full(conn, code: str) -> dict` — `{"route":{...}, "locations":[...], "stops":[...]}` with stops ordered **yard → pickups(seq ASC) → delivery**, deleted rows excluded, each stop joined with its location fields
  - `logic.sync_payload(conn, user_row) -> dict` — `{"me":{id,username,display_name,role}, "routes":[...], "locations":[...], "stops":[...], "photos":[...]}` (full snapshot; fine at this scale)
  - Endpoints (all mutating ones admin-only unless noted):
    - `POST /api/routes {code,name}` → 201 `{route}`
    - `GET /api/routes` → `[{id,code,name}]`
    - `POST /api/locations {kind,name,address?,lat?,lon?,maps_link?}` → 201 `{location}` (kind validated farm|yard|plant)
    - `POST /api/stops {route_id,seq,kind,location_id,directions_text?,notes?}` → 201 `{stop}`
    - `PATCH /api/stops/<id> {...}` → 200 + audit rows per changed field
    - `DELETE /api/stops/<id>` → 200 soft-delete (`deleted=1`)
    - `GET /api/routes/<code>/full` → `logic.route_full` (any authenticated user)
    - `GET /api/sync` → `logic.sync_payload` (any authenticated user; `me` block reflects **current** role — skill rule: role refreshes on every sync)

**Steps:**
- [ ] **Step 1: Write failing tests** `server/tests/test_routes_stops.py`:
  ```python
  def test_admin_only_writes(client, driver):            # driver POST /api/routes -> 403
  def test_create_route_location_stop_201(client, admin):
  def test_route_full_ordering(client, admin):           # yard seq0 + pickup seq2 + pickup seq1 + delivery -> payload order [yard, seq1, seq2, delivery]
  def test_route_full_excludes_deleted(client, admin):
  def test_patch_writes_audit(client, admin):            # PATCH directions_text -> audit_log row old/new/actor
  def test_sync_includes_me_with_current_role(client, admin): # promote user in DB -> next /api/sync me.role=='admin'
  def test_location_accepts_null_coords(client, admin):  # yard without lat/lon -> 201, payload has lat null
  ```
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement `logic.py` + endpoints. Ordering SQL: `ORDER BY CASE kind WHEN 'yard' THEN 0 WHEN 'delivery' THEN 2 ELSE 1 END, seq ASC`.
- [ ] **Step 4:** Run tests → PASS. **Step 5: Commit** — `feat: routes/locations/stops CRUD, audit, sync payload`

---

### Task 4: Google Maps link resolver

**Files:**
- Create: `server/app/geo.py`, `server/tests/test_resolver.py`, `server/tests/fixtures_recorded_urls.py`
- Modify: `server/app/main.py`

**Interfaces:**
- Consumes: `httpx`, Task 2 auth
- Produces:
  - `geo.resolve_maps_link(url: str, fetch) -> dict` where `fetch(final_target: str, timeout: float) -> tuple[str, int]` (follows redirects, returns effective URL + status) is **injectable for tests**; default impl `_httpx_fetch` uses `httpx.Client(follow_redirects=True, timeout=15, headers=<browser UA>)`.
  - Return shape: `{"kind": "pin"|"place"|"error", "lat": float|None, "lon": float|None, "address": str|None, "place_name": str|None, "reason": str|None}`
  - Parsing rules (locked from live 2026-12-09 resolutions):
    - effective URL contains `q=<lat>,<lon>` or `ll=<lat>,<lon>` → **pin** (coords parsed; 6+ decimals).
    - effective URL contains `/maps/place/<slug>` → **place**: address = slug with `+`→space; if slug starts with a name segment before the first `,` (e.g. `Shuler+Dairy+Farms,+10823+Date+Rd,...` or `Foremost+Farms+USA+-+Greenville+Dairy+Campus,+Greenville,...`) → `place_name` = that segment, address = remainder.
    - effective URL contains `/maps/dir/` → take the **last** coordinate pair in the URL (destination).
    - any exception / non-200 / none of the above → `{"kind":"error","reason":<short>}`. **Never raise.**
  - `POST /api/resolve-link {url}` (admin-only) → the resolver dict (always 200; failures carry `kind:"error"`).

**Steps:**
- [ ] **Step 1:** Write `server/tests/fixtures_recorded_urls.py` with today's four real cases. Fixture values are the final URLs the resolver saw live on 2026-12-09 (g_ep/skid tracking blobs trimmed — the parser must ignore them; structural parts verbatim):
  - **pin** (Powerline Jr.): `https://www.google.com/maps?q=41.473762,-85.909933&entry=gps&shorturl=1` → expect lat 41.473762, lon -85.909933
  - **place** (Nor-Bert): `https://www.google.com/maps/place/7081+1b+Rd,+Bremen,+IN+46506/data=!4m2!3m1!1s0x8816b38c9fd6398d:0x22d0f4f8b1b9306c!18m1!1e1` → expect address `7081 1b Rd, Bremen, IN 46506`
  - **place w/ name** (Shuler): `https://www.google.com/maps/place/Shuler+Dairy+Farms,+10823+Date+Rd,+Baroda,+MI+49101/data=!4m2!3m1!1s0x8810dec1c01007dd:0x58baede5280e0325!18m1!1e1` → expect place_name `Shuler Dairy Farms`, address `10823 Date Rd, Baroda, MI 49101`
  - **place w/ dash name** (Greenville plant): `https://www.google.com/maps/place/Foremost+Farms+USA+-+Greenville+Dairy+Campus,+Greenville,+MI+48838/data=!4m2!3m1!1s0x88188d03e70cac33:0x6dce53fb085576b!18m1!1e1` → expect place_name `Foremost Farms USA - Greenville Dairy Campus`
- [ ] **Step 2: Write failing tests** `server/tests/test_resolver.py`:
  ```python
  def test_pin_parses_coords():            # fake fetch returns Powerline final URL -> kind=pin, lat/lon match
  def test_place_parses_address():         # Nor-Bert -> address matches exactly
  def test_place_splits_name_and_address():# Shuler -> place_name + address both correct
  def test_plant_name_with_dash():         # Greenville -> place_name exact incl. ' - '
  def test_dir_link_takes_destination():   # synthetic /maps/dir/A/B URL -> coords of B
  def test_network_error_returns_error():  # fetch raises -> kind=error, no exception escapes
  def test_consent_page_returns_error():   # fetch returns consent URL + 200 -> kind=error
  ```
- [ ] **Step 3:** Run → FAIL.
- [ ] **Step 4:** Implement `geo.py` + `POST /api/resolve-link`.
- [ ] **Step 5:** Run → PASS. **Step 6: Commit** — `feat: maps link resolver (pin/place/dir/error)`

---

### Task 5: Photo upload, thumbnails, idempotency

**Files:**
- Create: `server/app/photos.py`, `server/tests/test_photos.py`
- Modify: `server/app/logic.py` or new router file; `server/app/main.py`

**Interfaces:**
- Consumes: `db.connect`, auth deps, `ROUTE_GUIDE_PHOTOS` env (storage root; default `server/data/photos`)
- Produces:
  - `photos.save_photo(conn, stop_id: int, user_id: int, data: bytes, caption: str|None, client_uuid: str) -> dict` — validates image (Pillow `Image.open` + verify; 415 on failure) and size (413 over 10 MB); **if `client_uuid` exists → return existing row, no write** (idempotent); stores `photos/<stop_id>/<uuid4>.jpg` (re-encode via `convert("RGB")`, JPEG q85) + `<uuid4>.thumb.jpg` (max dimension 400, q80); inserts row, returns photo dict.
  - `GET /api/photos/<id>` → original bytes (FileResponse + ETag from sha256, `Cache-Control: private, max-age=31536000, immutable` — content never changes for an id)
  - `GET /api/photos/<id>/thumb` → thumbnail
  - `POST /api/stops/<id>/photos` multipart (`file`, `caption?`, `client_uuid`) — **any authenticated user** (design: all drivers upload); 404 unknown stop
  - `DELETE /api/photos/<id>` — uploader or admin; soft-delete

**Steps:**
- [ ] **Step 1: Write failing tests** `server/tests/test_photos.py`:
  ```python
  def test_upload_png_creates_original_and_thumb(client, admin, stop):  # thumb max dim <= 400
  def test_same_client_uuid_is_idempotent(client, admin, stop):         # second upload same uuid -> same photo id, photos table count 1
  def test_oversize_rejected_413(client, admin, stop):                  # 11 MB bytes -> 413
  def test_non_image_rejected_415(client, admin, stop):                 # text/plain -> 415
  def test_cmyk_jpeg_converts(client, admin, stop):                     # CMYK jpeg -> 201, thumb exists
  def test_driver_cannot_delete_others_photo(client, driver, admin, stop): # 403; admin -> 200
  ```
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement `photos.py` + endpoints.
- [ ] **Step 4:** Run → PASS. **Step 5: Commit** — `feat: photo pipeline with thumbnails and uuid idempotency`

---

### Task 6: Seed import (601-13) through the API

**Files:**
- Create: `server/app/importer.py`, `scripts/import_seed.py`, `server/tests/test_importer.py`

**Interfaces:**
- Consumes: Task 2 `auth.create_session`, Task 3 endpoints, `seed/stops.csv` (columns: `seq,route,kind,name,address,lat,lon,maps_link,county,approach,notes`)
- Produces:
  - `importer.run(base_url: str, token: str, csv_path: str, dry_run: bool) -> dict` — **HTTP API only, never direct DB writes**; returns `{"created_locations": n, "created_stops": n, "created_route": bool, "skipped": [...]}`
  - Mapping: CSV `kind=yard` → location(kind=yard) + stop(seq 0, kind yard); `pickup` → location(kind=farm) + stop(kind=pickup, seq from CSV); `delivery` → location(kind=plant) + stop(kind=delivery). `approach` and `county` fold into `notes` (prefix `[approach: X] [county: Y]`). Empty lat/lon stay NULL.
  - Idempotency keys: location dedupe by `(name, address)` lookup before create; stop `client_uuid`-equivalent = deterministic hash `"seed-" + sha1(route|kind|name|lat|lon|address)` checked against existing stops' notes-free identity — **v1 rule: importer looks up existing stop by (route code, kind, location name) and skips if present.**
  - CLI: `scripts/import_seed.py --csv seed/stops.csv --base-url http://127.0.0.1:9125 --token <t> [--dry-run]`; `--dry-run` prints each planned action, writes nothing.
  - Token acquisition: `manage.py print-session derek` (admin) — documented in README.

**Steps:**
- [ ] **Step 1: Write failing tests** `server/tests/test_importer.py` (TestClient + tmp DB, importer posts through the real app):
  ```python
  def test_dry_run_writes_nothing(client, admin):        # run(dry_run=True) -> counts 0, DB tables empty
  def test_commit_creates_route_locations_stops(client, admin): # 1 route, 9 locations, 9 stops; yard first in /full
  def test_commit_is_idempotent(client, admin):          # run twice -> second run creates 0; counts unchanged
  def test_null_coords_rows_import(client, admin):       # yard/Conrad/Shuler rows land with lat NULL, address set
  ```
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement `importer.py` + CLI wrapper.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5: Real seed run** — start server locally, `print-session` admin, `--dry-run` (expect 1 route + 9 locations + 9 stops planned), then `--commit`, then `GET /api/routes/601-13/full` and eyeball: yard → Powerline Jr., Grabowski, Nor-Bert, Conrad, Al Hay, Foltz, Shuler → delivery. **Step 6: Commit** — `feat: seed importer; 601-13 loaded`

---

### Task 7: Windows service + NAS mirror

**Files:**
- Create: `server/app/nas_mirror.py`, `server/tests/test_nas_mirror.py`, `C:\Users\Derek\bin\route-guide.cmd`, `C:\Users\Derek\bin\route-guide.vbs`, Startup shortcut `route-guide.lnk`
- Modify: `server/app/main.py` (start mirror thread; `/api/health` includes `mirror` status; admin `POST /api/backup` forces one)

**Interfaces:**
- Consumes: `db.connect`, meta table, `ROUTE_GUIDE_MIRROR` env (`off` disables; tests always off)
- Produces:
  - `nas_mirror.mirror_now(db_path: str, photos_dir: str, target: str) -> dict` — copies a `VACUUM INTO` snapshot to `<target>/backup/route-guide-<ts>.db` (keep newest 30), rsync-style copies new/changed files from `photos/` to `<target>/photos/`, writes `<target>/last-mirror.json`; returns `{"ok": bool, "error": str|None}` — **never raises**
  - Debounced background thread (30 s after last write) started by `create_app` unless mirror off; target `\\192.168.50.28\AI\route-guide\` (UNC — credentials already in Windows store per AGENTS.md)
  - `POST /api/backup` (admin) → forces `mirror_now`, returns its dict
- Service launcher (exact pattern from `selfhosted-app-backend`):
  - `route-guide.cmd`: top line clears `PYTHONPATH`/`PYTHONHOME`/`VIRTUAL_ENV`; `:loop` → `cd /d D:\AISHIT\hermesworkspace\projects\route-guide\server` → `.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 9125 --forwarded-allow-ips "127.0.0.1" >> log 2>&1` → `timeout /t 5 /nobreak >nul` → `goto loop`; log to `%LOCALAPPDATA%\hermes\logs\route-guide.log`
  - `route-guide.vbs` runs the .cmd hidden (`wscript`, window 0); Startup-folder `.lnk` → the .vbs. Restart = kill the **cmd** parent, not python.

**Steps:**
- [ ] **Step 1: Write failing tests** `server/tests/test_nas_mirror.py`:
  ```python
  def test_mirror_writes_snapshot_and_manifest(tmp_path):   # fake target dir; mirror_now -> backup/*.db exists, last-mirror.json ok
  def test_mirror_failure_recorded_not_raised(tmp_path):    # unwritable target -> returns ok=False, no exception
  def test_mirror_keeps_30_snapshots(tmp_path):             # 32 runs -> 30 files
  ```
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement `nas_mirror.py` + wiring. **Step 4:** Run → PASS.
- [ ] **Step 5:** Install service files + Startup shortcut.
- [ ] **Step 6: Verify (Review Focus #5):** launch via .vbs → `curl http://127.0.0.1:9125/api/health` 200; `taskkill` the python child → loop revives within ~10 s (health 200 again); trigger `POST /api/backup` → **read back** `\\192.168.50.28\AI\route-guide\backup\` listing on disk (don't trust the log). **Step 7: Commit** — `feat: windows service loop + NAS mirror`

---

### Task 8: Cloudflare tunnel hostname + public verification

**Files:**
- Modify: `C:\Users\Derek\.cloudflared\config.yml` (add ingress); no repo files (verification task)

**Interfaces:**
- Consumes: existing tunnel `aishit` (config `C:\Users\Derek\.cloudflared\config.yml`, scheduled task `Cloudflared_Tunnel`), Task 7 service on :9125
- Produces: `https://routes.trihardgaming.com/api/health` → 200 `{"ok":true,...}`

**Steps (follow `cloudflare-tunnel-rig` skill):**
- [ ] **Step 1:** Load `cloudflare-tunnel-rig`; back up `config.yml`.
- [ ] **Step 2:** Add ingress `- hostname: routes.trihardgaming.com / service: http://127.0.0.1:9125` (above any catch-all); ensure the DNS route exists for the hostname per the skill (`cloudflared tunnel route dns` or the config-based flow the skill documents).
- [ ] **Step 3:** Restart cloudflared by killing its PID (the self-supervising loop respawns it). **Note:** brief WatchParty blip possible — check `party.trihardgaming.com/api/health` after, expect 200.
- [ ] **Step 4: Verify public path:** `curl -s https://routes.trihardgaming.com/api/health` → `{"ok":true}`; register a throwaway driver via the public URL; `GET /api/sync` with its token → 200 with `me` block; delete throwaway (soft) or leave as first driver account per Derek's call.
- [ ] **Step 5:** README update: service control, mirror path, seed run, hostname. **Commit** — `docs: readme + tunnel deploy notes`

---

### Task 9: Location map thumbnails (server-side, OSM tiles)

> Independent of Tasks 6–8 — runnable any time after Task 3. This is the server half of the spec's "saved static map thumbnail" offline layer; the client plan will cache these bytes with the route download.

**Files:**
- Create: `server/app/mapthumb.py`, `server/tests/test_mapthumb.py`
- Modify: `server/app/main.py`; storage root `server/data/mapthumbs/` (env `ROUTE_GUIDE_MAPTHUMBS`, tests → tmp)

**Interfaces:**
- Consumes: Pillow, httpx, `db.connect`
- Produces:
  - `mapthumb.render_or_load(conn, location_id: int, fetch_tile) -> bytes` — `fetch_tile(z: int, x: int, y: int) -> bytes` is **injectable** (tests mock it; default fetches `https://tile.openstreetmap.org/{z}/{x}/{y}.png` with a descriptive UA, per OSM tile usage policy: modest on-demand use + attribution, no bulk download). Renders a 2×2 tile mosaic at zoom 15 centered on the location's lat/lon → 512×512 JPEG with "© OpenStreetMap contributors" baked in; caches to `mapthumbs/<location_id>.jpg`, regenerating only if missing or the stored coords-hash changed (sidecar `.meta` JSON next to the jpg).
  - **lat/lon NULL → placeholder card** (Pillow-drawn: location name + address on gray, same dimensions, no tile fetch). This is the yard/Conrad/Shuler case — never fabricate coords.
  - `GET /api/locations/<id>/map-thumb` (any authenticated user) → image bytes, `Cache-Control: private, max-age=604800`

**Steps:**
- [ ] **Step 1: Write failing tests** `server/tests/test_mapthumb.py`:
  ```python
  def test_render_mocks_tiles_to_jpeg():        # fake fetch_tile -> 4 solid 256px PNGs -> 512x512 JPEG on disk
  def test_null_coords_placeholder():           # location w/o coords -> placeholder bytes, fetch_tile never called
  def test_cache_hit_skips_fetch():             # second render_or_load -> fetch_tile call count stays 0
  def test_coords_change_regenerates():         # update location lat -> next call re-fetches
  ```
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement `mapthumb.py` + endpoint.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5: Commit** — `feat: OSM map thumbnails with placeholder + cache`

---

## Out of scope for this plan (deliberately)

- **PWA client** (UI, offline IndexedDB/Cache API, service worker, camera capture) — separate plan written once the server is live and its payload shapes are proven against real data.
- NAS Postgres promotion (data-layer swap; schema is SQLite-shaped on purpose).
- Stop check-off/progress, search, photo annotations, embedded maps — phase 2 per spec.
- Timeline-data ingestion (Derek's Google Takeout export) — enrichment when the file arrives.