// photos.js — capture + upload (Task 4). THIN: decisions live in lib/.
//
// Three seams, all injectable so the whole pipeline is a node test (no DOM, no
// network):
//
//   createCaptureInputs(doc)  two file inputs — camera with capture=environment
//                             AND a separate gallery picker. The spec's "one
//                             input presents both natively" is false on iOS: a
//                             capture input opens the camera and removes the
//                             photo-library choice, so the gallery needs its
//                             own input.
//
//   prepareImage(source, …)   createImageBitmap (EXIF-aware) -> canvas resize
//                             per lib/resize.js -> JPEG q85. ANY failure in the
//                             decode/canvas/toBlob chain returns the ORIGINAL
//                             bytes: the server does its own exif_transpose, so
//                             a broken canvas must never lose the photo.
//
//   uploadPhoto(transport, stopId, blob, caption, uuid)
//                             one photo, classified ENTIRELY by Task 3's
//                             `processQueue`/`classifyResult` — this file adds
//                             no status table of its own. A 201 adopts the
//                             server id/caption and reconciles the optimistic
//                             row (`uuid:` -> `id:`, lib/sync-merge.js's
//                             photoKey/blobKeysForPhoto); a 409 returns a
//                             quarantine; a 401 returns a pause signal for the
//                             whole queue; terminal/retry rows carry the
//                             Task-3 message verbatim.
//
// All server text this layer emits is already plain strings; the renderer owns
// textContent (see no-innerhtml.test.js).

import { classifyResult, processQueue } from './lib/queue.js';
import { chooseResize } from './lib/resize.js';
import { blobKeysForPhoto, photoKey } from './lib/sync-merge.js';
import { revocableUrls } from './lib/urls.js';

const DEFAULT_MAX_EDGE = 2048;
const DEFAULT_QUALITY = 0.85;

/**
 * createCaptureInputs(doc = document) -> {camera, gallery}
 *
 * Two `<input type="file" accept="image/*">` elements: the camera one carries
 * `capture="environment"` (rear camera at the gate); the gallery one has NO
 * capture attribute so the OS shows the photo library instead of the camera.
 */
export function createCaptureInputs(doc = globalThis.document) {
  if (!doc || typeof doc.createElement !== 'function') {
    throw new Error('createCaptureInputs needs a document');
  }

  const make = (capture) => {
    const input = doc.createElement('input');
    input.setAttribute('type', 'file');
    input.setAttribute('accept', 'image/*');
    if (capture) {
      input.setAttribute('capture', capture);
      input.setAttribute('data-capture', 'camera');
    } else {
      input.setAttribute('data-capture', 'gallery');
    }
    return input;
  };

  return { camera: make('environment'), gallery: make(null) };
}

function releaseBitmap(bitmap) {
  if (bitmap && typeof bitmap.close === 'function') {
    try {
      bitmap.close();
    } catch {
      // A decoder that cannot close is not worth a failed upload.
    }
  }
}

function canvasToBlob(canvas, type, quality) {
  return new Promise((resolve) => {
    canvas.toBlob((blob) => resolve(blob ?? null), type, quality);
  });
}

function describeFailure(error) {
  if (error && typeof error.message === 'string' && error.message) return error.message;
  return String(error);
}

/**
 * prepareImage(source, {maxEdge, quality, createBitmap, createCanvas}) ->
 *   {blob, width, height, scale, resized, fallback, reason?}
 *
 * Under the cap: the original source is returned untouched (no re-encode, no
 * canvas). Over the cap: decoded EXIF-aware, drawn to a canvas at
 * chooseResize's scale, re-encoded as JPEG. Any error -> original bytes with
 * `fallback: true` and the decoded dimensions when they were known.
 */
