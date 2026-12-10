// idb.js — THIN IndexedDB layer (Task 3, #4).
//
// open/upgrade + get/put/delete + transact(ops) + the schema constants.
// NO merge, queue, ordering, planning or UI logic lives here: every piece of
// logic that can lose data is a pure module under `lib/`, so `transact` is the
// ONLY thing that executes an operation list — and the list it executes is
// exactly what `mergeBundle` returned.
//
// Key paths: `photos` is keyed by its `key` (`id:<id>` or `uuid:<uuid>`), so an
// optimistic row keeps its identity until the server assigns an id; `blobs` is
// keyed by blob id (`loc:1:thumb`, `photo:4:full`, …).

export const DB_VERSION = 1;

export const STORE = Object.freeze({
  META: 'meta',
  ROUTES: 'routes',
  LOCATIONS: 'locations',
  STOPS: 'stops',
  PHOTOS: 'photos',
  BLOBS: 'blobs',
  QUEUE: 'queue',
});

export const KEY_PATH = Object.freeze({
  meta: 'key',
  routes: 'id',
  locations: 'id',
  stops: 'id',
  photos: 'key',
  blobs: 'blobId',
  queue: 'id',
});

const DB_NAME = 'route-guide';

/** Open (and upgrade) the database. Upgrade creates any missing store. */
export function openDb(factory = globalThis.indexedDB) {
  if (!factory) return Promise.reject(new Error('IndexedDB is not available'));
  return new Promise((resolve, reject) => {
    const request = factory.open(DB_NAME, DB_VERSION);
    request.onupgradeneeded = () => {
      const db = request.result;
      for (const name of Object.values(STORE)) {
        if (!db.objectStoreNames.contains(name)) {
          db.createObjectStore(name, { keyPath: KEY_PATH[name] });
        }
      }
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

function requestAsPromise(request) {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

export function getRecord(db, store, key) {
  return requestAsPromise(db.transaction([store], 'readonly').objectStore(store).get(key));
}

export function getAllRecords(db, store) {
  return requestAsPromise(db.transaction([store], 'readonly').objectStore(store).getAll());
}

export function putRecord(db, store, value) {
  return requestAsPromise(
    db.transaction([store], 'readwrite').objectStore(store).put(value),
  );
}

export function deleteRecord(db, store, key) {
  return requestAsPromise(
    db.transaction([store], 'readwrite').objectStore(store).delete(key),
  );
}

/**
 * transact(db, ops) — execute one mergeBundle op list in ONE readwrite
 * transaction. `ops` = {put:[{store,value}], del:[{store,key}], delBlobs:[…]}.
 * Resolves `{puts, dels, blobs}` when the transaction commits.
 */
export function transact(db, ops = {}) {
  const puts = Array.isArray(ops.put) ? ops.put : [];
  const dels = Array.isArray(ops.del) ? ops.del : [];
  const blobDels = Array.isArray(ops.delBlobs) ? ops.delBlobs : [];

  const stores = new Set(puts.map((op) => op.store).filter(Boolean));
  for (const op of dels) {
    if (op.store) stores.add(op.store);
  }
  if (blobDels.length > 0) stores.add(STORE.BLOBS);

  // An empty op list must not reach `db.transaction([], 'readwrite')` — a
  // real IndexedDB throws on an empty scope (the fake-db test cannot see it).
  // Merge always emits at least `me`, so this is only the latent edge.
  if (puts.length === 0 && dels.length === 0 && blobDels.length === 0) {
    return Promise.resolve({ puts: 0, dels: 0, blobs: 0 });
  }
  if (stores.size === 0) {
    return Promise.reject(new TypeError('transact operations name no store'));
  }

  return new Promise((resolve, reject) => {
    const tx = db.transaction([...stores], 'readwrite');
    tx.oncomplete = () => resolve({ puts: puts.length, dels: dels.length, blobs: blobDels.length });
    tx.onerror = () => reject(tx.error || new Error('transaction failed'));
    tx.onabort = () => reject(tx.error || new Error('transaction aborted'));

    for (const op of puts) tx.objectStore(op.store).put(op.value);
    for (const op of dels) tx.objectStore(op.store).delete(op.key);
    for (const blobId of blobDels) tx.objectStore(STORE.BLOBS).delete(blobId);
  });
}
