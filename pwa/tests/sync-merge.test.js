// Task 3 — mergeBundle: the op-list merge is the data-integrity core.
//
// The failure this guards: a full-snapshot merge that trusts a local copy over
// the server resurrects soft-deleted stops (a dispatcher removed a farm; the
// device keeps routing a relief driver to it) and drops the blob half of a
// photo tombstone (a photo that is gone from the list but still pinned in
// IndexedDB for the whole shift). Every case here is a way to lose or resurrect
// data, not a formatting preference.

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  mergeBundle,
  photoKey,
  blobKeysForPhoto,
  isDeleted,
  STOP_STORE,
} from '../public/lib/sync-merge.js';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const read = (name) =>
  JSON.parse(readFileSync(path.join(HERE, 'fixtures', name), 'utf8'));

const recorded = read('sync-601-13.json');
const tombstoned = read('sync-tombstone-variant.json');

function localFrom(payload) {
  return {
    me: { ...payload.me },
    routes: payload.routes.map((row) => ({ ...row })),
    locations: payload.locations.map((row) => ({ ...row })),
    stops: payload.stops.map((row) => ({ ...row })),
    photos: payload.photos.map((row) => ({ ...row, key: photoKey(row) })),
  };
}

const putStops = (ops) =>
  ops.put.filter((op) => op.store === STOP_STORE).map((op) => op.value);
const delKeys = (ops, store) =>
  ops.del.filter((op) => op.store === store).map((op) => op.key);

test('a tombstoned stop is removed locally and its map-thumb blob is dropped', () => {
  const local = localFrom(recorded);
  const ops = mergeBundle(local, tombstoned, []);

  assert.ok(delKeys(ops, STOP_STORE).includes(5), 'stop 5 must be deleted');
  assert.equal(putStops(ops).some((stop) => stop.id === 5), false, 'no resurrect');
  // stop 5 references location 5; its rendered thumbnail is the stop's thumb.
  assert.ok(ops.delBlobs.includes('loc:5:thumb'));
});

test('a local stop absent from the full snapshot is removed', () => {
  const local = localFrom(recorded);
  local.stops.push({ ...recorded.stops[0], id: 999, location_id: 999 });
  const ops = mergeBundle(local, recorded, []);
  assert.ok(delKeys(ops, STOP_STORE).includes(999));
  assert.equal(putStops(ops).some((stop) => stop.id === 999), false);
});

test('a tombstoned photo is removed and BOTH blobs are dropped', () => {
  const local = localFrom(tombstoned);
  const ops = mergeBundle(local, tombstoned, []);

  assert.ok(delKeys(ops, 'photos').includes('id:2'));
  assert.ok(ops.delBlobs.includes('photo:2:full'));
  assert.ok(ops.delBlobs.includes('photo:2:thumb'));
  assert.equal(putStops(ops).length, tombstoned.stops.filter((s) => !s.deleted).length);
});

test('a live photo row is put under its server id, verbatim', () => {
  const local = localFrom(tombstoned);
  const ops = mergeBundle(local, tombstoned, []);
  const photoPuts = ops.put.filter((op) => op.store === 'photos').map((op) => op.value);
  assert.deepEqual(photoPuts.map((photo) => photo.id), [1]);
  assert.equal(photoPuts[0].deleted, 0);
  assert.equal(photoPuts[0].key, 'id:1');
});

test('an optimistic photo is keyed by client_uuid and adopts the server id', () => {
  const live = tombstoned.photos.find((photo) => photo.deleted === 0);
  const local = localFrom(tombstoned);
  local.photos = [
    {
      key: `uuid:${live.client_uuid}`,
      client_uuid: live.client_uuid,
      stop_id: live.stop_id,
      caption: 'typed offline',
      pending: true,
    },
  ];

  const ops = mergeBundle(local, tombstoned, []);
  assert.deepEqual(delKeys(ops, 'photos'), [`uuid:${live.client_uuid}`]);
  const photoPuts = ops.put.filter((op) => op.store === 'photos').map((op) => op.value);
  assert.equal(photoPuts.length, 1, 'keying by id alone would duplicate the photo');
  assert.equal(photoPuts[0].id, live.id);
  assert.equal(photoPuts[0].key, `id:${live.id}`);
  assert.equal(photoPuts[0].client_uuid, live.client_uuid);
});

