// Task 4 — the photo capture/upload seam: capture inputs, canvas resize with a
// safe fallback, and one-photo upload that DELEGATES every status decision to
// Task 3's `classifyResult`/`processQueue`.
//
// The expensive failures this guards:
//   - a 201 replay that uploads a second copy (the whole point of client_uuid);
//   - a 409 `uuid_conflict` reported as success, silently discarding a photo
//     that belongs to another stop/uploader;
//   - a 401 quarantined per item, draining a 30-day-expired token's queue into
//     "failed" at a farm gate instead of pausing for a re-login;
//   - a canvas that throws on a 12 MP phone shot and LOSES the photo — the
//     server does its own `exif_transpose`, so the original bytes are always a
//     valid upload.
//
// No network and no DOM: transports, bitmap factories and canvases are injected.

import test from 'node:test';
import assert from 'node:assert/strict';

import {
  createCaptureInputs,
  prepareImage,
  reconcileAdoption,
  syncPreviewUrls,
  uploadPhoto,
} from '../public/photos.js';
import { classifyResult, nextAttemptAt } from '../public/lib/queue.js';
import { blobKeysForPhoto, photoKey } from '../public/lib/sync-merge.js';

const NOW = 1_800_000_000_000;
const UUID = '6f1a2b3c-4d5e-4f60-8a7b-9c0d1e2f3a4b';
const original = () => new File([new Uint8Array([1, 2, 3, 4])], 'gate.jpg', { type: 'image/jpeg' });

/** fetch-like seam: one canned response per call, call log retained. */
function transportOf(responses) {
  const queue = Array.isArray(responses) ? [...responses] : [responses];
  const calls = [];
  const fn = async (item) => {
    calls.push(item);
    const next = queue.length > 1 ? queue.shift() : queue[0];
    if (next instanceof Error) throw next;
    return next;
  };
  return { fn, calls };
}

function fakeDocument() {
  return {
    createElement(tag) {
      const attributes = {};
      return {
        tagName: tag.toUpperCase(),
        attributes,
        setAttribute(name, value) { attributes[name] = String(value); },
        getAttribute(name) { return Object.prototype.hasOwnProperty.call(attributes, name) ? attributes[name] : null; },
        hasAttribute(name) { return Object.prototype.hasOwnProperty.call(attributes, name); },
      };
    },
  };
}

function fakeBitmap(width, height) {
  return { width, height, closed: false, close() { this.closed = true; } };
}

function canvasFactory(behavior = {}) {
  const events = [];
  const canvas = {
    width: 0,
    height: 0,
    getContext() {
      if (behavior.context === 'null') return null;
      return {
        drawImage(bitmap, dx, dy, width, height) {
          events.push(['drawImage', width, height]);
          if (behavior.draw === 'throw') throw new Error('draw failed');
        },
      };
    },
    toBlob(callback, type, quality) {
      events.push(['toBlob', type, quality, this.width, this.height]);
      if (behavior.produce === false) return callback(null);
      callback(behavior.blob ?? new Blob(['resized-jpeg'], { type: 'image/jpeg' }));
    },
  };
  const make = () => {
    events.push(['create']);
    return canvas;
  };
  return { make, events, canvas };
}

function fakeStore(seed = {}) {
  const photos = new Map(Object.entries(seed));
  const calls = [];
  return {
    photos,
    calls,
    async getPhoto(key) {
      calls.push(['get', key]);
      return photos.get(key) ?? null;
    },
    async putPhoto(row) {
      calls.push(['put', row.key]);
      photos.set(row.key, row);
      return row;
    },
    async deletePhoto(key) {
      calls.push(['delete', key]);
      photos.delete(key);
    },
    async moveBlob(from, to) {
      calls.push(['move', from, to]);
    },
  };
}

// ---------------------------------------------------------------- capture ----

