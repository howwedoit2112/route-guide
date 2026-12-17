# Device gate — Route Guide PWA v1 (plan Task 7)

**Gate rule:** no Task 8/9 shipping claim leaves this file until Stage A passes; no README
shipping claim until Stage B passes. Results are appended with dates — an unexercised claim
violates the honest-docs rule.

**Tooling pins (verified 2026-12-09/10):**
- **Chrome only — Obscura is disqualified**: its IndexedDB is a stub (`databases()` → `[]`,
  `open()` never fires success/upgradeneeded, a committed `put` reads back `count 0`), so the
  app cannot persist anything there (Task-5 smoke, independently reproduced by the Task-5 reviewer).
- **HTTPS origin is mandatory** for Stage A: `http://<ip>:9125` is not a secure context — no
  service worker, no install prompt, no standalone launch (I6.1). `http://127.0.0.1` is the only
  allowed http origin and that is the Task-5 smoke, not this gate.
- Production hostname: `https://routes.trihardgaming.com` (Cloudflare tunnel `aishit` → PC1 :9125).
- **Execution route: RESOLVED 2026-12-16** — Stage A ran on a localhost staging
  replica (secure context on `http://127.0.0.1`, no tunnel needed; @subq1's
  correction). The tunnel ingress for install-prompt/standalone rows remains
  @user's call and is deferred, not refused.

## Stage A — PC1 Chrome against the HTTPS origin (BLOCKING)

| # | Row | Expected | Result / date |
|---|-----|----------|---------------|
| A1 | Login + `navigator.storage.persist()` | Sync bar shows "saved on device" (or honestly "may be cleared" — recorded as-is) | PASS 2026-12-16: download screen reached; `persisted()`=false, syncbar reads "may be cleared" (headless, no prompt UI) — recorded as-is. `sdd/2026-12-16-stage-a-gate/evidence/A1-download-screen.png` |
| A2 | "Download for offline" (full) | Progress; ends "Downloaded 9 of 9."; no spinner on a dead radio | PASS 2026-12-16: "Downloaded 9 of 9." — `…/A2-after-download.png` |
| A3 | Devtools offline: browse the stop list | All 9 stops render, route order (yard first, delivery plant last) | PASS 2026-12-16: offline reload, 9 cards, Kirkdorffer yard first, Foremost Farms USA - Greenville Dairy Campus last — `…/A3-offline-stops.png` |
| A4 | Offline thumbnails | 3 placeholder cards + 2 "approx — verify on site" bands (numbers verified against `seed/stops.csv`); no client-invented map data | PASS 2026-12-16: placeholders are drawn IMAGES not DOM nodes; vision-verified Conrad = gray "no map location" card, Nor-Bert + Foremost = mosaic with baked approx band; locations 1/5/8 no-coord trio matches seed — `…/A4-list-offline.png`, `…/mapthumbs/4.jpg,5.jpg,9.jpg` |
| A5 | Queued edits survive restart | Edit a stop offline → restart the app → edit still queued/pending → syncs when back online | PASS 2026-12-16: "1 pending" before AND after restart + card badge; back online → "0 pending" — `…/A5-after-restart-offline.png` |
| A6 | Two-device LWW (I6.2) | Driver A edits notes offline; driver B edits the same field in another device/browser profile; A syncs — documented outcome must match the README claim Task 9 writes | PASS 2026-12-16 on **production** (same user `derek`): device A = LG V60 (Brave standalone, airplane mode), device B = headless Chrome on PC1 (fresh profile), field `stops.directions_text` on **Powerline Jr.** (stop 2). A offline → `LWW-PHONE-A-1797470988373`, "queued — will sync — 1 pending", server still NULL. B online → `LWW-PC-B-1797470988373`, server `LWW-PC-B-1797470988373` @ `2026-12-17T01:30:02Z`. A back online → auto-sync → server **`LWW-PHONE-A-1797470988373`** @ `01:30:10Z`, phone IDB = A, queue 0. **Outcome: last writer wins, whole-field** — A's later PATCH overwrote B's newer online edit; no field merge and no server-side `updated_at` arbitration (matches the 2026-12-10 staging result). Cleanup: `directions_text` PATCHed back to NULL, phone synced to NULL, 0 pending. `phone-gate/run_a6_prod.py`, `a6-prod-result.json`, `a6-A-queued-offline.png` |
| A7 | Clear-site-data (I6.3) | App says "not downloaded" — never an empty stop list | PASS 2026-12-16: IDB+caches cleared → "No route is saved on this device yet.", 0 cards — `…/A7-after-clear.png` |
| A8 | Partial download | Kill the network mid-download → "incomplete — N of M" (not 6 of 9 presented as whole) | PASS 2026-12-16 (network throttled to 30 KB/s; server killed mid-download): "incomplete — 1 of 9 / 1 of 9 saved. 8 items failed" — `…/A8-partial-real.png` |
| A9 | Logout | Clears the token (current behavior: ALL local stores → 0; confirm-when-pending fires) | PASS 2026-12-16: confirm dialog fired once with 1 pending; login screen shown; all 7 stores = 0 — `…/A9-logout-final.png` |
| A10 | SW update banner | New VERSION → waiting worker → "Reload for update" banner → driver tap reloads/promotes; no auto-skipWaiting loop | PASS 2026-12-16: v1→v2 in copy; banner shown; waiting promoted on tap; `route-guide-shell-v2` cache; nav count 1 = no auto loop — `…/A10-update-banner.png` |

