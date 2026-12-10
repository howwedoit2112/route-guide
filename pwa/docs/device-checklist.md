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
- **Execution route: PENDING DEREK'S CALL** — (a) staging replica on a second tunnel hostname
  (zero prod writes, throwaway user, then read-only prod smoke), (b) prod with a throwaway
  account (signup code from Derek; cleanup after; user row undeletable in v1), or (c) Derek runs
  Stage A himself and results are recorded here.

## Stage A — PC1 Chrome against the HTTPS origin (BLOCKING)

| # | Row | Expected | Result / date |
|---|-----|----------|---------------|
| A1 | Login + `navigator.storage.persist()` | Sync bar shows "saved on device" (or honestly "may be cleared" — recorded as-is) | _pending_ |
| A2 | "Download for offline" (full) | Progress; ends "Downloaded 9 of 9."; no spinner on a dead radio | _pending_ |
| A3 | Devtools offline: browse the stop list | All 9 stops render, route order (yard first, delivery plant last) | _pending_ |
| A4 | Offline thumbnails | 3 placeholder cards + 2 "approx — verify on site" bands (numbers verified against `seed/stops.csv`); no client-invented map data | _pending_ |
| A5 | Queued edits survive restart | Edit a stop offline → restart the app → edit still queued/pending → syncs when back online | _pending_ |
| A6 | Two-device LWW (I6.2) | Driver A edits notes offline; driver B edits the same field in another device/browser profile; A syncs — documented outcome must match the README claim Task 9 writes | _pending_ |
| A7 | Clear-site-data (I6.3) | App says "not downloaded" — never an empty stop list | _pending_ |
| A8 | Partial download | Kill the network mid-download → "incomplete — N of M" (not 6 of 9 presented as whole) | _pending_ |
| A9 | Logout | Clears the token (current behavior: ALL local stores → 0; confirm-when-pending fires) | _pending_ |
| A10 | SW update banner | New VERSION → waiting worker → "Reload for update" banner → driver tap reloads/promotes; no auto-skipWaiting loop | _pending_ |

## Stage B — Galaxy Tab S6 (before README shipping claims; Derek-assisted when ADB-over-OpenVPN is down — the gate is the device, not the transport)

| # | Row | Expected | Result / date |
|---|-----|----------|---------------|
| B1 | Add-to-home-screen install | Standalone launch (no URL bar) + icon + splash | _pending_ |
| B2 | Real camera capture at a stop | Photo queues → survives restart → uploads on signal | _pending_ |
| B3 | Maps link-out | Opens Google Maps (needs signal by nature — recorded as such, not a failure) | _pending_ |
| B4 | Android IDB eviction spot-check | Real eviction behavior observed; app degrades honestly (not a blank list at a farm gate) | _pending_ |
| B5 | Re-run A5 + A3 offline rows on-device | Same outcomes as Stage A | _pending_ |

## Anomalies / notes

_appended during execution with dates — anomalies are findings, not failures to hide._
