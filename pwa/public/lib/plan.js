// planDownloads — what to fetch for offline use (Task 3).
//
// Every blob the snapshot implies: one map thumbnail per location and, per
// live photo, the full file and its thumbnail. Already-stored blobs are
// skipped. The download itself is deliberately separate and injectable: a 502
// `tile_fetch_failed` thumb is SKIPPED, never fatal (one bad OSM tile must not
// abort a route download at the yard), and a partial set is a first-class
// state — the UI must be able to say "incomplete — N of M" instead of
// presenting six of nine farms as the whole round.
//
// This module owns the download DECISION TABLE and nothing else owns a copy of
// it (Task 5 review, M2): `runDownloads` is the only place that decides what a
// 200 / 502 tile_fetch_failed / 401 / anything-else response means, and app.js
// supplies the transport + a store hook.

import { ACTIONS, classifyResult } from './queue.js';
import { isDeleted } from './sync-merge.js';

/** planDownloads(bundle, haveBlobIds) -> {urls, total, stored, missing} */
export function planDownloads(bundle = {}, haveBlobIds = []) {
  const have = new Set(haveBlobIds);
  const required = [];

  for (const location of bundle.locations || []) {
    required.push({
      blobId: `loc:${location.id}:thumb`,
      url: `/api/locations/${location.id}/map-thumb`,
      kind: 'map-thumb',
      location_id: location.id,
    });
  }

  for (const photo of (bundle.photos || []).filter((row) => !isDeleted(row))) {
    required.push({
      blobId: `photo:${photo.id}:full`,
      url: `/api/photos/${photo.id}`,
      kind: 'photo',
      photo_id: photo.id,
    });
    required.push({
      blobId: `photo:${photo.id}:thumb`,
      url: `/api/photos/${photo.id}/thumb`,
      kind: 'photo-thumb',
      photo_id: photo.id,
    });
  }

  const urls = required.filter((entry) => !have.has(entry.blobId));
  return {
    urls,
    total: required.length,
    stored: required.length - urls.length,
    missing: urls.length,
  };
}

/**
 * isQuotaError(error) — did storage reject the write because the device is
 * full? A download that keeps fetching into a full disk is a hang with extra
 * steps: the run must stop and say "stopped at N of M".
 */
export function isQuotaError(error) {
  return Boolean(error) && (
    error.name === 'QuotaExceededError'
    || error.name === 'NS_ERROR_DOM_QUOTA_REACHED'
    || /quota/i.test(String(error.message || ''))
  );
}

/**
 * runDownloads(plan, transport, {store, onEntry}) — fetch the plan's urls
 * through an injected transport. Never throws; collects `{stored, skipped,
 * failed, aborted, quotaError}` so a partial download can be reported honestly.
 *
 *   transport(url) -> {status, body?, headers?, response?}   (may throw)
 *   store(entry, result) -> persist a 200 body. A throw is one failed entry,
 *     unless it is a quota error — then the run ABORTS (`aborted: 'quota'`) so
 *     the UI reports where it stopped instead of grinding on.
 *   onEntry(entry, outcome) -> progress. `outcome.kind` is 'stored' |
 *     'skipped' | 'failed' | 'session' | 'quota'. A hook that throws is
 *     ignored: progress must never break a download.
 *
 * A 401 is the SESSION class (classifyResult): the run stops instead of
 * recording a pile of "failed" blobs that a re-login would have fetched.
 */
export async function runDownloads(plan, transport, options = {}) {
  const store = typeof options.store === 'function' ? options.store : null;
  const onEntry = typeof options.onEntry === 'function' ? options.onEntry : null;
  const notify = (entry, outcome) => {
    if (!onEntry) return;
    try {
      onEntry(entry, outcome);
    } catch {
      // A progress renderer that throws must not abort the download.
    }
  };

  const stored = [];
  const skipped = [];
  const failed = [];
  let aborted = null;
  let quotaError = null;

  for (const entry of plan.urls || []) {
    let response;
    try {
      response = await transport(entry.url);
    } catch (error) {
      const reason = error?.message || 'network error';
      failed.push({ blobId: entry.blobId, reason });
      notify(entry, { kind: 'failed', reason });
      continue;
    }

    const status = response?.status ?? 0;
    if (status === 200) {
      if (store) {
        try {
          await store(entry, response);
        } catch (error) {
          if (isQuotaError(error)) {
            aborted = 'quota';
            quotaError = error;
            notify(entry, { kind: 'quota', reason: 'out of space' });
            break;
          }
          const reason = error?.message || 'could not save';
          failed.push({ blobId: entry.blobId, reason });
          notify(entry, { kind: 'failed', reason });
          continue;
        }
      }
      stored.push(entry.blobId);
      notify(entry, { kind: 'stored' });
      continue;
    }

    if (status === 502 && response?.body?.error === 'tile_fetch_failed') {
      // Non-fatal: the server has no tile for this location right now.
      skipped.push({ blobId: entry.blobId, reason: 'tile_fetch_failed' });
      notify(entry, { kind: 'skipped', reason: 'tile_fetch_failed' });
      continue;
    }

    const verdict = classifyResult(status, response?.body ?? null, response?.headers || {});
    if (verdict.action === ACTIONS.SESSION) {
      aborted = 'session';
      notify(entry, { kind: 'session', reason: verdict.message });
      break;
    }

    const reason = response?.body?.error || `http ${status}`;
    failed.push({ blobId: entry.blobId, reason });
    notify(entry, { kind: 'failed', reason });
  }

  return { stored, skipped, failed, aborted, quotaError };
}

/** incompleteLabel(completed, total) -> "incomplete — N of M" | null */
export function incompleteLabel(completed, total) {
  if (!Number.isFinite(total) || completed >= total) return null;
  return `incomplete — ${completed} of ${total}`;
}