test('capture is TWO inputs: camera (capture=environment) plus a separate gallery picker', () => {
  const doc = fakeDocument();
  const { camera, gallery } = createCaptureInputs(doc);

  assert.notEqual(camera, gallery, 'one input cannot present both on iOS');
  assert.equal(camera.tagName, 'INPUT');
  assert.equal(camera.attributes.type, 'file');
  assert.equal(camera.attributes.accept, 'image/*');
  assert.equal(camera.attributes.capture, 'environment');

  assert.equal(gallery.attributes.type, 'file');
  assert.equal(gallery.attributes.accept, 'image/*');
  assert.equal(gallery.hasAttribute('capture'), false, 'a capture attribute forces the camera and removes the gallery choice');
});

// --------------------------------------------------------- upload: 201 ------

test('a 201 upload succeeds and the transport saw the exact item (blob, caption, uuid)', async () => {
  const body = { photo: { id: 41, caption: 'gate 4', client_uuid: UUID, stop_id: 5 } };
  const transport = transportOf({ status: 201, body });
  const blob = original();

  const result = await uploadPhoto(transport.fn, 5, blob, 'gate 4', UUID, { now: NOW });

  assert.equal(result.action, classifyResult(201, body).action);
  assert.equal(result.message, 'saved');
  assert.equal(result.photo && result.photo.id, 41);
  assert.equal(result.photo && result.photo.caption, 'gate 4');
  assert.equal(result.queue.length, 0);
  assert.equal(transport.calls.length, 1);
  assert.deepEqual(
    {
      kind: transport.calls[0].kind,
      stop_id: transport.calls[0].stop_id,
      client_uuid: transport.calls[0].client_uuid,
      caption: transport.calls[0].caption,
      attempts: transport.calls[0].attempts,
    },
    { kind: 'photo', stop_id: 5, client_uuid: UUID, caption: 'gate 4', attempts: 0 },
  );
  assert.equal(transport.calls[0].blob, blob, 'the transport receives the prepared blob, not a copy');
});

test('a 201 replay adopts the server id/caption and uploads exactly once (client_uuid idempotency)', async () => {
  // Same stop + same uploader + same uuid => 201 with the EXISTING photo.
  // A replay's caption is ignored server-side, so the body caption is truth.
  const replay = { photo: { id: 41, caption: 'original (server)', client_uuid: UUID, stop_id: 5 } };
  const transport = transportOf({ status: 201, body: replay });

  const result = await uploadPhoto(transport.fn, 5, original(), 'retyped offline', UUID, { now: NOW });

  assert.equal(result.action, 'success');
  assert.deepEqual(result.photo, { id: 41, caption: 'original (server)' });
  assert.deepEqual(result.adoption, { client_uuid: UUID, id: 41, caption: 'original (server)' });
  assert.equal(transport.calls.length, 1, 'a replay must never produce a second upload call');
  assert.equal(result.queue.length, 0);
});

// ------------------------------------------- upload: the full status table ---

test('every outcome is EXACTLY the Task-3 classification (not a second opinion)', async (t) => {
  const rows = [
    [201, { photo: { id: 9, caption: 'c', client_uuid: UUID, stop_id: 5 } }, {}],
    [409, { error: 'uuid_conflict' }, {}],
    [401, { detail: 'unauthorized' }, {}],
    [413, { error: 'file_too_large' }, {}],
    [413, { error: 'too_many_pixels' }, {}],
    [415, { error: 'not_an_image' }, {}],
    [400, { error: 'missing_fields' }, {}],
    [404, { error: 'not_found' }, {}],
    [403, { error: 'not_uploader' }, {}],
    [405, { detail: 'Method Not Allowed' }, {}],
    [429, { error: 'throttled' }, { 'retry-after': '3' }],
    [503, { error: 'server_error' }, {}],
  ];

  for (const [status, body, headers] of rows) {
    await t.test(`${status} ${body.error || body.detail || 'ok'}`, async () => {
      const verdict = classifyResult(status, body, headers);
      const transport = transportOf({ status, body, headers });
      const result = await uploadPhoto(transport.fn, 5, original(), 'cap', UUID, { now: NOW });

      assert.equal(result.action, verdict.action, 'action must come from classifyResult');
      assert.equal(result.message, verdict.message, 'message must come from classifyResult');
      assert.equal(result.quarantine, verdict.quarantine === true);
      assert.equal(transport.calls.length, 1, 'uploadPhoto never retries the transport itself');
    });
  }
});