export async function prepareImage(source, options = {}) {
  const maxEdge = options.maxEdge ?? DEFAULT_MAX_EDGE;
  const quality = options.quality ?? DEFAULT_QUALITY;
  const decode = options.createBitmap ?? globalThis.createImageBitmap?.bind(globalThis);
  const makeCanvas = options.createCanvas ?? (() => globalThis.document.createElement('canvas'));

  let bitmap = null;
  let decodedWidth = 0;
  let decodedHeight = 0;

  try {
    if (typeof decode !== 'function') throw new Error('createImageBitmap is unavailable');
    // `from-image` applies the EXIF orientation during decode, so a portrait
    // phone shot is not silently rotated when drawn to the canvas.
    bitmap = await decode(source, { imageOrientation: 'from-image' });
    decodedWidth = Number(bitmap && bitmap.width) || 0;
    decodedHeight = Number(bitmap && bitmap.height) || 0;
    if (!(decodedWidth > 0 && decodedHeight > 0)) throw new Error('decoded image has no pixels');

    const { scale } = chooseResize(decodedWidth, decodedHeight, maxEdge);
    if (scale >= 1) {
      releaseBitmap(bitmap);
      return {
        blob: source,
        width: decodedWidth,
        height: decodedHeight,
        scale: 1,
        resized: false,
        fallback: false,
      };
    }

    const width = Math.max(1, Math.round(decodedWidth * scale));
    const height = Math.max(1, Math.round(decodedHeight * scale));

    const canvas = makeCanvas();
    canvas.width = width;
    canvas.height = height;
    const context = canvas.getContext('2d');
    if (!context) throw new Error('canvas 2d context is unavailable');
    context.drawImage(bitmap, 0, 0, width, height);

    const blob = await canvasToBlob(canvas, 'image/jpeg', quality);
    if (!blob) throw new Error('canvas produced no bytes');

    releaseBitmap(bitmap);
    return { blob, width, height, scale, resized: true, fallback: false };
  } catch (error) {
    releaseBitmap(bitmap);
    return {
      blob: source,
      width: decodedWidth > 0 ? decodedWidth : null,
      height: decodedHeight > 0 ? decodedHeight : null,
      scale: 1,
      resized: false,
      fallback: true,
      reason: describeFailure(error),
    };
  }
}

/**
 * reconcileAdoption(store, {client_uuid, id, caption}) -> row | null
 *
 * The optimistic row is keyed `uuid:<client_uuid>`; the adopted row is keyed
 * `id:<id>` (lib/sync-merge.js's photoKey is the single source of that shape).
 * The row swap is atomic when the store offers `replacePhoto` (Task 5 binds
 * it to idb.js's `transact`, so delete+put commit in ONE transaction);
 * otherwise it is delete-then-put. The three read/write methods are REQUIRED —
 * a partial store once left TWO rows (get+put, no delete) or deleted a row and
 * wrote nothing, so a missing method now throws before anything is touched.
 *
 * Local blobs follow the row (full + thumb) so a preview does not vanish while
 * the server thumb is still downloading. A blob move that throws (quota, a
 * stale handle) is reported as `moveBlobFailed` — never a rejection after the
 * server 201.
 *
 * `store` is the thin IndexedDB seam: {getPhoto, putPhoto, deletePhoto,
 * replacePhoto?, moveBlob?} — Task 5 binds it to idb.js.
 */
const REQUIRED_STORE_METHODS = ['getPhoto', 'putPhoto', 'deletePhoto'];

export async function reconcileAdoption(store, adoption) {
  if (!store || !adoption) return null;
  for (const method of REQUIRED_STORE_METHODS) {
    if (typeof store[method] !== 'function') {
      throw new TypeError(`reconcileAdoption needs a store with ${method}()`);
    }
  }
  if (adoption.id === null || adoption.id === undefined || !adoption.client_uuid) return null;

  const optimisticKey = photoKey({ client_uuid: adoption.client_uuid });
  const serverKey = photoKey({ id: adoption.id });
  const existing = await store.getPhoto(optimisticKey);
  // Nothing optimistic to reconcile: the row will arrive as a server row at
  // the next sync (or is already keyed by id).
  if (!existing) return null;

  const row = {
    ...existing,
    id: adoption.id,
    key: serverKey,
    client_uuid: adoption.client_uuid,
    caption: adoption.caption ?? existing.caption ?? null,
    pending: false,
  };

  if (typeof store.replacePhoto === 'function') {
    await store.replacePhoto(optimisticKey, row);
  } else {
    await store.deletePhoto(optimisticKey);
    await store.putPhoto(row);
  }

  let moveBlobFailed = false;
  if (typeof store.moveBlob === 'function') {
    const [oldFull, oldThumb] = blobKeysForPhoto({ client_uuid: adoption.client_uuid });
    const [newFull, newThumb] = blobKeysForPhoto({ id: adoption.id });
    try {
      await store.moveBlob(oldFull, newFull);
      await store.moveBlob(oldThumb, newThumb);
    } catch {
      // The row is already adopted; a failed blob move must not reject the
      // caller after a successful 201 (the retry is an idempotent replay).
      moveBlobFailed = true;
    }
  }

  return { row, moveBlobFailed };
}

