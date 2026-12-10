// queue.js — status classification, backoff, and queue hygiene (Task 3).
//
// The status -> action table is LOCKED (plan I1/#2, verified against
// `server/app/main.py` + `photos.py`):
//
//   201 (new OR replay — a matching-uuid replay IS a 201, never a 409)
//        -> success; adopt the returned photo id + caption, reconcile the
//           optimistic row by client_uuid
//   409 uuid_conflict (cross-stop/uploader — the only 409 that exists)
//        -> quarantine, "photo belongs to another stop"; NEVER success
//   401  -> session: pause the ENTIRE queue + re-login prompt. Per-item
//           quarantine here would silently drain the queue into "failed"
//           when a 30-day token expires offline.
//   413/415/400/404/403/405 -> terminal, specific message, never retry
//   429  -> retry, honour Retry-After
//   5xx / network throw -> retry via nextAttemptAt (monotonic backoff)
//
// Both error envelopes are read (I5): `{"error": code}` from the server's
// `_error` helper and `{"detail": …}` from FastAPI's HTTPException.

export const ACTIONS = Object.freeze({
  SUCCESS: 'success',
  RETRY: 'retry',
  TERMINAL: 'terminal',
  SESSION: 'session',
});

/** Retry cap shared with the shell (app.js) — one number, not two. */
export const MAX_BACKOFF_MS = 300_000;
const BASE_BACKOFF_MS = 1_000;

function headerValue(headers, name) {
  if (!headers) return undefined;
  const wanted = name.toLowerCase();
  for (const [key, value] of Object.entries(headers)) {
    if (String(key).toLowerCase() === wanted) return value;
  }
  return undefined;
}

function errorCode(body) {
  if (!body || typeof body !== 'object') return null;
  if (typeof body.error === 'string') return body.error;
  if (typeof body.detail === 'string') return body.detail;
  return null;
}

/**
 * classifyResult(status, body, headers) -> {action, message, code?,
 *   retryAfterMs?, quarantine?}
 *
 * PURE. `status` is null/0/undefined for a network throw (caller passes null).
 */
export function classifyResult(status, body = null, headers = {}) {
  const code = errorCode(body);

  if (status === null || status === undefined || status === 0) {
    return { action: ACTIONS.RETRY, message: 'network unavailable — will retry', code };
  }

  if (status >= 200 && status < 300) {
    return { action: ACTIONS.SUCCESS, message: 'saved', code };
  }

  if (status === 401) {
    return { action: ACTIONS.SESSION, message: 'session expired — sign in again', code };
  }

  if (status === 409) {
    // Only uuid_conflict exists; a foreign photo must never be marked success.
    return {
      action: ACTIONS.TERMINAL,
      quarantine: true,
      message: 'photo belongs to another stop',
      code,
    };
  }

  if (status === 429) {
    const retryAfter = Number(headerValue(headers, 'retry-after'));
    return {
      action: ACTIONS.RETRY,
      message: 'throttled — retrying',
      code,
      retryAfterMs: Number.isFinite(retryAfter) && retryAfter > 0 ? retryAfter * 1000 : undefined,
    };
  }

  if (status >= 500) {
    return { action: ACTIONS.RETRY, message: 'server error — will retry', code };
  }

  if (status === 413) {
    return {
      action: ACTIONS.TERMINAL,
      message: code === 'too_many_pixels' ? 'photo has too many pixels' : 'photo is too large',
      code,
    };
  }

  if (status === 415) {
    return { action: ACTIONS.TERMINAL, message: 'file is not an image', code };
  }

  if (status === 400) {
    return {
      action: ACTIONS.TERMINAL,
      message: code === 'missing_fields'
        ? 'photo upload is missing required fields'
        : `server rejected the request: ${code ?? 'bad request'}`,
      code,
    };
  }

  if (status === 404) {
    return { action: ACTIONS.TERMINAL, message: 'stop or photo no longer exists', code };
  }

  if (status === 403) {
    return {
      action: ACTIONS.TERMINAL,
      message: code === 'not_uploader' ? 'not allowed to change this photo' : 'not allowed',
      code,
    };
  }

  if (status === 405) {
    // Stale client endpoint: retrying looks like a wrong verb forever.
    return {
      action: ACTIONS.TERMINAL,
      message: 'the app is out of date — the server rejected this request',
      code,
    };
  }

  // Any other 4xx is still a client error: retrying cannot fix it.
  return { action: ACTIONS.TERMINAL, message: `server rejected the request (${status})`, code };
}

/**
 * nextAttemptAt(attempts, now, {baseMs, maxMs}) — monotonic exponential
 * backoff in epoch ms. Deterministic (no jitter) so tests pin the contract;
 * the queue survives restarts, so a jitterless schedule is still spread by
 * the device clocks the uploads were queued on.
 */
export function nextAttemptAt(attempts, now = Date.now(), options = {}) {
  const base = options.baseMs ?? BASE_BACKOFF_MS;
  const cap = options.maxMs ?? MAX_BACKOFF_MS;
  const count = Math.max(1, Number(attempts) || 1);
  return now + Math.min(base * 2 ** (count - 1), cap);
}

