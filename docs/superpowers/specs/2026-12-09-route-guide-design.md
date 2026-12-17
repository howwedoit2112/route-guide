# Route Guide — design doc (working title: "Route Guide" / milk-round stop guide)

Date: 2026-12-09
Status: APPROVED and implemented 2026-12-09 → 2026-12-16 (server v1, PWA v1, TWA APK).
Amendment 2026-12-16: see "Amendment — TWA APK" at the end.
Host decision: **PC1 first** (Derek, 2026-12-09: "let's do testing on pc 1 for now")

---

## Intent and why

A route-first reference app for Derek's milk-hauling rounds (Foremost Farms). The goal,
in his words: **"anyone can pick up any of the rounds at any time without ever having been
there before."** A relief driver — or Derek on a round he hasn't run in months — opens the
app, picks a route, sees the farms **in pickup order**, taps a farm, and gets:

- its **location** (map pin + "open in Google Maps"),
- **directions** written by someone who knows the place, and
- a **photo gallery** of that farm's specifics — the approach, the gate, the dock, the wash
  rig — because **"every farm is different: some you pull into, some you back into, and some
  of the wash systems are different."**

That farm-specific "here's how *this* one works" is the whole point. A map pin can't tell a
new driver to back into the left stall or that this farm's wash system is unlike the others.

It must work **offline**, because rural Indiana farm sites are dead zones and the moment a
new driver needs the info is exactly when there's no signal.

## Goals

1. Route → ordered stop list → stop detail (location, directions, photos, notes).
2. **Shared knowledge base:** any driver with an account can view every route/stop and
   upload photos + directions; everyone sees everyone's contributions.
3. **Offline-first:** open a route once with signal → it caches fully (stops, directions,
   photos, map thumbnails) → works with no bars. A per-route badge shows **✓ cached** vs
   **needs signal**.
4. **No install for relief drivers:** a web app (PWA) that opens in any phone browser and
   can be added to the home screen.
5. **Photos:** capture from camera *or* pick from gallery (Android/iOS present both natively),
   compressed on upload, stored efficiently, viewable offline.
6. **Reachable from anywhere** without opening a port on the locked-down NAS/rig.

## Non-goals (v1)

- **Not** a turn-by-turn navigation app (deep-link out to Google Maps for that).
- **Not** integrated with the employer's manifest / Ever.Ag system — that's a walled-off
  company system; this is a separate knowledge base. (Derek can't and shouldn't wire his
  custom app into the chain-of-custody manifest.)
- **Not** an operational manifest — no barcode sample/seal scanning, barn tickets, or payroll.
- **No** embedded live/interactive map in v1 (phase-2 candidate).
- **No** real-time GPS tracking of drivers.

## Anti-goals (would make this a failure even if it "works")

- Must **not** depend on the server at the moment of need (dead zones) — offline cache is
  mandatory, not a nicety.
- Must **not** expose the NAS or rig beyond a single tunnel endpoint; **no new open ports**
  (Derek locked the NAS to VPN-only on purpose).
- Must **not** reuse the NAS Postgres superuser; the app gets its own restricted role.
- Must **not** require relief drivers to install anything or run a VPN.

## Constraints

- Rural dead zones → offline is a hard requirement.
- Relief drivers use their **own** phones (mixed iOS/Android), possibly once → PWA/web.
- Rig security: NAS is VPN-only, no port-forwards, UPnP off → access via **Cloudflare
  tunnel** (outbound-only, HTTPS), the same pattern FuelLog and WatchParty already run.