## Stage B — Android device (executed on the LG V60; the Galaxy Tab S6 was not in the gate — decided 2026-12-16)

| # | Row | Expected | Result / date |
|---|-----|----------|---------------|
| B1 | Add-to-home-screen install | Standalone launch (no URL bar) + icon + splash | PASS 2026-12-16 (LG V60, Brave 1.101.66 / Chromium 159, Android 16 LineageOS 23.2, **no Play Services**): Brave menu → "Install and create shortcut" → Install → system sheet "Add to home screen" → **Routes** icon on home screen → tap → `WebappActivity`, `matchMedia('(display-mode: standalone)').matches === true`, no URL bar. Splash not captured (cold start too fast to grab). `phone-gate/b1-*.png` |
| B2 | Real camera capture at a stop | Photo queues → survives restart → uploads on signal | PASS 2026-12-16: "Take photo" → `org.lineageos.aperture` camera (Brave camera permission prompted once, granted) → shutter + Confirm → Photos (1). Offline: "photo saved on this device — will upload when online — 1 pending" → `am force-stop` Brave + relaunch from icon → still **1 pending / 1 photo** → airplane off → **0 pending**, photo row on server. Online capture uploads immediately. Both test photos soft-deleted afterwards. `phone-gate/b2-*.png` |
| B3 | Maps link-out | Opens Google Maps (needs signal by nature — recorded as such, not a failure) | PASS 2026-12-16: "Open in Maps" → in-app tab to Google Maps web (no native Maps app on a no-GMS build) → interstitial "Upgrade to a smarter Google Maps" → "No thanks" → pin at 41.473762, -85.909933 for Powerline Jr. `phone-gate/b3-maps*.png` |
| B4 | Android IDB eviction spot-check | Real eviction behavior observed; app degrades honestly (not a blank list at a farm gate) | CLOSED 2026-12-16 — **not observed**: genuine OS eviction needs real device storage pressure and cannot be triggered on demand over adb, so no eviction claim is made. The honest-degradation half is covered by A7 (site data cleared → "No route is saved on this device yet."), accepted as the stand-in. A later test that fills the device until Chrome evicts `route-guide` IDB would be the first real observation. |
| B5 | Re-run A5 + A3 offline rows on-device | Same outcomes as Stage A | PASS 2026-12-16: airplane mode → reload → "Offline — showing what is saved on this device." + 9 stops in route order (Kirkdorffer yard first, Foremost last) with thumbnails; offline directions edit → "queued — will sync — 1 pending" → force-stop + relaunch → 1 pending kept → online → 0 pending, server `directions_text` updated. Test edit reverted and test photos removed afterwards (prod back to 0 photos, stop 1 directions NULL). `phone-gate/b5-*.png` |

