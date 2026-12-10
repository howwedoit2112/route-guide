// Task 3 — orderStops: the server's STOP_ORDER_SQL rule, re-derived on device.
//
// `/api/sync` is ORDER BY id, not route order. The seed's two seq=0 rows (yard
// and delivery) make a naive `sort((a,b) => a.seq - b.seq)` put the delivery
// plant first — the whole round reads backwards and a driver starts at the
// destination. The kind CASE is the fix, and the fixture is the proof.

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { orderStops, kindRank } from '../public/lib/order.js';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const bundle = JSON.parse(
  readFileSync(path.join(HERE, 'fixtures', 'sync-601-13.json'), 'utf8'),
);

test('on the recorded fixture the yard is first and the delivery plant last', () => {
  // sync order is id order; deliver it shuffled so the test cannot pass by luck.
  const shuffled = [...bundle.stops].reverse();
  const ordered = orderStops(shuffled);

  assert.equal(ordered.length, 9);
  assert.equal(ordered[0].kind, 'yard');
  assert.equal(ordered[0].id, 1);
  assert.equal(ordered.at(-1).kind, 'delivery');
  assert.equal(ordered.at(-1).id, 9);
  assert.deepEqual(
    ordered.map((stop) => stop.id),
    [1, 2, 3, 4, 5, 6, 7, 8, 9],
  );
});

test('two seq=0 rows do not put the plant before the pickups', () => {
  // The exact I2 trap: seq alone sorts [yard(0,id1), delivery(0,id9), pickups(1..)].
  const stops = [
    { id: 9, kind: 'delivery', seq: 0 },
    { id: 1, kind: 'yard', seq: 0 },
    { id: 4, kind: 'pickup', seq: 3 },
    { id: 2, kind: 'pickup', seq: 1 },
    { id: 3, kind: 'pickup', seq: 1 },
  ];
  assert.deepEqual(
    orderStops(stops).map((stop) => stop.id),
    [1, 2, 3, 4, 9],
  );
  assert.equal(kindRank('yard'), 0);
  assert.equal(kindRank('pickup'), 1);
  assert.equal(kindRank('delivery'), 2);
  assert.equal(kindRank('unknown'), 1);
});

test('orderStops does not mutate its input', () => {
  const input = [...bundle.stops].reverse();
  const snapshot = input.map((stop) => stop.id);
  orderStops(input);
  assert.deepEqual(input.map((stop) => stop.id), snapshot);
});