test('409 uuid_conflict is a quarantine, never success', async () => {
  const transport = transportOf({ status: 409, body: { error: 'uuid_conflict' } });
  const result = await uploadPhoto(transport.fn, 5, original(), 'cap', UUID, { now: NOW });

  assert.equal(result.action, 'terminal');
  assert.equal(result.quarantine, true);
  assert.match(result.message, /belongs to another stop/);
  assert.notEqual(result.action, 'success');
  assert.equal(result.photo, null);
  assert.equal(result.queue.length, 0, 'a foreign photo must not be retried forever');
});

test('401 leaves the photo queued and signals a pause of the WHOLE queue', async () => {
  const transport = transportOf({ status: 401, body: { detail: 'unauthorized' } });
  const result = await uploadPhoto(transport.fn, 5, original(), 'cap', UUID, { now: NOW });

  assert.equal(result.action, 'session');
  assert.equal(result.paused, true);
  assert.equal(result.message, classifyResult(401, { detail: 'unauthorized' }).message);
  assert.equal(result.queue.length, 1, 'the photo stays queued for after re-login');
  assert.equal(result.queue[0].client_uuid, UUID);
  assert.equal(result.queue[0].nextAttemptAt, undefined, 'a session pause is not a timed retry');

  // A caller that stops on the pause signal never uploads the rest of the queue.
  const items = [{ uuid: `${UUID}-0` }, { uuid: `${UUID}-1` }, { uuid: `${UUID}-2` }];
  const looping = transportOf({ status: 401, body: { detail: 'unauthorized' } });
  const touched = [];
  for (const item of items) {
    const outcome = await uploadPhoto(looping.fn, 5, original(), '', item.uuid, { now: NOW });
    touched.push(item.uuid);
    if (outcome.paused) break;
  }
  assert.deepEqual(touched, [`${UUID}-0`], 'the whole queue halts at the 401');
  assert.equal(looping.calls.length, 1);
});

test('429 honours Retry-After through processQueue (3 s -> nextAttemptAt)', async () => {
  const transport = transportOf({
    status: 429,
    body: { error: 'throttled' },
    headers: { 'Retry-After': '3' },
  });
  const result = await uploadPhoto(transport.fn, 5, original(), 'cap', UUID, { now: NOW });

  assert.equal(result.action, 'retry');
  assert.equal(result.attempts, 1);
  assert.equal(result.nextAttemptAt, NOW + 3000);
  assert.equal(result.queue.length, 1);
});

test('5xx retries on the monotonic backoff schedule', async () => {
  const transport = transportOf({ status: 503, body: { error: 'unavailable' } });
  const result = await uploadPhoto(transport.fn, 5, original(), 'cap', UUID, { now: NOW });

  assert.equal(result.action, 'retry');
  assert.equal(result.attempts, 1);
  assert.equal(result.nextAttemptAt, nextAttemptAt(1, NOW));
  assert.equal(result.nextAttemptAt - NOW, 1000);
});

test('a network throw is a retry, not a lost photo', async () => {
  const transport = transportOf(new Error('fetch failed'));
  const result = await uploadPhoto(transport.fn, 5, original(), 'cap', UUID, { now: NOW });

  assert.equal(result.action, 'retry');
  assert.equal(result.queue.length, 1);
  assert.equal(result.queue[0].attempts, 1);
  assert.equal(result.message, classifyResult(null, null).message);
});

// ------------------------------------------------- optimistic reconciliation ---

