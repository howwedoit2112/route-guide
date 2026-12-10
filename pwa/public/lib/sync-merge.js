// mergeBundle — the data-integrity core (Task 3).
//
// `/api/sync` is a FULL SNAPSHOT including in-band tombstones: deleted stops
// and photos STAY in the payload with `deleted: 1` (an INT, never a boolean).
// Merging is therefore expressed as an OPERATION LIST — `{put, del, delBlobs,
// conflicts}` — which `idb.js` executes in one transaction and nothing else
// does. That split is what makes "a tombstoned photo also drops its blob" a
// node test instead of a browser session.
//
// Precedence (C3, stated once): tombstone (existence) > pending edit (field
// value) > server row. A pending edit or queued photo whose target row is
// tombstoned is DROPPED with a reason ("this stop was removed") — never
// retried, never resurrected. Without that rule a two-driver sequence
// (A edits offline -> server deletes the stop -> A syncs) PATCHes a 404 forever
// or sends a relief driver to a farm the dispatcher removed.
//
// `updated_at` only feeds the conflict list. It is server-generated at
// second resolution and bumped by the delete, so it can never decide
// "server newer -> overwrite": a same-second tie would silently drop a change.

export const STOP_STORE = 'stops';
const PHOTO_STORE = 'photos';
const LOCATION_STORE = 'locations';
const ROUTE_STORE = 'routes';
const META_STORE = 'meta';

/** IDB key for a photo: server id when known, else the optimistic uuid. */
export function photoKey(photo) {
  if (photo && photo.id !== null && photo.id !== undefined) return `id:${photo.id}`;
  return `uuid:${photo.client_uuid}`;
}

/** Blob ids a photo owns. Optimistic rows are keyed by uuid until adopted. */
export function blobKeysForPhoto(photo) {
  if (photo && photo.id !== null && photo.id !== undefined) {
    return [`photo:${photo.id}:full`, `photo:${photo.id}:thumb`];
  }
  return [
    `photo:uuid:${photo.client_uuid}:full`,
    `photo:uuid:${photo.client_uuid}:thumb`,
  ];
}

/**
 * The ONE tombstone predicate (Task 5 review, M4): tombstoned rows stay in the
 * `/api/sync` snapshot forever with `deleted` as the INT 1 — never a boolean.
 * `deleted: true` or `"1"` is NOT a tombstone, and treating it as one would
 * hide a live farm from the list.
 */
export function isDeleted(row) {
  return Boolean(row) && row.deleted === 1;
}

/**
 * Merge a fresh snapshot into the local copy.
 *
 * @param {object} local   `{me, routes, locations, stops, photos}` — photos
 *                         carry `key` (photoKey) whether server- or uuid-keyed.
 * @param {object} payload the exact five-key `/api/sync` body.
 * @param {Array}  pendingEdits `[{stop_id, fields, queued_at}]` — queued PATCHes.
 * @returns {{put: Array, del: Array, delBlobs: string[], conflicts: Array}}
 */
