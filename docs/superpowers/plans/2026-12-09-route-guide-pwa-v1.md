# Route Guide PWA v1 — Implementation Plan

**Date:** 2026-12-09 · **Branch:** `pwa-v1` (off `main` @ `9300076`) · **Spec:** `docs/superpowers/specs/2026-12-09-route-guide-design.md`
**Server state:** v1 complete — 9/9 tasks, 106 tests, live on PC1 :9125, public at `https://routes.trihardgaming.com`, boot task `RouteGuide-Server` installed.
**Revision 2 (2026-12-09):** folded the full plan review (`plan-review-report.md`: 3 Critical / 7 Important / 14 Minor — ALL folded; changelog at the bottom). Environment facts verified by the reviewer: venv Python **3.14.9**, fastapi 0.166.0, starlette 1.10.0, node **v24.22.3**, Unity OpenJDK **Temurin 17.0.18**, SDK build-tools **36.0.0 only**, platforms android-34/35/36/37.0.
**Revision 3 (2026-12-09):** folded the preflight scan (`preflight-report.md`: **6 Minor / 0 Critical / 0 Important** — ALL folded; fold completeness 24/24 verified in the body; commands scratch-verified). Fixes: `syncbar.test.js`/`urls.test.js`/`group.test.js` scheduled (issue 1), `lib/group.js` extracted + Task 5 renders its output (issue 2), quoted `node --test` command stated in Tasks 4/6 (issue 3), Task 1 Step 5 says Task 2 (issue 4), suite-count promise reworded — Tasks 2–9 stay at 114 (issue 5), Task 5 paths fully qualified (issue 6). Changelog addendum at the bottom.

## Goal

The driver-facing app: an offline-first PWA a milk-haul driver can install to the home
screen, download everything for offline use once (at the yard, on Wi-Fi), and then work
completely offline in the field — stop list in route order, map thumbnails, approach
notes, photos from the camera at the gate, Google Maps link-out, and notes/directions
edits that queue and sync when signal returns. Task 8 packages the same app as a real
Android APK (Trusted Web Activity, Google's official Bubblewrap tool) — the "actual
Android app"; the PWA stays the single codebase so iPhone drivers are not dropped.

## Global Constraints

- **Vanilla ES modules, zero runtime dependencies.** No framework, no bundler, no npm
  packages shipped to browsers — and **no `pwa/package.json` anywhere**: node 24's
  module-syntax detection handles ESM in `pwa/public/lib/*.js` without it (verified), and
  a package.json under a served root would be publicly fetchable (M14). `node` is for
  tests and packaging tools only. The only third-party tool is Google's official
  `@bubblewrap/cli` (Task 8; v1.27.0, Apache-2.0 — verified source); icons use Pillow
  (already pinned).
- **Offline-first reads.** The UI renders exclusively from IndexedDB. The network is
  used for sync only — never to render, never to block. A dead radio must never produce
  a spinner (`syncBarState` in `lib/` is the tested reducer; it is a property, not a vibe).
- **Server contracts are locked and consumed as-is** (inventory below). If a contract
  feels wrong during implementation: **stop, report, do not silently fork or work
  around it.**
- **Two error envelopes exist — the UI must read both** (I5): `{"detail": …}` from
  `HTTPException` (require_user's 401, FastAPI's 404/405) and `{"error": code}` from
  the server's `_error` helper (409 `uuid_conflict`, 413, 415, 400, 429, and **login's**
  `401 {"error":"invalid_credentials"}`). An error renderer that reads only one shows
  `undefined` on a wrong password.
