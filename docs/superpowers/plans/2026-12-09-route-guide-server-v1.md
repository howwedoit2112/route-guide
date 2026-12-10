# Route Guide Server v1 — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stand up the Route Guide backend on PC1 — driver accounts, routes/locations/stops seeded with the real 601-13 round, Google Maps link resolver, photo pipeline, offline-sync contract, and a nightly NAS mirror — reachable at `https://routes.trihardgaming.com` through the existing Cloudflare tunnel with zero open ports.

**Architecture:** One FastAPI app bound to loopback :9125 serving a JSON API (the PWA client is a separate later plan, served from the same app's static mount). SQLite (WAL, FK on) at `server/data/route-guide.db` for the test phase; NAS Postgres promotion is a later phase. Auth, sync, service, and mirror patterns follow the `selfhosted-app-backend` skill (the FuelLog proven stack).

**Tech Stack:** Python 3.14 (uv venv), FastAPI, uvicorn, httpx, python-multipart, Pillow, pytest, tzdata; stdlib sqlite3; Windows service pattern per `selfhosted-app-backend`; tunnel per `cloudflare-tunnel-rig`.

**Spec:** `docs/superpowers/specs/2026-12-09-route-guide-design.md`

**Revision:** 2026-12-09 — incorporates the pre-implementation plan review (`.superpowers/sdd/2026-12-09-route-guide-server-v1/plan-review-report.md`, verdict SOUND_WITH_FIXES: 4 Critical, 12 Important, 14 Minor). Every finding is addressed; the mapping table is at the bottom of this file. The seed CSV was also repaired and extended during review processing (see Task 6).

## Global Constraints

- Bind **127.0.0.1:9125** only; public access via Cloudflare tunnel only — no open ports, no change to the NAS lockdown.
- scrypt **N=2^15, r=8, p=1**, 16-byte salt, 32-byte derived key; store n/r/p per user row; compare with `hmac.compare_digest`.
- Bearer tokens: `secrets.token_urlsafe(32)`; store **sha256 only**; 30-day sliding expiry; logout deletes the row.
- Throttle: **5 failures / 15 min** per username (login) and per IP (register). The throttle subject is **normalized exactly as the unique index**: `username.strip().lower()` — otherwise `derek`/`Derek`/`dEREK` each get their own 5-attempt bucket. Client IP comes from, in order: `CF-Connecting-IP` (Cloudflare overwrites it), then the last `X-Forwarded-For` hop, then `request.client.host`. That chain is trustworthy **only because** the server binds loopback and uvicorn runs `--forwarded-allow-ips "127.0.0.1"` — just the local cloudflared can connect, and it forwards Cloudflare's header. Never key the register throttle on `request.client.host` alone (behind the tunnel every request arrives from 127.0.0.1 → one global 5-per-15-min cliff).
- Registration requires the signup code in `meta`; CLI prints/rotates it. **No email in any flow.**
- Roles: `admin` | `driver`, with **field-level authority** (spec Goal 2 — drivers contribute directions):
  - `require_admin`: `POST /api/routes`, `POST /api/locations`, `POST /api/stops`, `DELETE /api/stops/<id>`, `POST /api/resolve-link`, `POST /api/backup`, and any PATCH touching `seq`, `kind`, `location_id`, or `approach`. (*Controller ruling 2026-12-09: `approach` is safety-critical structured metadata — a wrong value sends a relief driver to the wrong side of a farm — so it is admin-curated and audited; drivers convey approach info via `notes`.*)
  - `require_user` (any authenticated): PATCH `directions_text` / `notes` on a stop, and photo upload. Every write audits with the **contributor's username** as `audit_log.actor`, so edits are attributable.
  - The relief-driver story must work: a driver who has never been to a farm can add what he learned at the gate, and everyone else sees it.
- Client server address is a compile-time constant: `https://routes.trihardgaming.com` (matters for the client plan; server just serves).
- `locations.lat`/`lon` are **NULLABLE** — address is authoritative; 3 of today's 9 seed rows have no coords (yard, Conrad, Shuler). Never fabricate coords.
- **Coords provenance:** `locations.coords_source ∈ ('pin','osm_approx') OR NULL`. `pin` = verified pin-drop resolution; `osm_approx` = road/town-level approximation (Nor-Bert, Greenville delivery) — carried in every payload; Task 9 renders those with an "approx — verify on site" annotation, never as a clean pin. NULL = no coords (the yard/Conrad/Shuler placeholder path).
- Route full-payload order: **yard stop first → pickups by seq ASC → delivery last** (kind-driven, not seq-driven), with `, id ASC` as final tiebreaker. The seed has two `seq=0` rows (yard + delivery) — kind-driven ordering plus the tiebreaker makes that harmless and deterministic.
- Bulk imports go through the **HTTP API**, never DB files. Importer idempotency (one rule, operational): `GET /api/routes/<code>/full` → **404 ⇒ create; 200 ⇒ skip** any stop whose `(kind, location name)` is already present and any location whose `(name, address)` appears in the payload (compare address casefolded + whitespace-collapsed; when address is empty, dedupe on name only). Photos: partial UNIQUE index on `client_uuid WHERE deleted=0`.
- Photos: reject non-images (415) and >10 MB (413) — **Content-Length pre-check before the body is read, plus a chunked read with a running cap** (a stalled cellular upload must not spool unbounded bytes before the 413). **Pixel cap ~40 MP → 413** (a 9.9 MB PNG can decode to 50k×50k). **`ImageOps.exif_transpose` before `convert("RGB")`** — every phone photo carries an Orientation tag; dropping it sideways-rotates gate shots on the exact screen this app exists for. Stored "original" = **server re-encode JPEG q85 with EXIF deliberately stripped** (camera-GPS privacy); say so plainly — it is not the raw uploaded bytes. Thumbnails ≤400 px JPEG q80. Filenames are **always server-generated `uuid4`**, never client-supplied.
- **DB connection lifecycle — one rule:** a `get_conn` FastAPI dependency opens `sqlite3.connect(path, check_same_thread=False)` **per request**, sets `busy_timeout=5000` + `PRAGMA foreign_keys=ON`, and closes in `finally`. FastAPI runs plain-`def` endpoints in a threadpool, so a connection created once in `create_app` and reused raises "SQLite objects created in a thread can only be used in that same thread". Every logic function takes `conn` as its first parameter (`auth.current_user(conn, token, now=None)`, `logic.route_full(conn, code)`, `photos.save_photo(conn, …)`, `mapthumb.render_or_load(conn, …)`). `mirror_now` opens its own connection with the same busy timeout — `VACUUM INTO` during a live write must not die with "database is locked".
- **Photo GET auth:** `GET /api/photos/<id>` and `/thumb` require the bearer token. Client contract (for the PWA plan): `fetch()` with the `Authorization` header, hand the `blob:` URL to `<img>`. **Never token-in-query** — it would land in Cloudflare and uvicorn access logs, the exact leak the sha256-only rule exists to prevent. Every file open is guarded by path containment: `Path(root, rel).resolve().is_relative_to(Path(root).resolve())`.
- Windows: clear `PYTHONPATH`/`PYTHONHOME`/`VIRTUAL_ENV` in every launcher; quote `--forwarded-allow-ips "127.0.0.1"`; install `tzdata` in the venv.
- Verified sources only: PyPI packages listed in Tech Stack. Nothing else.
- v1 data lives on PC1 local disk; debounced background mirror to `\\192.168.50.28\AI\route-guide\` (Derek's two-place rule). **The share was verified writable from PC1 on 2026-12-09** (sentinel write + read-back + delete) — do not cite AGENTS.md's older "empty password blob" note as fact; if auth ever breaks, re-establish with bare `net use \\192.168.50.28\AI /persistent:yes` (never `/user:` + `/savecred` — that combination always fails, NET HELPMSG 3510). Mirror failures never fail a user write, but they **must be visible**: `/api/health` exposes `mirror` as an enum — `ok` | `stale` (>24 h since last success) | `error` | `null` — plus `mirror_age_s`. **No UNC paths or exception text in the public payload** (details go to the server log and `last-mirror.json`). `ROUTE_GUIDE_MIRROR=off` in tests.
- Test runs (from `server/`): `env -u PYTHONPATH -u VIRTUAL_ENV -u PYTHONHOME .venv/Scripts/python.exe -m pytest -q`

## Review Focus

1. **Unresolvable Maps links** (expired share, consent page, 404) — resolver returns `{kind:"error", reason}` cleanly; the stop stays creatable with manual address/coords. → Task 4 error test.
2. **Seed rows without coords** (yard, Conrad, Shuler today) — schema, import, and payloads accept NULL lat/lon; nothing invents a position. → Task 1 + Task 6 tests.
3. **Two drivers offline-uploading photos of the same farm** — `client_uuid` idempotency makes retries safe; no duplicate rows, no lost uploads, and a replayed uuid from a different stop/user is rejected, not silently served. → Task 5 tests.
4. **Giant or exotic photo over cellular** — 10 MB limit → 413 (checked before the body is read); **pixel cap** → 413; CMYK/progressive JPEG → converts, doesn't crash thumbnailing; **EXIF orientation applied** so portrait gate shots aren't sideways. → Task 5 tests.
5. **PC1 reboot / service crash / NAS down** — crash → restart loop revives the service in ~5 s; DB on disk survives; mirror failure never fails a write and **is visible** on `/api/health` (enum + age, never swallowed). Reboot: the Startup `.lnk` revives the service at interactive logon; for start-at-boot with nobody logged in, `scripts/install-schtasks.ps1` (shipped by Task 7, needs one elevated run) creates a Scheduled Task. cloudflared's own task is at-logon too, so boot-to-public without logon is a documented gap, not a claim. → Task 7 verification.

---

### Task 1: Project skeleton, SQLite schema, signup-code CLI

**Files:**
- Create: `server/app/__init__.py`, `server/app/db.py`, `server/app/manage.py`, `server/tests/conftest.py`, `server/tests/test_db.py`, `README.md`
- Verify (already exist): `.gitignore`, git repo

**Interfaces:**
- Consumes: —
- Produces:
  - `db.connect(path: str) -> sqlite3.Connection` — WAL on, `PRAGMA foreign_keys=ON`, `busy_timeout=5000`, `row_factory=sqlite3.Row`; creates full schema if missing (idempotent); ensures `meta.schema_version` exists (= `db.SCHEMA_VERSION`, insert-or-ignore) so the future SQLite→Postgres promotion and any column add have a version contract to key off.
  - `db.SCHEMA_VERSION: int`
  - `manage.py` verbs: `init-db`, `signup-code show`, `signup-code rotate` (random 24-char `secrets.token_urlsafe(18)`, stored in `meta` key `signup_code`, printed once on rotate).

**Schema (exact columns):**
- `users(id INTEGER PK, username TEXT UNIQUE NOT NULL COLLATE NOCASE, display_name TEXT, role TEXT NOT NULL CHECK(role IN('admin','driver')), pw_hash BLOB, pw_salt BLOB, pw_n INTEGER, pw_r INTEGER, pw_p INTEGER, created_at TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1)`
- `sessions(id INTEGER PK, user_id INTEGER NOT NULL REFERENCES users(id), token_sha256 TEXT UNIQUE NOT NULL, expires_at TEXT NOT NULL, created_at TEXT NOT NULL)`
- `login_attempts(id INTEGER PK, subject TEXT NOT NULL, kind TEXT NOT NULL, ts TEXT NOT NULL)` — `subject` stores the **normalized** username (`strip().lower()`) or the client IP for register throttling.
- `routes(id INTEGER PK, code TEXT UNIQUE NOT NULL, name TEXT NOT NULL, created_by INTEGER, created_at TEXT NOT NULL)`
- `locations(id INTEGER PK, kind TEXT NOT NULL CHECK(kind IN('farm','yard','plant')), name TEXT NOT NULL, address TEXT, lat REAL, lon REAL, maps_link TEXT, coords_source TEXT CHECK(coords_source IN('pin','osm_approx') OR coords_source IS NULL), created_at TEXT NOT NULL, updated_at TEXT NOT NULL)`
- `stops(id INTEGER PK, route_id INTEGER NOT NULL REFERENCES routes(id), seq INTEGER NOT NULL, kind TEXT NOT NULL CHECK(kind IN('yard','pickup','delivery')), location_id INTEGER NOT NULL REFERENCES locations(id), approach TEXT CHECK(approach IN('pull-in','back-in','drive-through') OR approach IS NULL), directions_text TEXT, notes TEXT, updated_at TEXT NOT NULL, deleted INTEGER NOT NULL DEFAULT 0)`
- `photos(id INTEGER PK, stop_id INTEGER NOT NULL REFERENCES stops(id), uploaded_by INTEGER NOT NULL REFERENCES users(id), path TEXT NOT NULL, thumb_path TEXT, caption TEXT, client_uuid TEXT NOT NULL, created_at TEXT NOT NULL, deleted INTEGER NOT NULL DEFAULT 0)`
  - plus `CREATE UNIQUE INDEX IF NOT EXISTS ux_photos_client_uuid_active ON photos(client_uuid) WHERE deleted=0` — the partial index lets a retry after a soft-delete insert fresh, while active-row uniqueness still blocks duplicates.
- `audit_log(id INTEGER PK, table_name TEXT NOT NULL, row_id INTEGER NOT NULL, field TEXT NOT NULL, old_value TEXT, new_value TEXT, actor TEXT NOT NULL, ts TEXT NOT NULL)`
- `meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)`

**Steps:**
- [x] **Step 1: Verify repo state — do not re-init.** The repo is already initialized on branch `server-v1` and `.gitignore` already contains `.venv/ __pycache__/ *.pyc server/data/ FIRST-LOGINS.txt .pytest_cache/ .superpowers/`. Confirm both; recreate nothing.
- [x] **Step 2:** `uv venv server/.venv` then `uv pip install --python server/.venv/Scripts/python.exe fastapi uvicorn httpx python-multipart pillow pytest tzdata`
- [x] **Step 3: Write failing tests** `server/tests/test_db.py`:
  ```python
  def test_connect_creates_schema_idempotent(tmp_path): # connect twice; second call no error;
      # table assertion MUST filter: SELECT name FROM sqlite_master
      #   WHERE type='table' AND name NOT LIKE 'sqlite_%'   (autoindexes/sqlite_% rows would trip a raw count)
      # expect exactly the 9 app tables
  def test_lat_lon_nullable(tmp_path):                  # location with lat=None lon=None inserts fine
  def test_fk_enforced(tmp_path):                       # stop with bogus route_id raises IntegrityError
  def test_stop_kind_check(tmp_path):                   # kind='sideways' raises IntegrityError
  def test_approach_check(tmp_path):                    # approach='sideways' raises; 'pull-in'/'back-in'/NULL fine
  def test_coords_source_check(tmp_path):               # coords_source='gps' raises; 'pin'/'osm_approx'/NULL fine
  def test_photo_client_uuid_unique(tmp_path):          # two ACTIVE photos same client_uuid -> IntegrityError
  def test_schema_version_recorded(tmp_path):           # meta row schema_version == db.SCHEMA_VERSION
  ```
- [x] **Step 4:** Run tests → FAIL (no module `app.db`).
- [x] **Step 5:** Implement `db.py` with `connect()` + the exact schema above (including the partial unique index and the `schema_version` meta row).
- [x] **Step 6:** Run tests → PASS.
- [x] **Step 7: Implement `manage.py`** (`init-db`, `signup-code show|rotate`). **`conftest.py` — fixture-by-fixture contract (later tasks MUST use these exact fixtures; never invent parallel ones):**
  - Task 1 owns: session-scoped env setup — `ROUTE_GUIDE_MIRROR=off` and `ROUTE_GUIDE_PHOTOS` → a tmp dir, set **before importing `app`**; fixtures `db_path` (tmp file path) and `conn` (opens `db.connect(db_path)`, yields, closes).
  - Task 2 adds: `client` (TestClient over `create_app(db_path)` with `signup_code` pre-inserted into `meta`), `admin` and `driver` (user rows + tokens via `auth.create_session(conn, user_id)`, each returning `{id, username, token, role}`).
  - Task 5 adds: `stop` — a **factory** fixture creating route → location → stop through the API as admin and returning `{route_id, location_id, stop_id}`, so `client, admin, stop` compose.
- [x] **Step 8: Commit** — `git add -A && git commit -m "feat: schema, db helper, signup-code CLI"`

---

### Task 2: Auth — register gate, login, sessions, throttle, roles

**Files:**
- Create: `server/app/auth.py`, `server/app/main.py`, `server/tests/test_auth.py`
- Modify: `server/app/manage.py` (add `create-admin <username> <display_name>` and `print-session <username>`), `server/tests/conftest.py` (add `client`, `admin`, `driver` fixtures per the Task 1 Step 7 contract)

**Interfaces:**
- Consumes: `db.connect`
- Produces:
  - `auth.hash_password(password: str) -> tuple[bytes, bytes, int, int, int]` (hash, salt, n, r, p)
  - `auth.verify_password(password: str, user_row) -> bool`
  - `auth.create_session(conn, user_id: int) -> str` (returns raw token; stores sha256; 30-day expiry) — used by manage.py, importer, and login
  - `auth.current_user(conn, token, now=None) -> row|None` — **takes `conn`** so the 15-day sliding-expiry UPDATE is implementable; performs the refresh when token age > 15 days
  - `auth.client_ip(request) -> str` — `CF-Connecting-IP` → last `X-Forwarded-For` hop → `request.client.host` (trust rationale in Global Constraints)
  - FastAPI deps `require_user`, `require_admin` (raise 401/403), built on a `get_conn` dependency per the Global Constraints connection rule
  - `main.create_app(db_path: str) -> FastAPI` (app factory; tests build on it)
  - **`main.py` ends with a module-level app** so `uvicorn app.main:app` (Task 7) works:
    `app = create_app(os.environ.get("ROUTE_GUIDE_DB", str(HERE / "data" / "route-guide.db")))`
  - `GET /api/health` → `{"ok": true, "mirror": <null until Task 7>, "mirror_age_s": <null>}` — `mirror` is the enum shape from Global Constraints, never raw state
- Throttle behavior: login failures counted per **normalized** username; register attempts per client IP; on **successful login, delete all prior failure rows for that subject** (four old failures + one typo must not lock a legitimate user out); expired sessions are pruned opportunistically on login and register.

**Endpoints:**
- `POST /api/register {username, password, display_name, signup_code}` → 201 `{user:{id,username,display_name,role}}` | 400 `{error:"bad_signup_code"|"missing_fields"}` | 409 duplicate | 429 throttle. New users get `role='driver'`.
- `POST /api/login {username, password}` → 200 `{token, user:{id,username,display_name,role}}` | 401 | 429
- `POST /api/logout` (bearer) → 200 (deletes session row)
- `GET /api/me` (bearer) → `{id,username,display_name,role}`

**Steps:**
- [x] **Step 1: Write failing tests** `server/tests/test_auth.py`:
  ```python
  def test_register_requires_signup_code(client):        # no/wrong code -> 400 bad_signup_code
  def test_register_creates_driver(client, admin):       # with code -> 201, role=='driver'
  def test_register_duplicate_username_409(client, admin):
  def test_login_success_returns_token(client, admin):   # 200, token usable on /api/me
  def test_login_wrong_password_401(client, admin):
  def test_login_throttle_after_5_failures(client, admin): # 6th -> 429
  def test_throttle_case_insensitive(client, admin):     # failures as 'derek'/'Derek'/'dEREK' share ONE bucket -> 429 sooner
  def test_register_throttle_keyed_on_cf_header(client): # different CF-Connecting-IP -> separate register buckets
  def test_login_clears_prior_failures(client, admin):   # 4 failures then success then 1 failure -> no 429
  def test_logout_revokes_token(client, admin):          # /api/me with old token -> 401
  def test_expired_session_rejected(client, admin):      # backdate expires_at -> 401
  def test_driver_gets_403_on_admin_endpoint(client):    # driver token -> POST /api/routes 403
  def test_health_open(client):                          # /api/health 200 no auth
  def test_module_app_builds():                          # import app.main; module-level `app` is a FastAPI instance (uvicorn app.main:app must work)
  ```
- [x] **Step 2:** Run → FAIL.
- [x] **Step 3:** Implement `auth.py` (scrypt per Global Constraints; normalized-subject throttle: delete rows older than 15 min, count, block at ≥5) and `main.py` (factory + routers + health + module-level `app`). Add the `client`/`admin`/`driver` conftest fixtures exactly per the Task 1 Step 7 contract.
- [x] **Step 4:** Extend `manage.py`: `create-admin` (interactive password once; writes temp password file `FIRST-LOGINS.txt` per FuelLog pattern, gitignored), `print-session <username>` (mints via `auth.create_session`, prints token).
- [x] **Step 5:** Run tests → PASS. **Step 6: Commit** — `feat: auth, sessions, throttle, roles, admin CLI`

---

### Task 3: Routes / locations / stops CRUD, audit, sync payload

**Files:**
- Create: `server/app/logic.py`, `server/tests/test_routes_stops.py`
- Modify: `server/app/main.py` (add routers)

**Interfaces:**
- Consumes: `db.connect`, auth deps, Task 2 endpoints
- Produces:
  - `logic.audit(conn, table_name, row_id, field, old, new, actor)`
  - `logic.route_full(conn, code: str) -> dict` — stops ordered **yard → pickups(seq ASC, id ASC) → delivery**, **deleted rows excluded**, each stop joined with its location fields **and its active photos**. Exact JSON shape (the client plan codes against these names — do not improvise):
    ```json
    {"route": {"id": 0, "code": "601-13", "name": "..."},
     "locations": [{"id": 0, "kind": "farm", "name": "...", "address": null,
                    "lat": null, "lon": null, "maps_link": null, "coords_source": null,
                    "created_at": "...", "updated_at": "..."}],
     "stops": [{"id": 0, "seq": 0, "kind": "pickup", "location_id": 0,
                "approach": "pull-in", "directions_text": null, "notes": null, "updated_at": "...",
                "photos": [{"id": 0, "caption": null, "client_uuid": "...", "thumb_path": "...", "created_at": "..."}]}]}
    ```
    Unknown route code → **404** (this is also the importer's "have I imported yet?" probe).
  - `logic.sync_payload(conn, user_row) -> dict` — full snapshot **including tombstones** (deleted stops carry `deleted:1` and `updated_at`; deleted photos carry `deleted:1` only — the locked photo element has no `updated_at` and v1's `photos` table has no such column, so a merge-only client learns photo deletes from the `deleted:1` rows; "exclude deleted" + "never delete-then-reinsert" is jointly broken without them). Exact shape:
    ```json
    {"me": {"id": 0, "username": "...", "display_name": null, "role": "driver"},
     "routes": [{"id": 0, "code": "...", "name": "...", "created_at": "..."}],
     "locations": [ "...same element shape as route_full.locations..." ],
     "stops": [{"id": 0, "route_id": 0, "seq": 0, "kind": "...", "location_id": 0,
                "approach": null, "directions_text": null, "notes": null,
                "updated_at": "...", "deleted": 0}],
     "photos": [{"id": 0, "stop_id": 0, "uploaded_by": 0, "thumb_path": null, "caption": null,
                 "client_uuid": "...", "created_at": "...", "deleted": 0}]}
    ```
  - Endpoints and authority:
    - `POST /api/routes {code,name}` → 201 `{route}` — **admin**
    - `GET /api/routes` → `[{id,code,name}]` (any authenticated)
    - `POST /api/locations {kind,name,address?,lat?,lon?,maps_link?,coords_source?}` → 201 `{location}` (kind validated farm|yard|plant; coords_source validated pin|osm_approx|null) — **admin**
    - `POST /api/stops {route_id,seq,kind,location_id,directions_text?,notes?,approach?}` → 201 `{stop}` — **admin**; **validates `location.kind` against `stop.kind`** (yard↔yard, pickup↔farm, delivery↔plant) → 400 on mismatch (the shared-yard/plant design rests on this invariant)
    - `PATCH /api/stops/<id> {...}` → 200 + audit rows per changed field — `directions_text`/`notes`: **any authenticated user** (audit actor = requester's username); `seq`/`kind`/`location_id`/`approach`: **admin** (403 for drivers; the admin check runs before validation, and `approach` must be `pull-in|back-in|drive-through|NULL` — controller ruling 2026-12-09: safety-critical structured metadata, admin-curated + audited, drivers use notes)
    - `DELETE /api/stops/<id>` → 200 soft-delete (`deleted=1`) — **admin**
    - `GET /api/routes/<code>/full` → `logic.route_full` (any authenticated; 404 unknown code)
    - `GET /api/sync` → `logic.sync_payload` (any authenticated; `me` block reflects **current** role — skill rule: role refreshes on every sync)

**Steps:**
- [x] **Step 1: Write failing tests** `server/tests/test_routes_stops.py`:
  ```python
  def test_admin_only_creates(client, driver):            # driver POST /api/routes -> 403
  def test_driver_can_patch_directions(client, driver):   # driver PATCH directions_text -> 200; audit_log.actor == driver username
  def test_driver_cannot_patch_seq(client, driver):       # driver PATCH seq -> 403
  def test_create_route_location_stop_201(client, admin):
  def test_stop_kind_location_mismatch_400(client, admin): # yard stop on farm location -> 400
  def test_route_full_ordering(client, admin):           # yard seq0 + pickup seq2 + pickup seq1 + delivery -> payload order [yard, seq1, seq2, delivery]
  def test_route_full_excludes_deleted(client, admin):
  def test_route_full_unknown_code_404(client, admin):
  def test_route_full_lists_photos(client, admin):      # create the stop INLINE via client+admin (the `stop` factory fixture only arrives in Task 5); attach a photo -> it appears in the /full stop element
  def test_sync_includes_tombstones(client, admin):     # create the stop inline; soft-delete it -> /api/sync contains it with deleted==1
  def test_patch_writes_audit(client, admin):            # PATCH directions_text -> audit_log row old/new/actor
  def test_sync_includes_me_with_current_role(client, admin): # promote user in DB -> next /api/sync me.role=='admin'
  def test_location_accepts_null_coords(client, admin):  # yard without lat/lon -> 201, payload has lat null
  ```
- [x] **Step 2:** Run → FAIL.
- [x] **Step 3:** Implement `logic.py` + endpoints. Ordering SQL: `ORDER BY CASE kind WHEN 'yard' THEN 0 WHEN 'delivery' THEN 2 ELSE 1 END, seq ASC, id ASC`.
- [x] **Step 4:** Run tests → PASS. **Step 5: Commit** — `feat: routes/locations/stops CRUD, audit, sync payload`

---

### Task 4: Google Maps link resolver

**Files:**
- Create: `server/app/geo.py`, `server/tests/test_resolver.py`, `server/tests/fixtures_recorded_urls.py`
- Modify: `server/app/main.py`

**Interfaces:**
- Consumes: `httpx`, Task 2 auth
- Produces:
  - `geo.check_url_allowed(url: str) -> str|None` — returns `None` when allowed, else a short reject reason. Rules (SSRF guard — this endpoint will sit behind a public tunnel; without it the server is a LAN port-scanner): scheme must be `http`/`https`; **no userinfo** (`urlsplit().username/password` → reject); port must be 80/443/None; hostname must **equal or end with `.`+** one of `{maps.app.goo.gl, goo.gl, google.com, maps.google.com, www.google.com}` — label-boundary match, **never substring `in`** (so `evil-google.com` and `maps.app.goo.gl.evil.tld` are rejected).
  - `geo.resolve_maps_link(url: str, fetch) -> dict` where `fetch(final_target: str, timeout: float) -> tuple[str, int]` is **injectable for tests**. The default impl `_httpx_fetch` **walks redirects manually** (`follow_redirects=False`, max 5 hops): check the URL with `check_url_allowed` before **every hop** (not just the first — a `maps.app.goo.gl`-looking host can 302 to `192.168.50.28`), resolve relative `Location` values against the current URL first, re-run the check on each hop; a violation aborts as `kind:"error"`. Browser UA header; timeout 15 s per hop.
  - Return shape: `{"kind": "pin"|"place"|"error", "lat": float|None, "lon": float|None, "address": str|None, "place_name": str|None, "reason": str|None}`
  - Parsing rules (locked from live 2026-12-09 resolutions):
    - effective URL contains `q=<lat>,<lon>` or `ll=<lat>,<lon>` — **both values must parse as floats** (so `q=Shuler+Dairy+Farms,+Baroda` is not a pin) → **pin** (coords parsed; 6+ decimals preserved).
    - effective URL contains `/maps/place/<slug>` → **place**: address = slug with `+`→space. The first comma-separated segment becomes `place_name` **only when it does not start with a digit** (`^\d` ⇒ address-only — `7081 1b Rd` is an address, `Shuler Dairy Farms` is a name); then address = remainder.
    - effective URL contains `/maps/dir/` → take the **last coordinate pair in the path segment between `/dir/` and `/data=`, DROPPING any path component that starts with `@`** (the viewport) — NOT the last pair in the whole URL, which would pick up the `@lat,lon,15z` viewport that usually follows. *(Controller ruling after the Task 4 review: real Google dir URLs place `@lat,lon,15z` INSIDE that `/dir/…/data=` window, so the literal "between /dir/ and /data=" rule would return the viewport itself; dropping `@`-components preserves the locked intent — destination, never viewport — and stays correct when the viewport trails `/data=`. Test `test_dir_link_takes_destination` covers the realistic layout.)*
    - any exception / non-200 / none of the above / allowlist violation → `{"kind":"error","reason":<short>}`. **Never raise.**
  - Downstream mapping (used by Task 6 and any admin UI): `place_name → locations.name`, `address → locations.address`; importer-created and resolver-created locations must normalize names the same way — dedupe on **address only when address is non-empty**, else on name (see Task 6 idempotency).
  - `POST /api/resolve-link {url}` (**admin**) → the resolver dict (always 200; failures carry `kind:"error"`).

**Steps:**
- [x] **Step 1:** Write `server/tests/fixtures_recorded_urls.py` with today's four real cases. Fixture values are the final URLs the resolver saw live on 2026-12-09 (g_ep/skid tracking blobs trimmed — the parser must ignore them; structural parts verbatim):
  - **pin** (Powerline Jr.): `https://www.google.com/maps?q=41.473762,-85.909933&entry=gps&shorturl=1` → expect lat 41.473762, lon -85.909933
  - **place** (Nor-Bert): `https://www.google.com/maps/place/7081+1b+Rd,+Bremen,+IN+46506/data=!4m2!3m1!1s0x8816b38c9fd6398d:0x22d0f4f8b1b9306c!18m1!1e1` → expect address `7081 1b Rd, Bremen, IN 46506` and **no place_name** (first segment starts with a digit)
  - **place w/ name** (Shuler): `https://www.google.com/maps/place/Shuler+Dairy+Farms,+10823+Date+Rd,+Baroda,+MI+49101/data=!4m2!3m1!1s0x8810dec1c01007dd:0x58baede5280e0325!18m1!1e1` → expect place_name `Shuler Dairy Farms`, address `10823 Date Rd, Baroda, MI 49101`
  - **place w/ dash name** (Greenville plant): `https://www.google.com/maps/place/Foremost+Farms+USA+-+Greenville+Dairy+Campus,+Greenville,+MI+48838/data=!4m2!3m1!1s0x88188d03e70cac33:0x6dce53fb085576b!18m1!1e1` → expect place_name `Foremost Farms USA - Greenville Dairy Campus`