/**
 * sanitizeQueue(records) -> {kept, dropped:[{record, reason}]}
 *
 * A torn or legacy queue record (crash mid-write, a schema from an older
 * build) is dropped with a reason on load — never a crash that loses the
 * whole queue.
 */
export function sanitizeQueue(records) {
  if (!Array.isArray(records)) {
    return {
      kept: [],
      dropped: records == null ? [] : [{ record: records, reason: 'queue is not a list' }],
    };
  }

  const kept = [];
  const dropped = [];
  for (const record of records) {
    if (!record || typeof record !== 'object' || Array.isArray(record)) {
      dropped.push({ record, reason: 'torn record' });
      continue;
    }

    if (record.kind === 'edit') {
      if (!Number.isInteger(record.stop_id)) {
        dropped.push({ record, reason: 'edit record without a stop_id' });
        continue;
      }
      if (
        !record.fields
        || typeof record.fields !== 'object'
        || Array.isArray(record.fields)
        || Object.keys(record.fields).length === 0
      ) {
        dropped.push({ record, reason: 'edit record without fields' });
        continue;
      }
      kept.push(record);
      continue;
    }

    if (record.kind === 'photo') {
      if (!Number.isInteger(record.stop_id)) {
        dropped.push({ record, reason: 'photo record without a stop_id' });
        continue;
      }
      if (typeof record.client_uuid !== 'string' || !record.client_uuid) {
        dropped.push({ record, reason: 'photo record without a client_uuid' });
        continue;
      }
      kept.push(record);
      continue;
    }

    dropped.push({ record, reason: `unknown queue kind ${String(record.kind)}` });
  }

  return { kept, dropped };
}

/**
 * readyItems(queue, now) -> items not in backoff.
 *
 * Scheduling is the caller's job (Task 3 minor #4): a stored `nextAttemptAt`
 * in the future must never be retried early, even across an app restart. An
 * absent/NaN time is ready; the function never mutates the records.
 */
export function readyItems(queue = [], now = Date.now()) {
  if (!Array.isArray(queue)) return [];
  return queue.filter((item) => {
    if (!item || typeof item !== 'object') return false;
    const at = Number(item.nextAttemptAt);
    return !Number.isFinite(at) || at <= now;
  });
}

/**
 * signOutConfirm(pending) -> message | null
 *
 * Sign-out clears EVERY local row (the shared-tablet threat, M8), so one tap
 * must not silently discard queued edits/photos. This is the tested decision
 * (Task 5 review, M3); the shell only supplies `window.confirm`.
 */
export function signOutConfirm(pending) {
  const count = Number(pending);
  if (!Number.isFinite(count) || count <= 0) return null;
  return `Sign out and discard ${count} unsynced item${count === 1 ? '' : 's'}? They are only on this device.`;
}

/**
 * processQueue(queue, transport, {now}) — run the queue in order.
 *
 * `transport(item)` is the injectable fetch-like seam (tests never leave the
 * process); it returns `{status, body, headers?}` or throws. Results:
 *   {queue: remaining, completed, adopted, quarantined, dropped, paused}
 * `adopted` entries are `{client_uuid, id, caption}` — the caller reconciles
 * its optimistic photo row by uuid (Task 4's uploadPhoto).
 */
export async function processQueue(queue = [], transport, options = {}) {
  if (typeof transport !== 'function') throw new TypeError('processQueue needs a transport function');
  const now = options.now ?? Date.now();

  const remaining = [];
  const completed = [];
  const adopted = [];
  const quarantined = [];
  const dropped = [];
  let paused = false;

  for (let index = 0; index < queue.length; index += 1) {
    const item = queue[index];
    let response;
    try {
      response = await transport(item);
    } catch (error) {
      response = { status: null, body: null, headers: {}, error };
    }

    const verdict = classifyResult(
      response?.status ?? null,
      response?.body ?? null,
      response?.headers || {},
    );

    if (verdict.action === ACTIONS.SUCCESS) {
      completed.push({ item, result: response });
      const photo = response?.body?.photo;
      if (item.kind === 'photo' && item.client_uuid && photo) {
        adopted.push({
          client_uuid: item.client_uuid,
          id: photo.id,
          caption: photo.caption ?? null,
        });
      }
      continue;
    }

    if (verdict.action === ACTIONS.SESSION) {
      // Pause the whole queue: this item and everything behind it stay put.
      paused = true;
      remaining.push(item, ...queue.slice(index + 1));
      break;
    }

    if (verdict.action === ACTIONS.RETRY) {
      const attempts = (item.attempts || 0) + 1;
      const nextAt = verdict.retryAfterMs != null
        ? now + verdict.retryAfterMs
        : nextAttemptAt(attempts, now);
      remaining.push({ ...item, attempts, nextAttemptAt: nextAt });
      continue;
    }

    const entry = {
      item,
      message: verdict.message,
      code: verdict.code ?? null,
      quarantine: verdict.quarantine === true,
    };
    dropped.push(entry);
    if (entry.quarantine) quarantined.push(entry);
  }

  return { queue: remaining, completed, adopted, quarantined, dropped, paused };
}
