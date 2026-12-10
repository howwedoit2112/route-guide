// Task 3 — revocableUrls: object-URL lifecycle.
//
// The failure this guards: a per-render createObjectURL with no revoke pins
// every photo blob in memory for a whole shift, and a tombstoned photo's URL
// keeps a deleted image alive on screen. The module decides what to revoke;
// creating URLs stays with the renderer (this stays pure and testable).

import test from 'node:test';
import assert from 'node:assert/strict';

import { revocableUrls } from '../public/lib/urls.js';

test('a screen change revokes only the ids that left', () => {
  const result = revocableUrls([1, 2, 3], [2, 3, 4]);
  assert.deepEqual(result.revoke, [1]);
  assert.deepEqual(result.keep, [2, 3]);
  assert.deepEqual(result.create, [4]);
});

test('a tombstone (id disappearing entirely) revokes it', () => {
  const result = revocableUrls([1, 2], []);
  assert.deepEqual(result.revoke, [1, 2]);
  assert.deepEqual(result.keep, []);
  assert.deepEqual(result.create, []);
});

test('a stable set is churn-free', () => {
  const result = revocableUrls([1, 2], [1, 2]);
  assert.deepEqual(result.revoke, []);
  assert.deepEqual(result.create, []);
});

test('first render creates everything and revokes nothing', () => {
  const result = revocableUrls([], [1, 2, 3]);
  assert.deepEqual(result.create, [1, 2, 3]);
  assert.deepEqual(result.revoke, []);
});
