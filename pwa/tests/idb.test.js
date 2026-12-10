// Task 3 — idb.js is THIN: schema constants + the one op executor.
//
// The failure this guards: logic creeping back into the IndexedDB layer, where
// it cannot be tested without a browser. `transact` executes the op list
// `mergeBundle` produced and nothing else; the fake `db` here proves the
// mapping (puts/dels/blobs) and that a failed transaction rejects.

import test from 'node:test';
import assert from 'node:assert/strict';

import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  DB_VERSION,
  STORE,
  transact,
} from '../public/idb.js';
import { mergeBundle } from '../public/lib/sync-merge.js';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const bundle = JSON.parse(
  readFileSync(path.join(HERE, 'fixtures', 'sync-601-13.json'), 'utf8'),
);

test('schema contract: version 1 and the six store names', () => {
  assert.equal(DB_VERSION, 1);
  assert.deepEqual(Object.values(STORE).sort(), [
    'blobs',
    'locations',
    'meta',
    'photos',
    'queue',
    'routes',
    'stops',
  ]);
});

test('mergeBundle only writes to stores idb.js declares', () => {
  const ops = mergeBundle(
    { me: null, routes: [], locations: [], stops: [], photos: [] },
    bundle,
    [],
  );
  const declared = new Set(Object.values(STORE));
  for (const op of ops.put) assert.ok(declared.has(op.store), `unknown store ${op.store}`);
  for (const op of ops.del) assert.ok(declared.has(op.store), `unknown store ${op.store}`);
});

function fakeDb(calls) {
  const tx = {
    oncomplete: null,
    onerror: null,
    onabort: null,
    error: new Error('boom'),
    objectStore(name) {
      return {
        put(value) {
          calls.push(['put', name, value]);
        },
        delete(key) {
          calls.push(['delete', name, key]);
        },
      };
    },
  };
  return {
    tx,
    db: {
      transaction(names, mode) {
        calls.push(['tx', names, mode]);
        return tx;
      },
    },
  };
}

test('transact runs puts, dels and blob drops in ONE readwrite transaction', async () => {
  const calls = [];
  const { db, tx } = fakeDb(calls);
  const promise = transact(db, {
    put: [{ store: STORE.STOPS, value: { id: 1 } }],
    del: [{ store: STORE.STOPS, key: 2 }],
    delBlobs: ['photo:3:full'],
  });
  tx.oncomplete();
  const summary = await promise;

  assert.deepEqual(calls[0], ['tx', ['stops', 'blobs'], 'readwrite']);
  assert.deepEqual(calls[1], ['put', 'stops', { id: 1 }]);
  assert.deepEqual(calls[2], ['delete', 'stops', 2]);
  assert.deepEqual(calls[3], ['delete', 'blobs', 'photo:3:full']);
  assert.deepEqual(summary, { puts: 1, dels: 1, blobs: 1 });
});

test('an empty op list resolves without opening a transaction (real IDB throws on an empty scope)', async () => {
  const calls = [];
  const { db } = fakeDb(calls);
  const summary = await transact(db, {});
  assert.deepEqual(calls, [], 'db.transaction must never be called with an empty store list');
  assert.deepEqual(summary, { puts: 0, dels: 0, blobs: 0 });

  const alsoEmpty = await transact(db, { put: [], del: [], delBlobs: [] });
  assert.deepEqual(calls, []);
  assert.deepEqual(alsoEmpty, { puts: 0, dels: 0, blobs: 0 });
});

test('a failed transaction rejects instead of pretending success', async () => {
  const calls = [];
  const { db, tx } = fakeDb(calls);
  const promise = transact(db, { put: [{ store: STORE.STOPS, value: { id: 3 } }] });
  tx.onerror();
  await assert.rejects(promise, /boom/);
});

test('getAllRecords reads every row of one store in a readonly transaction', async () => {
  const { getAllRecords } = await import('../public/idb.js');
  const calls = [];
  const rows = [{ id: 1 }, { id: 2 }];
  const request = {};
  const db = {
    transaction(names, mode) {
      calls.push([names, mode]);
      return {
        objectStore(name) {
          return {
            getAll() {
              calls.push(['getAll', name]);
              queueMicrotask(() => request.onsuccess && request.onsuccess());
              return request;
            },
          };
        },
      };
    },
  };
  Object.defineProperty(request, 'result', { value: rows });

  const result = await getAllRecords(db, STORE.STOPS);
  assert.deepEqual(result, rows);
  assert.deepEqual(calls, [[['stops'], 'readonly'], ['getAll', 'stops']]);
});
