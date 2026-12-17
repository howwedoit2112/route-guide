# Route Guide (server v1)

Backend for a milk-hauling route guide: driver accounts, routes/locations/stops,
photo pipeline, offline-sync contract. FastAPI + SQLite on PC1, reachable via the
existing Cloudflare tunnel at `https://routes.trihardgaming.com`.

**Status: server v1 complete (Tasks 1-9)** — schema, auth, endpoints, maps-link
resolver, photo pipeline, seed importer (route `601-13` loaded), the Windows service
with its NAS mirror, the public tunnel hostname (`https://routes.trihardgaming.com`),
and OSM map thumbnails.
**The PWA does not exist yet:** this is a JSON API and nothing else — see
[Public access](#public-access-cloudflare-tunnel) for what does and does not
work over the tunnel today.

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
    mapthumb.py  # 2x2 OSM mosaic | placeholder card | osm_approx band (cached)
    importer.py  # seed CSV -> API (never the DB)
    nas_mirror.py# VACUUM INTO snapshots + photo copy to the NAS (never raises)
  tests/
    conftest.py  # env setup before importing app; db_path + conn fixtures
    test_db.py, test_auth.py, test_routes_stops.py, test_resolver.py,
    test_photos.py, test_mapthumb.py, test_mapthumb_endpoint.py, test_importer.py,
    test_nas_mirror.py
scripts/
  import_seed.py # seed/stops.csv -> a running server (dry-run + commit)
  install-schtasks.ps1  # start-at-boot task (installed 2026-12-09, elevated)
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

PWA (node 24, from `pwa/`): the `node --test` glob form is required — a bare directory arg fails:

```bash
cd pwa && node --test "tests/*.test.js"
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
Registration requires that code; there is no email anywhere in the flow.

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

## Service (Windows, `127.0.0.1:9125`)

A hidden, self-supervising loop — same shape as `fuel-log.cmd`:

| file | role |
|---|---|
| `C:\Users\Derek\bin\route-guide.cmd` | the loop: `cd` into `server/`, run uvicorn, restart on exit |
| `C:\Users\Derek\bin\route-guide.vbs` | runs the `.cmd` with window style 0 (no console window) |
| Startup `route-guide.lnk` | → `wscript` + the `.vbs`; starts at interactive logon |
| `scripts/install-schtasks.ps1` | created the start-at-boot task — **run 2026-12-09** (see below) |

The launcher pins, absolutely, `ROUTE_GUIDE_DB` =
`D:\AISHIT\hermesworkspace\projects\route-guide\server\data\route-guide.db` and
`ROUTE_GUIDE_MIRROR` = `\\192.168.50.28\AI\route-guide\`; it clears
`PYTHONPATH`/`PYTHONHOME`/`VIRTUAL_ENV` (the user environment leaks a cp314
`PYTHONPATH`, and `pydantic_core` then fails to import) and appends to
`%LOCALAPPDATA%\hermes\logs\route-guide.log`.

**Start / stop / restart**

```bash
wscript "C:\Users\Derek\bin\route-guide.vbs"      # start (hidden)
curl http://127.0.0.1:9125/api/health             # -> {"ok":true,"mirror":"ok","mirror_age_s":3}
```

- **Stop:** kill the `cmd.exe` that runs `route-guide.cmd` (the loop's parent), then the
  python child if it lingers.
- **Restart:** kill that same `cmd.exe` — *not* `python.exe`. Killing python alone
  (or just the listener PID) is exactly what the loop survives: it respawns after the
  ~5 s throttle — measured 2026-12-09: kill listener → healthy in ~6 s.
- Two pythons are involved (the venv shim spawns uv's `cpython-3.14`), so find the listener by
  port — `netstat -ano | findstr :9125` — never by image name. **`9120` is the fuel-log API:
  hands off.**

**Start-at-boot — installed 2026-12-09** (Derek's elevated run of
`scripts\install-schtasks.ps1`):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install-schtasks.ps1
```

Scheduled Task `RouteGuide-Server`: ONSTART + 30 s delay, runs as SYSTEM,
wscript → `route-guide.vbs` → the loop. Honest caveats, not claims:

- **A non-elevated `schtasks /Query /TN RouteGuide-Server` says `Access is denied`** —
  the task exists, but its descriptor hides it from non-admin queries (it is absent
  from plain `Get-ScheduledTask` listings too). "Access is denied" ≠ missing: a task
  that isn't there answers `cannot find the file specified`. Full config is visible
  from an elevated window.
- `route-guide.cmd` carries a **port guard** (added 2026-12-09): if 9125 is already
  LISTENING it exits instead of crash-looping — so the Startup `.lnk` firing at logon
  never fights the boot task's instance (without it: a ~5 s "server exited" spam loop
  for the whole session).
