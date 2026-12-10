// planDownloads — what to fetch for offline use (Task 3).
//
// Every blob the snapshot implies: one map thumbnail per location and, per
// live photo, the full file and its thumbnail. Already-stored blobs are
// skipped. The download itself is deliberately separate and injectable: a 502
// `tile_fetch_failed` thumb is SKIPPED, never fatal (one bad OSM tile must not
// abort a route download at the yard), and a partial set is a first-class
// state — the UI must be able to say "incomplete — N of M" instead of
// presenting six of nine farms as the whole round.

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

  for (const photo of (bundle.photos || []).filter((row) => row.deleted !== 1)) {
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
 * runDownloads(plan, transport) — fetch the plan's urls through an injected
 * transport. Never throws; collects `{stored, skipped, failed}` so a partial
 * download can be reported honestly.
 */
export async function runDownloads(plan, transport) {
  const stored = [];
  const skipped = [];
  const failed = [];

  for (const entry of plan.urls || []) {
    let response;
    try {
      response = await transport(entry.url);
    } catch (error) {
      failed.push({ blobId: entry.blobId, reason: error?.message || 'network error' });
      continue;
    }

    const status = response?.status ?? 0;
    if (status === 200) {
      stored.push(entry.blobId);
    } else if (status === 502 && response?.body?.error === 'tile_fetch_failed') {
      // Non-fatal: the server has no tile for this location right now.
      skipped.push({ blobId: entry.blobId, reason: 'tile_fetch_failed' });
    } else {
      failed.push({
        blobId: entry.blobId,
        reason: response?.body?.error || `http ${status}`,
      });
    }
  }

  return { stored, skipped, failed };
}

/** incompleteLabel(completed, total) -> "incomplete — N of M" | null */
export function incompleteLabel(completed, total) {
  if (!Number.isFinite(total) || completed >= total) return null;
  return `incomplete — ${completed} of ${total}`;
}
