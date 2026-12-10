// revocableUrls — blob-URL lifecycle decisions (Task 3 / security #6).
//
// One object URL per photo id, created on render, revoked on screen change
// AND on tombstone removal. A per-render createObjectURL that never revokes
// pins every photo blob in memory for a whole shift; a URL that outlives its
// tombstone keeps a deleted image on screen. This module is PURE: it says
// what to revoke/keep/create; the renderer owns URL.createObjectURL.

/** revocableUrls(prevIds, nextIds) -> {revoke, keep, create} */
export function revocableUrls(prevIds = [], nextIds = []) {
  const prev = new Set(prevIds);
  const next = new Set(nextIds);

  return {
    revoke: prevIds.filter((id) => !next.has(id)),
    keep: nextIds.filter((id) => prev.has(id)),
    create: nextIds.filter((id) => !prev.has(id)),
  };
}
