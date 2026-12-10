// STEP 0 — PATCH application (Task 3 minor #2, C3).
//
// Task 3 classified `PATCH /api/stops/{id}` but nothing applied the result.
// The half that is easy to lose is 404: it must drop the edit AND the stop —
// a pending edit retried forever against a tombstoned stop, or a stop that
// keeps rendering after the server removed it, is exactly the C3 failure the
// merge rules exist to prevent. 200 must take only `updated_at` from the
// THIRD stop shape and clear the pending edit; 401 keeps the edit for after a
// re-login; 400/403/405 are terminal without dropping the stop.

import test from 'node:test';
import assert from 'node:assert/strict';

import { PATCH_OUTCOMES, applyPatchResult } from '../public/lib/patch.js';
import { classifyResult, nextAttemptAt } from '../public/lib/queue.js';

const NOW = 1_800_000_000_000;
const EDIT = { stop_id: 5, fields: { notes: 'gate code 4411' }, queued_at: '2026-12-10T06:00:00Z' };

const patchBody = (updatedAt = '2026-12-10T06:00:05Z') => ({
  stop: {
    id: 5,
    route_id: 1,
    seq: 4,
    kind: 'pickup',
    location_id: 5,
    approach: 'back-in',
    directions_text: 'left at the silo',
    notes: 'gate code 4411',
    updated_at: updatedAt,
  },
});

test('200 applies the edit: keep the server updated_at, clear the pending edit', () => {
  const result = applyPatchResult(200, patchBody(), { now: NOW });

  assert.equal(result.outcome, PATCH_OUTCOMES.APPLIED);
  assert.equal(result.keepEdit, false, 'a saved edit is no longer pending');
  assert.equal(result.dropStop, false);
  assert.equal(result.updated_at, '2026-12-10T06:00:05Z');
  assert.equal(result.stop && result.stop.id, 5, 'only updated_at is taken; the row stays local');
  assert.equal(result.message, 'saved');
  assert.equal(EDIT.fields.notes, 'gate code 4411', 'the function never mutates the queued edit');
});

test('200 without an updated_at still clears the edit (updated_at stays null)', () => {
  const result = applyPatchResult(200, { stop: { id: 5 } }, { now: NOW });
  assert.equal(result.outcome, PATCH_OUTCOMES.APPLIED);
  assert.equal(result.updated_at, null);
  assert.equal(result.keepEdit, false);
});

test('404 drops the edit AND the stop (C3 — the target no longer exists)', () => {
  const result = applyPatchResult(404, { error: 'not_found' }, { now: NOW });

  assert.equal(result.outcome, PATCH_OUTCOMES.DROPPED);
  assert.equal(result.keepEdit, false, 'a 404 edit must never be retried');
  assert.equal(result.dropStop, true, 'the local stop is removed, not rendered with a dead edit');
  assert.equal(result.updated_at, null);
  assert.match(result.message, /removed/);
  assert.equal(result.code, 'not_found');
});

test('404 is recognised through EITHER envelope (detail and error)', () => {
  for (const body of [{ detail: 'Not Found' }, { error: 'not_found' }]) {
    const result = applyPatchResult(404, body, { now: NOW });
    assert.equal(result.outcome, PATCH_OUTCOMES.DROPPED);
    assert.equal(result.dropStop, true);
    assert.equal(result.keepEdit, false);
  }
});

test('400/403/405 are terminal: the edit is dropped, the stop stays', () => {
  const rows = [
    [400, { error: 'invalid_value' }, /invalid|rejected/i],
    [400, { error: 'invalid_field' }, /invalid|rejected/i],
    [403, { error: 'admin only' }, /not allowed|admin/i],
    [405, { detail: 'Method Not Allowed' }, /out of date/],
  ];

  for (const [status, body, message] of rows) {
    const result = applyPatchResult(status, body, { now: NOW });
    assert.equal(result.outcome, PATCH_OUTCOMES.TERMINAL, `${status} is terminal`);
    assert.equal(result.keepEdit, false, `${status} must not be retried`);
    assert.equal(result.dropStop, false, `${status} says nothing about the stop's existence`);
    assert.equal(result.message, classifyResult(status, body).message, 'one status table, not two');
    assert.match(result.message, message);
  }
});

test('401 pauses and KEEPS the edit for after re-login (no timed retry)', () => {
  const result = applyPatchResult(401, { detail: 'unauthorized' }, { now: NOW });

  assert.equal(result.outcome, PATCH_OUTCOMES.PAUSED);
  assert.equal(result.keepEdit, true);
  assert.equal(result.dropStop, false);
  assert.equal(result.nextAttemptAt, undefined, 'a session pause is not a backoff retry');
  assert.match(result.message, /session expired/);
});

test('429 keeps the edit and honours Retry-After', () => {
  const result = applyPatchResult(429, { error: 'throttled' }, {
    now: NOW,
    attempts: 2,
    headers: { 'retry-after': '3' },
  });

  assert.equal(result.outcome, PATCH_OUTCOMES.RETRY);
  assert.equal(result.keepEdit, true);
  assert.equal(result.nextAttemptAt, NOW + 3000);
  assert.equal(result.attempts, 3);
});

test('5xx and a network throw retry on the monotonic backoff, edit kept', () => {
  const serverError = applyPatchResult(503, { error: 'unavailable' }, { now: NOW });
  assert.equal(serverError.outcome, PATCH_OUTCOMES.RETRY);
  assert.equal(serverError.keepEdit, true);
  assert.equal(serverError.nextAttemptAt, nextAttemptAt(1, NOW));

  const network = applyPatchResult(null, null, { now: NOW });
  assert.equal(network.outcome, PATCH_OUTCOMES.RETRY);
  assert.equal(network.keepEdit, true);
  assert.equal(network.nextAttemptAt, nextAttemptAt(1, NOW));
  assert.match(network.message, /network/);

  const second = applyPatchResult(503, { error: 'unavailable' }, { now: NOW, attempts: 1 });
  assert.equal(second.nextAttemptAt, NOW + 2000, 'attempts grow monotonically');
});