test('a 201 reconciles the optimistic row: uuid: -> id:, caption from the server', async () => {
  const optimisticKey = photoKey({ client_uuid: UUID });
  const serverKey = photoKey({ id: 41 });
  const store = fakeStore({
    [optimisticKey]: {
      key: optimisticKey,
      client_uuid: UUID,
      stop_id: 5,
      caption: 'typed offline',
      pending: true,
    },
  });

  const body = { photo: { id: 41, caption: 'original (server)', client_uuid: UUID, stop_id: 5 } };
  const transport = transportOf({ status: 201, body });
  const result = await uploadPhoto(transport.fn, 5, original(), 'typed offline', UUID, { now: NOW, store });

  assert.equal(optimisticKey, `uuid:${UUID}`);
  assert.equal(serverKey, 'id:41');
  assert.equal(store.photos.has(optimisticKey), false, 'the optimistic row must not survive as a duplicate');
  const adoptedRow = store.photos.get(serverKey);
  assert.ok(adoptedRow, 'the photo must now be keyed by the server id');
  assert.equal(adoptedRow.id, 41);
  assert.equal(adoptedRow.client_uuid, UUID);
  assert.equal(adoptedRow.stop_id, 5);
  assert.equal(adoptedRow.pending, false);
  assert.equal(adoptedRow.caption, 'original (server)', 'the replay caption is ignored server-side; the body wins');

  assert.deepEqual(
    store.calls.filter(([op]) => op !== 'move'),
    [['get', optimisticKey], ['delete', optimisticKey], ['put', serverKey]],
    'delete then put — a crash between them leaves one row, never two',
  );
  const [uuidFull, uuidThumb] = blobKeysForPhoto({ client_uuid: UUID });
  assert.deepEqual(store.calls.filter(([op]) => op === 'move'), [
    ['move', uuidFull, 'photo:41:full'],
    ['move', uuidThumb, 'photo:41:thumb'],
  ]);
  assert.equal(result.reconciled, true);
});

test('a soft-deleted replay (NEW id, 201) replaces the uuid row instead of duplicating it', async () => {
  const optimisticKey = photoKey({ client_uuid: UUID });
  const store = fakeStore({
    [optimisticKey]: { key: optimisticKey, client_uuid: UUID, stop_id: 5, caption: 'offline', pending: true },
  });
  const transport = transportOf({
    status: 201,
    body: { photo: { id: 88, caption: null, client_uuid: UUID, stop_id: 5 } },
  });

  const result = await uploadPhoto(transport.fn, 5, original(), 'offline', UUID, { now: NOW, store });

  assert.equal(store.photos.has(optimisticKey), false);
  assert.equal(store.photos.size, 1);
  const row = store.photos.get('id:88');
  assert.equal(row.caption, 'offline', 'null server caption keeps the typed one');
  assert.equal(result.photo.id, 88);
});

test('without a store the upload still succeeds (reconciliation is the caller\'s seam)', async () => {
  const transport = transportOf({ status: 201, body: { photo: { id: 7, caption: null, client_uuid: UUID } } });
  const result = await uploadPhoto(transport.fn, 5, original(), '', UUID, { now: NOW });

  assert.equal(result.action, 'success');
  assert.equal(result.reconciled, false);
  assert.deepEqual(result.adoption, { client_uuid: UUID, id: 7, caption: null });
  assert.equal(await reconcileAdoption(null, result.adoption), null);
});

// --------------------------------------------------- canvas / fallback path ---