test('locations and routes are upsert-only — never removed', () => {
  const local = localFrom(recorded);
  local.locations.push({ ...recorded.locations[0], id: 999 });
  local.routes.push({ ...recorded.routes[0], id: 42, code: 'STALE' });

  const ops = mergeBundle(local, recorded, []);
  assert.equal(delKeys(ops, 'locations').length, 0);
  assert.equal(delKeys(ops, 'routes').length, 0);
  // ...but the server rows are still written.
  const locationIds = ops.put
    .filter((op) => op.store === 'locations')
    .map((op) => op.value.id);
  assert.equal(locationIds.length, recorded.locations.length);
});

test('me is replaced verbatim (role changes drive the UI)', () => {
  const local = localFrom(recorded);
  local.me.role = 'admin';
  const ops = mergeBundle(local, recorded, []);
  const me = ops.put.find((op) => op.store === 'meta' && op.value.key === 'me');
  assert.ok(me, 'me must be written to the meta store');
  assert.deepEqual(me.value.value, recorded.me);
});

test('pending edits are applied as field values on rows that still exist', () => {
  const stop = recorded.stops.find((row) => row.id === 5);
  const local = localFrom(recorded);
  const pending = [
    { stop_id: 5, fields: { notes: 'gate code 4471' }, queued_at: stop.updated_at },
  ];

  const ops = mergeBundle(local, recorded, pending);
  const merged = putStops(ops).find((row) => row.id === 5);
  assert.equal(merged.notes, 'gate code 4471');
  assert.equal(merged.directions_text, stop.directions_text, 'other fields stay server-side');
  assert.equal(merged.seq, stop.seq, 'a pending edit never changes structure');
  assert.deepEqual(ops.conflicts, [], 'no conflict when the queue time matches the row');
});

test('a pending edit whose stop vanished is dropped with a reason', () => {
  const payload = { ...recorded, stops: recorded.stops.filter((row) => row.id !== 5) };
  const local = localFrom(recorded);
  const ops = mergeBundle(local, payload, [
    { stop_id: 5, fields: { notes: 'mine' }, queued_at: '2026-12-10T05:00:00Z' },
  ]);

  assert.equal(putStops(ops).some((row) => row.id === 5), false);
  const conflict = ops.conflicts.find((entry) => entry.stop_id === 5);
  assert.ok(conflict, 'the dropped edit must be reported');
  assert.equal(conflict.reason, 'stop_removed');
  assert.equal(conflict.kind, 'edit');
});

test('C3: a tombstone beats a pending edit (two-driver sequence)', () => {
  const local = localFrom(recorded);
  const stop = recorded.stops.find((row) => row.id === 5);
  local.photos = [
    {
      key: 'uuid:aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa',
      client_uuid: 'aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa',
      stop_id: 5,
      caption: 'offline shot',
      pending: true,
    },
  ];
  const pending = [
    { stop_id: 5, fields: { notes: 'driver A was here' }, queued_at: stop.updated_at },
  ];

  const ops = mergeBundle(local, tombstoned, pending);
  assert.equal(putStops(ops).some((row) => row.id === 5), false, 'never PATCH a 404 forever');
  assert.ok(delKeys(ops, STOP_STORE).includes(5));
  assert.ok(delKeys(ops, 'photos').includes('uuid:aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa'));
  assert.ok(ops.delBlobs.includes('photo:uuid:aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa:full'));

  const reasons = ops.conflicts.map((entry) => entry.reason);
  assert.ok(reasons.includes('stop_removed'), 'edit target gone');
  assert.equal(
    ops.conflicts.some((entry) => entry.kind === 'photo' && entry.reason === 'stop_removed'),
    true,
    'queued photo target gone',
  );
});

