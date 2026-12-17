# Fuel tab in the Route Guide PWA — design (short)

Date: 2026-12-16
Status: approved by Derek ("yup sounds good"), implemented same day.

## Why

Derek wants the driver's console to be one app: Route Guide (routes + stops) and
Fuel Log (fills + totals) under one icon. Step 1 is a Fuel tab inside the Route
Guide PWA with the fuel log's own sign-in; merging the two user tables is a
later step.

## What changed

### Server — same-origin proxy (route-guide `server/app/main.py`)

- `ANY /api/fuel/{path}` → `http://127.0.0.1:9120/api/{path}` (env
  `ROUTE_GUIDE_FUEL_API` overrides; default `http://127.0.0.1:9120`). Methods
  GET/POST/PATCH/DELETE; query string, JSON body, `Authorization` and
  `Content-Disposition` pass through verbatim; status/body pass through
  unchanged; upstream errors → `502 {"error":{"code":"fuel_api_unreachable"}}`;
  `..` path segments refused with 404 before any upstream call.
- Why a proxy instead of calling `fuel.trihardgaming.com` from the browser: the
  PWA's CSP is `default-src 'self'`, so a cross-origin fetch is blocked; the
  proxy keeps CSP tight, needs no CORS on fuel-log, and works on a localhost
  replica. The proxy holds NO credentials — it only forwards the fuel token
  the client already has; route-guide auth is not consulted on `/api/fuel/*`.
- fuel-log server itself is unchanged (v0.5.0).

### PWA

- **Tabs** under the header (`#tabs`): `Routes | Fuel`, hidden on the login
  screen. `setScreen()` shows the strip and marks the active tab.
- **`#screen-fuel`** (new screen, in `SCREEN_NAMES`):
  - Signed out: fuel sign-in card — username, password, name + sign-up code
    (new accounts; posts to `/api/fuel/register`, otherwise `/api/fuel/login`).
  - Signed in: truck picker (active trucks, `last odometer` from the entries on
    file), Gallons, `No odometer (tank sheet)` checkbox (disables the odometer
    field, sends `mileage: 0`), Odometer, `Full tank`, Note, `Save fill`;
    status line; confirm box (`Save anyway` / `Cancel`); totals line
    (`This week: … · This month: …`); Recent (12) rows
    `Today 10:42 AM · 171 · 62.4 gal · 184,209 mi · 7.1 mpg`; `Sign out of Fuel`.
- **Offline-first**: a fill is appended to `meta.fuelPending` (an array in
  IndexedDB) with a `client_uuid` and pushed on save, on opening the tab, and
  on the browser `online` event — fuel-log's `client_uuid` uniqueness makes
  retries idempotent. Queued rows render in the list as `queued — will sync`.
- **Confirm flow**: `409 {error:{code:'confirm_required',reasons}}` keeps the
  item queued, shows the reasons in the confirm box; `Save anyway` re-posts the
  item with `confirm: true` (persisted with the item); `Cancel` drops it.
- **Session**: fuel token in `meta.fuelToken`; snapshot (`me`, `trucks`,
  `entries`) in `meta.fuelSnapshot` so the tab renders offline. `401` clears
  the token and shows the sign-in card again; pending fills survive and push
  after re-sign-in. Route-guide sign-out clears the fuel keys too (same stores).
- **Logic**: `pwa/public/lib/fuel.js` (pure, node-tested) — `parseGallons`
  (→ integer thousandths), `parseOdometer`, `buildFuelDraft`,
  `fuelSaveOutcome` / `fuelSyncOutcome` / `fuelSignInOutcome` /
  `fuelErrorMessage`, `fuelRows` / `fuelRowText`, `weekRange` (Mon 00:00 →
  next Mon, local) / `monthRange`, `fuelTotals` / `totalsLine`,
  `lastOdometer` / `lastOdometerText`. `app.js` = glue (`showFuel`,
  `refreshFuel`, `pushPendingFuel`, `saveFuel`, confirm handlers); `ui.js` =
  `buildTabs` / `renderTabs` / `buildFuel` / `renderFuel`.
- SW `VERSION` v4 → v5; `/lib/fuel.js` precached. CSS: `.stack[hidden]` fix
  (flex display was overriding the `hidden` attribute), tab + fuel styles.

## Scope / non-goals (v1)

- Mileage, MPG and reports maths stay on the fuel-log server (entries come from
  `/api/fuel/sync` with `mpg` / `interval_miles` precomputed).
- No edit/delete/undo, no MPG dashboard/sparklines, no CSV export, no truck or
  user admin in the PWA — those remain in the Android app.
- Two logins until the account-merge step.

## Verification

- Node: **197** tests green (14+2 new fuel tests, renderFuel + tabs UI tests,
  shell + app-wiring pins). Server: **128** green (11 new proxy tests).
- Headless Chrome against ephemeral replicas (route-guide 9127 proxying to a
  fuel-log replica on 9128, mirror off): route sign-up → Fuel tab → fuel sign-up
  by code → fill with odometer saved (row shows mpg, totals update) → offline
  tank-only fill queued → online → pushed → backwards odometer → 409 confirm
  box → Save anyway → saved; DB went 58 → 61 entries. Evidence:
  `.superpowers/sdd/2026-12-16-fuel-tab/`.
