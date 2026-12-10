// Task 3 — groupPhotos: per-stop photo lists + pending flags.
//
// Task 5 renders ONLY this output, so the photo counts and badges a driver
// sees are tested here rather than in the UI: a tombstoned photo must not be
// counted, an optimistic (not-yet-uploaded) photo must be flagged so the card
// does not imply the server has it.

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { groupPhotos } from '../public/lib/group.js';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const bundle = JSON.parse(
  readFileSync(path.join(HERE, 'fixtures', 'sync-601-13.json'), 'utf8'),
);

test('photos land under their stop, live rows only, sorted by id', () => {
  const photos = [
    { id: 3, stop_id: 4, deleted: 0, client_uuid: 'c' },
    { id: 1, stop_id: 4, deleted: 0, client_uuid: 'a' },
    { id: 2, stop_id: 4, deleted: 1, client_uuid: 'b' },
    { id: 4, stop_id: 5, deleted: 0, client_uuid: 'd' },
  ];
  const grouped = groupPhotos(bundle.stops, photos);

  assert.deepEqual(grouped.byStop[4].map((photo) => photo.id), [1, 3]);
  assert.equal(grouped.counts[4], 2);
  assert.equal(grouped.counts[5], 1);
  assert.equal(grouped.pendingByStop[4], 0);
});

test('an optimistic photo is included and flagged pending for its stop', () => {
  const grouped = groupPhotos(bundle.stops, [
    { key: 'uuid:u1', client_uuid: 'u1', stop_id: 4, pending: true },
    { id: 9, stop_id: 4, deleted: 0, client_uuid: 'u9' },
  ]);

  assert.equal(grouped.byStop[4].length, 2);
  assert.equal(grouped.pendingByStop[4], 1);
  assert.equal(grouped.counts[4], 2);
  assert.equal(grouped.byStop[4][0].pending, undefined); // server rows sorted first by id
});

test('orphan photos and stops with no photos are handled', () => {
  const grouped = groupPhotos(bundle.stops, [
    { id: 1, stop_id: 999, deleted: 0, client_uuid: 'x' },
  ]);
  assert.equal(grouped.byStop[999], undefined);
  assert.equal(grouped.counts[1], 0);
  assert.deepEqual(grouped.byStop[1], []);
  assert.equal(grouped.pendingByStop[1], 0);
});