test('an over-cap image is resized to the cap and re-encoded as JPEG q85', async () => {
  const bitmap = fakeBitmap(4096, 3072);
  const decoder = async (source, options) => {
    assert.equal(source, file, 'the decoder gets the captured file');
    assert.deepEqual(options, { imageOrientation: 'from-image' }, 'EXIF orientation must be honoured');
    return bitmap;
  };
  const canvas = canvasFactory();
  const file = original();

  const result = await prepareImage(file, { createBitmap: decoder, createCanvas: canvas.make, maxEdge: 2048 });

  assert.equal(result.resized, true);
  assert.equal(result.fallback, false);
  assert.equal(result.scale, 0.5);
  assert.equal(result.width, 2048);
  assert.equal(result.height, 1536);
  assert.notEqual(result.blob, file, 'the resized bytes are what uploads');
  assert.equal(result.blob.type, 'image/jpeg');
  assert.equal(bitmap.closed, true, 'the decoded bitmap is released');
  assert.deepEqual(canvas.events, [
    ['create'],
    ['drawImage', 2048, 1536],
    ['toBlob', 'image/jpeg', 0.85, 2048, 1536],
  ]);
});

test('an image under the cap uploads untouched (no canvas, no re-encode)', async () => {
  const bitmap = fakeBitmap(1600, 1200);
  const canvas = canvasFactory();
  const file = original();

  const result = await prepareImage(file, {
    createBitmap: async () => bitmap,
    createCanvas: canvas.make,
  });

  assert.equal(result.blob, file);
  assert.equal(result.resized, false);
  assert.equal(result.fallback, false);
  assert.equal(result.scale, 1);
  assert.equal(result.width, 1600);
  assert.equal(result.height, 1200);
  assert.equal(canvas.events.length, 0, 'no canvas work when there is nothing to resize');
  assert.equal(bitmap.closed, true);
});

test('any canvas failure falls back to the ORIGINAL bytes (server does exif_transpose)', async (t) => {
  const file = original();
  const cases = [
    ['the decoder throws', async () => { throw new Error('no decoder'); }, () => canvasFactory()],
    ['no createImageBitmap at all', undefined, () => canvasFactory()],
    ['a null 2d context', async () => fakeBitmap(4096, 3072), () => canvasFactory({ context: 'null' })],
    ['drawImage throws', async () => fakeBitmap(4096, 3072), () => canvasFactory({ draw: 'throw' })],
    ['toBlob yields null', async () => fakeBitmap(4096, 3072), () => canvasFactory({ produce: false })],
    ['a zero-pixel decode', async () => fakeBitmap(0, 0), () => canvasFactory()],
  ];

  for (const [label, createBitmap, makeCanvas] of cases) {
    await t.test(label, async () => {
      const canvas = makeCanvas();
      const result = await prepareImage(file, { createBitmap, createCanvas: canvas.make });
      assert.equal(result.blob, file, 'a broken canvas must never lose the photo');
      assert.equal(result.fallback, true);
      assert.equal(result.resized, false);
      assert.ok(typeof result.reason === 'string' && result.reason.length > 0);
    });
  }
});

test('a fallback after a successful decode still reports the decoded dimensions', async () => {
  const file = original();
  const result = await prepareImage(file, {
    createBitmap: async () => fakeBitmap(4096, 3072),
    createCanvas: canvasFactory({ context: 'null' }).make,
  });

  assert.equal(result.fallback, true);
  assert.equal(result.blob, file);
  assert.equal(result.width, 4096);
  assert.equal(result.height, 3072);
});

// ------------------------------------------------------------- previews ------

test('a partial store THROWS instead of duplicating or losing the optimistic row', async () => {
  const optimisticKey = photoKey({ client_uuid: UUID });
  const adoption = { client_uuid: UUID, id: 41, caption: null };

  // get + put but NO deletePhoto: the old code silently left TWO rows.
  const photos = new Map([[optimisticKey, { key: optimisticKey, client_uuid: UUID, stop_id: 5 }]]);
  const getPutOnly = {
    photos,
    async getPhoto(key) { return photos.get(key) ?? null; },
    async putPhoto(row) { photos.set(row.key, row); },
  };
  await assert.rejects(
    reconcileAdoption(getPutOnly, adoption),
    /deletePhoto/,
    'a store that cannot delete must not be trusted to reconcile',
  );
  assert.equal(photos.size, 1, 'nothing was written: the optimistic row is still the only row');
  assert.equal(photos.has(optimisticKey), true);

  // get + delete but NO putPhoto: the old code deleted the row and wrote nothing.
  const deletes = [];
  const getDeleteOnly = {
    async getPhoto() { return { key: optimisticKey, client_uuid: UUID, stop_id: 5 }; },
    async deletePhoto(key) { deletes.push(key); },
  };
  await assert.rejects(reconcileAdoption(getDeleteOnly, adoption), /putPhoto/);
  assert.deepEqual(deletes, [], 'the guard throws before anything is deleted');

  // A store with no read at all is equally unusable.
  await assert.rejects(reconcileAdoption({ putPhoto() {}, deletePhoto() {} }, adoption), /getPhoto/);
});