- **PC1 is the build/test host** (Derek's choice). Production data promotes to the NAS.
- Derek's standing rule: **verified sources only** — no unvetted dependencies or APKs.
- Reuse proven patterns: `selfhosted-app-backend` (FuelLog: FastAPI + auth + offline sync +
  tunnel) and `nas-postgres-archive` (DB security: restricted non-superuser role).

## Approaches considered

- **A. PC1 server (FuelLog-style), data promotes to NAS — CHOSEN.**
  Server runs on PC1 loopback, exposed via the existing Cloudflare tunnel pattern. Builds
  and tests start PC1-local (SQLite); production swaps the data layer to NAS Postgres +
  photos in a NAS ZFS dataset. *Why:* fastest to stand up, proven end-to-end on this rig,
  needs no NAS elevation to begin, and matches "testing on PC1 for now." The NAS still
  owns the data in production — PC1 is just the front door.
- **B. Everything on the NAS (TrueNAS app + tunnel runner on the box).**
  Single machine, most reliable (NAS is the 24/7 box), truly "all on the NAS." *Why not now:*
  needs elevation + installing a tunnel runner on the NAS; more setup before anything works.
  **Revisit for production** if Derek wants the server itself off PC1.
- **C. Cloud-only (Cloudflare Workers + D1 + R2).** Rejected: Derek wants the data on his
  own hardware, no cloud DB fees.

## The how — decisions made (as decided)

- **Client = PWA.** Vanilla JS or a tiny framework (builder's call). Offline via service
  worker (app shell) + IndexedDB (routes/stops/notes) + Cache API (photos, map thumbnails).
  Camera/gallery = `<input type="file" accept="image/*" capture>` (OS shows both choices).
- **Maps, two layers:** (1) **"Open in Google Maps"** deep link per stop for turn-by-turn
  when there's signal; (2) a **saved static map thumbnail** per stop, cached with the route,
  so the location is visible offline. Embedded live map deferred to phase 2.
- **Stop location capture = paste a Google Maps link.** Derek drops a Maps link into the
  add-stop form — short `maps.app.goo.gl`, a place link, a dropped pin, or a directions link
  — the **server follows the redirect and extracts the coordinates**, storing lat/lon plus the
  original link and a place name. Manual address/coordinate entry stays as the fallback if a
  link won't resolve (Google consent pages, expired live-share links). This is the fastest way
  to mark a farm and fits the offline model: the link is resolved **once, at save time with
  signal**, then cached like everything else. We only *parse* the link and use it as a deep
  link — we do **not** embed Google Maps tiles (that needs the paid Maps API; deferred to the
  phase-2 embedded map), so v1 stays license-clean.
- **Server = FastAPI + uvicorn** on PC1 in a project `.venv` (uv), per `selfhosted-app-backend`.
  Loopback-bound; Cloudflare tunnel in front → public HTTPS hostname (proposed
  `routes.trihardgaming.com`, alongside `fuel.` and `party.` — Derek to confirm).
- **Auth = FuelLog pattern:** scrypt password hashing, opaque bearer tokens (store sha256),
  30-day sliding expiry, login throttle (5 fails/15 min), `admin`/`driver` roles, and a
  **sign-up code gate** (public hostname collects junk accounts otherwise). Audit log.
  No email anywhere (no SMTP on the rig).
- **Data — test phase:** SQLite on PC1 (WAL, foreign keys on), no ORM.
  **Data — production:** NAS Postgres `route_guide` @ `192.168.50.28:5432`, new database with
  a dedicated `routeguide_owner` (non-superuser, owns only its schema) + a read-only role —
  never the superuser. **Photos live in a NAS ZFS dataset** (e.g.
  `/mnt/Tartarus/AI/route-guide/photos`); Postgres stores metadata + paths. Server reaches the
  NAS over LAN; photo writes via UNC `\\192.168.50.28\...` (the skill's NAS-mirror pattern).
- **Photo pipeline:** client compresses before upload (resize ~1600 px, re-encode ~0.8) so a
  dozen-farm route caches in tens of MB, not hundreds; server stores original + thumbnail.
- **Offline/sync contract (per skill):** client writes local-first, pushes with a
  `client_uuid` (idempotent retries); pulls **merge** (never delete-then-reinsert);
  "download route" = pull all stops + directions + photos + thumbnails into IndexedDB/Cache
  and flip the cached badge. Client's server address is a compile-time constant, not editable.
- **Draft schema:** `users`, `routes`(code,name), `locations` (shared place records — name,
  address, lat, lon, maps_link, kind[farm|yard|plant]; the yard and the delivery plant are
  ONE shared location each that every route references, not per-route copies),
  `stops`(route_id, seq, kind[pickup|delivery], location_id, directions_text, notes),
  `photos`(stop_id, uploaded_by, path, thumb_path, caption, client_uuid, created_at),
  `sessions`, `login_attempts`, `audit_log`, `meta`(signup_code). **Seed data:**
  `seed/stops.csv` (in-repo canonical; staging copy retired 2026-12-09) — route 601-13: yard (Kirkdorffer Milk
  Transport LLC Truck Yard, New Paris IN) + 7 pickups + delivery (Foremost Farms USA -
  Greenville Dairy Campus, Greenville MI), collected live 2026-12-09 from Derek's Maps
  links (pin-drop links → coords; place links → address).

## What's left to the builder (me)

- PWA framework choice (vanilla vs. minimal lib).
- Static-map thumbnail source for offline maps — must be license-clean (OSM static maps, or
  capture the thumbnail when a stop is created).
- SQLite → Postgres migration script for the production promotion.
- Exact tunnel hostname + config (follows `cloudflare-tunnel-rig`).
- v1 scope trim (below) confirmed with Derek.

## Proposed v1 scope (test on PC1)

Auth (driver+admin, sign-up code) · admin builds routes + ordered stops · stop = name,
location, directions, approach type, notes · photo upload (camera/gallery, compressed,
thumbnails) · **download/cache a route → full offline** + cached badge · "Open in Google
Maps" + offline map thumbnail · installable PWA · PC1 server + Cloudflare tunnel · SQLite.

## Phase 2 / later

Promote data to NAS Postgres + photos to NAS dataset · embedded interactive map (tile cache) ·
stop check-off / progress while running a round · search across farms · photo annotations ·
move the server onto the NAS (Option B) if Derek wants it off PC1.

## Open questions for Derek (the "theirs" pile)

1. **Route source:** confirmed you build each route in the app (no work-manifest integration)?
   *(Assumed yes — the manifest is company-walled.)*
2. **v1 scope:** the list above — cut or add anything?
3. **Public hostname:** `routes.trihardgaming.com` OK, or a different name?
4. **App name:** working title "Route Guide" — want something else?

---

## Amendment — TWA APK (2026-12-16)

**What changed.** The spec's v1 scope says "installable PWA" and Goal 4 says "No install
for relief drivers: a web app (PWA) that can be added to the home screen." A packaged
**Trusted Web Activity APK** was NOT in that scope. It was built anyway on Derek's
directive of 2026-12-09 ("the actual app for android"), and the device gate on the
LG V60 showed why an APK matters: the phone has no Play Services, so the browser
"install" is a Brave-owned shortcut rather than a Play-minted WebAPK — an APK is the
only way to hand a driver a normal-looking app there. Play Store distribution stays out
of scope, as the spec said ("later"); this is a sideloaded APK (`pwa/dist/RouteGuide-1.0.0.apk`,
package `com.trihardgaming.routeguide`).

**Consequences, as verified 2026-12-16.**

- `pwa/public/.well-known/assetlinks.json` (public) lists the cert fingerprint — the TWA
  launches fullscreen with no URL bar; Google's Digital Asset Links API returns the
  statement.
- The TWA shares storage with the host browser (same token / same `lastSyncAt` as the
  Brave PWA tab), so the earlier assumption that a TWA runs in its own storage partition
  did not hold on this device.
- The keystore lives outside the served root (two-place: `pwa/keystore/` +
  `\\192.168.50.28\AI\route-guide\twa-keystore\`); losing it means a new signature and
  every device re-installs.

Gate record: `pwa/docs/device-checklist.md` (Stage A A1–A10, Stage B B1–B5, Task 8 TWA
verify). Build notes: README section "Android app (TWA)".