- [x] **Step 2: Write failing tests** `server/tests/test_resolver.py`:
  ```python
  def test_pin_parses_coords():            # fake fetch returns Powerline final URL -> kind=pin, lat/lon match
  def test_place_parses_address():         # Nor-Bert -> address matches exactly, place_name is None
  def test_place_splits_name_and_address():# Shuler -> place_name + address both correct
  def test_plant_name_with_dash():         # Greenville -> place_name exact incl. ' - '
  def test_dir_link_takes_destination():   # synthetic /maps/dir/A/B URL WITH a trailing @lat,lon,15z viewport -> coords of B, not the viewport
  def test_ll_q_requires_numeric_pairs():  # q=Shuler+Dairy+Farms,+Baroda -> NOT a pin (error or place, never fabricated coords)
  def test_network_error_returns_error():  # fetch raises -> kind=error, no exception escapes
  def test_consent_page_returns_error():   # fetch returns consent URL + 200 -> kind=error
  def test_localhost_url_rejected():       # check_url_allowed('http://127.0.0.1:9125/api/sync') -> reject reason; resolve never fetches it
  def test_redirect_to_lan_host_rejected():# fake fetch chain: allowed host 302s to http://192.168.50.28:5432/ -> kind=error, second hop never fetched
  def test_substring_host_rejected():      # 'https://maps.app.goo.gl.evil.tld/' and 'https://evil-google.com/' -> reject
  ```
