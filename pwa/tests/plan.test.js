// Task 3 — planDownloads: what to fetch, what to skip, and how to say
// "incomplete — N of M" without pretending a partial route is whole.
//
// The failure this guards: one OSM tile miss (502 tile_fetch_failed) aborting
// a whole route download at the yard, or a half-downloaded set presented as
// complete so the app shows six farms at a gate and calls it the round.

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  planDownloads,
  runDownloads,
  incompleteLabel,
} from '../public/lib/plan.js';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const bundle = JSON.parse(
  readFileSync(path.join(HERE, 'fixtures', 'sync-601-13.json'), 'utf8'),
);

test('every location thumb is planned when nothing is stored', () => {
  const plan = planDownloads(bundle, []);
  assert.equal(plan.total, bundle.locations.length);
  assert.equal(plan.stored, 0);
  assert.equal(plan.urls.length, bundle.locations.length);

  const first = plan.urls[0];
  assert.equal(first.kind, 'map-thumb');
  assert.equal(first.url, `/api/locations/${bundle.locations[0].id}/map-thumb`);
});

test('stored blobs are skipped, and the total still counts them', () => {
  const stored = [`loc:${bundle.locations[0].id}:thumb`, `loc:${bundle.locations[1].id}:thumb`];
  const plan = planDownloads(bundle, stored);

  assert.equal(plan.total, bundle.locations.length);
  assert.equal(plan.stored, 2);
  assert.equal(plan.urls.length, bundle.locations.length - 2);
  assert.equal(
    plan.urls.some((entry) => entry.blobId === stored[0]),
    false,
  );
});

test('live photos plan both the full file and the thumbnail', () => {
  const withPhoto = {
    ...bundle,
    photos: [
      {
        id: 1,
        stop_id: 4,
        uploaded_by: 2,
        thumb_path: 'photos/4/x.thumb.jpg',
        caption: null,
        client_uuid: 'u1',
        created_at: '2026-12-10T05:40:00Z',
        deleted: 0,
      },
      {
        id: 2,
        stop_id: 4,
        uploaded_by: 2,
        thumb_path: 'photos/4/y.thumb.jpg',
        caption: null,
        client_uuid: 'u2',
        created_at: '2026-12-10T05:41:00Z',
        deleted: 1,
      },
    ],
  };
  const plan = planDownloads(withPhoto, []);
  const ids = plan.urls.map((entry) => entry.blobId);
  assert.ok(ids.includes('photo:1:full'));
  assert.ok(ids.includes('photo:1:thumb'));
  assert.equal(ids.includes('photo:2:full'), false, 'tombstoned photos are not downloaded');
});

test('a 502 tile_fetch_failed thumb is skipped, not fatal', async () => {
  const plan = planDownloads(bundle, []);
  let index = 0;
  const transport = async () => {
    index += 1;
    if (index === 2) return { status: 502, body: { error: 'tile_fetch_failed' } };
    return { status: 200, body: new Uint8Array([1, 2, 3]) };
  };

  const result = await runDownloads(plan, transport);
  assert.equal(result.skipped.length, 1);
  assert.equal(result.skipped[0].reason, 'tile_fetch_failed');
  assert.equal(result.failed.length, 0);
  assert.equal(result.stored.length, plan.urls.length - 1, 'the rest still downloads');
});

test('network failures are collected, never thrown', async () => {
  const plan = planDownloads(bundle, []);
  const transport = async () => {
    throw new Error('offline');
  };
  const result = await runDownloads(plan, transport);
  assert.equal(result.failed.length, plan.urls.length);
  assert.equal(result.stored.length, 0);
});

test('incomplete counting reads "N of M" and disappears when whole', () => {
  assert.equal(incompleteLabel(6, 9), 'incomplete — 6 of 9');
  assert.equal(incompleteLabel(0, 9), 'incomplete — 0 of 9');
  assert.equal(incompleteLabel(9, 9), null);
});