export function mergeBundle(local = {}, payload = {}, pendingEdits = []) {
  const put = [];
  const del = [];
  const delBlobs = [];
  const conflicts = [];

  const pending = Array.isArray(pendingEdits) ? pendingEdits : [];
  const serverStops = Array.isArray(payload.stops) ? payload.stops : [];
  const serverPhotos = Array.isArray(payload.photos) ? payload.photos : [];
  const localStops = Array.isArray(local.stops) ? local.stops : [];
  const localPhotos = Array.isArray(local.photos) ? local.photos : [];

  const liveStopIds = new Set(serverStops.filter((row) => !isDeleted(row)).map((row) => row.id));
  const deadStopIds = new Set(serverStops.filter(isDeleted).map((row) => row.id));
  const livePhotoIds = new Set(serverPhotos.filter((row) => !isDeleted(row)).map((row) => row.id));
  const deadPhotoUuids = new Set(
    serverPhotos.filter(isDeleted).map((row) => row.client_uuid).filter(Boolean),
  );
  const livePhotosByUuid = new Map(
    serverPhotos
      .filter((row) => !isDeleted(row))
      .map((row) => [row.client_uuid, row]),
  );

  // --- stops: tombstones and vanished ids leave, with their thumb blob ----
  const removedStopIds = new Set();
  for (const row of localStops) {
    if (!liveStopIds.has(row.id)) {
      removedStopIds.add(row.id);
      del.push({ store: STOP_STORE, key: row.id });
      delBlobs.push(`loc:${row.location_id}:thumb`);
    }
  }

  // --- photos: tombstoned, vanished, or orphaned by a removed stop --------
  for (const row of localPhotos) {
    const key = row.key || photoKey(row);
    const stopGone = removedStopIds.has(row.stop_id);
    const optimistic = row.id === null || row.id === undefined;

    if (optimistic) {
      if (deadPhotoUuids.has(row.client_uuid)) {
        del.push({ store: PHOTO_STORE, key });
        delBlobs.push(...blobKeysForPhoto(row));
        conflicts.push({
          kind: 'photo',
          stop_id: row.stop_id,
          client_uuid: row.client_uuid,
          reason: 'photo_removed',
        });
      } else if (stopGone) {
        del.push({ store: PHOTO_STORE, key });
        delBlobs.push(...blobKeysForPhoto(row));
        conflicts.push({
          kind: 'photo',
          stop_id: row.stop_id,
          client_uuid: row.client_uuid,
          reason: 'stop_removed',
        });
      } else if (livePhotosByUuid.has(row.client_uuid)) {
        // Server accepted this photo: drop the uuid-keyed duplicate; the
        // server row is put under `id:<id>` below (reconciliation).
        del.push({ store: PHOTO_STORE, key });
      }
      // else: still queued on a live stop — leave the optimistic row alone.
      continue;
    }

    if (!livePhotoIds.has(row.id) || stopGone) {
      del.push({ store: PHOTO_STORE, key });
      delBlobs.push(...blobKeysForPhoto(row));
    }
  }

  // --- live stops: server row verbatim + pending edits as field values ----
  for (const row of serverStops) {
    if (isDeleted(row)) continue;
    const merged = { ...row };
    for (const edit of pending.filter((entry) => entry.stop_id === row.id)) {
      for (const [field, value] of Object.entries(edit.fields || {})) {
        merged[field] = value;
        if (edit.queued_at && row.updated_at && row.updated_at > edit.queued_at) {
          conflicts.push({
            kind: 'edit',
            stop_id: row.id,
            field,
            server_value: row[field],
            pending_value: value,
            server_updated_at: row.updated_at,
            queued_at: edit.queued_at,
          });
        }
      }
    }
    put.push({ store: STOP_STORE, value: merged });
  }

  // --- pending edits whose target is gone: dropped with a visible reason --
  for (const edit of pending) {
    if (!liveStopIds.has(edit.stop_id)) {
      conflicts.push({
        kind: 'edit',
        stop_id: edit.stop_id,
        reason: 'stop_removed',
      });
    }
  }

  // --- live photos (skip ones orphaned by a tombstoned stop) -------------
  for (const row of serverPhotos) {
    if (isDeleted(row) || deadStopIds.has(row.stop_id) || !liveStopIds.has(row.stop_id)) {
      continue;
    }
    put.push({ store: PHOTO_STORE, value: { ...row, key: photoKey(row) } });
  }

  // --- locations / routes: upsert only, NEVER removed ---------------------
  // A stale location is harmless; a vanished one breaks every stop that
  // references it, and there is no delete endpoint to learn the intent from.
  for (const row of Array.isArray(payload.routes) ? payload.routes : []) {
    put.push({ store: ROUTE_STORE, value: { ...row } });
  }
  for (const row of Array.isArray(payload.locations) ? payload.locations : []) {
    put.push({ store: LOCATION_STORE, value: { ...row } });
  }

  // --- me: replace verbatim (role changes drive the UI) -------------------
  if (payload.me) {
    put.push({ store: META_STORE, value: { key: 'me', value: payload.me } });
  }

  return { put, del, delBlobs: [...new Set(delBlobs)], conflicts };
}