test('replacePhoto (Task 5 idb.transact binding) swaps delete+put into ONE call', async () => {
  const optimisticKey = photoKey({ client_uuid: UUID });
  const store = fakeStore({
    [optimisticKey]: { key: optimisticKey, client_uuid: UUID, stop_id: 5, caption: 'offline', pending: true },
  });
  const replacements = [];
  store.replacePhoto = async (oldKey, row) => {
    replacements.push([oldKey, row.key]);
    store.photos.delete(oldKey);
    store.photos.set(row.key, row);
  };

  const outcome = await reconcileAdoption(store, { client_uuid: UUID, id: 41, caption: 'server' });

  assert.deepEqual(replacements, [[optimisticKey, 'id:41']]);
  assert.deepEqual(
    store.calls.filter(([op]) => op !== 'move' && op !== 'get'),
    [],
    'no separate delete/put transactions — the adapter binds both atomically',
  );
  assert.equal(store.photos.has(optimisticKey), false);
  assert.equal(store.photos.get('id:41').caption, 'server');
  assert.equal(outcome.moveBlobFailed, false);
});

test('a moveBlob throw is a flag on a SUCCESSFUL 201, never a rejection', async () => {
  for (const failOn of ['full', 'thumb']) {
    const optimisticKey = photoKey({ client_uuid: UUID });
    const store = fakeStore({
      [optimisticKey]: { key: optimisticKey, client_uuid: UUID, stop_id: 5, caption: 'offline', pending: true },
    });
    const [uuidFull, uuidThumb] = blobKeysForPhoto({ client_uuid: UUID });
    let moves = 0;
    store.moveBlob = async (from) => {
      moves += 1;
      const failingKey = failOn === 'full' ? uuidFull : uuidThumb;
      if (from === failingKey) throw new DOMException('quota', 'QuotaExceededError');
    };

    const body = { photo: { id: 41, caption: 'server', client_uuid: UUID } };
    const transport = transportOf({ status: 201, body });
    const result = await uploadPhoto(transport.fn, 5, original(), 'offline', UUID, { now: NOW, store });

    assert.equal(result.action, 'success', `${failOn}: the upload itself succeeded`);
    assert.equal(result.reconciled, true, `${failOn}: the row was adopted`);
    assert.equal(result.moveBlobFailed, true, `${failOn}: the blob failure is surfaced as a flag`);
    assert.equal(store.photos.has(optimisticKey), false);
    assert.equal(store.photos.has('id:41'), true);
    assert.ok(moves >= 1);
  }
});

test('previews are driven by lib/urls.js decisions (revoke on change, create on render)', () => {
  const calls = [];
  const controller = {
    activeIds: ['1', '2'],
    create(id) { calls.push(['create', id]); },
    revoke(id) { calls.push(['revoke', id]); },
  };

  const plan = syncPreviewUrls(controller, ['2', '3']);
  assert.deepEqual(plan, { revoke: ['1'], keep: ['2'], create: ['3'] });
  assert.deepEqual(calls, [['revoke', '1'], ['create', '3']]);
  assert.deepEqual(controller.activeIds, ['2', '3']);

  calls.length = 0;
  syncPreviewUrls(controller, ['2', '3']);
  assert.deepEqual(calls, [], 'a stable render is churn-free — no URL churn, no flicker');
});
