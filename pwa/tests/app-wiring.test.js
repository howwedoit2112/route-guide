// Task 6 STEP 0 — app.js is GLUE: it may not keep a second copy of a decision
// a tested lib module already owns (Task 5 review M1/M2/M3/M4/M5 + nit 1).
//
// These are source-grep binding tests, in the no-innerhtml/shell style. They
// exist because no node test imports app.js (no DOM/IDB in the suite — the
// Task-7 device gate owns that), so a refactor could silently re-inline the
// download table, the sync-pull status gate, the tombstone predicate or a
// non-atomic replacePhoto and every behavioural test would stay green.
//
// Grep bindings are deliberately narrow: they assert the SHAPE that makes the
// lib module reachable from the shipped shell, not the shell's wording.

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const PUBLIC = fileURLToPath(new URL('../public/', import.meta.url));
const app = readFileSync(path.join(PUBLIC, 'app.js'), 'utf8');

function slice(source, startMarker, endMarker) {
  const start = source.indexOf(startMarker);
  assert.ok(start >= 0, `app.js no longer contains ${startMarker}`);
  const end = source.indexOf(endMarker, start + startMarker.length);
  assert.ok(end > start, `app.js no longer contains ${endMarker} after ${startMarker}`);
  return source.slice(start, end);
}

test('replacePhoto is ONE transact — never a delete+put pair (kills the S8 mutant)', () => {
  const adapter = slice(app, 'replacePhoto:', 'moveBlob:');
  assert.match(adapter, /transact\(state\.db, \{/, 'the adapter must bind transact');
  assert.match(adapter, /del: \[\{ store: STORE\.PHOTOS/, 'the delete must live in the same op list');
  assert.match(adapter, /put: \[\{ store: STORE\.PHOTOS/, 'the put must live in the same op list');
  assert.doesNotMatch(
    adapter,
    /deleteRecord\(|putRecord\(/,
    'a delete+put pair is two transactions: a torn adopt duplicates or loses the row',
  );
});

test('the download loop is lib/plan.runDownloads — the 502 table is not re-stated (M2)', () => {
  assert.match(
    app,
    /runDownloads\(plan, transport, \{ store, onEntry \}\)/,
    'app.js must call the tested download table with its transport + store hooks',
  );
  assert.doesNotMatch(app, /tile_fetch_failed/, 'the 502-skip predicate belongs to lib/plan.js only');
  assert.doesNotMatch(app, /status\s*===\s*502/, 'the shell must not classify a 502 itself');
  assert.ok(
    /import \{[^}]*\brunDownloads\b[^}]*\} from '\.\/lib\/plan\.js'/.test(app),
    'runDownloads must stay imported — a dead import is a dead table',
  );
});

test('the /api/sync pull is classified, not hand-coded (M5)', () => {
  assert.match(
    app,
    /classifyResult\(res\.status, res\.body, res\.headers\)/,
    'every pull result must go through classifyResult',
  );
  assert.doesNotMatch(app, /res\.status\s*===\s*401/, 'a 401 is the SESSION class, not a literal');
  assert.doesNotMatch(app, /res\.status\s*!==\s*200/, 'success is the SUCCESS class, not a literal');
  assert.match(app, /schedulePullRetry\(/, 'a retry-class pull must schedule a backed-off retry');
  assert.match(app, /ACTIONS\.RETRY/, 'the shell must branch on the class, not the number');
});

test('the retry cap is imported, not re-typed (nit 1)', () => {
  assert.doesNotMatch(app, /300_000/, 'no local copy of the 5-minute cap');
  assert.match(app, /MAX_BACKOFF_MS/, 'the cap must come from lib/queue.js');
});

test('sign-out asks for confirmation through the tested decision (M3)', () => {
  assert.match(app, /signOutConfirm\(queued\)/, 'the decision must come from lib/queue.js');
  assert.match(app, /window\.confirm\(warning\)/, 'a non-empty queue must ask before clearing');
});

test('the tombstone predicate is imported, not re-typed (M4)', () => {
  assert.match(app, /import \{[^}]*\bisDeleted\b[^}]*\} from '\.\/lib\/sync-merge\.js'/);
  assert.doesNotMatch(app, /deleted\s*[!=]==?\s*1\b/, 'app.js must not compare `deleted` itself');
});

test('the app lands on the route picker and narrows stops through lib/routes.js', () => {
  assert.match(
    app,
    /import \{[^}]*\brouteSummaries\b[^}]*\} from '\.\/lib\/routes\.js'/,
    'the picker summaries must come from the tested lib module',
  );
  assert.match(
    app,
    /function routeStopList\(\)\s*\{\s*return routeStops\(state\.bundle\.stops, state\.routeId\);/,
    'route filtering must go through lib/routes.routeStops — never a hand-rolled filter',
  );
  const after = slice(app, 'async function afterLogin', 'async function logout');
  assert.match(after, /await showRoutes\(\)/, 'afterLogin must land on the picker');
  assert.doesNotMatch(after, /showStops\(\)/, 'afterLogin must not jump straight into a route');
  const bootFn = slice(app, 'async function boot', 'boot().catch');
  assert.match(bootFn, /await showRoutes\(\)/, 'boot must land on the picker');
  assert.doesNotMatch(bootFn, /\n\s*(?:await )?showStops\(\)/, 'boot must not open a route directly');
});

test('the Fuel tab reaches fuel-log only through the same-origin proxy and lib/fuel.js', () => {
  assert.match(
    app,
    /import \{[^}]*\bFUEL_API_PREFIX\b[^}]*\} from '\.\/lib\/fuel\.js'/,
    'the fuel API prefix and decisions must come from the tested lib module',
  );
  assert.match(
    app,
    /return api\(`\$\{FUEL_API_PREFIX\}\$\{path\}`, \{ method, body, token \}\);/,
    'every fuel call must go through apiFuel -> /api/fuel/* on this origin',
  );
  assert.doesNotMatch(
    app,
    /fuel\.trihardgaming\.com/,
    'the PWA must never call the fuel host cross-origin (CSP default-src self)',
  );
  const showFuelFn = slice(app, 'async function showFuel', 'async function refreshFuel');
  assert.match(showFuelFn, /setScreen\(state\.ui, 'fuel'\)/, 'the Fuel tab opens #screen-fuel');
  const fuelSection = slice(app, '// ------------------------------------------------------------------ fuel ----', 'function wireEvents()');
  assert.match(fuelSection, /buildFuelDraft\(/, 'the fill payload must be validated by lib/fuel.js');
  assert.match(fuelSection, /fuelSaveOutcome\(/, 'the 409 confirm flow must be classified by lib/fuel.js');
  assert.match(fuelSection, /FUEL_META_KEYS\.pending/, 'offline fills queue under the fuelPending meta key');
});
