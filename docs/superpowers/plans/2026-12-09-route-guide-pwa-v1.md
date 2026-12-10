# Route Guide PWA v1 — Implementation Plan

**Date:** 2026-12-09 · **Branch:** `pwa-v1` (off `main` @ `9300076`) · **Spec:** `docs/superpowers/specs/2026-12-09-route-guide-design.md`
**Server state:** v1 complete — 9/9 tasks, 106 tests, live on PC1 :9125, public at `https://routes.trihardgaming.com`, boot task `RouteGuide-Server` installed.

## Goal

The driver-facing app: an offline-first PWA a milk-haul driver can install to the home
screen, download route `601-13` once (at the yard, on Wi-Fi), and then work completely
offline in the field — stop list in sequence, map thumbnails, approach notes, photos
from the camera at the gate, Google Maps link-out, and notes/directions edits that
queue and sync when signal returns. Task 8 packages the same app as a real Android
APK (Trusted Web Activity, Google's official Bubblewrap tool) — the "actual Android
app"; the PWA stays the single codebase so iPhone drivers are not dropped.

## Global Constraints

- **Vanilla ES modules, zero runtime dependencies.** No framework, no bundler, no
  npm packages shipped to browsers. `node` (v24 on PC1) is for tests and packaging
  tools only. Verified-sources rule: the only third-party build tool is Google's
  official `@bubblewrap/cli` (Task 8); the icon generator uses Pillow (already pinned).
- **Offline-first reads.** The UI renders exclusively from IndexedDB. The network is
  used for sync only — never to render, never to block. A dead radio must never produce
  a spinner.
- **Server contracts are locked and consumed as-is.** The PWA talks to the exact API
  the server plan pinned: sync payload + tombstones (`server/tests/test_routes_stops.py`),
  photo upload/idempotency/blob-fetch (`server/tests/test_photos.py`), map-thumb
  endpoint (`server/tests/test_mapthumb.py`, `test_mapthumb_endpoint.py`), auth shapes
  (`401 {"detail":"unauthorized"}` app-wide). If a contract feels wrong during
  implementation: **stop, report, do not silently fork or work around it.**
- **Test strategy — pure core / thin shell.** All logic that can lose data lives in
  pure modules (`pwa/lib/*.js`) tested with `node --test` against **recorded live
  server fixtures** (the Task-4 recorded-URLs precedent). DOM/IndexedDB/service-worker
  layers stay thin and are verified by the Task-7 tablet gate — a checklist executed
  on the real Galaxy Tab with results documented. Server-touching tasks stay pytest and
  the full server suite (106 + new) must be green after every one.
- **Injectable transports.** Every network touchpoint takes an injectable fetch-like
  function (the `fetch_tile` pattern that made the resolver and thumbnails testable) —
  tests never leave the process.
- **Token storage, stated plainly:** the bearer token lives in IndexedDB on the device.
  Threat model: any script running on the origin can read it (XSS). Mitigations in v1:
  no third-party scripts, single origin, small trusted fleet, HTTPS via tunnel. CSP
  headers and a token-refresh flow are backlog, not v1.
- **Never fabricate offline.** Missing coords → the server-rendered placeholder card
  (already handled server-side). Missing photos → empty states. The client never
  invents addresses, coords, or map data.
- **Honest docs.** Every README claim about what works offline is verified on a device
  before it is written (Task 7 gate precedes Task 9).
- **UI floor for the job:** ≥44 px touch targets, high-contrast text, works one-handed
  with a glove on. Functional v1 styling, not a design project.

## Server Contract Inventory (consume, don't reinvent)

| need | contract (locked by) |
|---|---|
| register / login | `POST /api/register` (signup code), `POST /api/login` → `token`; exact fields per `server/tests/test_auth.py` |
| full bundle | `GET /api/sync` (Bearer) → keys `routes, locations, stops, photos, deleted, me` — **exact locked field sets in `test_routes_stops.py`; tombstones in `deleted` with `updated_at`** |
| map thumbnail | `GET /api/locations/{location_id}/map-thumb` → `image/jpeg`, `Cache-Control: private, max-age=604800`; `404 {"error":"not_found"}`, `502 {"error":"tile_fetch_failed"}` (`test_mapthumb_endpoint.py`) |
| photo upload | `POST /api/stops/{stop_id}/photos` multipart (`file`, `caption?`, `client_uuid`) → `201`; uuid replay `409` on mismatch (`test_photos.py`, incl. `test_uuid_replay_other_stop_409`) |
| photo reads | photo file/thumb GETs, Bearer required, **fetch→blob: — never token-in-query** (`test_photo_get_requires_bearer`, serving contract in `test_photos.py`) |
| field edits | `PATCH /api/stops/{id}` with `directions_text` / `notes` — contributor-audited, driver-allowed; every other key is admin-only → `400 invalid_field` (`test_routes_stops.py` authority matrix) |
| liveness | `GET /api/health` (no auth) → `{ok, mirror, mirror_age_s}` — sync bar shows "server ok" only; the mirror enum is server-side information |

Exact paths for photo GETs and any field not listed here: read `server/app/main.py` —
it is the contract; the table above points at the tests that lock it.

## Architecture

```
pwa/
  index.html            # app shell (Task 1 placeholder → Task 2 real)
  app.js                # bootstrap: auth state, screens, sync bar
  lib/                  # PURE modules — node:test territory
    sync-merge.js       # mergeBundle(local, serverPayload, pendingEdits)
    queue.js            # upload/edit queue model, backoff, quarantine
    resize.js           # chooseResize(w, h, maxEdge) — pure decision
  idb.js                # thin IndexedDB wrapper (stores: meta, bundle, blobs, queue)
  ui.js                 # screens + rendering (thin, tablet-verified)
  sw.js                 # service worker: shell precache, versioned
  manifest.webmanifest  # installability
  icons/                # generated by tools/make_icons.py (committed PNGs)
  tools/make_icons.py   # Pillow icon generator
  tests/                # node:test *.test.js + fixtures/ (recorded live payloads)
  dist/                 # TWA output + APK (gitignored)
  keystore/             # TWA signing keystore (gitignored; NAS-backed)
  .well-known/assetlinks.json   # TWA digital asset links (committed; served by Task 1's mount)
  docs/tablet-checklist.md      # Task 7 gate
```

**Serving:** the FastAPI app mounts `pwa/` at `/` (Task 1) — same origin as the API:
no CORS, service-worker scope covers everything, the existing tunnel hostname just
works. Mount is added **after** all API routes so explicit routes win by insertion
order; tests pin both directions.

**Data flow:** login → "Download route" → `GET /api/sync` + every photo file + every
map-thumb (Bearer, fetch→blob:) → IndexedDB → fully offline browsing. "Sync now" (or
auto on `online`) → pull → merge (pending local edits win per field until pushed) →
push queue → refresh. Photos and edits captured offline queue in IndexedDB and
survive app restarts.

## Tasks

### Task 1: Server serves the PWA (static mount)

**Files:** Modify `server/app/main.py`; create `pwa/index.html` (placeholder),
`pwa/manifest.webmanifest` (valid minimal); modify `README.md` (the "GET / answers
404" claim becomes a staged-honesty claim until Task 5).

**Interfaces:** consumes: Starlette `StaticFiles`, `mimetypes`. Produces:
`create_app()` mounts `pwa/` at `/` with `html=True`; `.webmanifest` registered as
`application/manifest+json`.

- [ ] **Step 1: Failing tests** (`server/tests/test_pwa_serving.py`):
  ```python
  def test_root_serves_index_html():            # GET / -> 200 text/html (placeholder until Task 5)
  def test_manifest_mime_registered():          # GET /manifest.webmanifest -> application/manifest+json
  def test_api_routes_win_over_mount():         # GET /api/health -> 200; /api/nope -> 404 JSON envelope
  def test_mapthumb_still_served():             # with a minted user: /api/locations/<id>/map-thumb -> 200 image/jpeg
  def test_missing_asset_404():                 # GET /nope.js -> 404
  def test_wellknown_dir_served():              # a committed pwa/.well-known/assetlinks.json -> 200 application/json
  ```
- [ ] **Step 2:** Run → FAIL (no mount).
- [ ] **Step 3:** Implement: `mimetypes.add_type("application/manifest+json", ".webmanifest")`
  before the mount; `app.mount("/", StaticFiles(directory=<repo>/pwa, html=True))`
  **after** every route registration in `create_app()`; placeholder `index.html`
  ("Route Guide — UI lands with the PWA build") + minimal valid manifest; commit the
  `.well-known/` directory with a placeholder `assetlinks.json` so Task 1's test is
  real (Task 8 replaces its contents).
- [ ] **Step 4:** Run → PASS. Full server suite green (106 + 6).
- [ ] **Step 5:** README: replace the `GET /` 404 bullet with the staged claim.
- [ ] **Step 6: Commit** — `feat: serve the PWA shell from the API origin (static mount)`

### Task 2: App shell, manifest, icons

**Files:** Create `pwa/index.html` (real shell), `pwa/manifest.webmanifest` (full),
`pwa/icons/*`, `pwa/tools/make_icons.py`, `pwa/tests/icons.test.js`.

**Interfaces:** Produces: installable manifest (standalone, start_url `/`, 192/512 +
maskable icons); `make_icons.py` regenerates the PNGs (Pillow, server venv).

- [ ] **Step 1:** `tools/make_icons.py` — Pillow-drawn route icon (simple, high-contrast:
  rounded square, route line + pin motif); emits `icon-192.png`, `icon-512.png`,
  `icon-maskable-512.png` (safe-zone padding), `apple-touch-icon-180.png`. Commit the
  script AND the PNGs (assets, small).
- [ ] **Step 2: Failing test** `pwa/tests/icons.test.js` (node:test): PNG IHDR width/height
  == 192/512/512/180 (parse bytes 16–24 big-endian — ~10 lines, no deps); maskable PNG
  exists; manifest lists every emitted icon with correct `sizes` + `purpose`.
- [ ] **Step 3:** Run → FAIL, then implement shell + manifest: viewport/theme-color
  metas, `display: "standalone"`, `name: "Route Guide"`, `short_name: "Routes"`,
  `orientation: "portrait"`, `start_url: "/"`, icons array, theme/background colors.
- [ ] **Step 4:** Run → PASS (`node --test pwa/tests/`). Installability verified in the
  Task-7 gate (Chrome "installable" audit on the tablet).
- [ ] **Step 5: Commit** — `feat: PWA app shell, manifest, generated icons`

### Task 3: Storage + sync engine (pure core)

**Files:** Create `pwa/lib/sync-merge.js`, `pwa/lib/queue.js`, `pwa/idb.js`,
`pwa/tests/sync-merge.test.js`, `pwa/tests/queue.test.js`, `pwa/tests/fixtures/`
(recorded live payloads), `pwa/tests/record_fixtures.py` (the recorder — admin token
via `manage.py print-session`, piped, never printed; redaction checked in).

**Interfaces:**
- `mergeBundle(local, serverPayload, pendingEdits) -> {bundle, conflicts}` — PURE.
  Rules: ids present in `serverPayload.deleted` (tombstones) are removed locally;
  otherwise upsert by id; **a field with a pending local edit wins over the server
  value until that edit is pushed** (documented last-write-wins per field; the
  conflict list names entities where a pending edit exists and the server row also
  moved); `me` block replaced verbatim.
- `queue.js` — PURE: `addPhoto(item)`, `addEdit(item)`, `nextAttemptAt(attempts)`
  (backoff schedule), `markSuccess(id)`, `quarantine(id, reason)`; 409-with-matching-uuid
  → `markSuccess` (idempotent replay, per `test_photos.py` semantics); 409 mismatch →
  quarantine + user-visible reason.
- `idb.js` — THIN wrapper only (open/upgrade, get/put/delete over stores
  `meta`, `bundle`, `blobs`, `queue`); no logic lives here (that is the test boundary).

- [ ] **Step 1:** Record fixtures: run `record_fixtures.py` against the LIVE server
  (prod DB, admin token) → `fixtures/sync-601-13.json` (the real bundle: 1 route, 9
  locations, 9 stops, photos empty today, tombstones empty), plus one recorded
  map-thumb response header set. Commit fixtures (no tokens inside — verify).
- [ ] **Step 2: Failing tests** (`node --test pwa/tests/sync-merge.test.js`,
  `queue.test.js`): tombstone removal; updated_at upsert; pending-edit-wins + conflict
  listing; queue drain/success/quarantine; backoff monotonic; 409-matching-uuid →
  success; 409-mismatch → quarantine. Merge tests run against the RECORDED fixture
  (real payload shape, not a hand-made one).
- [ ] **Step 3:** Run → FAIL, implement the three modules, Run → PASS.
- [ ] **Step 4: Commit** — `feat: pure sync-merge + queue core with recorded live fixtures`

### Task 4: Photo pipeline

**Files:** Create `pwa/lib/resize.js`, `pwa/photos.js` (capture + upload transport),
`pwa/tests/resize.test.js`, `pwa/tests/photos.test.js`.

**Interfaces:**
- `chooseResize(w, h, maxEdge=2048) -> {scale}` — PURE (client-side downscale before
  upload: rural LTE bytes; the server re-encodes q85 + strips EXIF anyway, so this is
  bandwidth-only and always safe to skip).
- `uploadPhoto(transport, stopId, blob, caption, uuid) -> result` — INJECTABLE
  transport (the `fetch_tile` pattern): `201` → success; `409` → per queue rules;
  `401` → session-expired signal (UI: re-login prompt); network error → retry via
  queue backoff. Capture: `<input type="file" accept="image/*" capture="environment">`
  (camera) + a gallery input; `createImageBitmap` with EXIF-aware orientation; canvas
  resize per `chooseResize`; any canvas failure → **fall back to original bytes**
  (server handles EXIF via `exif_transpose`).
- Blob previews: object URLs from queued/downloaded blobs, revoked on screen change.

- [ ] **Step 1: Failing tests** (`resize.test.js`: scale decisions incl. no-op under
  cap; `photos.test.js` with a fake transport: 201 path, 409-matching path,
  409-mismatch quarantine, 401 signal, network-error retry — transport call log
  asserted, nothing touches the network).
- [ ] **Step 2:** Run → FAIL, implement, Run → PASS.
- [ ] **Step 3: Commit** — `feat: camera/gallery capture, resize, idempotent upload queue`

### Task 5: UI (screens, sync bar, offline states)

**Files:** Create `pwa/ui.js`, `pwa/app.js`, `pwa/styles.css`; modify `pwa/index.html`.

**Interfaces:** screens: **login** (username/password; registration folds in the
signup code), **download** (progress: bundle → thumbs → photos), **stop list** (seq
order; name; approach badge — color-coded pull-in / back-in / drive-through / NULL;
thumbnail; photo count; pending-edit badge), **stop detail** (big Maps button →
`window.open(saved maps_link)`; photo grid; add-photo (camera/gallery); notes +
directions textareas → save queues a PATCH with pending indicator), **sync bar**
(last-sync time, pending count, online/offline dot, "Sync now"). Offline banner when
`navigator.onLine === false` or a sync fails. Vanilla DOM, one CSS file, ≥44 px
targets, high contrast.

- [ ] **Step 1:** Implement screens against the Task-3 core (no new logic in UI —
  it renders state and dispatches intents; any logic found here belongs in `lib/`).
- [ ] **Step 2:** Obscura smoke on PC1: open `http://127.0.0.1:9125/` (the mounted
  shell), click through login → download → stops → detail with screenshots; fix what
  the screenshots show.
- [ ] **Step 3:** Server suite still green; `node --test pwa/tests/` still green.
- [ ] **Step 4: Commit** — `feat: PWA screens — login, route download, stop cards, edits, sync bar`

### Task 6: Service worker

**Files:** Create `pwa/sw.js`; modify `pwa/app.js` (registration + update banner).

**Interfaces:** `sw.js` with a `VERSION` constant; install precaches the shell list
(index, app.js, ui.js, lib/*, idb.js, styles.css, icons, manifest); activate prunes
old caches; fetch handler: **shell = cache-first (versioned), everything else =
network-only** — data lives in IndexedDB, the SW never caches API responses (single
source of truth; no stale-data class of bugs). Update flow: new VERSION detected →
banner "Reload for update" (conservative; no auto-`skipWaiting` loops).

- [ ] **Step 1: Failing test** `pwa/tests/sw.test.js` (node:test): `sw.js` parses
  (`node --check` via child_process or a syntax probe); every URL in the precache
  list exists on disk (fs check — a renamed file can't silently break installs);
  VERSION is present and bump-detectable.
- [ ] **Step 2:** Run → FAIL, implement, Run → PASS.
- [ ] **Step 3: Commit** — `feat: service worker — versioned shell precache, conservative updates`

### Task 7: Tablet E2E gate (mandatory before Task 8)

**Files:** Create `pwa/docs/tablet-checklist.md`; results appended there with dates.

The checklist runs on the **Galaxy Tab S6** (ADB over OpenVPN when reachable; Derek-
assisted with screenshots when not — the gate is the device, not the transport):

- [ ] Install via browser (Add to Home Screen) → launches standalone, icon + splash.
- [ ] Login with a real driver account (signup code) → "Download route 601-13"
      completes with progress; size recorded.
- [ ] **Airplane mode:** all 9 stops browse; thumbnails render incl. the three
      placeholder cards and the two "approx — verify on site" bands; existing photos
      display; Maps buttons open the saved link (link-out needs signal by nature —
      recorded as such, not a failure).
- [ ] Camera capture at a stop → queued (pending badge), app restart → **queue
      survives** (IndexedDB persistence).
- [ ] Notes edit offline → queued; airplane-mode restart → still queued.
- [ ] Back online → Sync now → queue drains; server `audit_log` shows the contributor
      rows; the new photo is fetchable via the API; thumbnails/photos still render
      offline afterwards.
- [ ] Kill-the-app-and-reopen offline → shell loads (SW precache), data intact.
- [ ] Results + anomalies documented in the checklist file with dates. **No Task 8/9
      claim ships before this gate has a passed run.**

### Task 8: TWA — the actual Android app

**Files:** create `pwa/dist/` (gitignored), `pwa/keystore/` (gitignored),
`pwa/.well-known/assetlinks.json` (committed — replaces the Task-1 placeholder);
modify `README.md`, `.gitignore`.

**Interfaces:** consumes: `npx @bubblewrap/cli` (Google's official tool — verified
source), Unity's OpenJDK (`D:\Unity\Editor\6000.3.26f1\Editor\Data\PlaybackEngines\AndroidPlayer\OpenJDK`)
and SDK build-tools 36.0.0 + platform-tools adb (all verified present 2026-12-09).
Produces: signed APK, package `com.trihardgaming.routeguide`, launched from
`https://routes.trihardgaming.com/`.

- [ ] **Step 1:** `bubblewrap init --manifest https://routes.trihardgaming.com/manifest.webmanifest
      --packageName com.trihardgaming.routeguide` (JDK/SDK env pointed at Unity's);
      record the CLI version used in the README.
- [ ] **Step 2: Keystore discipline (two-place rule):** generated keystore copied to
      `pwa/keystore/` (gitignored) AND `\\192.168.50.28\AI\route-guide\twa-keystore\`;
      README documents both paths + the failure mode: **lose it = new signature =
      every device must uninstall/reinstall.**
- [ ] **Step 3:** Bubblewrap's generated `assetlinks.json` committed to
      `pwa/.well-known/` (public information) → served by Task 1's mount; test:
      `GET /.well-known/assetlinks.json` → 200 `application/json` (extend
      `test_pwa_serving.py`).
- [ ] **Step 4:** `bubblewrap build` → signed APK in `pwa/dist/` (gitignored);
      document the sideload path in the README: `adb install` (Unity's platform-tools
      adb) or transfer-and-tap on driver phones.
- [ ] **Step 5: Device verify:** install on the Galaxy Tab → launches FULLSCREEN
      standalone (no URL bar) → the Task-7 offline behaviors still hold inside the TWA
      (TWA verifies asset links once online, then runs the same PWA).
- [ ] **Step 6: Commit** — `feat: TWA Android packaging — signed APK path, assetlinks, keystore discipline`
      (committed: assetlinks + README + .gitignore; NOT the APK/keystore binaries).

### Task 9: Docs truth-up + handoff

**Files:** modify `README.md`, `D:\AISHIT\AGENTS.md` (Route Guide row), ledger.

- [ ] **Step 1:** README PWA section: install instructions (browser Add-to-HS + TWA
      APK), what works offline (**only** what the Task-7 gate verified, with its date),
      sync semantics (pending edits win until pushed; documented LWW), the token
      threat-model note, honest gaps: no check-off/progress, no push, iOS unverified,
      `/docs` still publicly reachable (decision stands: keep for v1).
- [ ] **Step 2:** Remove/replace any remaining "GET / answers 404" claims (Task 1
      staged them; now the root serves the real app).
- [ ] **Step 3:** AGENTS.md row: PWA live, APK path, keystore NAS location, tablet
      gate reference.
- [ ] **Step 4: Commit** — `docs: PWA v1 shipped — README, AGENTS row, handoff notes`

## Out of scope (deliberately)

- Stop check-off / progress tracking (phase 2 per spec — the server schema has no
  check-off tables yet; this plan does not add them).
- Push notifications, multi-device real-time sync (documented LWW only).
- Route management UI, user management UI (admin actions stay CLI/API for v1).
- iOS verification, Play Store submission (Derek's $25-account decision, later).
- CSP headers, token refresh, log rotation for the PWA origin (backlog).
- Anything requiring server schema changes — the PWA consumes the locked v1 API.

## Review Focus (for the plan reviewer)

1. **Sync-merge rules vs the locked server contracts** — is there a data-loss hole
   (pending edit vs tombstone vs updated_at)? Does "pending wins per field" contradict
   anything `test_routes_stops.py` locks?
2. **409 handling** vs `test_photos.py`'s idempotency semantics (matching-uuid replay
   = 201-on-replay? or 409? — read the test, encode the truth in `queue.js`).
3. **Static mount ordering + MIME** — can the mount shadow an API route (insertion
   order in `create_app`)? Is `.webmanifest` MIME handling correct on Python 3.13?
4. **node:test harness honesty** — is the pure/thin split actually testable, or does
   logic leak into `idb.js`/`ui.js`? (The reviewer should name any leak.)
5. **TWA prerequisites** — Unity's JDK (version?) + build-tools 36.0.0 vs Bubblewrap's
   actual requirements; keystore handling; assetlinks serving through StaticFiles
   (dot-directory — does Starlette serve `.well-known/`?).
6. **Security** — token-in-IDB threat model adequate for v1? blob-URL lifecycle?
   recorded fixtures containing anything sensitive?
7. **The Task-7 gate** — sufficient as the verification standard, or are there
   offline failure modes (quota eviction, SW update mid-offline, queue corruption)
   that need a test rather than a checklist line?