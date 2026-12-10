// orderStops — the server's STOP_ORDER_SQL rule, re-derived on device (Task 3).
//
// `/api/sync` is `ORDER BY id`, not route order. Route order lives only in
// `route_full`'s `STOP_ORDER_SQL`:
//
//   ORDER BY CASE s.kind WHEN 'yard' THEN 0 WHEN 'delivery' THEN 2 ELSE 1 END,
//            s.seq ASC, s.id ASC
//
// The seed has two seq=0 rows (yard and delivery), so sorting on seq alone
// starts the round at the delivery plant. The kind rank comes first, then seq,
// then id — exactly the SQL.

const KIND_RANK = { yard: 0, pickup: 1, delivery: 2 };

/** Rank for a stop kind: yard 0, delivery 2, anything else (pickups) 1. */
export function kindRank(kind) {
  return Object.prototype.hasOwnProperty.call(KIND_RANK, kind) ? KIND_RANK[kind] : 1;
}

/** Return a new array in route order; never mutates the argument. */
export function orderStops(stops = []) {
  return [...stops].sort((a, b) => {
    const rank = kindRank(a.kind) - kindRank(b.kind);
    if (rank !== 0) return rank;
    if (a.seq !== b.seq) return a.seq - b.seq;
    return a.id - b.id;
  });
}