- The API loop now comes up at **boot + 30 s with nobody logged in**. The public URL
  still does not — cloudflared's task is at-logon (hardening it is phase 2).
- The task runs as SYSTEM and a `net use` mapping is per-user. **SYSTEM has no NAS
  credentials** (they live in Derek's user store), so after an unattended reboot the
  mirror's sentinel fails on purpose — health reports `mirror:"error"` and the log
  says why — while the API and the local DB keep serving. To keep the NAS copy alive
  unattended, re-point the task at a user with share credentials ("run whether user is
  logged on or not" in taskschd.msc) — a password decision, not a default.
- The restart gap is ~5 s plus uvicorn boot: the loop's throttle is
  `ping -n 6 127.0.0.1 >nul` (the rig-proven form — `timeout /t 5` returns
  immediately when the hidden launcher has no console stdin, which is how the
  old line ended up inert). A crash loop is therefore throttled to roughly one
  attempt every 5 s instead of spinning; the log is still unbounded (rotation
  is phase 2).

## NAS mirror (the two-place rule)

Every database write is followed, after a 30 s debounce (db / `-wal` mtime polling), by a
mirror run into `\\192.168.50.28\AI\route-guide\`:

```
route-guide/
  backup/route-guide-<YYYYMMDDThhmmssffffffZ>.db   # VACUUM INTO snapshots, newest 30 kept
  photos/...                                       # new/changed photos only
  last-mirror.json                                 # ok, error, snapshot, counts, exclusions
```

- `nas_mirror.mirror_now(db_path, photos_dir, target)` opens its **own** SQLite connection
  (`busy_timeout=5000`) and **never raises**: a dead share returns `{"ok": false, "error": ...}`.
- **Sentinel prerequisite:** at startup the app writes, reads back and deletes a file under the
  target. If that fails the mirror stays disabled, `/api/health` shows `mirror:"error"`, and the
  log carries the path and the reason. The second copy is never silently missing.
- `/api/health` is **enum-only**: `mirror` ∈ `ok|stale|error|null` (`stale` = last success more
  than 24 h ago; `null` = enabled but no successful mirror yet) plus `mirror_age_s`. UNC paths
  and exception text live in the server log and `last-mirror.json` — never in the public payload.
- `POST /api/backup` (admin) forces one run now and returns `mirror_now`'s dict (200 with
  `ok:false` when the share is down, not a 500). When the mirror is disabled/off it returns
  `{"ok": false, "error": "mirror_disabled"}` instead — that one is not `mirror_now`'s dict.
- **`mapthumbs/` is deliberately NOT mirrored** — it is a regenerable cache, not data; a later
  rebuild must not look like data loss. The same goes for deletions: the mirror does not
  propagate them (it is a backup; it keeps history until rotation prunes it).
- `GET /api/locations/<id>/map-thumb` (any authenticated user, `Cache-Control: private, max-age=604800`)
  serves `server/data/mapthumbs/<id>.jpg` — a 512×512 zoom-15 OSM mosaic with baked attribution, a
  placeholder card when `lat`/`lon` is NULL, and an `approx — verify on site` band for
  `coords_source='osm_approx'`; **map thumbnails are NOT mirrored — regenerable, M12**. Root:
  `ROUTE_GUIDE_MAPTHUMBS`. A tile fetch failure is `502 {"error":"tile_fetch_failed"}` and caches nothing.
- A missing `photos/` directory is tolerated (production has none yet), as is a missing
  `mapthumbs/`.
- `ROUTE_GUIDE_MIRROR=off` (or unset) disables the thread entirely — which is how the test
  suite runs: tests never touch the NAS or the production database.
- `ROUTE_GUIDE_PHOTOS` is *not* pinned in the launcher: `photos.storage_root()` defaults to a
  module-relative `server/data/photos`, so it cannot follow the cwd the way the old DB default
  did. Pinning it would only add a second place to edit.

## Public access (Cloudflare tunnel)

Live: `https://routes.trihardgaming.com` → tunnel `aishit`
(`bc7642f7-8fcb-4c13-98ca-d212b1b98aee`) → `http://127.0.0.1:9125`. Verified from
outside the LAN on **2026-12-09**.

What works today, and what does not:

- `GET /api/health` → 200 `{"ok":true,"mirror":"ok","mirror_age_s":...}`.
- The whole driver flow over the public URL: `POST /api/register` (201) →
  `POST /api/login` (200, returns `token`) → `GET /api/sync` (200, `me` block with
  `role:"driver"`). Proven end-to-end through the tunnel with a throwaway driver.
- `GET /` serves the **PWA** (shipped 2026-12-16 — see [Web app (PWA)](#web-app-pwa)).
- `/docs`, `/redoc` and `/openapi.json` are reachable through the tunnel too (FastAPI's
  default). **Decision 2026-12-16: keep them public for v1** — the surface is small,
  auth is bearer-token only, and the schema helps when debugging the phone. Revisit
  before wide driver rollout.

### Tunnel change history / how to add a hostname

Ingress lives in `C:\Users\Derek\.cloudflared\config.yml` (local config, not the
dash). It also carries `metrics: 127.0.0.1:20919` — **keep that key**. Rules are
evaluated **top-down, first match wins, and the last rule must be the catch-all**
(`service: http_status:404`); this hostname's rule was inserted above it. Config is
read **at connector start**, so edits do nothing until the connector restarts.

```yaml
  - hostname: routes.trihardgaming.com
    service: http://127.0.0.1:9125  # route-guide API on PC1 (2026-12-09)
    originRequest:
      connectTimeout: 15s
      httpHostHeader: routes.trihardgaming.com
```

The 2026-12-09 change is exactly that block; the pre-change file is
`config.yml.bak-task8-20261209-202017` (next to `config.yml.bak-ipchg-20261027`).
Restore it if the rule ever needs backing out.

1. **Back up** `config.yml`, then edit. Validate before restarting:
   `python -c "import yaml; print(yaml.safe_load(open('config.yml'))['ingress'])"`.
2. **DNS:** `cloudflared tunnel route dns aishit routes.trihardgaming.com` →
   `INF Added CNAME`. Additive and reversible. The hostname is proxied, so a
   `type=A` DoH lookup answers Cloudflare edge IPs with an empty CNAME — that is
   CNAME flattening, not a missing route.
3. **Restart the connector:** `Get-Process cloudflared | Stop-Process -Force`. The
   `bin\cloudflared-tunnel.cmd` supervisor loop (`:loop`) respawns it in ~10 s with
   the new config. Confirm a **new PID** and `curl http://127.0.0.1:20919/ready` →
   200. Do not touch the `Cloudflared_Tunnel` task.
4. **Blip check:** `fuel.trihardgaming.com` and `party.trihardgaming.com` share
   this one connector, so a restart can briefly 5xx them. Re-check both
   (`/api/health` on each) — not just the hostname you changed.

If the public URL serves 522 after a restart, suspect zombie connectors: multiple
instances fail the metrics bind but still register, and the edge reaps them slowly.
Clean state = kill the `.cmd` supervisor first, then cloudflared, confirm exactly
**one** instance, wait, retry.

**Boot-to-public needs both loops.** The API loop now comes up at boot
(`RouteGuide-Server`, startup +30 s, SYSTEM — see [Service](#service-windows-1270019125)),
but cloudflared still starts from its own **at-logon** task: after a reboot the public
URL stays down until someone logs in. Hardening the connector to start-at-boot is
phase 2: `scripts/install-cloudflared-boot.ps1` is written and syntax-checked
(2026-12-16) — one elevated run (`-SwitchNow` cuts over immediately, otherwise next
boot; `-Rollback` restores the at-logon task). Under SYSTEM the NAS mirror also
reports `error` until the task runs as a user with share credentials (Service caveats).

### Throwaway driver account — deactivated 2026-12-16

`throwaway-task8` (role `driver`, display name "Throwaway driver (Task 8
public-path check)") was created on 2026-12-09 to prove register → login → sync
over the public URL. Its password was never recorded and it holds no data.

**Retired 2026-12-16** with the new admin endpoint `DELETE /api/users/{id}` — the v1
"delete": the row stays (photos/edits still attribute to it) but `active=0` refuses
login, `require_user` rejects its tokens, and its sessions are dropped at once.
Idempotent; an admin disabling themselves gets `400 cannot_disable_self` so the last
admin can't lock the door behind them. `throwaway-task8` now reads `active=0`.

### `mirror:"stale"` on an idle server (by design)

`/api/health` reports `mirror:"stale"` once the last successful mirror is over 24 h
old (see [NAS mirror](#nas-mirror-the-two-place-rule)). A server that sits idle for
a day therefore goes `stale` **on purpose**: "no fresh backup in 24 h" is true and
worth surfacing, and v1 deliberately makes no code change to hide it. A future
watcher should tell *stale with no writes* (expected, harmless) apart from *writes
landing while the mirror fails* (a real problem — normally `error`, meaning the
share is unreachable or the sentinel failed). **Decision 2026-12-16: no watcher in
v1** — the `ok` / `stale` / `error` enum plus this note is the whole contract.

## Web app (PWA)

Driver-facing client in `pwa/public/` (vanilla ESM, IndexedDB, service worker), served by
the API at `/` — installable from `https://routes.trihardgaming.com` in a browser or as the
TWA APK (below). Tests: **197** node (quote the glob: `node --test "tests/*.test.js"`), **128** server (pytest).

**Install**

- Android + Chromium: open the URL → sign in → pick a route → "Download for offline" → browser menu →
  Install / Add to home screen. Verified 2026-12-16 on the LG V60 (Brave 1.101.66,
  LineageOS 23.2, no Play Services): home-screen icon that launches
  `display-mode: standalone`, no URL bar. (No Play Services on that build, so Android gives
  a Brave-owned shortcut, not a WebAPK; with Play Services Chrome mints a WebAPK.)
- Or sideload the TWA APK: `pwa/dist/RouteGuide-1.0.0.apk` (`adb install -r`).
- iOS: never run. Unverified.

**What works offline** — gate record: `pwa/docs/device-checklist.md` (Stage A = headless
Chrome at the HTTPS origin, rows A1–A10; Stage B = the LG V60 phone, rows B1–B5; both run
2026-12-15/16, all PASS except B4 = eviction not observed, closed against A7).

- **Route picker (2026-12-16):** after sign-in / launch the app lands on the Routes screen, one
  card per route, with a small detail line `9 stops · 6 pickups · — mi` and
  `✓ saved for offline` / `not downloaded — needs signal`. Tapping a route opens its filtered
  stop list (`← Routes` back); an undownloaded route opens its per-route download first.
  Mileage is a **placeholder** (`— mi`): `routes` has no mileage column and three stops (yard,
  Conrad, Shuler) have no coordinates, so no honest number exists yet.
- "Download for offline" (per route) → "Downloaded 9 of 9."; stop list, directions, notes and
  thumbnails render offline in route order (yard first, delivery plant last).
- Stop detail: approach badge, map thumbnail (or a "no map location" placeholder / an
  "approx — verify on site" band — never an invented map), "Open in Maps" (needs signal by
  nature; opens Google Maps web), photo capture from the real camera, notes editing.
- An offline edit is queued ("queued — will sync — 1 pending"), survives a full app
  restart, and uploads on signal ("0 pending"). A photo taken offline does the same
  ("photo saved on this device — will upload when online").
- Partial download says "incomplete — N of M" — never 6 of 9 presented as whole; a map
  thumbnail the server cannot serve is skipped and reported.
- Cleared site data / fresh install: the Routes screen shows "No routes saved on this
  device yet — connect and sync to fetch them." — never an empty stop list.
- Sign out clears the token and all local stores; with unsynced work it asks first
  ("Sign out and discard 1 unsynced item? They are only on this device.").
- New shell version: banner "A new version is ready — Reload for update"; the worker only
  activates on that tap (no auto-skipWaiting loop; the shell precaches with
  `cache: 'reload'` so a CDN `max-age` cannot stuff a new VERSION cache with old bytes).
- `navigator.storage.persisted()` is false here; the label reads "may be cleared".

**Fuel tab (2026-12-16)** — the second half of the driver console, inside the same app

- Tabs under the header once signed in: `Routes | Fuel`. The Fuel tab opens `#screen-fuel`,
  which first asks for the **fuel-log account** (separate user table — the two logins merge
  in a later step; sign-up with the fuel sign-up code works from the same card).
- After fuel sign-in: truck picker (active trucks, `last odometer` on file), Gallons,
  `No odometer (tank sheet)` (disables the odometer field, sends `mileage: 0`), Odometer,
  `Full tank`, Note, `Save fill`; a status line; a confirm box; `This week` / `This month`
  totals (Mon–Sun week, calendar month, local time); the 12 most recent fills
  (`Today 10:42 AM · 171 · 62.4 gal · 184,209 mi · 7.1 mpg`); `Sign out of Fuel`.
- **Offline-first:** a fill is saved to IndexedDB first (`meta.fuelPending`, with a
  `client_uuid`) and pushed on save / on opening the tab / on the browser `online` event —
  fuel-log is idempotent on `client_uuid`, so retries never double-log. Queued fills read
  `queued — will sync`.
- **Confirm flow:** a suspicious fill (odometer jumped, odometer went backwards, big
  gallons) answers 409 `confirm_required`; the tab shows the server's reasons and only
  saves after `Save anyway` (`confirm: true` on the queued item). `Cancel` drops it.
- **Transport:** the PWA calls `/api/fuel/*` on its OWN origin; the route-guide server
  proxies that to the fuel-log API on `127.0.0.1:9120` (env `ROUTE_GUIDE_FUEL_API`
  overrides). CSP stays `default-src 'self'`, fuel-log needs no CORS, and the proxy holds
  no credentials — the client's own fuel token is passed through. fuel-log itself is
  unchanged (v0.5.0) and keeps its NAS mirror.
- **Not in the PWA (still in the Android app):** edit/delete, MPG dashboard, CSV reports,
  truck/user admin. `401` on any fuel call drops the fuel token and asks for sign-in;
  queued fills survive and push after re-signing in.

**Sync semantics**

- Pull = `/api/sync` (route, stops, locations, photos) into IndexedDB; push = a queue of
  edits plus photo uploads. Precedence: server tombstone > pending local edit > server row.
  401 pauses the queue; 5xx/network retries with capped backoff; 409/413/415/400/404/403/405
  are terminal for that item.
- **Two-device last-write-wins (verified 2026-12-16 on prod):** the last sync wins,
  whole-field. An offline edit that syncs later overwrites a newer online edit made on
  another device — no field merge, no server-side `updated_at` arbitration. (Phone offline
  edited `directions_text` on Powerline Jr.; a second browser edited the same field online;
  the phone reconnected → the server ended up with the phone's value.)

**Token / threat model (v1)**

- The bearer token lives in IndexedDB (`meta.token`) and is sent as an `Authorization`
  header; no cookies. All rendered text goes through `textContent` (no `innerHTML` in the
  shipped JS — test-enforced) and the static mount sends `Content-Security-Policy:
  default-src 'self'` (previews are drawn to canvas, no `blob:` URLs). Signing out deletes
  the token from the device.
- `/docs`, `/redoc` and `/openapi.json` stay publicly reachable by decision for v1.

**Honest gaps (v1)**

- No stop check-off / progress while running a round.
- No push notifications.
- Fuel tab (v1): log + recent + week/month totals only; edit/delete, dashboard, CSV and
  truck admin are still in the fuel-log Android app. Fuel has its own sign-in until the
  accounts merge.
- iOS unverified.
- One route in the data (601-13), 9 stops. The picker lists every route the server has; a
  second route would show up with its own counts, but per-route mileage stays the `— mi`
  placeholder until the schema carries a number. `/api/sync` still pulls every route's text
  data; only the blob download is per-route.

## Android app (TWA)

The PWA is packaged as a Trusted Web Activity with Google's `@bubblewrap/cli`
**1.27.0** (Apache-2.0; Node ≥ 18, JDK 17 exactly, Android SDK build-tools 36.1.0).

- **Build input (committed):** `pwa/twa/twa-manifest.json` — host, package id
  `com.trihardgaming.routeguide`, versionCode/versionName, keystore path + alias. No passwords.
- **Passwords:** `BUBBLEWRAP_KEYSTORE_PASSWORD` / `BUBBLEWRAP_KEY_PASSWORD` env, read from
  `pwa/keystore/route-guide-twa.pass` (chmod 600, gitignored) — never in the manifest or repo.
- **Generated project (gitignored):** `pwa/dist/twa/` — Gradle project + `manifest-checksum.txt`.
- **Signed APK:** `pwa/dist/RouteGuide-1.0.0.apk`; AAB alongside in `pwa/dist/twa/`.

### Environment pins (PC1)

| what | where |
|---|---|
| JDK 17 | `D:\Unity\Editor\6000.3.26f1\Editor\Data\PlaybackEngines\AndroidPlayer\OpenJDK` (Temurin 17.0.18) |
| Android SDK | **`D:\Android`** — a dedicated tree, NOT Unity's (`build-tools;36.1.0` installed there with `sdkmanager --sdk_root=D:\Android`) |
| bubblewrap config | `%USERPROFILE%\.bubblewrap\config.json` → `{"jdkPath": "...", "androidSdkPath": "D:\\Android"}` |

On this box the git-bash env sets `NODEFAULTCURRENTDIRECTORYINEXEPATH=1`, which makes
bubblewrap's `gradlew.bat` spawn fail with `'gradlew.bat' is not recognized as an internal or
external command`. Run the build with `env -u NODEFAULTCURRENTDIRECTORYINEXEPATH`.

### Rebuild

```bash
cd pwa/dist/twa
env -u NODEFAULTCURRENTDIRECTORYINEXEPATH \
  BUBBLEWRAP_KEYSTORE_PASSWORD="$(cat ../../keystore/route-guide-twa.pass)" \
  BUBBLEWRAP_KEY_PASSWORD="$(cat ../../keystore/route-guide-twa.pass)" \
  npx --yes @bubblewrap/cli@1.27.0 build
```

After bumping `appVersionCode` / `appVersion` in `pwa/twa/twa-manifest.json`, copy it over
`pwa/dist/twa/twa-manifest.json` and rewrite `pwa/dist/twa/manifest-checksum.txt` with the
sha1 hex of the manifest file, or bubblewrap stops to ask about updating the project.
`bubblewrap init` is interactive (≈20 prompts); the project was generated non-interactively
with `@bubblewrap/core` (`TwaManifest.fromWebManifest()` → `TwaGenerator.createTwaProject()`),
which writes the same files.

### Keystore (the two-place rule)

- `pwa/keystore/route-guide-twa.jks` — gitignored, next to `route-guide-twa.pass`
- `\\192.168.50.28\AI\route-guide\twa-keystore\` — NAS copy (same two files)
- alias `route-guide`, RSA 2048, 10,000 days; cert SHA-256
  `14:12:80:D4:3B:BD:F0:C8:5F:8C:B5:96:BC:61:86:89:A7:A0:61:EE:D2:F0:00:61:BD:00:52:A9:39:C4:16:BD`
- **Lose it = new signature = every device uninstalls/reinstalls.** It must never sit under
  `pwa/public/`.
- `pwa/public/.well-known/assetlinks.json` carries the fingerprint for
  `com.trihardgaming.routeguide` (public info, committed). Google's
  `digitalassetlinks.googleapis.com` `statements:list` returns the statement for
  `https://routes.trihardgaming.com`.

### Install / verify

- Sideload: `adb install -r pwa/dist/RouteGuide-1.0.0.apk` (or transfer and tap).
- Launch: `adb shell am start -n com.trihardgaming.routeguide/.LauncherActivity`.
- On the V60 (LineageOS 23.2, Brave 1.101.66 as the host browser) it opens fullscreen with no
  URL bar (`display-mode: standalone` true); first launch shows Brave's "Running in Brave"
  snackbar. In airplane mode the stop list and thumbnails still load.
- **Storage:** the TWA shares the host browser's storage for the origin — the TWA page and the
  Brave PWA tab carried the same token and the same `lastSyncAt` (checked over CDP on both
  targets). A driver who logged in and downloaded in the browser therefore needs no second
  download inside the APK.