## Anomalies / notes

_appended during execution with dates — anomalies are findings, not failures to hide._

- 2026-12-16: Stage A ran on a **localhost staging replica**, not the HTTPS origin, after
  @subq1 pointed out `http://127.0.0.1` is a secure context. Install-prompt/standalone rows
  (Stage B) still need the tunnel hostname; everything else ran without it.
- 2026-12-16: The shared browser tools (`browser_exec`/`browser_cdp`) refuse private/localhost
  origins and lose the tab between calls, so the gate drives its own headless Chrome via a
  purpose-built CDP driver (`evidence/gate_cdp.py`, `run_gate*.py`).
- 2026-12-16: A8 and A2 needed `Network.emulateNetworkConditions` throttling (30 KB/s) before
  the "kill mid-download" attempt was observable; unthrottled localhost downloads finish in
  under 200 ms and the first two A8 attempts passed vacuously.
- 2026-12-16: A4's "placeholder cards" are **drawn images** (Pillow gray cards with name +
  address + "no map location"), not DOM placeholders — DOM-only probes undercount them. The
  "approx — verify on site" band is baked into the mosaic pixels, so it is verifiable only by
  looking at the image.
- 2026-12-16: Full evidence and report: `.superpowers/sdd/2026-12-16-stage-a-gate/`
  (gitignored, on-repo, durable). Baseline comparison: the 2026-12-10 report's A1 FAIL and
  A2–A10 BLOCKED verdicts (non-booting app on stale edge-cached assets) are all superseded by
  real verdicts; its raw per-row evidence was pruned from scratch and survives only as the
  summary report.
- 2026-12-16 (Stage B): rows were run on the **LG V60 phone** (USB adb), not the Galaxy Tab S6.
  Decided 2026-12-16: the V60 results stand as the Stage B gate and the Tab S6 is **not in the
  gate** (it was never connected to adb this session). If a Tab S6 pass ever happens, B1 (install,
  it has Play Services so it would be a WebAPK not a Brave shortcut) and B2 (camera) are the two
  device-specific rows worth repeating; B3/B4/B5 are browser behaviour. Evidence + the CDP driver
  used: `.superpowers/sdd/2026-12-09-route-guide-pwa-v1/phone-gate/` (`cdp_phone.py` over
  `adb forward tcp:9223 localabstract:chrome_devtools_remote`).
- 2026-12-16 (Stage B): on this no-GMS LineageOS build Brave's **Install** produces a
  Brave-owned shortcut (the icon carries the Brave badge; `pm list packages -3` shows no
  separate webapk package) — yet it launches **standalone** via `WebappActivity`, so B1 passes
  without a Play-minted WebAPK. It also means no Play Store install path exists on this device:
  the shipped APK/TWA (Task 8) is the real distribution route.
- 2026-12-16 (Stage B): the stop list rendered **"no map" for all 9 cards** during the
  session; the blobs were in IDB and `createImageBitmap` on `loc:N:thumb` succeeded, so the
  list had simply been drawn before the download finished. Root cause of the reachable state:
  while a download is busy the download screen hides "Continue offline", so **no visible-UI tap
  leaves the list mid-download** — the state came from a synthetic click on the hidden start
  button. Fixed anyway (cheap hardening): `startDownload()` now tracks whether any blob was
  stored and calls `refreshScreen()` in `finally`, so a download that lands while the list is
  the visible screen redraws the tiles instead of waiting for the next navigation.
  Verified on the V60: deleted `loc:2:thumb`, reloaded (1 "no map", 8 canvases), started the
  download from the list under throttled network → list redrew by itself in ~3 s (0 "no map",
  9 canvases) — `phone-gate/verify_fix.py`, `fix-*.png`.