- **Test strategy — pure core / thin shell.** All logic that can lose data lives in
  pure modules (`pwa/public/lib/*.js`) tested with **`node --test "pwa/tests/*.test.js"`
  (quoted — a bare directory argument resolves as a module and FAILS on node 24, I3;
  verified)** or `cd pwa && node --test`. DOM/IndexedDB/service-worker layers stay thin
  and are verified by the Task-7 device gate. Server-touching tasks stay pytest and the
  full server suite must be green after every one (Task 1: 106 + 8 = **114**; Tasks 2–9 add no
  server tests — the suite stays at 114; node-test counts are recorded in each task's report).
- **Injectable transports.** Every network touchpoint takes an injectable fetch-like
  function (the `fetch_tile` pattern) — tests never leave the process.
- **Token + XSS threat model (security review #6 — v1, not backlog):** the bearer token
  lives in IndexedDB; any script on the origin can read it. Two cheap controls are
  therefore mandatory in v1: **(a) render ALL server-supplied text with `textContent`
  — never `innerHTML`** (driver-writable `notes`/`directions_text` are the exfil path:
  one `<img onerror=…>` typed into a note would steal every device's token on next sync,
  and the service worker makes it persistent) — enforced by the grep test
  `pwa/tests/no-innerhtml.test.js`; **(b) `Content-Security-Policy: default-src 'self'`
  on the static mount only** (Task 1; `/docs` stays exempt so Swagger loads).
- **Storage persistence is a feature, not a polish item** (I6.3): call
  `navigator.storage.persist()` during login; surface `persisted ? "saved on device" :
  "may be cleared"` in the sync bar; `navigator.storage.estimate()` pre-check before a
  download; handle `QuotaExceededError` with a real message instead of a half-downloaded
  route that renders as a blank list at a farm gate.
- **Blob URL lifecycle** (#6): one object URL per photo id, created on render, revoked
  on screen change **and** on tombstone removal — via `lib/urls.js`
  (`revocableUrls(prevIds, nextIds)`), never a per-render `createObjectURL` that pins
  blobs in memory for a whole shift.
- **Never fabricate offline.** Missing coords → the server-rendered placeholder card
  (the API returns a 200 image for NULL-coord locations — the client just displays it;
  it does NOT render placeholder logic itself, M13). Missing photos → empty states.
  The client never invents addresses, coords, or map data.
- **Honest docs.** Every README claim about what works offline is verified on a device
  against the HTTPS origin before it is written (Task 7 gate precedes Task 9).
- **UI floor for the job:** ≥44 px touch targets, high contrast, one-handed with a
  glove, and a **logout** affordance (M8: the token otherwise lives 30 days in IDB on a
  shared tablet). Functional v1 styling, not a design project.

## Server Contract Inventory (verified against the locked tests — consume, don't reinvent)

`GET /api/sync` (Bearer) returns **exactly five keys**: `{"me","routes","locations","stops","photos"}` —
**there is NO `deleted` array** (`test_routes_stops.py:539`). Tombstones are **rows that stay in
the snapshot forever with `deleted: 1`** (in-band int flag — **not a boolean**, M4; `test_sync_includes_tombstones`).

| element | exact field set | locked by |
|---|---|---|
| `me` | `id, username, display_name, role` | `test_sync_includes_me_with_current_role` |
| `routes[i]` | `id, code, name, created_at` | `logic.sync_payload` |
| `locations[i]` | `id, kind, name, address, lat, lon, maps_link, coords_source, created_at, updated_at` | `LOCK_LOC` (`test_routes_stops.py:451`) |
| `stops[i]` | `id, route_id, seq, kind, location_id, approach, directions_text, notes, updated_at, deleted` | `LOCK_SYNC_STOP` (:476) |
| `photos[i]` | `id, stop_id, uploaded_by, thumb_path, caption, client_uuid, created_at, deleted` | `LOCK_SYNC_PHOTO` (:488) — **no `updated_at`, no `path`** |

| need | contract |
|---|---|
| register / login | `POST /api/register` (signup code), `POST /api/login` → `{token}`; login failure is `401 {"error":"invalid_credentials"}` (the `_error` envelope!) |
| map thumbnail | `GET /api/locations/{location_id}/map-thumb` → `image/jpeg`, `Cache-Control: private, max-age=604800`; `404 {"error":"not_found"}`, `502 {"error":"tile_fetch_failed"}` (`test_mapthumb_endpoint.py`) |
| photo upload | `POST /api/stops/{stop_id}/photos` multipart (`file`, `caption?`, `client_uuid`) → **201**. **Replay semantics (I1, verified):** same stop + same uploader + same `client_uuid` → **201 again** (existing row, same `id`, no new files — a replay's caption is IGNORED); same uuid on a **different stop or uploader** → **409 `{"error":"uuid_conflict"}`**; replay whose original was soft-deleted → **201 with a NEW `id`** (partial unique index `WHERE deleted=0`). Upload against a deleted stop → `404 {"error":"not_found"}` (`main.py:632–636`) |
| photo reads | photo file/thumb GETs, Bearer required, **fetch→blob: — never token-in-query** (`test_photo_get_requires_bearer`) |
| field edits | `PATCH /api/stops/{id}` (`directions_text`/`notes`, driver-allowed, contributor-audited) → **200 `{"stop": {…9 keys…}}` — the PATCH response has NO `deleted` key and is a THIRD stop shape** (M3: `/full` = 10 keys incl. `photos`+`location`; `/sync` = 10 keys incl. `deleted`; PATCH = 9 keys). **Never merge a PATCH response as if it were a sync row** — take its `updated_at`, then re-pull. Non-driver fields → 403; bad values → `400 {"error":"invalid_field"\|"invalid_value"\|"invalid_approach"}`; unknown id → `404 {"error":"not_found"}` |
| ordering | **`/api/sync` is `ORDER BY id` — NOT route order** (I2). Route order lives only in `route_full`'s `STOP_ORDER_SQL` (`CASE kind WHEN 'yard' THEN 0 WHEN 'delivery' THEN 2 ELSE 1 END, seq ASC, id ASC`), and the seed has **two `seq=0` rows** (yard + delivery) — a naive `sort((a,b)=>a.seq-b.seq)` puts the **delivery plant first** and the whole round reads backwards. The client re-derives order via `lib/order.js` (Task 3) |
| never merge from `/full` | `logic.route_full` **excludes** deleted stops/photos (`WHERE s.deleted = 0`) — merging from it can never see a tombstone (#1 rule 5) |
| liveness | `GET /api/health` (no auth) → `{ok, mirror, mirror_age_s}` — sync bar shows "server ok" only |
| 405 trap | every unknown **non-GET** path answers `405 {"detail":"Method Not Allowed"}` once the static mount exists (I5.3, probed) — a stale client endpoint looks like "wrong verb" forever; `queue.js` treats 405 on a known path as terminal ("client too old") |

Exact photo GET paths and anything else not listed: read `server/app/main.py` — it is the contract.

## Architecture

```
pwa/
  public/               # THE SERVED ROOT — shipping files only (C1: leaks structurally impossible)
    index.html            # app shell (Task 1 placeholder → Task 2 real)
    app.js                # bootstrap: auth state, screens, sync bar, persist() call
    ui.js                 # screens + rendering (thin; textContent only)
    idb.js                # THIN: open/upgrade + get/put/delete + transact(ops) + DB_VERSION/store constants (#4)
    photos.js             # capture + upload transport (thin; logic in lib/)
    styles.css
    lib/                  # PURE modules — node:test territory
      sync-merge.js       # mergeBundle -> OPERATION LIST {put, del, delBlobs, conflicts} (I4)
      queue.js            # classifyResult + backoff + sanitizeQueue (I1/C3/#7)
      order.js            # orderStops — STOP_ORDER_SQL rule (I2)
      resize.js           # chooseResize(w, h, maxEdge=2048)
      plan.js             # planDownloads(bundle, haveBlobIds) -> urls[]; 502 thumb = skip, non-fatal (I4)
      syncbar.js          # syncBarState(prev, event) reducer (I4)
      urls.js             # revocableUrls(prevIds, nextIds) (I4/#6)
      group.js            # groupPhotos(stops, photos) + pending flags (preflight #2)
    sw.js                 # service worker: versioned shell precache (no imports — M10)
    manifest.webmanifest
    icons/                # generated by tools/make_icons.py (committed PNGs)
    .well-known/assetlinks.json   # TWA (Task 1 placeholder → Task 8 real; serving verified by probe)
  tools/make_icons.py     # NOT served
  tests/                  # node:test *.test.js + fixtures/ + no-innerhtml.test.js — NOT served
  twa/twa-manifest.json   # committed rebuild input (I7; keystore path/alias ONLY, passwords via env)
  keystore/               # gitignored; NAS-backed; NEVER under the served root
  dist/                   # gitignored (TWA project + APK)
  docs/device-checklist.md
```

**Serving (Task 1):** the FastAPI app mounts **`pwa/public`** at `/` — same origin as the
API: no CORS, SW scope covers everything, the existing tunnel hostname just works.
Implementation pins (I5, all probed): absolute path `Path(__file__).parents[2] / "pwa" / "public"`
(the launcher's cwd is `server/` — a relative directory resolves to `server/pwa` and raises);
`ROUTE_GUIDE_PWA` env override mirroring `ROUTE_GUIDE_PHOTOS`; **mount only if the directory
exists** (a missing dir with `check_dir=True` raises `RuntimeError` AT IMPORT and kills the
whole pytest suite, which imports `app.main` at module scope — warn + skip instead);
mount added **after** all API routes (insertion-order precedence verified real: API routes and
`/docs`+`/openapi.json` win); `html=True` (no SPA fallback — v1 has no history-API routes);
`.webmanifest` MIME is already `application/manifest+json` natively on Python 3.14.9 (M1 — the
`mimetypes.add_type` call stays as harmless insurance, not load-bearing); dot-directories ARE
served (`.well-known/` verified 200); CSP `default-src 'self'` on mount-served responses only.

**Data flow:** login (+ `persist()`) → "Download for offline" (the label, not "Download route
601-13" — `/api/sync` is a GLOBAL snapshot with no route filter, M7; the client filters by
`route_id`; v1 has one route and no route picker) → sync + planned photo/thumb fetches
(`planDownloads`: skip already-stored blobs, **a 502 `tile_fetch_failed` thumb is skipped
non-fatally** — one bad tile must not abort a route download) → IndexedDB → fully offline
browsing. "Sync now" / auto-on-online → pull → merge (op list) → push queue → refresh.
Queued work survives app restarts.

## Tasks

### Task 1: Server serves the PWA (public-root mount)

**Status: COMPLETE 2026-12-10 — commit `d0ce7b4`, review APPROVED (0 Blocking / 0 Major / 4 Minor; minors 1–3 folded into Task 2 STEP 0, #4 deferred to Task 9). Mount live-probed on local + https://routes.trihardgaming.com: / → 200 text/html + CSP, manifest MIME native, assetlinks 200, 4 leak paths 404, CSP absent on /api + /docs; service PID 7860.**

**Files:** Modify `server/app/main.py`, `.gitignore` (add `pwa/dist/` + `pwa/keystore/` NOW —
M5: Tasks 4–7 must not be able to commit build output), `README.md` (staged claim).
Create `pwa/public/index.html` (placeholder), `pwa/public/manifest.webmanifest` (valid minimal),
`pwa/public/.well-known/assetlinks.json` (placeholder — Task 8 replaces contents).

**Interfaces:** consumes: Starlette `StaticFiles`. Produces: `create_app()` mounts
`pwa/public` at `/` per the Serving pins above; CSP header on mount-served paths only.

- [x] **Step 1: Failing tests** (`server/tests/test_pwa_serving.py` — **8 tests; suite gate 106+8=114**):
  ```python
  def test_root_serves_index_html():        # 200 + text/html — NOT the placeholder copy (M2: Task 2 replaces it)
  def test_manifest_mime_registered():      # 200 application/manifest+json (native on 3.14.9 — M1)
  def test_api_routes_win_over_mount():     # GET /api/health 200; GET /api/nope -> 404 {"detail":"Not Found"} + application/json (M2); POST /api/nope -> 405 (I5.3)
  def test_mapthumb_still_served():         # minted user -> /api/locations/<id>/map-thumb -> 200 image/jpeg
  def test_missing_asset_404():             # GET /nope.js -> 404
  def test_wellknown_dir_served():          # /.well-known/assetlinks.json -> 200 application/json
  def test_repo_tree_not_served():          # GET /tests/fixtures/x.json, /tools/make_icons.py, /dist/x.apk, /keystore/x -> ALL 404 (C1)
  def test_csp_header_on_static_only():     # GET / carries CSP default-src 'self'; GET /docs does NOT (Swagger exempt)
  ```
- [x] **Step 2:** Run → FAIL (no mount).
- [x] **Step 3:** Implement per the Serving pins (absolute path + env override + exists-guard +
  CSP middleware scoped to mount-served paths). Placeholder `index.html` + minimal valid manifest
  + placeholder `.well-known/assetlinks.json`. `.gitignore` entries.
- [x] **Step 4:** Run → PASS. Full suite **114 green**. Also verify: suite imports fine with the
  `pwa/public` dir temporarily absent (exists-guard, I5.1 — scratch check, never committed broken).
- [x] **Step 5:** README: replace the "`GET /` answers 404" bullet with the staged-honesty claim
  ("serves a placeholder until the app shell lands — Task 2; working UI follows in Task 5").
- [x] **Step 6: Commit** — `feat: serve PWA public root from API origin (mount, CSP, leak tests)`

### Task 2: App shell, manifest, icons

**Status: COMPLETE 2026-12-10 — commits `a1c3842` (STEP 0: Task 1 review minors — segment-boundary CSP exempt, /apifoo assertion, docstring) + `21e0762` (shell, manifest, generated icons); review APPROVED (0 Blocking / 0 Major / 3 Minor — #1 maskable safe-zone art untested: ACCEPTED for v1 placeholder art, revisit with real branding at TWA; #2 moot — shell.test.js ruled in-plan; #3 dangling-ref scan is /icons/-only: folded into Task 5). node 12/12, pytest 114. Shell + icons live-probed without restart; STEP 0 CSP live after controller restart (PID 6832): /apifoo → 404 + CSP, /api/health exempt.**

**Files:** `pwa/public/index.html` (real shell), `pwa/public/manifest.webmanifest` (full),
`pwa/public/icons/*`, `pwa/tools/make_icons.py`, `pwa/tests/icons.test.js`, `pwa/tests/shell.test.js`.

**Interfaces:** installable manifest (standalone, `start_url: "/"`, 192/512 + maskable +
apple-touch icons); `make_icons.py` regenerates the PNGs (Pillow, server venv).

- [x] **Step 1:** `tools/make_icons.py` — Pillow route icon (high-contrast: rounded square, route
  line + pin motif); emits `icon-192.png`, `icon-512.png`, `icon-maskable-512.png` (safe-zone
  padding), `apple-touch-icon-180.png`. Commit script AND PNGs.
- [x] **Step 2: Failing tests** (`node --test "pwa/tests/*.test.js"`): `icons.test.js` — PNG IHDR
  dimensions == 192/512/512/180 (bytes 16–24 big-endian, no deps); manifest lists every emitted
  icon with correct `sizes`+`purpose`. `shell.test.js` (M11) — **every manifest icon AND the
  `<link rel="apple-touch-icon" href="/icons/apple-touch-icon-180.png">` + `theme-color` meta are
  referenced in `index.html`** (an unreferenced generated icon is an unused generated icon).
- [x] **Step 3:** Run → FAIL, implement shell + manifest: viewport/theme-color metas,
  `display: "standalone"`, `name: "Route Guide"`, `short_name: "Routes"`, `orientation:
  "portrait"`, icons array.
- [x] **Step 4:** Run → PASS. Installability verified at the Task-7 gate (Chrome install audit on
  the HTTPS origin).
- [x] **Step 5: Commit** — `feat: PWA app shell, manifest, generated icons (all referenced)`

### Task 3: Storage + sync engine (pure core) — the data-integrity task

**Status: COMPLETE 2026-12-10 — commit `c7c53f8` (21 files, +2445: 8 lib/idb modules, 9 test files, 3 fixtures, record_fixtures.py); review APPROVED (0 Blocking / 0 Major / 5 Minor, all non-gating) — 12/12 mutants KILLED by named tests, contract fidelity verbatim (merge rules 1–5, C3, full queue table, STOP_ORDER_SQL ordering, thin idb), fixture sha e902355a…66b8 verified + C1 re-probed (fixtures 404 live), recorder hygiene source-read (env/stdin token only, GETs only, self-checking `_assert_clean`), all 7 deviations ACCEPT. node 71/71, pytest 114. Minors #1 (empty-transact guard), #2 (PATCH application: 200 adopts updated_at / 404 drops edit AND stop), #4 (caller honours stored nextAttemptAt) → folded into Task 5; #3 (shared-location re-download — harmless, seed 1:1) and #5 (jitterless backoff — deliberate) accepted.**

**Files:** `pwa/public/lib/sync-merge.js`, `queue.js`, `order.js`, `plan.js`, `syncbar.js`,
`urls.js`, `group.js`, `pwa/public/idb.js`, `pwa/tests/sync-merge.test.js`, `queue.test.js`,
`order.test.js`, `plan.test.js`, `syncbar.test.js`, `urls.test.js`, `group.test.js`,
`pwa/tests/fixtures/` (recorded live payload + hand-built tombstone variants),
`pwa/tests/record_fixtures.py`, `pwa/tests/no-innerhtml.test.js`.

**Interfaces:**
- `mergeBundle(local, serverPayload, pendingEdits) -> {put: [...], del: [...], delBlobs: [...], conflicts: [...]}`
  — **PURE, returns an OPERATION LIST (I4)**; `idb.js` executes ops in one transaction and nothing
  else, so "tombstoned photo also drops its blob" is a node test. Merge rules (**verbatim from
  the review's Focus answer #1 — these are the contract**):
  1. **stops** — key by `id`. `deleted === 1` (INT, M4) → remove locally **and drop its thumb
     blob**; also remove any local stop id absent from the payload. `updated_at` is server-generated,
     second-resolution, and **bumped by the delete** (`main.py:588`) — it may order a stop write vs a
     stop delete, but **never use it for "server newer → overwrite"** (a same-second tie silently
     skips a real change). The payload is a FULL SNAPSHOT: take the server row verbatim, apply pending
     edits on top **of rows that still exist**; use `updated_at` only to populate the conflict list.
  2. **photos** — key by `id` when present, **by `client_uuid` for optimistic local rows** (an offline
     photo has no server id; keying only by `id` duplicates every photo after its first sync).
     `deleted === 1` → remove + drop the full blob AND the thumb blob. **Photos have no
     `updated_at`** — a photo tombstone is absolute; no timestamp comparison exists or is needed.
  3. **locations / routes** — upsert only. No `deleted` field, no delete endpoints; **never remove
     them** (a stale location is harmless; a vanished one breaks every stop referencing it).
  4. **`me`** — replace verbatim (role changes drive the UI).
  5. **Never merge from `/api/routes/{code}/full`** — it excludes deleted rows; tombstones invisible.
- **PRECEDENCE (C3, stated once, here):** `tombstone (existence) > pending edit (field value) >
  server row`. A pending edit or queued photo whose target row is tombstoned is **dropped with a
  user-visible reason** ("this stop was removed") — never retried. Without this rule, a two-driver
  sequence (A edits offline → server deletes the stop → A syncs) resurrects the stop and PATCHes a
  404 forever, or routes a relief driver to a farm the dispatcher removed.
- `queue.js` — PURE: `classifyResult(status, body) -> 'success' | 'retry' | 'terminal' | 'session'`
  implementing the **full status→action table (I1/#2, verified)**:

  | result | action |
  |---|---|
  | 201 (new **or replay** — a matching-uuid replay IS a 201, never a 409) | `markSuccess`; adopt returned `photo.id` + `caption`; reconcile the optimistic row by `client_uuid` |
  | 409 `uuid_conflict` (cross-stop/uploader — the ONLY 409 that exists) | **quarantine** + "photo belongs to another stop"; **never success** (marking it success silently discards a photo) |
  | 401 `{"detail":"unauthorized"}` | **pause the ENTIRE queue** + re-login prompt + resume on success — NOT per-item quarantine (a 30-day token expiring offline must not silently drain the queue into "failed") |
  | 413 `file_too_large\|too_many_pixels` (fires BEFORE auth — an expired token can produce a 413), 415 `not_an_image`, 400 `missing_fields\|invalid_*`, 404 `not_found`, 403, 405 | **terminal** — drop/quarantine with the specific message; never retry |
  | 429 `throttled` | backoff, honour `Retry-After` |
  | 5xx / network throw | retry via `nextAttemptAt(attempts)` (monotonic backoff) |

  PATCH table: 200 → success (clear pending, take `updated_at`); 400/403/404/405 → terminal
  (**404 → drop the edit AND the stop** — C3); 401 → pause. Plus `sanitizeQueue` (#7): a torn or
  legacy queue record on load is dropped with a reason, not a crash.
- `order.js` — `orderStops(stops)` implementing the exact `STOP_ORDER_SQL` rule (yard CASE 0,
  delivery CASE 2, else 1; `seq ASC, id ASC`); tested against the recorded fixture: **yard first,
  delivery plant last** (I2 — the seed's two `seq=0` rows make the naive sort wrong).
- `group.js` — `groupPhotos(stops, photos)` → `{stopId: photos[]}` + per-stop pending-photo flags
  (preflight issue 2 — the review's named extraction; Task 5 renders ONLY this output, so the
  per-stop photo counts and badges are tested here, not in the UI).
- `plan.js` — `planDownloads(bundle, haveBlobIds) -> urls[]`: skip stored blobs; **502
  `tile_fetch_failed` thumb = skip, non-fatal**; a partial download is a first-class state (the UI
  must be able to say "incomplete — N of M", #7).
- `syncbar.js` — `syncBarState(prev, event)`: idle/syncing/offline/error/paused + persisted-status
  string; the reducer behind "a dead radio must never produce a spinner".
- `urls.js` — `revocableUrls(prevIds, nextIds)`: one object URL per photo id; revoke on screen
  change and on tombstone removal.
- `idb.js` — THIN: `open/upgrade + get/put/delete + transact(ops)`; exports `DB_VERSION` +
  store-name constants so a test can assert the schema contract (#4). No logic lives here.
- Recorder hygiene (M9): `record_fixtures.py` takes the token via **stdin or env — never argv**
  (argv is in process listings and shell history — the server review's `--token` lesson), issues
  **GETs only**, and the redaction normalizes the `me` block (`username`/`display_name` → `"driver"`)
  — the recorded fixture otherwise holds nine real farm addresses.

- [x] **Step 1:** Record fixtures against the LIVE server: `fixtures/sync-601-13.json` (real
  bundle: 1 route, 9 locations, 9 stops, photos empty today, tombstone rows empty) + one recorded
  map-thumb header set. **Keep the recording byte-identical forever**; tombstone cases are
  **separate hand-built variants** (`fixtures/sync-tombstone-variant.json`) because the recording
  can't contain tombstones that don't exist yet (C2). Commit fixtures; verify no token/password
  inside and `me` normalized.
- [x] **Step 2: Failing tests** (`node --test "pwa/tests/*.test.js"`): merge — tombstone removal +
  **blob drop** (stop and photo), absent-id removal, optimistic photo keyed by `client_uuid`,
  locations/routes never removed, `me` replaced, conflict list populated, pending-edit-wins
  **only on field values of existing rows**, tombstone-beats-pending (the C3 sequence); queue —
  every row of the status table via fake transport (201-replay adopts id/caption, 409 quarantine,
  401 pauses the WHOLE queue, each terminal class, 429 backoff, 5xx retry), `sanitizeQueue`;
  order — yard first / plant last on the recorded fixture; plan — skip-stored, 502 non-fatal,
  incomplete counting; syncbar — reducer transitions incl. the persisted-status string
  ("saved on device" / "may be cleared"); urls — revoke-on-screen-change and revoke-on-tombstone;
  group — per-stop photo grouping + pending flags; `no-innerhtml.test.js` — grep
  `pwa/public/**/*.js` for `innerHTML` → zero.
- [x] **Step 3:** Run → FAIL, implement, Run → PASS.
- [x] **Step 4: Commit** — `feat: pure sync core — op-list merge, ordering, queue classification, download planning`

### Task 4: Photo pipeline

**Status: COMPLETE 2026-12-10 — commit `b973488` (4 files, +880: lib/resize.js, photos.js, resize.test.js, photos.test.js); review APPROVED (0 Blocking / 0 Major / 3 Minor + 3 nits) — mutants **9/9 KILLED**, delegation PROVEN (zero status literals in photos.js; processQueue sole result handler; adoption keys from photoKey/blobKeysForPhoto; previews from revocableUrls), thinness + injectability confirmed (fakeDocument/fakeBitmap/canvasFactory — no browser in node tests), node **113** (71+7+35; 35=17+12+6 exact), pytest **114**. Minors #1 (partial-store guards can duplicate/lose rows), #2 (moveBlob throw escapes a successful 201), #3 (crash window is ZERO rows — adapter must bind put+del via idb.transact) + Task-3 minors #1/#2 → **Task 5 STEP 0**; Task-3 #4 (nextAttemptAt honoring) + the transact binding are **Task 5 body requirements**; nits 4–6 accepted (same-pure-function double classify; under-cap HEIC → terminal 415 is a documented consequence of deviation #5; real browsers always call toBlob back).**

**Files:** `pwa/public/lib/resize.js`, `pwa/public/photos.js`, `pwa/tests/resize.test.js`,
`pwa/tests/photos.test.js`.

**Interfaces:** `chooseResize(w, h, maxEdge=2048) -> {scale}` — PURE (client downscale is
bandwidth-only; the server re-encodes q85 + strips EXIF anyway — 2048 vs the spec's ~1600 is a
named deviation, M6a). `uploadPhoto(transport, stopId, blob, caption, uuid)` — injectable
transport; result handling delegates to `classifyResult` (Task 3); 201 → adopt `photo.id`/`caption`
+ reconcile the optimistic row by uuid; 409 → quarantine message; 401 → pause signal; terminal
classes → specific messages. Capture: `<input type="file" accept="image/*" capture="environment">`
(camera) **plus a separate gallery input** — the spec's "one input presents both natively" is false
on iOS; two inputs is the fix (keep). `createImageBitmap` EXIF-aware; canvas resize per
`chooseResize`; **any canvas failure → fall back to original bytes** (server does `exif_transpose`).
Previews via `urls.js`.

- [x] **Step 1: Failing tests:** resize decisions (incl. no-op under cap); photos — the full status
  table against a fake transport with call-log assertions; optimistic-row reconciliation; canvas-failure
  fallback path (injectable bitmap factory).
- [x] **Step 2:** Run → FAIL, implement, Run → PASS (`node --test "pwa/tests/*.test.js"` — quoted;
  preflight issue 3). Server suite still green at **114** (no server changes).
- [x] **Step 3: Commit** — `feat: camera/gallery capture, resize, idempotent upload queue`

### Task 5: UI (screens, sync bar, offline states)

**Status: COMPLETE 2026-12-10 — commits `ac4f88e` (STEP 0 folded minors: transact guard, lib/patch.js incl. 404-drops-stop, widened scan, required store guards + moveBlobFailed, replacePhoto seam) + `529caac` (five screens, lib/errors.js dual-envelope, readyItems, getAllRecords); review APPROVED (0 Blocking / 0 Major / 5 Minor / 3 nits) — mutants 9/10 KILLED (S8 = known untested-shell coverage gap, NOT a defect: committed adapter is a single transact, inspection-verified), node 132/132 re-derived file-for-file via git-archive scratch (113→126→132), pytest 114. SMOKE DONE on Chrome 158 headless CDP vs ephemeral replica (Obscura DISQUALIFIED — stub IDB, reviewer independently reproduced: open never fires success): 10 steps all ok, consoleErrors [], yard-first/delivery-last DOM order, PATCH applied (IDB '4411'), photo 201 adopted uuid:→id:1, offline banner + phase-offline dot + NO spinner, logout → all 7 stores 0 with 10-logged-out.png BYTE-IDENTICAL to 01-login.png. Green tile RESOLVED: driver's single-colour (40,140,90) test JPEG rendered correctly (getcolors → 1 entry). Deviations #1–#7 ALL ACCEPT — #1 blob:-blocked re-probed live with a real securitypolicyviolation event, zero createObjectURL in shipped code, urls.js decisions intact. Minors 1–5 + nit 1 (S8 grep-binding test, runDownloads dead-code duplication in app.js, sign-out confirm when queue non-empty, isDeleted single-source, sync-pull through classifyResult, MAX_BACKOFF_MS import) → **folded into Task 6 STEP 0**; nits 2–3 informational.**

**Files:** `pwa/public/ui.js`, `pwa/public/app.js`, `pwa/public/styles.css`; modify
`pwa/public/index.html` (preflight issue 6 — all paths fully qualified).

**Interfaces:** screens — **login** (username/password; registration folds in the signup code;
calls `navigator.storage.persist()` on success and stores the token), **download** (progress;
"incomplete — N of M" state on partial), **stop list** (renders `orderStops` output ONLY — I2;
name; approach badge color-coded pull-in/back-in/drive-through/NULL; thumbnail incl. server-rendered
placeholder cards; photo count; pending badge), **stop detail** (big Maps button →
`window.open(saved maps_link)`; photo grid; add-photo camera/gallery; notes + directions textareas →
save queues a PATCH with pending indicator; **logout**), **sync bar** (`syncBarState` output: last-sync
time, pending count, online/offline/paused dot, "Sync now", **"saved on device" vs "may be cleared"**
persistence status). Offline banner when `navigator.onLine === false` or a sync fails. Error
renderer reads **both envelopes** (I5). **All server text via `textContent`** (the no-innerhtml test
guards it). "Download for offline" label (M7 — global snapshot, client filters `route_id`, no route
picker in v1). Vanilla DOM, one CSS file, ≥44 px targets.

- [x] **Step 1:** Implement against the Task-3 core — the UI renders state and dispatches intents
  (stop list renders `orderStops` output; photo counts/grids render `groupPhotos` output);
  any logic found here belongs in `lib/` (move it, test it there).
- [x] **Step 2:** Obscura smoke on PC1 against `http://127.0.0.1:9125/` (localhost IS a secure
  context — fine for smoke; the Task-7 gate uses the HTTPS origin, I6.1): login → download → stops →
  detail with screenshots; fix what the screenshots show.
- [x] **Step 3:** Server suite green at **114**; `node --test "pwa/tests/*.test.js"` green.
- [x] **Step 4: Commit** — `feat: PWA screens — login, offline download, stop cards, edits, sync bar, logout`

### Task 6: Service worker

**Status: COMPLETE 2026-12-10 — commits `04abf4d` (STEP 0: runDownloads is the SHIPPED table via {store,onEntry} — the hand-written 502 copy deleted from app.js; sync-pull through classifyResult; isDeleted single-sourced int-1-only; signOutConfirm tested; app-wiring grep tests; MAX_BACKOFF_MS) + `0e82f83` (sw.js 110 lines: VERSION→versioned cache, install addAll of 21 URLs = shell refs + all 14 graph-walked modules, activate prunes older shells + clients.claim, /api bypassed BEFORE any cache, shell cache-first w/ honest 503, no skipWaiting, import-free M10; sw.test.js 10 tests incl. a vm harness executing the REAL sw.js with stub globals — 5 /api shapes never respondWith, pre-seeded /api/sync cache entry never served; app.js feature-detected registration + driver-tapped update banner). Review APPROVED (0/0/3 Minor/2 nits) — mutants **12/12 KILLED**, import graph independently re-derived exact both ways, live 21/21 → 200 with correct MIME. node **156/156**, pytest **114**. Minors (503 branch untested, quote-sensitive precache parser, report wording) → micro-fix round. Deviations #1–#5 ALL ACCEPT.**

**Files:** `pwa/public/sw.js`; modify `app.js` (registration + update banner).

**Interfaces:** `sw.js` with a `VERSION` constant; install precaches the shell list; activate prunes
old caches; fetch handler: **shell = cache-first (versioned), everything else = network-only — and
`/api/*` is always bypassed** (single source of truth; asserted by test, M12, not trusted from prose).
Update flow: new VERSION detected → banner "Reload for update" (conservative; no auto-`skipWaiting`
loops). `sw.js` stays import-free (globals only) so `node --check`'s classic-script parse is valid —
noted in the test file (M10).

- [x] **Step 1: Failing test** `pwa/tests/sw.test.js`: `sw.js` parses (`node --check`); **two-way
  diff** — every `src`/`href` in `index.html` is in the precache list AND every precache URL exists
  on disk (a renamed import = offline shell loads, then a blank screen; M12); fetch-handler source
  bypasses `/api/`; VERSION present and bump-detectable.
- [x] **Step 2:** Run → FAIL, implement, Run → PASS (`node --test "pwa/tests/*.test.js"` — quoted;
  preflight issue 3). Server suite untouched at **114** (no server changes).
- [x] **Step 3: Commit** — `feat: service worker — versioned shell precache, /api bypass, conservative updates`

### Task 7: Device gate (mandatory before any shipping claim)

**Files:** `pwa/docs/device-checklist.md`; results appended with dates.

**Stage A — PC1 Chrome against `https://routes.trihardgaming.com` (BLOCKING; Derek's earlier
decision was PC1-first testing):** the HTTPS origin is mandatory — `http://<ip>:9125` is not a
secure context: **no service worker, no install prompt, no standalone launch** (I6.1; localhost is
the only allowed http origin, and that's Task 5's smoke, not this gate). Rows: login +
`persist()` → "saved on device"; full download with progress; **devtools offline**: all 9 stops
browse, thumbnails render (3 placeholder cards, 2 "approx — verify on site" bands — numbers verified
against `seed/stops.csv`), queued edits survive restart; **two-device LWW (I6.2):** driver A edits
notes offline, driver B edits the same field on another device/browser profile, A syncs — documented
outcome must match the README claim Task 9 writes (an unexercised claim violates the honest-docs
rule); clear-site-data → app says "not downloaded", never an empty stop list (I6.3); **partial
download:** kill the network mid-download → "incomplete — N of M" (not 6 of 9 presented as whole);
logout clears the token; SW update banner flow.

**Stage B — Galaxy Tab S6 (before README shipping claims; Derek-assisted when ADB-over-OpenVPN is
down — the gate is the device, not the transport):** Add-to-HS install → standalone launch + icon +
splash; **real camera capture** at a stop → queued → survives restart; Maps link-out opens (needs
signal by nature — recorded as such, not a failure); real Android IDB eviction behavior spot-check;
the queue-survives-restart and offline rows re-run on-device.

- [ ] **Step 1:** Write the checklist file with every row above.
- [ ] **Step 2:** Execute Stage A; document results + anomalies with dates. **No Task 8/9 claim
      ships before Stage A passes.**
- [ ] **Step 3:** Execute Stage B when the tablet is reachable; document. **No README shipping
      claim before Stage B passes.**
- [ ] **Step 4: Commit** — `docs: device gate results (stage A [+ B])`

### Task 8: TWA — the actual Android app

**Files:** `pwa/twa/twa-manifest.json` (committed), `pwa/public/.well-known/assetlinks.json`
(replaces placeholder — committed), `README.md`, `.gitignore` (entries added in Task 1, M5);
`pwa/dist/` (gitignored: TWA project + APK), `pwa/keystore/` (gitignored; NAS-backed).

**Interfaces:** consumes `npx @bubblewrap/cli` (v1.27.0, Google's official tool, Apache-2.0 —
verified source; requires Node ≥18 ✓ 24.22.3 and **JDK 17 exactly** — Unity's OpenJDK is
**Temurin 17.0.18 ✓ no conflict**, reviewer-verified). Produces: signed APK, package
`com.trihardgaming.routeguide`, launched from `https://routes.trihardgaming.com/`.

**Environment pins (I7, all reviewer-verified):**
- **Dedicated SDK copy — do NOT let Bubblewrap mutate Unity's SDK.** build-tools is 36.0.0-only in
  Unity's tree; Bubblewrap pins its own `buildToolsVersion`/AGP and will install into whatever SDK
  root it's pointed at. Copy (or `sdkmanager --sdk_root`) a dedicated tree outside
  `D:/Unity/.../AndroidPlayer/SDK`, point Bubblewrap there, and record the choice in the README —
  a Unity upgrade/verify-install would otherwise reset the mutation mid-project. SDK path contains
  no spaces ✓ (Bubblewrap's known trap).
- **`--directory pwa/dist/twa`** — `bubblewrap init` defaults to the CWD, which would drop the whole
  generated Gradle project in the repo root for the next `git add -A`.
- **`pwa/twa/twa-manifest.json` IS the rebuild input — commit it** (keystore path/alias only;
  passwords via `BUBBLEWRAP_KEYSTORE_PASSWORD`/`BUBBLEWRAP_KEY_PASSWORD` env, never in the file).
  Without it, re-signing or a version bump needs a hand-rebuilt project.
- Task 8 depends on the **deployed public hostname** (init fetches the manifest over HTTPS): a
  tunnel outage or a Task-1 regression surfaces as a confusing `fetch failed` at `init` — check
  `https://routes.trihardgaming.com/manifest.webmanifest` → 200 first.

- [ ] **Step 1:** Pre-flight: manifest URL 200; dedicated SDK tree in place; `bubblewrap init
      --manifest https://routes.trihardgaming.com/manifest.webmanifest --packageName
      com.trihardgaming.routeguide --directory pwa/dist/twa` (JDK/SDK env pointed at the pins).
      Record the CLI version in the README.
- [ ] **Step 2: Keystore discipline (two-place rule):** generated keystore → `pwa/keystore/`
      (gitignored) AND `\\192.168.50.28\AI\route-guide\twa-keystore\`; README documents both paths +
      the failure mode: **lose it = new signature = every device uninstalls/reinstalls.** The
      keystore must never be under `pwa/public/` (C1 — structurally enforced by the layout).
- [ ] **Step 3:** Bubblewrap's generated `assetlinks.json` → commit to `pwa/public/.well-known/`
      (public information; served — Task 1's `test_wellknown_dir_served` covers it).
- [ ] **Step 4:** `bubblewrap build` → signed APK in `pwa/dist/` (gitignored); README documents
      sideloading: `adb install` (platform-tools adb) or transfer-and-tap on driver phones.
- [ ] **Step 5: Device verify (I6.4):** install on the tablet/phone → launches FULLSCREEN standalone
      (no URL bar) → **download the route INSIDE the TWA first** (a TWA runs in the APK's own
      storage partition — browser-gate data does NOT carry in; testing airplane mode without an
      in-TWA download "fails" for the wrong reason) → offline rows hold.
- [ ] **Step 6: Commit** — `feat: TWA Android packaging — twa-manifest, assetlinks, keystore discipline`
      (committed: twa-manifest.json + assetlinks + README; NOT the APK/keystore binaries).

### Task 9: Docs truth-up + handoff

**Files:** `README.md`, `docs/superpowers/specs/2026-12-09-route-guide-design.md` (amendment),
`D:\AISHIT\AGENTS.md` (Route Guide row), ledger.

- [ ] **Step 1:** README PWA section: install (browser Add-to-HS + TWA APK path), what works
      offline (**only** what the gate verified, with dates — Stage A/B distinction stated), sync
      semantics (tombstone > pending > server precedence; documented LWW — **only if the I6.2
      two-device row passed**), persistence status wording, logout, partial-download states, the
      token threat-model note (textContent + CSP controls), honest gaps: no check-off/progress, no
      push, iOS unverified, `/docs` still publicly reachable (decision stands: keep for v1).
- [ ] **Step 2: Amend the spec** — TWA/APK is NOT in the spec's v1 scope (spec = installable PWA,
      Play Store explicitly later); it's justified by Derek's 2026-12-09 directive ("the actual app
      for android") — add the amendment so the documents agree (reviewer sanity-check).
- [ ] **Step 3:** Remove/replace any remaining "GET / answers 404" claims (Task 1 staged them; the
      root now serves the real app).
- [ ] **Step 4:** AGENTS.md row: PWA live, APK path, keystore NAS location, gate reference.
- [ ] **Step 5: Commit** — `docs: PWA v1 shipped — README, spec amendment, AGENTS row, handoff`

## Spec deviations (named, per M6 — documented so the next reviewer doesn't re-open them)

| # | spec says | plan does | why |
|---|---|---|---|
| a | client resize cap ~1600 px | 2048 px | server re-encodes q85 + strips EXIF regardless; the cap is bandwidth-only; 2048 keeps modern-phone quality |
| b | photos/thumbs in the **Cache API** | IndexedDB blobs | photo GETs require a Bearer header; the Cache API is URL-keyed and would force token-in-query (forbidden by `test_photo_get_requires_bearer`) |
| c | per-route "✓ cached / needs signal" badge | sync bar + persistence status replaces it | one global snapshot (M7) — a per-route badge promises a filter the API doesn't have |
| d | v1 scope = installable PWA; Play Store later | TWA/APK added (Task 8) | Derek's directive 2026-12-09 ("the actual app for android"); spec amended in Task 9 Step 2 |
| e | (CSP was my backlog) | CSP on the static mount IN v1 (Task 1) | security review #6: the XSS exfil path via driver-writable notes is real; CSP + textContent discipline are cheap and belong in v1 |

## Out of scope (deliberately)

- Stop check-off / progress tracking (phase 2 per spec — no server schema changes in this plan).
- Push notifications; multi-device real-time sync (documented LWW only).
- Route management UI, user management UI (admin stays CLI/API for v1).
- iOS verification; Play Store submission (Derek's $25-account decision, later).
- Token refresh flow; service log rotation.
- CSP beyond `default-src 'self'` on the static mount (reported-urls etc. are backlog).

## Review-fix changelog (2026-12-09, plan-review-report.md → this revision)

| Finding | Where it landed |
|---|---|
| **C1** whole `pwa/` tree served publicly (fixtures/keystore/APKs world-readable on the LIVE hostname) | Architecture restructured: served root = `pwa/public/` (shipping files only; tests/tools/keystore/dist structurally outside); Task 1 `test_repo_tree_not_served` (4 paths → 404) |
| **C2** merge written against a nonexistent `deleted` array; real tombstones are in-band `deleted:0\|1`; photos have no `updated_at` | Contract Inventory now carries the exact five-key payload + per-element field sets (locked-test line refs); Task 3 merge rules rewritten verbatim from Focus #1 (incl. optimistic-photo `client_uuid` keying, int-not-bool, updated_at never decides overwrite); separate hand-built tombstone fixtures (recording stays byte-identical) |
| **C3** "pending wins per field" resurrects server deletes → infinite PATCH-404 | Precedence stated once in Task 3: tombstone(existence) > pending(field value) > server row; tombstoned targets drop with user-visible reason; 404 = terminal class in the queue table |
| **I1** 409/replay misread; no terminal classes | Full status→action table verbatim in Task 3 (replay = **201** adopting id/caption; 409 = cross-stop/uploader only → quarantine, never success; 401 pauses the WHOLE queue; 413/415/400/404/403/405 terminal; 429 honours Retry-After); Task 4 delegates to `classifyResult` |
| **I2** sync is ORDER BY id; two seq=0 rows → naive sort starts at the delivery plant | `lib/order.js` `orderStops` (STOP_ORDER_SQL rule) + fixture test (yard first, plant last); Task 5 renders only its output |
| **I3** `node --test pwa/tests/` fails on node 24 (dir arg resolves as module) | Every task's command fixed to `node --test "pwa/tests/*.test.js"` (quoted); no-package.json constraint stated (also M14) |
| **I4** merge-apply + six more logic leaks in idb.js/ui.js | `mergeBundle` returns an op list `{put, del, delBlobs, conflicts}`; `idb.js` = transact(ops) + DB_VERSION/constants; extracted to lib/: `order.js`, `classifyResult`, 401-pause, `plan.js` (502-thumb non-fatal), `syncbar.js`, `urls.js`, `sanitizeQueue` |
| **I5** mount sharp edges: import-time crash on missing dir; cwd-relative path; 405s; dual envelopes | Task 1 pins: exists-guard (warn+skip), absolute `parents[2]/"pwa"/"public"` + `ROUTE_GUIDE_PWA` override, `POST /api/nope → 405` test case, 405-terminal in queue; Global Constraints carry the two-envelope rule for the UI error renderer |
| **I6** gate: HTTPS origin mandatory; LWW claim unexercised; eviction unhandled; TWA separate storage | Task 7 restructured (Stage A PC1-Chrome-on-HTTPS blocking per Derek's PC1-first decision; Stage B tablet before shipping claims); `persist()`/estimate/QuotaExceeded rows in Constraints + Tasks 5/7; two-device LWW row; clear-site-data + partial-download rows; Task 8 Step 5 downloads INSIDE the TWA first |
| **I7** TWA: SDK mutation risk; init CWD pollution; twa-manifest uncommitted; deployed-hostname dependency | Task 8 Environment Pins: dedicated SDK tree (never Unity's), `--directory pwa/dist/twa`, `pwa/twa/twa-manifest.json` committed (paths/alias only, env passwords), manifest-URL pre-flight check; JDK 17.0.18 == Bubblewrap's exact requirement (no conflict) |
| **M1** Python 3.14.9; `.webmanifest` MIME already native | Task 1 test comment + Serving pins: `add_type` = harmless insurance, not load-bearing |
| **M2** over-specified Task-1 assertions | Root test asserts 200+text/html (not copy); `/api/nope` asserts `{"detail":"Not Found"}` + status (not `not_found` envelope); POST→405 case added |
| **M3** three stop shapes; PATCH response ≠ sync row | Contract Inventory row + Task 3 rule: never merge a PATCH response; take `updated_at`, re-pull |
| **M4** `deleted` is int 0/1; nullables everywhere | Task 3 rules + Contract Inventory ("INT, not a boolean") |
| **M5** .gitignore ahead of the action | `pwa/dist/` + `pwa/keystore/` entries moved into Task 1 |
| **M6** unnamed spec deviations | "Spec deviations" table (a–e) incl. the Cache-API-vs-IDB rationale and the iOS capture-input note |
| **M7** "Download route 601-13" is fiction (sync is global) | Relabeled "Download for offline"; client filters `route_id`; no route picker in v1 (Data Flow + Task 5 + Contract Inventory) |
| **M8** no logout / persist / QuotaExceeded | Logout in Task 5 screens + gate row; persist/estimate/quota in Global Constraints + Tasks 5/7 |
| **M9** recorder hygiene | Task 3: token via stdin/env never argv; GETs only; `me` block normalized to `"driver"` |
| **M10** `node --check` classic-script limit | Task 6: sw.js stays import-free; constraint noted in the test file |
| **M11** generated icons unreferenced | Task 2 `shell.test.js`: every manifest icon + apple-touch-icon link + theme-color referenced in index.html |
| **M12** SW test weaker than the failure it guards | Task 6: two-way precache↔index.html diff + `/api/` bypass asserted from source |
| **M13** placeholder-card wording; checklist numbers | Constraints reworded (client displays the server-rendered card); 3 placeholders / 2 approx bands / 9 stops confirmed against `seed/stops.csv`, kept |
| **M14** package.json trap | Global Constraints: no `pwa/package.json` (publicly fetchable under a served root; ESM detection makes it unnecessary) |
| Security #6 (XSS exfil via notes; blob pinning) | Global Constraints: textContent-only + `no-innerhtml.test.js` grep + CSP on the static mount (Task 1) — v1, not backlog; `revocableUrls` lifecycle |
| Sanity: suite count, spec scope, ordering | Task 1 gate stated as 106+8=114; spec amendment for TWA in Task 9 Step 2; ordering confirmed coherent (Task 3 independent of Task 1 — fixtures come from the live API; Task 8 depends on the deployed hostname) |
| "Already right — do not fix" list | Preserved: contract-consumption rule, recorded fixtures, fetch→blob:, injectable transports, zero deps, SW never caching API responses, camera+gallery inputs, canvas-failure fallback, gate numbers, keystore two-place rule, APK uncommitted |
| **Preflight issues 1–6** (revision 3) | 1: `syncbar.test.js`/`urls.test.js` in Task 3 Files + Step 2 coverage; 2: `lib/group.js` (`groupPhotos` + pending flags) in tree, Task 3 interfaces + tests, Task 5 renders only its output; 3: quoted `node --test "pwa/tests/*.test.js"` stated in Tasks 4/6 Step 2; 4: Task 1 Step 5 → "app shell lands — Task 2; working UI follows in Task 5"; 5: global wording → "Tasks 2–9 add no server tests — the suite stays at 114" + Task 4/5/6 gates state 114; 6: Task 5 Files fully qualified; M7 changelog ref corrected to Data Flow |
