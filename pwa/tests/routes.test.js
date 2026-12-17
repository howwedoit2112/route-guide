// Route picker (2026-12-16) — the pure summaries behind #screen-routes.
//
// The app used to open straight into `showStops()`, which rendered every live
// stop with no route filter. These tests pin the grouping, the tombstone rule
// (deleted must be the int 1 — never truthy/falsey guessing), the per-route
// download scope and the placeholder mileage.

import test from 'node:test';
import assert from 'node:assert/strict';

import {
  MILEAGE_PLACEHOLDER,
  routeCached,
  routeBundle,
  routeDetailLine,
  routeStops,
  routeSummaries,
} from '../public/lib/routes.js';

const route = (id, code, name = code) => ({ id, code, name });
const stop = (id, route_id, kind = 'pickup', extra = {}) => ({
  id, route_id, kind, location_id: id + 100, deleted: 0, ...extra,
});

test('routeStops narrows to the route and drops tombstones (deleted:1 int only)', () => {
  const stops = [
    stop(1, 10),
    stop(2, 10, 'pickup', { deleted: 1 }),
    stop(3, 11),
    stop(4, 10, 'delivery'),
  ];
  assert.deepEqual(routeStops(stops, 10).map((s) => s.id), [1, 4]);
  assert.deepEqual(routeStops(stops, 11).map((s) => s.id), [3]);
  assert.deepEqual(routeStops(stops, 99), []);
  // deleted: 0 / missing deleted are live; `deleted: true` is NOT a tombstone per isDeleted.
  assert.equal(routeStops([{ id: 5, route_id: 10, deleted: 0 }], 10).length, 1);
  assert.equal(routeStops([{ id: 6, route_id: 10 }], 10).length, 1);
  assert.equal(routeStops([{ id: 7, route_id: 10, deleted: true }], 10).length, 1);
});

test('routeBundle keeps only that route’s locations and photos', () => {
  const stops = [stop(1, 10), stop(2, 10, 'pickup', { deleted: 1 }), stop(3, 11)];
  const bundle = {
    stops,
    locations: [{ id: 101 }, { id: 102 }, { id: 103 }],
    photos: [
      { id: 1, stop_id: 1 },
      { id: 2, stop_id: 2 }, // tombstoned stop 2 — photo must not leak into the scope
      { id: 3, stop_id: 3 },
    ],
  };
  const scoped = routeBundle(route(10, '601-13'), bundle);
  assert.deepEqual(scoped.locations.map((l) => l.id), [101]);
  assert.deepEqual(scoped.photos.map((p) => p.id), [1]);
  // a route with no live stops scopes to nothing
  assert.deepEqual(routeBundle(route(12, '601-14'), bundle), { locations: [], photos: [] });
});

test('routeSummaries counts stops + pickups, placeholder mileage, sorted by code', () => {
  const routes = [route(2, '601-9'), route(1, '601-13')];
  const stops = [
    stop(1, 1, 'yard'),
    stop(2, 1, 'pickup'),
    stop(3, 1, 'pickup'),
    stop(4, 1, 'delivery'),
    stop(5, 1, 'pickup', { deleted: 1 }),
    stop(6, 2, 'pickup'),
  ];
  const summaries = routeSummaries({ routes, stops, locations: [], photos: [], haveBlobIds: [] });
  assert.deepEqual(summaries.map((s) => s.code), ['601-9', '601-13']);
  const main = summaries.find((s) => s.code === '601-13');
  assert.equal(main.stopCount, 4);
  assert.equal(main.pickupCount, 2);
  assert.equal(main.mileage, null, 'mileage stays a placeholder until routes carry a number');
  assert.equal(main.cached, false, 'no blobs stored → not saved for offline');
  const other = summaries.find((s) => s.code === '601-9');
  assert.equal(other.stopCount, 1);
  assert.equal(other.pickupCount, 1);
});

test('routeSummaries marks a route cached only when every blob it needs is stored', () => {
  const routes = [route(1, '601-13')];
  const stops = [stop(1, 1, 'pickup')]; // location 101
  const locations = [{ id: 101 }];
  const photos = [{ id: 7, stop_id: 1, deleted: 0 }];
  const needed = ['loc:101:thumb', 'photo:7:full', 'photo:7:thumb'];

  const none = routeSummaries({ routes, stops, locations, photos, haveBlobIds: [] })[0];
  assert.equal(none.cached, false);
  assert.equal(none.blobsMissing, 3);

  const partial = routeSummaries({
    routes, stops, locations, photos, haveBlobIds: ['loc:101:thumb'],
  })[0];
  assert.equal(partial.cached, false, 'partial blobs are NOT saved for offline');
  assert.equal(partial.blobsMissing, 2);

  const full = routeSummaries({ routes, stops, locations, photos, haveBlobIds: needed })[0];
  assert.equal(full.cached, true);
  assert.equal(full.blobsMissing, 0);

  // a tombstoned photo is not required
  const withDead = routeSummaries({
    routes, stops, locations,
    photos: [...photos, { id: 8, stop_id: 1, deleted: 1 }],
    haveBlobIds: needed,
  })[0];
  assert.equal(withDead.cached, true);
});

test('routeCached agrees with routeSummaries and needs a non-empty plan', () => {
  const r = route(1, '601-13');
  const stops = [stop(1, 1, 'pickup')];
  const bundle = { stops, locations: [{ id: 101 }], photos: [] };
  assert.equal(routeCached(r, bundle, []), false);
  assert.equal(routeCached(r, bundle, ['loc:101:thumb']), true);
  // route with no live stops: nothing to download → not "saved for offline"
  assert.equal(routeCached(r, { stops: [], locations: [], photos: [] }, ['loc:101:thumb']), false);
});

test('routeDetailLine formats the small detail line with placeholder mileage', () => {
  assert.equal(MILEAGE_PLACEHOLDER, '— mi');
  assert.equal(
    routeDetailLine({ stopCount: 9, pickupCount: 6, mileage: null }),
    '9 stops · 6 pickups · — mi',
  );
  assert.equal(
    routeDetailLine({ stopCount: 1, pickupCount: 1, mileage: 168 }),
    '1 stop · 1 pickup · 168 mi',
  );
  assert.equal(
    routeDetailLine({ stopCount: 0, pickupCount: 0, mileage: null }),
    '0 stops · 0 pickups · — mi',
  );
});
