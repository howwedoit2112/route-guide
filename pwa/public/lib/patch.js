// patch.js — applying a PATCH result to local state (Task 3 minors #1/#2, C3).
//
// Task 3 classified `PATCH /api/stops/{id}` responses but applied nothing; the
// half that is easy to lose is 404 = "drop the edit AND the stop". C3 is
// stated once: tombstone (existence) beats a pending edit, so a 404 must never
// retry into a deleted row forever, and the stop it targeted must not keep
// rendering from the local copy.
//
// The verdict itself still comes from `classifyResult` (one status table);
// this module only adds the application half:
//   200        -> applied: take `updated_at`, clear the pending edit
//   401        -> paused: keep the edit for after re-login
//   404        -> dropped: clear the edit AND drop the stop
//   400/403/405 (and any other 4xx) -> terminal: clear the edit, keep the stop
//   429/5xx/network -> retry: keep the edit with the queue's next attempt time
//
// The PATCH response is a THIRD stop shape (9 keys, no `deleted`, no photos/
// location): only `updated_at` may be taken from it — never merged as a row.

import { classifyResult, nextAttemptAt } from './queue.js';

export const PATCH_OUTCOMES = Object.freeze({
  APPLIED: 'applied',
  TERMINAL: 'terminal',
  DROPPED: 'dropped',
  PAUSED: 'paused',
  RETRY: 'retry',
});

/**
 * applyPatchResult(status, body, {now, attempts}) -> {
 *   outcome, keepEdit, dropStop, updated_at, message, code, nextAttemptAt?}
 *
 * PURE. `status` is null/0/undefined for a network throw (caller passes null).
 */
export function applyPatchResult(status, body = null, options = {}) {
  const now = options.now ?? Date.now();
  const attempts = Math.max(0, Number(options.attempts) || 0);
  const verdict = classifyResult(status, body, options.headers || {});
  const code = verdict.code ?? null;

  if (verdict.action === 'success') {
    const stop = body && typeof body === 'object' ? body.stop : null;
    return {
      outcome: PATCH_OUTCOMES.APPLIED,
      keepEdit: false,
      dropStop: false,
      stop: stop ?? null,
      updated_at: stop && typeof stop.updated_at === 'string' ? stop.updated_at : null,
      message: verdict.message,
      code,
    };
  }

  if (verdict.action === 'session') {
    return {
      outcome: PATCH_OUTCOMES.PAUSED,
      keepEdit: true,
      dropStop: false,
      updated_at: null,
      message: verdict.message,
      code,
    };
  }

  if (verdict.action === 'retry') {
    return {
      outcome: PATCH_OUTCOMES.RETRY,
      keepEdit: true,
      dropStop: false,
      updated_at: null,
      message: verdict.message,
      code,
      attempts: attempts + 1,
      nextAttemptAt: verdict.retryAfterMs != null
        ? now + verdict.retryAfterMs
        : nextAttemptAt(attempts + 1, now),
    };
  }

  // Terminal. 404 is the special case C3 names: the target row is gone, so
  // the edit goes with it and the local stop is dropped instead of rendered.
  if (status === 404) {
    return {
      outcome: PATCH_OUTCOMES.DROPPED,
      keepEdit: false,
      dropStop: true,
      updated_at: null,
      message: 'this stop was removed',
      code: code ?? 'not_found',
    };
  }

  return {
    outcome: PATCH_OUTCOMES.TERMINAL,
    keepEdit: false,
    dropStop: false,
    updated_at: null,
    message: verdict.message,
    code,
  };
}
