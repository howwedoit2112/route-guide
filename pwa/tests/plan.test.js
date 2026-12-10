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

// --- Task 6 STEP 0 (Task 5 review M2): runDownloads is the SHIPPED table ----
// app.js used to keep a hand-written second copy of these decisions.

test('the store hook persists every 200 and progress fires once per entry', async () => {
  const plan = planDownloads(bundle, []);
  const stored = [];
  const seen = [];
  const transport = async (url) => ({ status: 200, url, response: { blob: () => url } });

  const result = await runDownloads(plan, transport, {
    store: async (entry, res) => { stored.push([entry.blobId, res.response.blob()]); },
    onEntry: (entry, outcome) => { seen.push(outcome.kind); },
  });

  assert.equal(stored.length, plan.urls.length, 'every 200 body is written through the store hook');
  assert.equal(stored[0][1], plan.urls[0].url, 'the hook receives the response the transport returned');
  assert.equal(result.stored.length, plan.urls.length);
  assert.deepEqual(new Set(seen), new Set(['stored']), 'progress reports the outcome kind');
  assert.equal(seen.length, plan.urls.length);
});

test('a quota error aborts the run where it stopped — never grinds on to the end', async () => {
  const plan = planDownloads(bundle, []);
  assert.ok(plan.urls.length > 2);
  let writes = 0;
  const kinds = [];
  const quota = Object.assign(new Error('quota exceeded'), { name: 'QuotaExceededError' });

  const result = await runDownloads(
    plan,
    async () => ({ status: 200, response: {} }),
    {
      store: async () => {
        writes += 1;
        if (writes === 2) throw quota;
      },
      onEntry: (entry, outcome) => kinds.push(outcome.kind),
    },
  );

  assert.equal(result.aborted, 'quota');
  assert.equal(result.quotaError, quota, 'the estimate UI gets the real error');
  assert.equal(result.stored.length, 1, 'the entry before the failure is kept');
  assert.equal(result.failed.length, 0, 'a full disk is not a failed download');
  assert.equal(writes, 2, 'the run stops at the failing write — it does not retry the rest');
  assert.equal(kinds.at(-1), 'quota');
});

test('a 401 is the session class — the run stops instead of recording failures', async () => {
  const plan = planDownloads(bundle, []);
  let calls = 0;
  const result = await runDownloads(plan, async () => {
    calls += 1;
    if (calls === 2) return { status: 401, body: { detail: 'Not authenticated' } };
    return { status: 200 };
  });

  assert.equal(result.aborted, 'session');
  assert.equal(result.stored.length, 1);
  assert.equal(result.failed.length, 0, 'a re-login fetches these; they are not failures');
  assert.equal(calls, 2, 'the loop breaks at the 401');
});

test('a throwing progress hook cannot break a download', async () => {
  const plan = planDownloads(bundle, []);
  const result = await runDownloads(
    plan,
    async () => ({ status: 200 }),
    { onEntry: () => { throw new Error('renderer exploded'); } },
  );
  assert.equal(result.stored.length, plan.urls.length);
  assert.equal(result.failed.length, 0);
});