test('a photo tombstoned under an optimistic row drops both copies', () => {
  const dead = tombstoned.photos.find((photo) => photo.deleted === 1);
  const local = localFrom(tombstoned);
  local.photos.push({
    key: `uuid:${dead.client_uuid}`,
    client_uuid: dead.client_uuid,
    stop_id: dead.stop_id,
    pending: true,
  });

  const ops = mergeBundle(local, tombstoned, []);
  assert.ok(delKeys(ops, 'photos').includes(`uuid:${dead.client_uuid}`));
  const conflict = ops.conflicts.find((entry) => entry.kind === 'photo');
  assert.ok(conflict);
  assert.equal(conflict.reason, 'photo_removed');
});

test('the conflict list is populated from updated_at while pending still wins', () => {
  const stop = recorded.stops.find((row) => row.id === 6);
  const local = localFrom(recorded);
  const ops = mergeBundle(local, recorded, [
    {
      stop_id: 6,
      fields: { notes: 'my note' },
      queued_at: '2026-01-01T00:00:00Z', // much older than the server's updated_at
    },
  ]);

  const merged = putStops(ops).find((row) => row.id === 6);
  assert.equal(merged.notes, 'my note', 'pending edit wins on the field value');

  const conflict = ops.conflicts.find((entry) => entry.kind === 'edit' && entry.stop_id === 6);
  assert.ok(conflict, 'updated_at only feeds the conflict list');
  assert.equal(conflict.field, 'notes');
  assert.equal(conflict.server_value, stop.notes);
  assert.equal(conflict.pending_value, 'my note');
  assert.equal(conflict.server_updated_at, stop.updated_at);
});

test('live rows are taken verbatim from the snapshot', () => {
  const local = localFrom(recorded);
  local.stops[0].notes = 'local scratch value';
  const ops = mergeBundle(local, recorded, []);
  const row = putStops(ops).find((stop) => stop.id === recorded.stops[0].id);
  assert.deepEqual(
    { notes: row.notes, updated_at: row.updated_at, deleted: row.deleted },
    {
      notes: recorded.stops[0].notes,
      updated_at: recorded.stops[0].updated_at,
      deleted: recorded.stops[0].deleted,
    },
  );
});

test('blobKeysForPhoto covers server ids and optimistic rows', () => {
  assert.deepEqual(blobKeysForPhoto({ id: 4 }), ['photo:4:full', 'photo:4:thumb']);
  assert.deepEqual(blobKeysForPhoto({ client_uuid: 'u1' }), [
    'photo:uuid:u1:full',
    'photo:uuid:u1:thumb',
  ]);
});

// --- Task 6 STEP 0 (Task 5 review M4): ONE tombstone predicate -------------

test('isDeleted accepts ONLY the int 1 — tombstones are never booleans', () => {
  assert.equal(isDeleted({ deleted: 1 }), true);
  assert.equal(isDeleted({ deleted: 0 }), false);
  assert.equal(isDeleted({ deleted: true }), false, 'a boolean true is not the server contract');
  assert.equal(isDeleted({ deleted: '1' }), false, 'a string is not the server contract');
  assert.equal(isDeleted({}), false);
  assert.equal(isDeleted(null), false);
  assert.equal(isDeleted(undefined), false);
});

test('the tombstone rule is single-sourced: plan/group/app import isDeleted from here', () => {
  const publicDir = path.join(HERE, '..', 'public');
  const sources = {
    'app.js': readFileSync(path.join(publicDir, 'app.js'), 'utf8'),
    'lib/plan.js': readFileSync(path.join(publicDir, 'lib', 'plan.js'), 'utf8'),
    'lib/group.js': readFileSync(path.join(publicDir, 'lib', 'group.js'), 'utf8'),
  };
  for (const [name, source] of Object.entries(sources)) {
    assert.match(source, /import \{[^}]*\bisDeleted\b/, `${name} must import isDeleted`);
    assert.doesNotMatch(
      source,
      /deleted\s*[!=]==?\s*1\b/,
      `${name} re-states the tombstone comparison instead of using isDeleted`,
    );
  }
});
