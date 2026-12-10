// syncBarState — the sync-bar reducer (Task 3).
//
// "A dead radio must never produce a spinner" is a property, not a vibe: a
// `sync-start` while offline leaves the bar offline and non-spinning. The
// reducer also owns the persistence wording I6.3 requires, because a tablet
// that may evict the downloaded route is the one thing the driver must see.

export const SYNCBAR_INITIAL = Object.freeze({
  phase: 'idle', // idle | syncing | offline | error | paused
  syncing: false,
  pending: 0,
  persisted: null,
  persistence: 'may be cleared',
  lastSyncAt: null,
  message: null,
});

/** `persisted` -> the exact strings the UI shows. */
export function persistenceLabel(persisted) {
  return persisted === true ? 'saved on device' : 'may be cleared';
}

/**
 * Pure reducer: (state, event) -> state.
 * Events: online · offline · sync-start · sync-ok{at} · sync-fail{message} ·
 *         pause{message} · resume · pending{count} · persisted{value}
 */
export function syncBarState(prev = SYNCBAR_INITIAL, event = {}) {
  const state = { ...SYNCBAR_INITIAL, ...prev };

  switch (event.type) {
    case 'offline':
      state.phase = 'offline';
      state.syncing = false;
      state.message = 'offline';
      break;
    case 'online':
      if (state.phase === 'offline') {
        state.phase = 'idle';
        state.message = null;
      }
      break;
    case 'sync-start':
      // Offline wins: retrying into a dead radio would show a spinner forever.
      if (state.phase === 'offline') {
        state.syncing = false;
      } else {
        state.phase = 'syncing';
        state.syncing = true;
        state.message = null;
      }
      break;
    case 'sync-ok':
      state.phase = 'idle';
      state.syncing = false;
      state.lastSyncAt = event.at ?? state.lastSyncAt;
      state.message = null;
      break;
    case 'sync-fail':
      state.phase = 'error';
      state.syncing = false;
      state.message = event.message || 'sync failed';
      break;
    case 'pause':
      state.phase = 'paused';
      state.syncing = false;
      state.message = event.message || 'paused';
      break;
    case 'resume':
      if (state.phase === 'paused') {
        state.phase = 'idle';
        state.message = null;
      }
      break;
    case 'pending':
      state.pending = Number.isFinite(event.count) ? event.count : state.pending;
      break;
    case 'persisted':
      state.persisted = event.value === true;
      state.persistence = persistenceLabel(event.value === true);
      break;
    default:
      break;
  }

  return state;
}
