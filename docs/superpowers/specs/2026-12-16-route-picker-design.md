# Route picker — design (short)

Date: 2026-12-16
Status: approved by Derek ("just leave it placeholder for now" → mileage placeholder), implemented same day.

## Why

The PWA opened straight into the only route: `afterLogin()` / `boot()` called
`showStops()`, and `showStops()` rendered every live stop in IndexedDB with no
`route_id` filter. Derek's requirement: the app must land on a **route picker** —
pick a route, see small details on each card (stop count, pickup count, mileage,
offline-saved status) — then open that route's stop list.

## What changes (PWA only — no server change)

- New `routes` screen (`#screen-routes`, listed in `SCREEN_NAMES`) is the home
  screen after sign-in and on launch with a saved token, whether or not anything
  is downloaded.
- Card (`button.route-card[data-route-id]`), small detail line:
  `N stops · M pickups · — mi` plus `✓ saved for offline` or
  `not downloaded — needs signal`.
- Mileage is a **placeholder** (`— mi`): `routes` has no mileage column and it
  cannot be auto-computed (yard, Conrad, Shuler have no coordinates). A future
  admin-set `mileage_miles` fills the same field; the UI reads
  `summary.mileage` when it exists.
- Tapping a route selects it (`state.routeId`). The Stops list, the detail
  back-link and the download are scoped to that route (`lib/routes.js`:
  `routeStops`, `routeBundle`). Stops toolbar gets `← Routes`.
- Offline download is per-route: a route whose blobs (`planDownloads` over the
  route's locations + photos) are all stored opens straight to Stops; otherwise
  the download screen opens for that route (with `← Routes` and, when the route
  data is present locally, `Continue offline`).
- `refreshScreen()` also redraws the routes screen; after login/boot the app
  always shows the picker and then syncs.

## Where the logic lives

- `pwa/public/lib/routes.js` (pure, node-tested): `routeStops`, `routeBundle`,
  `routeSummaries`, `routeCached`, `routeDetailLine` — counts exclude tombstones
  via `isDeleted` (int `deleted: 1`), never re-implemented.
- `ui.js`: `buildRoutes` + `renderRoutes` (textContent only, no innerHTML);
  `renderStops` takes the route code for the heading; download gains a back
  button.
- `app.js`: glue only — `showRoutes`, `openRoute`, route-scoped `showStops` /
  `startDownload`, wiring.
- `sw.js`: precache `/lib/routes.js`, `VERSION` `v3` → `v4`.

## Non-goals

- No mileage data source, no schema change (placeholder only).
- No multi-route sync changes: `/api/sync` still returns every route.
- No stop check-off / progress.