/**
 * uploadPhoto(transport, stopId, blob, caption, uuid, {now, store}) ->
 *   {action, message, code, quarantine, client_uuid, stop_id, photo,
 *    adoption, reconciled, paused, queue, attempts, nextAttemptAt}
 *
 * `transport(item)` is the injectable fetch-like seam and receives the queued
 * item ({kind:'photo', stop_id, client_uuid, caption, blob, attempts}); it
 * returns {status, body, headers} or throws. `action`/`message`/`quarantine`
 * are copied straight from Task 3's classification — this function only
 * attaches the adoption and the reconciliation.
 */
export async function uploadPhoto(transport, stopId, blob, caption, uuid, options = {}) {
  if (typeof transport !== 'function') throw new TypeError('uploadPhoto needs a transport function');
  const now = options.now ?? Date.now();

  const item = {
    kind: 'photo',
    stop_id: stopId,
    client_uuid: uuid,
    caption: caption ?? null,
    blob,
    attempts: 0,
  };

  // processQueue catches transport throws; capture the response anyway so the
  // verdict (and its exact message) can be read from the same classifier.
  let response = null;
  const capture = async (queued) => {
    try {
      response = await transport(queued);
    } catch (error) {
      response = { status: null, body: null, headers: {}, error };
      throw error;
    }
    return response;
  };

  const result = await processQueue([item], capture, { now });
  const verdict = classifyResult(
    response?.status ?? null,
    response?.body ?? null,
    response?.headers || {},
  );

  const base = {
    action: verdict.action,
    message: verdict.message,
    code: verdict.code ?? null,
    quarantine: verdict.quarantine === true,
    client_uuid: uuid,
    stop_id: stopId,
    photo: null,
    adoption: null,
    reconciled: false,
    moveBlobFailed: false,
    paused: false,
    queue: result.queue,
    attempts: undefined,
    nextAttemptAt: undefined,
  };

  if (result.completed.length > 0) {
    const adopted = result.adopted[0] ?? null;
    const photo = adopted ? { id: adopted.id, caption: adopted.caption } : null;
    let reconciled = false;
    let moveBlobFailed = false;
    if (adopted && options.store) {
      const outcome = await reconcileAdoption(options.store, adopted);
      reconciled = outcome !== null;
      moveBlobFailed = outcome?.moveBlobFailed === true;
    }
    return { ...base, photo, adoption: adopted, reconciled, moveBlobFailed };
  }

  if (result.paused) {
    return { ...base, paused: true };
  }

  if (result.dropped.length > 0) {
    const entry = result.dropped[0];
    return {
      ...base,
      message: entry.message,
      code: entry.code ?? null,
      quarantine: entry.quarantine === true,
    };
  }

  const retried = result.queue[0] ?? null;
  return {
    ...base,
    attempts: retried?.attempts,
    nextAttemptAt: retried?.nextAttemptAt,
  };
}

/**
 * syncPreviewUrls(controller, nextIds) -> {revoke, keep, create}
 *
 * Drives lib/urls.js's decision for blob previews: `controller.create(id)` /
 * `controller.revoke(id)` own URL.createObjectURL/revokeObjectURL, and
 * `controller.activeIds` is the previously rendered set. One URL per photo id,
 * revoked on screen change — never a per-render create that pins every blob in
 * memory for a shift.
 */
export function syncPreviewUrls(controller, nextIds = []) {
  const active = Array.isArray(controller?.activeIds) ? controller.activeIds : [];
  const plan = revocableUrls(active, nextIds);

  for (const id of plan.revoke) controller?.revoke?.(id);
  for (const id of plan.create) controller?.create?.(id);

  if (controller) controller.activeIds = [...plan.keep, ...plan.create];
  return plan;
}
