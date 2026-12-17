// routes.js — the route picker's pure core (2026-12-16).
//
// The PWA used to open straight into one route: every live stop was rendered
// with no route filter. This module owns the grouping and the per-route scope,
// so app.js stays glue and the rules are node-tested:
//
//   * routeStops / routeBundle — narrow stops, locations and photos to ONE
//     route. Tombstones (deleted === 1 int, via isDeleted) are excluded; a
//     photo on a dead stop never leaks into the route's download scope.
//   * routeSummaries — the small detail line on each picker card: stop count,
//     pickup count, mileage (placeholder `null` until routes carry a number —
//     the schema has no mileage column and 3 stops have no coordinates), and
//     whether every blob the route needs is stored on this device.
//   * routeCached — the same "saved for offline" answer for one route, used by
//     the tap handler to decide Stops vs the download screen.
//
// Mileage is a PLACEHOLDER on purpose: never invent a number.

import { isDeleted } from './sync-merge.js';
import { planDownloads } from './plan.js';

export const MILEAGE_PLACEHOLDER = '— mi';

/** Live stops belonging to one route. */
export function routeStops(stops = [], routeId) {
  return (stops || []).filter((stop) => stop.route_id === routeId && !isDeleted(stop));
}

/** The slice of a sync bundle a single route owns: its locations + photos. */
export function routeBundle(route, { stops = [], locations = [], photos = [] } = {}) {
  const live = route ? routeStops(stops, route.id) : [];
  const stopIds = new Set(live.map((stop) => stop.id));
  const locationIds = new Set(live.map((stop) => stop.location_id));
  return {
    locations: (locations || []).filter((location) => locationIds.has(location.id)),
    photos: (photos || []).filter((photo) => stopIds.has(photo.stop_id)),
  };
}

/** One picker card's data per route, sorted by code (601-9 before 601-13). */
export function routeSummaries({
  routes = [], stops = [], locations = [], photos = [], haveBlobIds = [],
} = {}) {
  return (routes || [])
    .map((route) => {
      const live = routeStops(stops, route.id);
      const plan = planDownloads(routeBundle(route, { stops, locations, photos }), haveBlobIds);
      return {
        id: route.id,
        code: route.code,
        name: route.name,
        stopCount: live.length,
        pickupCount: live.filter((stop) => stop.kind === 'pickup').length,
        mileage: null, // placeholder — see module header
        cached: plan.total > 0 && plan.missing === 0,
        blobsTotal: plan.total,
        blobsMissing: plan.missing,
      };
    })
    .sort((a, b) => String(a.code).localeCompare(String(b.code), undefined, { numeric: true }));
}

/** Is every blob this route needs already on the device? */
export function routeCached(route, bundle, haveBlobIds = []) {
  if (!route) return false;
  const plan = planDownloads(routeBundle(route, bundle), haveBlobIds);
  return plan.total > 0 && plan.missing === 0;
}

/** The small detail line under a route code on the picker card. */
export function routeDetailLine({ stopCount = 0, pickupCount = 0, mileage = null } = {}) {
  const stops = `${stopCount} ${stopCount === 1 ? 'stop' : 'stops'}`;
  const pickups = `${pickupCount} ${pickupCount === 1 ? 'pickup' : 'pickups'}`;
  const miles = Number.isFinite(mileage) ? `${mileage} mi` : MILEAGE_PLACEHOLDER;
  return `${stops} · ${pickups} · ${miles}`;
}
