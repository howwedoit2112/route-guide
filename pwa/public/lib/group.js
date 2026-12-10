// groupPhotos — per-stop photo lists + pending flags (Task 3).
//
// Task 5 renders ONLY this output, so the counts and badges a driver sees are
// tested here: a tombstoned photo must not be counted, and an optimistic
// (not-yet-uploaded) photo must be flagged so a card never implies the server
// already has it.

import { isDeleted } from './sync-merge.js';

const sortKey = (photo) => (photo.id === null || photo.id === undefined ? Infinity : photo.id);

/** groupPhotos(stops, photos) -> {byStop, counts, pendingByStop, pending} */
export function groupPhotos(stops = [], photos = []) {
  const byStop = {};
  const counts = {};
  const pendingByStop = {};
  const pending = [];

  for (const stop of stops) {
    byStop[stop.id] = [];
    counts[stop.id] = 0;
    pendingByStop[stop.id] = 0;
  }

  for (const photo of photos) {
    if (isDeleted(photo)) continue;
    if (!Object.prototype.hasOwnProperty.call(byStop, photo.stop_id)) continue; // orphan

    const isPending = photo.pending === true || photo.id === null || photo.id === undefined;
    const row = isPending ? { ...photo, pending: true } : photo;

    byStop[photo.stop_id].push(row);
    counts[photo.stop_id] += 1;
    if (isPending) {
      pendingByStop[photo.stop_id] += 1;
      pending.push(row);
    }
  }

  for (const id of Object.keys(byStop)) {
    byStop[id].sort(
      (a, b) => sortKey(a) - sortKey(b)
        || String(a.client_uuid || '').localeCompare(String(b.client_uuid || '')),
    );
  }

  return { byStop, counts, pendingByStop, pending };
}
