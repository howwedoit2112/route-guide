// Task 3 — queue classification: the full status table, verbatim.
//
// The failures this guards are expensive ones: a 409 replay marked success
// silently discards a photo; a per-item quarantine on 401 drains the whole
// queue into "failed" when Derek's 30-day token expires mid-shift; a 405 on a
// stale app is retried forever against a server that will never accept it.

import test from 'node:test';
import assert from 'node:assert/strict';

import {
  classifyResult,
  nextAttemptAt,
  sanitizeQueue,
  processQueue,
  signOutConfirm,
  MAX_BACKOFF_MS,
} from '../public/lib/queue.js';

const NOW = 1_800_000_000_000;

function transportOf(responses) {
  const calls = [];
  const fn = async (item) => {
    calls.push(item);
    const next = responses.shift();
    if (next instanceof Error) throw next;
    return next;
  };
  return { fn, calls };
}

const photoItem = (uuid) => ({
  kind: 'photo',
  stop_id: 4,
  client_uuid: uuid,
  attempts: 0,
});

test('201 (new upload) is success', () => {
  const verdict = classifyResult(201, { photo: { id: 7 } });
  assert.equal(verdict.action, 'success');
  assert.equal(verdict.quarantine, undefined);
});

test('201 replay adopts the returned id + caption and reconciles by client_uuid', async () => {
  const item = photoItem('uuid-1');
  const transport = transportOf([
    {
      status: 201,
      body: { photo: { id: 7, caption: 'server caption', client_uuid: 'uuid-1', stop_id: 4 } },
    },
  ]);

  const result = await processQueue([item], transport.fn, { now: NOW });
  assert.equal(result.queue.length, 0);
  assert.equal(result.completed.length, 1);
  assert.deepEqual(result.adopted, [
    { client_uuid: 'uuid-1', id: 7, caption: 'server caption' },
  ]);
});

test('409 uuid_conflict quarantines and NEVER succeeds', async () => {
  const transport = transportOf([
    { status: 409, body: { error: 'uuid_conflict' } },
  ]);
  const result = await processQueue([photoItem('uuid-2')], transport.fn, { now: NOW });

  assert.equal(result.quarantined.length, 1);
  assert.match(result.quarantined[0].message, /another stop/);
  assert.equal(result.completed.length, 0);
  assert.equal(result.queue.length, 0);

  const verdict = classifyResult(409, { error: 'uuid_conflict' });
  assert.notEqual(verdict.action, 'success');
  assert.equal(verdict.quarantine, true);
});

test('401 pauses the WHOLE queue (not per-item quarantine)', async () => {
  const items = [photoItem('a'), photoItem('b'), photoItem('c')];
  const transport = transportOf([
    { status: 201, body: { photo: { id: 1, caption: null, client_uuid: 'a' } } },
    { status: 401, body: { detail: 'unauthorized' } },
    { status: 201, body: { photo: { id: 3, caption: null, client_uuid: 'c' } } },
  ]);

  const result = await processQueue(items, transport.fn, { now: NOW });
  assert.equal(result.paused, true);
  assert.equal(result.queue.length, 2, 'the 401 item and everything behind it stay queued');
  assert.equal(result.queue[0].client_uuid, 'b');
  assert.equal(result.completed.length, 1);
  assert.equal(transport.calls.length, 2, 'the queue stops at the 401');
  assert.equal(classifyResult(401, {}).action, 'session');
});

test('terminal classes carry their specific message and never retry', async (t) => {
  const cases = [
    [413, 'file_too_large', /too large/],
    [413, 'too_many_pixels', /too many pixels/],
    [415, 'not_an_image', /not an image/],
    [400, 'missing_fields', /missing required/],
    [404, 'not_found', /no longer exists/],
    [403, 'not_uploader', /not allowed/],
    [405, 'method_not_allowed', /out of date/],
  ];

  for (const [status, code, pattern] of cases) {
    await t.test(`${status} ${code}`, async () => {
      const transport = transportOf([{ status, body: { error: code } }]);
      const result = await processQueue([photoItem(`uuid-${status}`)], transport.fn, { now: NOW });
      assert.equal(result.queue.length, 0, 'a terminal result is not retried');
      assert.equal(result.dropped.length, 1);
      assert.match(result.dropped[0].message, pattern);
      assert.equal(result.completed.length, 0);
    });
  }
});