- 2026-12-16 (Stage B, **real deployment bug found**): the first update to `VERSION = 'v2'`
  installed a worker whose cache held the **v1 `app.js`** (38663 B) while the network was
  already serving v2 (39282 B) — the browser HTTP cache fed `cache.addAll(PRECACHE)` stale
  bytes. Why: the origin sends `cache-control: no-cache` but **Cloudflare rewrites it to
  `Cache-Control: max-age=14400`** on `.js` (4 h browser cache). So after any shell change a
  client could get "new worker, old app.js". Fixed in the worker: `install` precaches with
  `new Request(url, { cache: 'reload' })` (bypasses the HTTP cache) and the cache-miss fetch
  uses `{ cache: 'no-cache' }`; `VERSION = 'v3'`. Proven on the V60: the v3 cache holds the new
  `app.js` (v2 cache still had the old one), banner → Reload → page runs the new build.
  Follow-up (needs a Cloudflare API token or dashboard): set the zone's Browser Cache TTL to
  "Respect Existing Headers" so the origin's `no-cache` is not overridden.
- 2026-12-16 (Stage B): no native Google Maps app is installed (no Play Services), so "Open in
  Maps" opens Google Maps **web** inside the app window (with a "Upgrade to a smarter Google
  Maps" interstitial first). Recorded as pass per the row's "needs signal by nature" wording.
- 2026-12-16 (A6 on prod, minor observation): after A's queue drained (`0 pending` in the sync
  bar, server updated) the detail screen's save-status line still read "queued — will sync"
  until the screen was re-entered — the status text is not refreshed by the sync that drains the
  queue. Cosmetic; not a row failure.



## Task 8 — TWA APK (device verify, 2026-12-16, LG V60)

| Check | Result |
|---|---|
| Build | `@bubblewrap/cli` 1.27.0 (JDK 17.0.18, SDK `D:\Android`, build-tools 36.1.0) → `pwa/dist/RouteGuide-1.0.0.apk` (1.2 MB) + `app-release-bundle.aab` |
| Identity | `aapt2 dump badging`: package `com.trihardgaming.routeguide`, versionCode 1, versionName 1.0.0, label "Route Guide", minSdk 24, targetSdk 36 |
| Signature | `apksigner verify`: SHA-256 `14:12:80:D4:3B:BD:F0:…:16:BD` = the assetlinks fingerprint |
| Asset Links | `digitalassetlinks.googleapis.com` `statements:list` returns the delegate statement for `https://routes.trihardgaming.com` → `com.trihardgaming.routeguide` |
| Install + launch | `adb install -r` → `am start -n com.trihardgaming.routeguide/.LauncherActivity` → **fullscreen, no URL bar**, `matchMedia('(display-mode: standalone)').matches === true`; first launch shows Brave's "Running in Brave" snackbar (host browser = Brave 1.101.66, no Chrome / no Play Services on this build) |
| Offline | airplane mode → relaunch TWA → "Offline — showing what is saved on this device." + 9 stop cards with thumbnails |
| Storage | **shared with the host browser**: the TWA page and the Brave PWA tab carried the same token suffix and the same `lastSyncAt` (CDP on both targets). The plan's I6.4 assumption that "a TWA runs in the APK's own storage partition" is **not true with Brave** — a browser-gate download carries into the TWA and vice versa |

Anomalies (TWA build):

- `bubblewrap init` is fully interactive; the project was generated non-interactively through
  `@bubblewrap/core` (`TwaManifest.fromWebManifest` → `TwaGenerator.createTwaProject`), then
  `bubblewrap build` ran non-interactively with passwords from env vars.
- git-bash exports `NODEFAULTCURRENTDIRECTORYINEXEPATH=1`; bubblewrap's `gradlew.bat` spawn then
  fails `'gradlew.bat' is not recognized` — the build needs
  `env -u NODEFAULTCURRENTDIRECTORYINEXEPATH`.
- SDK `D:\Android` had build-tools 34/35 only; bubblewrap pins **36.1.0** and its own
  auto-install looks for `D:\Android\bin\sdkmanager` (missing) — installed directly with
  `cmdline-tools\latest\bin\sdkmanager.bat --sdk_root=D:\Android "build-tools;36.1.0"`.
- `~/.bubblewrap/config.json` paths must use escaped backslashes or single forward slashes;
  a naive `printf` produced invalid JSON (`Bad escaped character` at every command).