- [x] **Step 3:** Run → FAIL.
- [x] **Step 4:** Implement `geo.py` + `POST /api/resolve-link`.
- [x] **Step 5:** Run → PASS. **Step 6: Commit** — `feat: maps link resolver (pin/place/dir/error) with SSRF guard`

---

### Task 5: Photo upload, thumbnails, idempotency

**Files:**
- Create: `server/app/photos.py`, `server/tests/test_photos.py`
- Modify: `server/app/logic.py` or new router file; `server/app/main.py`; `server/tests/conftest.py` (add the `stop` factory fixture per the Task 1 Step 7 contract)

**Interfaces:**
- Consumes: `db.connect`, auth deps, `ROUTE_GUIDE_PHOTOS` env (storage root; default `server/data/photos`)
- Produces:
  - `photos.save_photo(conn, stop_id: int, user_id: int, data: bytes, caption: str|None, client_uuid: str) -> dict`:
    - **Size/pixel guards (order matters):** the endpoint rejects on `Content-Length` > 10 MB **before parsing multipart**, and the handler reads the upload in chunks with a running cap (defense when the header is missing/lying). After `Image.open`: `img.size[0]*img.size[1] > MAX_PIXELS (40_000_000)` → 413 (decompression bomb — a byte cap says nothing about pixels).
    - validates image (Pillow `Image.open` + verify; 415 on failure); **`ImageOps.exif_transpose(img)` before `convert("RGB")`** (phone Orientation tags); q85 JPEG re-encode stored as the "original" — **EXIF deliberately stripped** (farm-location GPS privacy); this is a server re-encode, not the raw bytes — say so in the README.
    - stores `photos/<stop_id>/<uuid4>.jpg` + `<uuid4>.thumb.jpg` (max dimension 400, q80). Filenames are always server-generated `uuid4` — never client-supplied.
    - **idempotency (M8 rules):** on `client_uuid` hit among **active** rows (the partial unique index): if `stop_id` AND `uploaded_by` match the request → return the existing row, no write; if they **mismatch** → **409** (a replayed uuid from another driver must not silently return someone else's photo). A hit on a soft-deleted row is excluded by the partial index, so a fresh insert succeeds.
  - `GET /api/photos/<id>` → original bytes; `GET /api/photos/<id>/thumb` → thumbnail. **Both require the bearer token** (client contract: `fetch()` with header → `blob:` URL for `<img>`; never token-in-query). ETag from sha256, `Cache-Control: private, max-age=31536000, immutable` — content never changes for an id. **Path containment before every open:** `Path(root, rel).resolve().is_relative_to(Path(root).resolve())` → reject otherwise.
  - `POST /api/stops/<id>/photos` multipart (`file`, `caption?`, `client_uuid`) — **any authenticated user** (design: all drivers upload; spec Goal 2); 404 unknown stop.
  - `DELETE /api/photos/<id>` — uploader or admin; soft-delete.

**Steps:**
- [x] **Step 1: Write failing tests** `server/tests/test_photos.py`:
  ```python
  def test_upload_png_creates_original_and_thumb(client, admin, stop):  # thumb max dim <= 400
  def test_same_client_uuid_is_idempotent(client, admin, stop):         # second upload same uuid -> same photo id, photos table count 1
  def test_uuid_replay_other_stop_409(client, driver, admin, stop):     # same uuid, different stop_id -> 409 (not a silent swap)
  def test_oversize_rejected_413(client, admin, stop):                  # 11 MB bytes -> 413
  def test_pixel_cap_rejected_413(client, admin, stop):                 # e.g. 8000x8000 valid PNG (64 MP) -> 413
  def test_non_image_rejected_415(client, admin, stop):                 # text/plain -> 415
  def test_cmyk_jpeg_converts(client, admin, stop):                     # CMYK jpeg -> 201, thumb exists
  def test_exif_orientation_applied(client, admin, stop):               # JPEG with Orientation=6 -> stored thumb dimensions transposed (not sideways)
  def test_photo_get_requires_bearer(client, admin, stop):              # GET /api/photos/<id> without token -> 401
  def test_path_containment_rejects_traversal(client, admin, stop):     # resolve helper rejects '../outside.jpg' style rel paths
  def test_driver_cannot_delete_others_photo(client, driver, admin, stop): # 403; admin -> 200
  ```
- [x] **Step 2:** Run → FAIL.
- [x] **Step 3:** Implement `photos.py` + endpoints (including the `stop` factory conftest fixture).
- [x] **Step 4:** Run → PASS. **Step 5: Commit** — `feat: photo pipeline with thumbnails, orientation fix, and uuid idempotency`

---

### Task 6: Seed import (601-13) through the API

**Files:**
- Create: `server/app/importer.py`, `scripts/import_seed.py`, `server/tests/test_importer.py`

**Interfaces:**
- Consumes: Task 2 `auth.create_session`, Task 3 endpoints, **`seed/stops.csv`** — the in-repo canonical copy (the spec's old `D:\AISHIT\staging\route-guide\stops.csv` path is stale; do not hunt for the staging copy).
  The CSV was **repaired and extended on 2026-12-09**: three rows previously had unquoted commas in `notes` that silently split columns under `csv.DictReader`, and a 12th column **`coords_source`** was added (`pin` | `osm_approx` | empty). Columns are now: `seq,route,kind,name,address,lat,lon,maps_link,county,approach,notes,coords_source` — **all twelve are mapped; nothing is dropped** (the earlier draft mapped 7 of 11 and lost `maps_link` + `notes`, which would have left the "Open in Google Maps" feature empty for the whole route).
- Produces:
  - `importer.run(base_url: str, token: str, csv_path: str, dry_run: bool) -> dict` — **HTTP API only, never direct DB writes**; returns `{"created_locations": n, "created_stops": n, "created_route": bool, "skipped": [...]}`
  - Mapping (complete):
    - location: `kind` (CSV yard→yard, pickup→farm, delivery→plant), `name`, `address`, `lat`, `lon`, `maps_link`, `coords_source` (empty→NULL).
    - stop: `seq` **taken from the CSV for every row** (yard=0, delivery=0 — kind-driven ordering + id tiebreaker make the duplicate seq harmless), `kind` from CSV, `approach` (empty→NULL; values are exactly `pull-in`/`back-in`), `notes` composed as `"[county: <county>] " + <csv notes>` with empty parts omitted (approach is a **column** now, not a notes prefix — it survives driver notes edits).
    - **Normalization rule (locked):** an empty CSV field becomes **NULL** for `address`, `lat`, `lon`, `maps_link`, `notes`, `approach`. `lat`/`lon`: empty → NULL, **never 0.0** (a lenient float cast would fabricate a position in the Gulf of Guinea); non-numeric non-empty → the row is reported in `skipped` with a reason, not guessed.
  - Idempotency (one operational rule — no hash columns, no `client_uuid` for stops): `GET /api/routes/<code>/full`; **404 ⇒ create** route + all locations + stops; **200 ⇒ skip** any stop whose `(kind, location name)` is already present and any location whose `(name, address)` appears in the payload (address compared casefolded + whitespace-collapsed; when address is empty, dedupe on name only — matches the resolver's name-normalization rule from Task 4).
  - `--dry-run` prints, per row, the planned action **plus the composed `notes`, `maps_link`, and `coords_source`** so a human eyeballs them before commit.
  - CLI: `scripts/import_seed.py --csv seed/stops.csv --base-url http://127.0.0.1:9125 [--dry-run]`; token from **`ROUTE_GUIDE_TOKEN` env var or `--token-stdin`** (preferred — a bare `--token <t>` lands in shell history; if the flag is used anyway, the README warns about it). Token acquisition: `manage.py print-session derek` (admin) — documented in README.

**Steps:**
- [x] **Step 1: Write failing tests** `server/tests/test_importer.py` (TestClient + tmp DB, importer posts through the real app):
  ```python
  def test_dry_run_writes_nothing(client, admin):        # run(dry_run=True) -> counts 0, DB tables empty
  def test_commit_creates_route_locations_stops(client, admin): # 1 route, 9 locations, 9 stops; yard first in /full
  def test_commit_is_idempotent(client, admin):          # run twice -> second run creates 0; counts unchanged
  def test_null_coords_rows_import(client, admin):       # yard/Conrad/Shuler rows land with lat NULL, address set
  def test_seed_rows_keep_maps_link(client, admin):      # ALL 9 rows have non-empty maps_link; the three NULL-coord rows have address AND maps_link set, lat IS NULL
  def test_empty_address_stored_null(client, admin):     # Powerline/Grabowski/Al Hay/Foltz address is NULL, not ''
  def test_delivery_ordered_last_despite_seq_0(client, admin): # delivery (seq 0) sorts after all pickups
  def test_coords_source_mapped(client, admin):          # Nor-Bert + Greenville = 'osm_approx'; Powerline/Grabowski/Al Hay/Foltz = 'pin'; yard/Conrad/Shuler = NULL
  def test_approach_column_mapped(client, admin):        # 4x 'pull-in', 3x 'back-in', yard/delivery NULL
  ```
- [x] **Step 2:** Run → FAIL.
- [x] **Step 3:** Implement `importer.py` + CLI wrapper.
- [x] **Step 4:** Run → PASS.
- [x] **Step 5: Real seed run** — start server locally, `print-session` admin, `--dry-run` (expect 1 route + 9 locations + 9 stops planned; eyeball composed notes + maps_link + coords_source per row), then commit, then `GET /api/routes/601-13/full` and eyeball: yard → Powerline Jr., Grabowski, Nor-Bert, Conrad, Al Hay, Foltz, Shuler → delivery; spot-check Nor-Bert/Greenville carry `coords_source:"osm_approx"`. **Step 6: Commit** — `feat: seed importer; 601-13 loaded`

---

### Task 7: Windows service + NAS mirror

**Files:**
- Create: `server/app/nas_mirror.py`, `server/tests/test_nas_mirror.py`, `C:\Users\Derek\bin\route-guide.cmd`, `C:\Users\Derek\bin\route-guide.vbs`, `scripts/install-schtasks.ps1`, Startup shortcut `route-guide.lnk`
- Modify: `server/app/main.py` (start mirror thread; `/api/health` includes mirror enum; admin `POST /api/backup` forces one)

**Interfaces:**
- Consumes: `db.connect`, meta table, `ROUTE_GUIDE_MIRROR` env (`off` disables; tests always off)
- Produces:
  - `nas_mirror.mirror_now(db_path: str, photos_dir: str, target: str) -> dict` — opens **its own** sqlite connection with `busy_timeout=5000` (a `VACUUM INTO` during a live write must not die with "database is locked" and then silently record failure forever); copies a `VACUUM INTO` snapshot to `<target>/backup/route-guide-<ts>.db` (keep newest 30), copies new/changed files from `photos/` to `<target>/photos/`, writes `<target>/last-mirror.json`; returns `{"ok": bool, "error": str|None}` — **never raises**. **`mapthumbs/` is deliberately NOT mirrored** — it is a regenerable cache, not data; a later rebuild must not look like data loss (say so in `last-mirror.json` and the README).
  - **Sentinel prerequisite (before the mirror thread is enabled):** write + read back + delete a sentinel file under `<target>`; on failure the mirror stays **disabled**, `/api/health` shows `mirror:"error"`, and the task aborts with a clear message — the two-place rule must never silently not exist. (The share was verified writable from PC1 on 2026-12-09; if auth breaks later: bare `net use \\192.168.50.28\AI /persistent:yes`, never `/user:`+`/savecred`.)
  - Debounced background thread (30 s after last write) started by `create_app` unless mirror off; target `\\192.168.50.28\AI\route-guide\`.
  - `/api/health` mirror fields: `mirror` ∈ `ok|stale|error|null` (`stale` = >24 h since last success) + `mirror_age_s` — **enum only**; UNC paths and exception text stay in the server log and `last-mirror.json`, never in the public payload.
  - `POST /api/backup` (admin) → forces `mirror_now`, returns its dict.
- **Mandatory carry-forward from Task 6 (controller ruling — not optional):** `server/app/main.py:23` and `:657` default to `server/app/data/route-guide.db`, while `server/app/manage.py:28` defaults to `server/data/route-guide.db`. Implemented verbatim, the service would serve a **fresh empty DB** while the CLIs (`create-admin`, `print-session`, and the seed import that loaded route 601-13) write the populated one — the live 601-13 route would look gone, and the failure looks like data loss. Task 7 must (a) align `main.py`'s default DB path with `manage.py`'s (`server/data/route-guide.db`), (b) pin `ROUTE_GUIDE_DB` to the **absolute** path of `server/data/route-guide.db` in `route-guide.cmd` — the launcher must not depend on cwd or on a module default, and (c) add a default-agreement test asserting `main`'s default == `manage`'s default. Task 6 pinned `ROUTE_GUIDE_DB` as a stopgap; that workaround is not the fix.
- Service launcher (exact pattern from `selfhosted-app-backend`):
  - `route-guide.cmd`: top line clears `PYTHONPATH`/`PYTHONHOME`/`VIRTUAL_ENV`; sets `ROUTE_GUIDE_DB` to the **absolute** path `D:\AISHIT\hermesworkspace\projects\route-guide\server\data\route-guide.db` (mandatory carry-forward above — never rely on the module default); creates the logs dir; `:loop` → `cd /d D:\AISHIT\hermesworkspace\projects\route-guide\server` → `.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 9125 --forwarded-allow-ips "127.0.0.1" >> "%LOCALAPPDATA%\hermes\logs\route-guide.log" 2>&1` → `timeout /t 5 /nobreak >nul` → `goto loop`. (The earlier draft's `>> log 2>&1` would have written a file literally named `log`.) Note: the restart loop can spin, so the log grows unbounded — acceptable for v1; rotation is phase 2.
  - `route-guide.vbs` runs the .cmd hidden (`wscript`, window 0); Startup-folder `.lnk` → the .vbs. Restart = kill the **cmd** parent, not python.
  - **Startup caveat (honest claim):** the `.lnk` fires only at interactive logon — after a power cut at the lock screen the service (and cloudflared, whose task is also at-logon) stay down until someone logs in. `scripts/install-schtasks.ps1` creates Scheduled Task **`RouteGuide-Server`** (ONSTART, absolute log path so it works for any principal) for start-at-boot; it needs **one elevated run by Derek**: `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install-schtasks.ps1`. The plan does not claim boot-to-public without it.

**Steps:**
- [ ] **Step 1: Write failing tests** `server/tests/test_nas_mirror.py`:
  ```python
  def test_mirror_writes_snapshot_and_manifest(tmp_path):   # fake target dir; mirror_now -> backup/*.db exists, last-mirror.json ok
  def test_mirror_failure_recorded_not_raised(tmp_path):    # unwritable target -> returns ok=False, no exception
  def test_mirror_keeps_30_snapshots(tmp_path):             # 32 runs -> 30 files
  def test_health_mirror_enum(tmp_path, client):            # stale/error states surface as enum strings, no UNC path or exception text in /api/health
  def test_db_defaults_agree():                            # main's default DB path == manage's default (Task 6 carry-forward; absolute, same file)
  ```
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement `nas_mirror.py` + wiring (incl. sentinel prerequisite + health enum). **Step 4:** Run → PASS.
- [ ] **Step 4b (MANDATORY — controller ruling, cannot be skipped):** Align `main.py:23`/`:657`'s default DB path with `manage.py:28` (`server/data/route-guide.db`) and pin `ROUTE_GUIDE_DB` to the **absolute** path of `server/data/route-guide.db` in `route-guide.cmd`; `test_db_defaults_agree` must pass. Why unskippable: implemented verbatim, the service would serve a fresh empty DB while the CLIs write the populated one — the live 601-13 route would look gone, and the failure looks like data loss (discovered in Task 6, worked around there only by pinning the env var).
- [ ] **Step 5:** Install service files: `route-guide.cmd`/`.vbs` + Startup `.lnk`; write `scripts/install-schtasks.ps1` (do **not** run it elevated — that is a Derek step; document it in the README).
- [ ] **Step 6: Verify (Review Focus #5):** launch via .vbs → `curl http://127.0.0.1:9125/api/health` 200 with mirror enum present; `taskkill` the python child → loop revives within ~10 s (health 200 again); trigger `POST /api/backup` → **read back** `\\192.168.50.28\AI\route-guide\backup\` listing on disk (don't trust the log). If `install-schtasks.ps1` exists, verify `schtasks /Query /TN RouteGuide-Server` reports it (created-by-Derek step); document the reboot-without-logon caveat in the README rather than claiming it works. **Step 7: Commit** — `feat: windows service loop + NAS mirror`

---

### Task 8: Cloudflare tunnel hostname + public verification

**Files:**
- Modify: `C:\Users\Derek\.cloudflared\config.yml` (add ingress); README
- No repo code (verification task)

**Interfaces:**
- Consumes: existing tunnel `aishit` (config `C:\Users\Derek\.cloudflared\config.yml`, scheduled task `Cloudflared_Tunnel`), Task 7 service on :9125
- Produces: `https://routes.trihardgaming.com/api/health` → 200 `{"ok":true,...}`

**Steps (follow `cloudflare-tunnel-rig` skill):**
- [ ] **Step 1:** Load `cloudflare-tunnel-rig`; back up `config.yml`.
- [ ] **Step 2:** Add ingress `- hostname: routes.trihardgaming.com / service: http://127.0.0.1:9125` (above any catch-all); ensure the DNS route exists for the hostname per the skill (`cloudflared tunnel route dns` or the config-based flow the skill documents).
- [ ] **Step 3:** Restart cloudflared by killing its PID (the self-supervising loop respawns it). **Note:** brief WatchParty blip possible — `fuel.` and `party.` share this tunnel config, so after the restart check **both** `party.trihardgaming.com/api/health` and the fuel-log health endpoint, expect 200 on each — not just WatchParty.
- [ ] **Step 4: Verify public path:** `curl -s https://routes.trihardgaming.com/api/health` → `{"ok":true}`; register a throwaway driver via the public URL; `GET /api/sync` with its token → 200 with `me` block. **v1 has no user-delete endpoint — do not claim a soft-delete here:** leave the throwaway as the first driver account (or dormant) and note it in the README.
- [ ] **Step 5: Note for the README (do not overclaim):** `https://routes.trihardgaming.com/` serves **nothing** until the PWA plan lands — no static mount exists in v1, so `/` 404s; "health is 200" is not "v1 shipped". Also document: boot-to-public without logon requires the Task 7 scheduled task (cloudflared's own task is at-logon too). README update: service control, mirror path + enum semantics, seed run, hostname, throwaway account. **Commit** — `docs: readme + tunnel deploy notes`

---

### Task 9: Location map thumbnails (server-side, OSM tiles)

> Independent of Tasks 6–8 — runnable any time after Task 3. This is the server half of the spec's "saved static map thumbnail" offline layer; the client plan will cache these bytes with the route download.

**Files:**
- Create: `server/app/mapthumb.py`, `server/tests/test_mapthumb.py`
- Modify: `server/app/main.py`; storage root `server/data/mapthumbs/` (env `ROUTE_GUIDE_MAPTHUMBS`, tests → tmp)

**Interfaces:**
- Consumes: Pillow, httpx, `db.connect`
- Produces:
  - `mapthumb.render_or_load(conn, location_id: int, fetch_tile) -> bytes` — `fetch_tile(z: int, x: int, y: int) -> bytes` is **injectable** (tests mock it; default fetches `https://tile.openstreetmap.org/{z}/{x}/{y}.png` with a descriptive UA, per OSM tile usage policy: modest on-demand use + attribution, no bulk download). Renders a 2×2 tile mosaic at zoom 15 centered on the location's lat/lon → 512×512 JPEG with "© OpenStreetMap contributors" baked in; caches to `mapthumbs/<location_id>.jpg`, regenerating only if missing or the stored coords-hash changed (sidecar `.meta` JSON next to the jpg). Not mirrored (regenerable — see Task 7).
  - **lat/lon NULL → placeholder card** (Pillow-drawn: location name + address on gray, same dimensions, no tile fetch). This is the yard/Conrad/Shuler case — never fabricate coords.
  - **`coords_source='osm_approx'` → approx card** (I10): at z15 a 2×2 mosaic spans ~1.8 km, so a town-level pin presented as the campus would send a relief driver to the wrong gate. Render the tile mosaic **plus a Pillow-drawn "approx — verify on site" band**, so the approximation is visible everywhere the thumbnail appears. Only `pin`-sourced coords render as a clean image.
  - `GET /api/locations/<id>/map-thumb` (any authenticated user) → image bytes, `Cache-Control: private, max-age=604800`

**Steps:**
- [ ] **Step 1: Write failing tests** `server/tests/test_mapthumb.py`:
  ```python
  def test_render_mocks_tiles_to_jpeg():        # fake fetch_tile -> 4 solid 256px PNGs -> 512x512 JPEG on disk
  def test_null_coords_placeholder():           # location w/o coords -> placeholder bytes, fetch_tile never called
  def test_osm_approx_gets_annotation():        # coords_source='osm_approx' -> output bytes differ from pin render (annotation band present; e.g. pixel-compare vs pin render of same coords)
  def test_cache_hit_skips_fetch():             # second render_or_load -> fetch_tile call count stays 0
  def test_coords_change_regenerates():         # update location lat -> next call re-fetches
  ```
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement `mapthumb.py` + endpoint.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5: Commit** — `feat: OSM map thumbnails with placeholder, approx annotation + cache`

---

## Out of scope for this plan (deliberately)

- **PWA client** (UI, offline IndexedDB/Cache API, service worker, camera capture, blob:-URL photo loading) — separate plan written once the server is live and its payload shapes are proven against real data.
- NAS Postgres promotion (data-layer swap; schema is SQLite-shaped on purpose; `meta.schema_version` is the version contract).
- Stop check-off/progress, search, photo annotations, embedded maps — phase 2 per spec.
- Timeline-data ingestion (Derek's Google Takeout export) — enrichment when the file arrives.
- Log rotation for the service loop; boot-to-public hardening of cloudflared itself.

---

## Review-fix changelog (2026-12-09, plan-review-report.md → this revision)

| Finding | Where it landed |
|---|---|
| **C1** SSRF in resolve-link | Task 4: `check_url_allowed` allowlist (label-boundary, no userinfo, ports 80/443) + manual redirect walk re-checked every hop; tests `test_localhost_url_rejected`, `test_redirect_to_lan_host_rejected`, `test_substring_host_rejected` |
| **C2** drivers can't contribute directions | Global Constraints (field-level authority) + Task 3: PATCH `directions_text`/`notes` = `require_user` with contributor audit actor; structural fields admin; tests `test_driver_can_patch_directions`, `test_driver_cannot_patch_seq` |
| **C3** NAS creds assumed + silent mirror failure | Global Constraints + Task 7: verified-writable note (sentinel-tested 2026-12-09), sentinel prerequisite step, health enum `ok/stale/error` + `mirror_age_s`, `test_health_mirror_enum`; AGENTS.md claim no longer cited as fact |
| **C4** seed mapping drops maps_link + notes | Task 6: all 12 columns mapped; dry-run prints composed notes/maps_link/coords_source; `test_seed_rows_keep_maps_link`. **Data fix:** CSV re-quoted (3 rows had unquoted commas silently splitting columns) + `coords_source` column added |
| **I1** no module-level app / unspecified fixtures | Task 2: `app = create_app(...)` at module scope + `test_module_app_builds`; Task 1 Step 7: conftest fixture-by-fixture contract (`db_path`, `conn` → Task 2 adds `client`/`admin`/`driver` → Task 5 adds `stop` factory) |
| **I2** conn lifecycle undefined | Global Constraints: `get_conn` per-request rule (check_same_thread=False, busy_timeout=5000, FK on, close in finally); `auth.current_user(conn, token, now)`; `mirror_now` own connection |
| **I3** throttle casing + IP source | Global Constraints + Task 2: normalized subject; CF-Connecting-IP → XFF → client.host chain with trust rationale; `test_throttle_case_insensitive`, `test_register_throttle_keyed_on_cf_header` |
| **I4** approach squashed into notes | Task 1 schema: `stops.approach` column (CHECK pull-in/back-in/drive-through/NULL); Task 3 + Task 6 carry it; `test_approach_column_mapped` |
| **I5** no tombstones / no photo listing | Task 3: sync includes tombstones (`deleted`, `updated_at`), route_full includes per-stop `photos`, exact JSON field sets locked; `test_sync_includes_tombstones`, `test_route_full_lists_photos` |
| **I6** contradictory idempotency keys | Task 6: sha1 sentence deleted; operational rule via `GET /full` 404/200; Task 3 pins `test_route_full_unknown_code_404` |
| **I7** delivery seq + empty-string→NULL | Task 6: seq from CSV for all rows; empty→NULL normalization rule; lat/lon never 0.0; Task 3 `, id ASC` tiebreaker; `test_empty_address_stored_null`, `test_delivery_ordered_last_despite_seq_0` |
| **I8** place rule vs Nor-Bert fixture | Task 4: first segment is a name only when it does not start with a digit; fixture expectation corrected (address-only); `place_name → locations.name` mapping note + dedupe-on-address rule |
| **I9** EXIF / size cap order / pixel bomb | Global Constraints + Task 5: Content-Length pre-check + chunked running cap; `exif_transpose` before convert; 40 MP pixel cap → 413; "original" = q85 re-encode, EXIF stripped (GPS privacy), stated plainly; `test_exif_orientation_applied`, `test_pixel_cap_rejected_413` |
| **I10** approximations laundered as pin-drops | `locations.coords_source` (Task 1) + CSV column (data fix) + Task 6 mapping + Task 9 "approx — verify on site" annotation card; `test_coords_source_mapped`, `test_osm_approx_gets_annotation` |
| **I11** startup-folder autostart vs reboot claim | Task 7: honest claim (logon vs boot), `scripts/install-schtasks.ps1` shipped as a Derek elevated step, cloudflared at-logon gap documented; Review Focus #5 rewritten |
| **I12** photo GET auth + containment | Global Constraints + Task 5: bearer required on both GETs, fetch→blob: client contract (no token-in-query), `is_relative_to` containment guard, server-generated filenames only; `test_photo_get_requires_bearer`, `test_path_containment_rejects_traversal` |
| **M1** stale seed path in spec | Task 6 names `seed/stops.csv` canonical; spec line patched 2026-12-09 |
| **M2** Task 1 Step 1 already done | Task 1 Step 1 = verify repo/.gitignore, recreate nothing |
| **M3** `.cmd` writes a file named `log` | Task 7: absolute `%LOCALAPPDATA%\hermes\logs\route-guide.log` redirect + logs dir creation + growth note |
| **M4** location.kind vs stop.kind unvalidated | Task 3: 400 on mismatch + `test_stop_kind_location_mismatch_400` |
| **M5** health leaks raw mirror state | Task 7 + Global Constraints: enum-only public payload |
| **M6** SCHEMA_VERSION unused | Task 1: `meta.schema_version` written by `connect()` + `test_schema_version_recorded` |
| **M7** "delete throwaway" with no endpoint | Task 8 Step 4: leave throwaway as first driver account; no false delete claim |
| **M8** uuid replay across stops/users | Task 1 partial unique index (`WHERE deleted=0`) + Task 5: match check → 409 on mismatch; `test_uuid_replay_other_stop_409` |
| **M9** sqlite_master assertion trips on sqlite_% | Task 1: filtered table query in the test |
| **M10** dir/ll/q parsing loose ends | Task 4: numeric-pair requirement; last pair **between `/dir/` and `/data=`** (viewport ignored); `test_ll_q_requires_numeric_pairs`, revised `test_dir_link_takes_destination` |
| **M11** `/` serves nothing | Task 8 Step 5: README note — health 200 ≠ v1 shipped; PWA rides the next plan |
| **M12** mapthumbs not mirrored | Task 7 + Task 9: deliberate, regenerable — stated in manifest + README |
| **M13** expired sessions / stale failures | Task 2: login clears prior failures for the subject; expired sessions pruned on login+register; `test_login_clears_prior_failures` |
| **M14** token in shell history | Task 6: `ROUTE_GUIDE_TOKEN`/`--token-stdin` preferred; README warning |
| Reviewer "already right" list | NULL-coords handling, seed counts/order, kind-driven ordering, loopback+tunnel posture, port 9125, catch-all ordering — all preserved verbatim |