test('429 honours Retry-After (seconds -> ms)', async () => {
  const transport = transportOf([
    { status: 429, body: { error: 'throttled' }, headers: { 'retry-after': '3' } },
  ]);
  const result = await processQueue([photoItem('uuid-3')], transport.fn, { now: NOW });

  assert.equal(result.queue.length, 1);
  assert.equal(result.queue[0].attempts, 1);
  assert.equal(result.queue[0].nextAttemptAt, NOW + 3000);
  assert.equal(classifyResult(429, {}, { 'retry-after': '3' }).retryAfterMs, 3000);
});

test('5xx retries via nextAttemptAt (monotonic backoff)', async () => {
  const transport = transportOf([{ status: 503, body: { error: 'server' } }]);
  const result = await processQueue([photoItem('uuid-4')], transport.fn, { now: NOW });

  assert.equal(result.queue.length, 1);
  assert.equal(result.queue[0].attempts, 1);
  assert.equal(result.queue[0].nextAttemptAt, nextAttemptAt(1, NOW));
  assert.equal(nextAttemptAt(1, NOW) - NOW, 1000);
});

test('a network throw is a retry, not a terminal failure', async () => {
  const transport = transportOf([new Error('fetch failed')]);
  const result = await processQueue([photoItem('uuid-5')], transport.fn, { now: NOW });
  assert.equal(result.queue.length, 1);
  assert.equal(result.dropped.length, 0);
  assert.equal(result.queue[0].attempts, 1);
  assert.equal(classifyResult(null, null).action, 'retry');
});

test('nextAttemptAt is exponential and capped', () => {
  assert.equal(nextAttemptAt(1, 0), 1000);
  assert.equal(nextAttemptAt(2, 0), 2000);
  assert.equal(nextAttemptAt(3, 0), 4000);
  assert.equal(nextAttemptAt(99, 0), 300_000);
  // non-decreasing across attempts
  let prev = 0;
  for (let attempt = 1; attempt <= 12; attempt += 1) {
    const value = nextAttemptAt(attempt, 0);
    assert.ok(value >= prev, 'backoff must never go backwards');
    prev = value;
  }
});

test('sanitizeQueue drops torn and legacy records with a reason', () => {
  const records = [
    null,
    42,
    { kind: 'mystery' },
    { kind: 'edit' },
    { kind: 'edit', stop_id: 5, fields: {} },
    { kind: 'photo', stop_id: 5 },
    { kind: 'edit', stop_id: 5, fields: { notes: 'keep me' } },
    { kind: 'photo', stop_id: 4, client_uuid: 'keep-uuid' },
  ];

  const result = sanitizeQueue(records);
  assert.equal(result.kept.length, 2);
  assert.equal(result.dropped.length, 6);
  for (const entry of result.dropped) {
    assert.ok(typeof entry.reason === 'string' && entry.reason.length > 0);
  }
  assert.equal(result.kept[0].fields.notes, 'keep me');
  assert.equal(sanitizeQueue(null).kept.length, 0);
});

test('readyItems never attempts an item before its stored nextAttemptAt (survives restart)', async () => {
  const { readyItems } = await import('../public/lib/queue.js');
  const now = 1_800_000_000_000;
  const records = [
    { id: 'a', nextAttemptAt: now - 1 },
    { id: 'b', nextAttemptAt: now + 1 },
    { id: 'c' },
    { id: 'd', nextAttemptAt: String(now + 60_000) },
    { id: 'e', nextAttemptAt: 'not-a-time' },
  ];

  const ready = readyItems(records, now).map((item) => item.id);
  assert.deepEqual(ready, ['a', 'c', 'e']);
  assert.equal(records[1].nextAttemptAt, now + 1, 'the records are not mutated');
  assert.equal(readyItems(records, now + 1).map((item) => item.id).includes('b'), true);
  assert.deepEqual(readyItems(null), []);
});

// --- Task 6 STEP 0 (Task 5 review M3 + nit 1) ------------------------------

test('sign-out asks first when the queue is not empty (tested decision, not a string in the shell)', () => {
  assert.equal(signOutConfirm(0), null, 'an empty queue signs out without a prompt');
  assert.equal(signOutConfirm(null), null);
  assert.equal(signOutConfirm(undefined), null);
  assert.equal(signOutConfirm('nope'), null);

  const one = signOutConfirm(1);
  assert.match(one, /1 unsynced item\b/);
  assert.match(one, /discard/);

  const many = signOutConfirm(3);
  assert.match(many, /3 unsynced items/);
  assert.notEqual(one, many);
});

test('the retry cap is exported once, so the shell has no second 300_000 literal', () => {
  assert.equal(MAX_BACKOFF_MS, 300_000);
  assert.equal(nextAttemptAt(50, NOW), NOW + MAX_BACKOFF_MS, 'the ladder saturates at the cap');
});
