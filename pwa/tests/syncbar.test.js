// Task 3 — syncBarState: the reducer behind "a dead radio never produces a
// spinner", plus the persisted-status wording I6.3 requires.
//
// The failure this guards: `sync-start` flipping the bar to "syncing" while the
// device is offline, so a driver at a farm gate watches a spinner forever; and
// the persistence status silently disappearing (the only signal that this
// tablet may evict the downloaded route).

import test from 'node:test';
import assert from 'node:assert/strict';

import {
  syncBarState,
  persistenceLabel,
  SYNCBAR_INITIAL,
} from '../public/lib/syncbar.js';

test('initial state is idle with no last-sync claim', () => {
  assert.equal(SYNCBAR_INITIAL.phase, 'idle');
  assert.equal(SYNCBAR_INITIAL.lastSyncAt, null);
  assert.equal(SYNCBAR_INITIAL.pending, 0);
});

test('offline wins over a sync start — no spinner on a dead radio', () => {
  const offline = syncBarState(SYNCBAR_INITIAL, { type: 'offline' });
  assert.equal(offline.phase, 'offline');

  const start = syncBarState(offline, { type: 'sync-start' });
  assert.equal(start.phase, 'offline');
  assert.equal(start.syncing, false);
});

test('online + sync-start + sync-ok walks idle -> syncing -> idle', () => {
  const online = syncBarState(syncBarState(SYNCBAR_INITIAL, { type: 'offline' }), {
    type: 'online',
  });
  assert.equal(online.phase, 'idle');

  const syncing = syncBarState(online, { type: 'sync-start' });
  assert.equal(syncing.phase, 'syncing');
  assert.equal(syncing.syncing, true);

  const done = syncBarState(syncing, { type: 'sync-ok', at: '2026-12-10T06:00:00Z' });
  assert.equal(done.phase, 'idle');
  assert.equal(done.syncing, false);
  assert.equal(done.lastSyncAt, '2026-12-10T06:00:00Z');
});

test('failure and paused states are distinct from error', () => {
  const failed = syncBarState(SYNCBAR_INITIAL, { type: 'sync-fail', message: 'server ok?' });
  assert.equal(failed.phase, 'error');
  assert.equal(failed.message, 'server ok?');

  const paused = syncBarState(failed, { type: 'pause', message: 'sign in again' });
  assert.equal(paused.phase, 'paused');
  assert.equal(paused.syncing, false);

  assert.equal(syncBarState(paused, { type: 'resume' }).phase, 'idle');
});

test('pending count rides along without changing the phase', () => {
  const state = syncBarState(SYNCBAR_INITIAL, { type: 'pending', count: 3 });
  assert.equal(state.pending, 3);
  assert.equal(state.phase, 'idle');
});

test('persisted status always carries the exact I6.3 wording', () => {
  assert.equal(persistenceLabel(true), 'saved on device');
  assert.equal(persistenceLabel(false), 'may be cleared');
  assert.equal(persistenceLabel(null), 'may be cleared');

  const saved = syncBarState(SYNCBAR_INITIAL, { type: 'persisted', value: true });
  assert.equal(saved.persistence, 'saved on device');
  const evictable = syncBarState(saved, { type: 'persisted', value: false });
  assert.equal(evictable.persistence, 'may be cleared');
});
