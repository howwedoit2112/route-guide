// app.js — bootstrap: auth, screens, downloads, the sync loop (Task 5).
//
// Reads render from IndexedDB only; the network is used for sync/download.
// Every status/queue/order decision comes from `lib/` (pure + node-tested):
//   mergeBundle -> transact      planDownloads/runDownloads -> blob fetches
//   orderStops / groupPhotos     syncBarState -> the bar
//   applyPatchResult / classify  errorMessage -> BOTH error envelopes
//   signOutConfirm               isDeleted  -> tombstones are ints, once
//
// This file is glue: it owns DOM wiring, IndexedDB calls and the injected
// transports. It must not re-state a decision table a lib module already owns
// (Task 5 review M1/M2/M4/M5 — pinned by pwa/tests/app-wiring.test.js).
//
// Previews are canvases, not blob: URLs: the static mount's CSP is
// `default-src 'self'`, which blocks `img src="blob:…"` — decoding the stored
// blob and drawing it keeps the photo grid working under the locked header.

import {
  KEY_PATH,
  STORE,
  deleteRecord,
  getAllRecords,
  getRecord,
  openDb,
  putRecord,
  transact,
} from './idb.js';
import { blobKeysForPhoto, isDeleted, mergeBundle, photoKey } from './lib/sync-merge.js';
import { orderStops } from './lib/order.js';
import { incompleteLabel, isQuotaError, planDownloads, runDownloads } from './lib/plan.js';
import { groupPhotos } from './lib/group.js';
import { routeBundle, routeCached, routeStops, routeSummaries } from './lib/routes.js';
import {
  FUEL_API_PREFIX,
  FUEL_META_KEYS,
  buildFuelDraft,
  fuelRowText,
  fuelRows,
  fuelSaveOutcome,
  fuelSignInOutcome,
  fuelSyncOutcome,
  fuelTotals,
  lastOdometerText,
  monthRange,
  totalsLine,
  weekRange,
} from './lib/fuel.js';
import { SYNCBAR_INITIAL, syncBarState } from './lib/syncbar.js';
import {
  ACTIONS,
  MAX_BACKOFF_MS,
  classifyResult,
  nextAttemptAt,
  readyItems,
  sanitizeQueue,
  signOutConfirm,
} from './lib/queue.js';
import { applyPatchResult } from './lib/patch.js';
import { errorMessage } from './lib/errors.js';
import {
  createCaptureInputs,
  prepareImage,
  reconcileAdoption,
  syncPreviewUrls,
  uploadPhoto,
} from './photos.js';
import {
  mountUi,
  renderDetail,
  renderDownload,
  renderFuel,
  renderLogin,
  renderOfflineBanner,
  renderRoutes,
  renderStops,
  renderSyncBar,
  renderUpdateBanner,
  setScreen,
} from './ui.js';

const PAGE_SIZE = 160;

function freshFuelState() {
  return {
    token: null,
    snapshot: null,
    pending: [],
    truckId: null,
    busy: false,
    pushing: false,
    signinBusy: false,
    signinError: null,
    status: '',
    statusIsError: false,
    confirm: null,
  };
}

const state = {
  db: null,
  ui: null,
  token: null,
  me: null,
  bar: { ...SYNCBAR_INITIAL },
  bundle: { me: null, routes: [], locations: [], stops: [], photos: [], queue: [], lastSyncAt: null },
  screen: 'login',
  routeId: null,
  fuel: freshFuelState(),
  detail: { stopId: null, photos: [], location: null },
  busyLogin: false,
  busyDownload: false,
  syncing: false,
  captureInputs: null,
  saveStatus: '',
  retryTimer: null,
  pullTimer: null,
  pullAttempts: 0,
  swRegistration: null,
  updateRequested: false,
  reloading: false,
};

const nowIso = () => new Date().toISOString();
const mb = (bytes) => Math.round((Number(bytes) / 1048576) * 10) / 10;

function uuid() {
  try {
    if (globalThis.crypto && typeof globalThis.crypto.randomUUID === 'function') {
      return globalThis.crypto.randomUUID();
    }
  } catch {
    // fall through to the timestamp form
  }
  return `b-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function headersToObject(headers) {
  const out = {};
  if (headers && typeof headers.forEach === 'function') {
    headers.forEach((value, name) => { out[name] = value; });
  }
  return out;
}

async function readJson(response) {
  const type = response.headers.get('content-type') || '';
  const body = type.includes('application/json') ? await response.json().catch(() => null) : null;
  return { body, headers: headersToObject(response.headers) };
}

async function api(path, { method = 'GET', body, token = state.token, form = null } = {}) {
  const headers = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  let payload;
  if (form) {
    payload = form;
  } else if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    payload = JSON.stringify(body);
  }
  const response = await fetch(path, { method, headers, body: payload });
  const parsed = await readJson(response);
  return { status: response.status, body: parsed.body, headers: parsed.headers };
}

async function estimateSpace() {
  try {
    if (!navigator.storage || typeof navigator.storage.estimate !== 'function') return null;
    return await navigator.storage.estimate();
  } catch {
    return null;
  }
}

async function requestPersistence() {
  try {
    if (!navigator.storage || typeof navigator.storage.persist !== 'function') return false;
    return (await navigator.storage.persist()) === true;
  } catch {
    return false;
  }
}

// ------------------------------------------------------------------ data ----

async function loadBundle() {
  const [routes, locations, stops, photos, queueRows, meRow, lastSyncRow] = await Promise.all([
    getAllRecords(state.db, STORE.ROUTES),
    getAllRecords(state.db, STORE.LOCATIONS),
    getAllRecords(state.db, STORE.STOPS),
    getAllRecords(state.db, STORE.PHOTOS),
    getAllRecords(state.db, STORE.QUEUE),
    getRecord(state.db, STORE.META, 'me'),
    getRecord(state.db, STORE.META, 'lastSyncAt'),
  ]);
  state.bundle = {
    me: meRow ? meRow.value : null,
    routes,
    locations,
    stops,
    photos,
    queue: sanitizeQueue(queueRows).kept,
    lastSyncAt: lastSyncRow ? lastSyncRow.value : null,
  };
  state.me = state.bundle.me || state.me;
  return state.bundle;
}

async function loadQueueRows() {
  return sanitizeQueue(await getAllRecords(state.db, STORE.QUEUE)).kept;
}

async function replaceQueue(records) {
  const current = await getAllRecords(state.db, STORE.QUEUE);
  await transact(state.db, {
    del: current.map((row) => ({ store: STORE.QUEUE, key: row.id })),
    put: records.map((row) => ({ store: STORE.QUEUE, value: row })),
  });
}

/** Persist the queue after a push without losing rows added mid-flight. */
async function persistPushedQueue(attemptedIds, remaining) {
  const current = await getAllRecords(state.db, STORE.QUEUE);
  const remainingIds = new Set(remaining.map((row) => row.id));
  const untouched = current.filter(
    (row) => !attemptedIds.has(row.id) && !remainingIds.has(row.id),
  );
  const next = [...remaining, ...untouched];
  await transact(state.db, {
    del: current.map((row) => ({ store: STORE.QUEUE, key: row.id })),
    put: next.map((row) => ({ store: STORE.QUEUE, value: row })),
  });
}

function liveStops() {
  return state.bundle.stops.filter((stop) => !isDeleted(stop));
}

/** The stops the current route owns — every list/detail render is scoped to it. */
function routeStopList() {
  return routeStops(state.bundle.stops, state.routeId);
}

function currentRoute() {
  return state.bundle.routes.find((row) => row.id === state.routeId) || null;
}

async function haveBlobIds() {
  return (await getAllRecords(state.db, STORE.BLOBS)).map((row) => row.blobId);
}

function indexes() {
  return {
    locations: new Map(state.bundle.locations.map((row) => [row.id, row])),
    stops: new Map(routeStopList().map((row) => [row.id, row])),
  };
}

// ---------------------------------------------------------------- render ----

function dispatch(event) {
  state.bar = syncBarState(state.bar, event);
  if (state.ui) renderSyncBar(state.ui, state.bar);
  updateBanner();
}

function updateBanner() {
  if (!state.ui) return;
  const offline = (typeof navigator !== 'undefined' && navigator.onLine === false)
    || state.bar.phase === 'error';
  renderOfflineBanner(state.ui, { visible: offline });
}

function updatePending() {
  dispatch({
    type: 'pending',
    count: state.bundle && Array.isArray(state.bundle.queue) ? state.bundle.queue.length : 0,
  });
}

function showLogin(message = null) {
  state.screen = 'login';
  setScreen(state.ui, 'login');
  state.ui.syncbar.hidden = true;
  renderLogin(state.ui, { error: message });
  updateBanner();
}

async function showRoutes() {
  state.screen = 'routes';
  setScreen(state.ui, 'routes');
  state.ui.syncbar.hidden = !state.token;
  state.detail = { stopId: null, photos: [], location: null };
  syncPreviewUrls(previewController, []);
  const summaries = routeSummaries({
    routes: state.bundle.routes,
    stops: state.bundle.stops,
    locations: state.bundle.locations,
    photos: state.bundle.photos,
    haveBlobIds: await haveBlobIds(),
  });
  renderRoutes(state.ui, { summaries });
  renderSyncBar(state.ui, state.bar);
  updatePending();
  updateBanner();
}

async function openRoute(routeId) {
  const route = state.bundle.routes.find((row) => row.id === routeId);
  if (!route) {
    await showRoutes();
    return;
  }
  state.routeId = routeId;
  state.detail = { stopId: null, photos: [], location: null };
  if (routeCached(route, state.bundle, await haveBlobIds())) {
    await showStops();
  } else {
    showDownload();
  }
}

function showDownload(message = null) {
  const route = currentRoute();
  if (!route) {
    showRoutes();
    return;
  }
  state.screen = 'download';
  setScreen(state.ui, 'download');
  state.ui.syncbar.hidden = !state.token;
  const hasCopy = routeStopList().length > 0;
  renderDownload(state.ui, {
    status: hasCopy
      ? `Download ${route.code} for offline use — map images and photos are saved to this device.`
      : `No copy of ${route.code} is saved on this device yet.`,
    done: 0,
    total: 0,
    message,
    showContinue: hasCopy,
  });
  renderSyncBar(state.ui, state.bar);
  updatePending();
  updateBanner();
}

function drawTile(doc, bitmap, width, height) {
  const canvas = doc.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  canvas.className = 'tile';
  const context = canvas.getContext('2d');
  if (context) context.drawImage(bitmap, 0, 0, width, height);
  return canvas;
}

async function buildThumbTiles(stops) {
  const tiles = new Map();
  const doc = state.ui.doc;
  const seen = new Set();
  for (const stop of stops) {
    if (seen.has(stop.location_id)) continue;
    seen.add(stop.location_id);
    const row = await getRecord(state.db, STORE.BLOBS, `loc:${stop.location_id}:thumb`);
    if (!row || !row.blob) continue;
    try {
      const bitmap = await createImageBitmap(row.blob);
      tiles.set(stop.location_id, drawTile(doc, bitmap, PAGE_SIZE, PAGE_SIZE));
      if (typeof bitmap.close === 'function') bitmap.close();
    } catch {
      // A blob that will not decode is simply "no map" — never fabricated.
    }
  }
  return tiles;
}

const previewController = {
  activeIds: [],
  bitmaps: new Map(),
  tiles: new Map(),
  doc: null,
  create(id) {
    const bitmap = this.bitmaps.get(id);
    if (!bitmap) return;
    this.tiles.set(id, drawTile(this.doc, bitmap, PAGE_SIZE, PAGE_SIZE));
  },
  revoke(id) {
    this.tiles.delete(id);
  },
};

async function showStops() {
  const route = currentRoute();
  if (!route) {
    await showRoutes();
    return;
  }
  const stops = orderStops(routeStopList());
  const { locations } = indexes();
  const groups = groupPhotos(routeStopList(), state.bundle.photos);
  const pendingEdits = new Map();
  for (const item of state.bundle.queue) {
    if (item.kind === 'edit') pendingEdits.set(item.stop_id, (pendingEdits.get(item.stop_id) || 0) + 1);
  }
  syncPreviewUrls(previewController, []);
  state.detail = { stopId: null, photos: [], location: null };
  const thumbTiles = await buildThumbTiles(stops);
  state.screen = 'stops';
  setScreen(state.ui, 'stops');
  state.ui.syncbar.hidden = !state.token;
  renderStops(state.ui, {
    stops, locations, groups, pendingEdits, thumbTiles, routeCode: route.code,
  });
  renderSyncBar(state.ui, state.bar);
  updatePending();
  updateBanner();
}

async function findPhotoBlob(photo) {
  for (const key of blobKeysForPhoto(photo)) {
    const row = await getRecord(state.db, STORE.BLOBS, key);
    if (row && row.blob) return row;
  }
  return null;
}

async function openDetail(stopId, { keepStatus = false } = {}) {
  const stop = routeStopList().find((row) => row.id === stopId);
  if (!stop) {
    await showStops();
    return;
  }
  const location = state.bundle.locations.find((row) => row.id === stop.location_id) || null;
  const groups = groupPhotos(routeStopList(), state.bundle.photos);
  const photos = groups.byStop[stop.id] || [];
  const keys = photos.map((photo) => photo.key || photoKey(photo));

  previewController.doc = state.ui.doc;
  previewController.bitmaps.clear();
  for (const photo of photos) {
    const key = photo.key || photoKey(photo);
    const row = await findPhotoBlob(photo);
    if (!row) continue;
    try {
      previewController.bitmaps.set(key, await createImageBitmap(row.blob));
    } catch {
      // no preview; the tile falls back to a text placeholder
    }
  }
  syncPreviewUrls(previewController, keys);
  for (const bitmap of previewController.bitmaps.values()) {
    if (typeof bitmap.close === 'function') bitmap.close();
  }
  previewController.bitmaps.clear();

  state.screen = 'detail';
  state.detail = { stopId, photos, location };
  if (!keepStatus) state.saveStatus = '';
  const pending = state.bundle.queue.filter(
    (item) => item.kind === 'edit' && item.stop_id === stopId,
  ).length + (groups.pendingByStop[stopId] || 0);

  setScreen(state.ui, 'detail');
  state.ui.syncbar.hidden = !state.token;
  renderDetail(state.ui, {
    stop,
    location,
    photos,
    previewTiles: previewController.tiles,
    pendingCount: pending,
    saveStatus: state.saveStatus,
    mapsLink: location ? location.maps_link : null,
  });
  renderSyncBar(state.ui, state.bar);
  updatePending();
  updateBanner();
}

async function refreshScreen() {
  if (state.screen === 'routes') await showRoutes();
  else if (state.screen === 'stops') await showStops();
  else if (state.screen === 'detail' && state.detail.stopId !== null) {
    await openDetail(state.detail.stopId, { keepStatus: true });
  }
}

// ------------------------------------------------------------------ auth ----

async function handleLogin(event) {
  event.preventDefault();
  if (state.busyLogin) return;
  const username = state.ui.login.username.value.trim();
  const password = state.ui.login.password.value;
  const signupCode = state.ui.login.signupCode.value.trim();
  let error = null;

  if (!username || !password) {
    renderLogin(state.ui, { error: 'Enter your username and password.' });
    return;
  }

  state.busyLogin = true;
  renderLogin(state.ui, { busy: true });
  try {
    if (signupCode) {
      const registered = await api('/api/register', {
        method: 'POST',
        body: { username, password, signup_code: signupCode },
        token: null,
      });
      if (registered.status !== 201) {
        error = errorMessage(registered.status, registered.body);
        return;
      }
    }

    const login = await api('/api/login', {
      method: 'POST',
      body: { username, password },
      token: null,
    });
    if (login.status !== 200 || !login.body || !login.body.token) {
      error = errorMessage(login.status, login.body);
      return;
    }

    state.token = login.body.token;
    await putRecord(state.db, STORE.META, { key: 'token', value: state.token });
    if (login.body.user) {
      state.me = login.body.user;
      await putRecord(state.db, STORE.META, { key: 'me', value: login.body.user });
    }
    const persisted = await requestPersistence();
    await putRecord(state.db, STORE.META, { key: 'persisted', value: persisted });
    dispatch({ type: 'persisted', value: persisted });
    state.ui.login.password.value = '';
    state.ui.login.signupCode.value = '';
    await afterLogin();
  } catch {
    error = 'could not reach the server — check the signal and try again';
  } finally {
    state.busyLogin = false;
    renderLogin(state.ui, { error });
  }
}

async function afterLogin() {
  await loadBundle();
  await showRoutes();
  await syncAll();
}

async function logout() {
  const queued = state.bundle && Array.isArray(state.bundle.queue) ? state.bundle.queue.length : 0;
  const warning = signOutConfirm(queued);
  if (warning && !window.confirm(warning)) return;

  const token = state.token;
  state.token = null;
  if (state.retryTimer) {
    clearTimeout(state.retryTimer);
    state.retryTimer = null;
  }
  if (state.pullTimer) {
    clearTimeout(state.pullTimer);
    state.pullTimer = null;
  }
  state.pullAttempts = 0;
  try {
    if (token) await api('/api/logout', { method: 'POST', token });
  } catch {
    // Best effort: the local copy is what keeps the shared tablet safe.
  }
  try {
    await clearLocalData();
  } catch {
    // Clearing is best effort; the token is already gone from state.
  }
  state.me = null;
  state.bundle = { me: null, routes: [], locations: [], stops: [], photos: [], queue: [], lastSyncAt: null };
  state.bar = { ...SYNCBAR_INITIAL };
  state.routeId = null;
  state.fuel = freshFuelState();
  state.detail = { stopId: null, photos: [], location: null };
  state.saveStatus = '';
  syncPreviewUrls(previewController, []);
  state.ui.login.username.value = '';
  state.ui.login.password.value = '';
  state.ui.login.signupCode.value = '';
  showLogin();
  renderSyncBar(state.ui, state.bar);
  updatePending();
}

async function clearLocalData() {
  for (const name of Object.values(STORE)) {
    const rows = await getAllRecords(state.db, name);
    if (rows.length === 0) continue;
    const keyPath = KEY_PATH[name];
    await transact(state.db, {
      del: rows.map((row) => ({ store: name, key: row[keyPath] })),
    });
  }
}

// -------------------------------------------------------------- download ----

async function pullOnce(payload) {
  const local = await loadBundle();
  const pendingEdits = local.queue.filter((item) => item.kind === 'edit');
  const ops = mergeBundle(local, payload, pendingEdits);
  await transact(state.db, ops);
  return loadBundle();
}

async function markSynced(at = Date.now()) {
  await putRecord(state.db, STORE.META, { key: 'lastSyncAt', value: at });
  dispatch({ type: 'sync-ok', at });
}

async function startDownload() {
  if (!state.token) return;
  const route = currentRoute();
  if (!route) {
    await showRoutes();
    return;
  }
  if (navigator.onLine === false) {
    renderDownload(state.ui, {
      status: 'Offline — connect to the network to download.',
      message: 'The route already saved on this device still works.',
      showContinue: routeStopList().length > 0,
    });
    return;
  }
  if (state.busyDownload) return;
  state.busyDownload = true;
  let storedAny = false;

  const estimate = await estimateSpace();
  if (estimate && estimate.quota > 0 && estimate.quota - estimate.usage < 2 * 1024 * 1024) {
    renderDownload(state.ui, {
      status: 'Not enough space on this device.',
      message: `About ${mb(Math.max(0, estimate.quota - estimate.usage))} MB free — free up space, then download again.`,
      showContinue: routeStopList().length > 0,
    });
    state.busyDownload = false;
    return;
  }

  renderDownload(state.ui, { busy: true, status: `Fetching ${route.code}…`, done: 0, total: 0 });
  try {
    const res = await api('/api/sync');
    const verdict = classifyResult(res.status, res.body, res.headers);
    if (verdict.action === ACTIONS.SESSION) {
      dispatch({ type: 'pause', message: verdict.message });
      renderDownload(state.ui, { status: 'Session expired.', message: errorMessage(401, res.body) });
      return;
    }
    if (verdict.action !== ACTIONS.SUCCESS) {
      renderDownload(state.ui, {
        status: 'Could not download the route.',
        message: errorMessage(res.status, res.body),
      });
      return;
    }

    await pullOnce(res.body);
    await markSynced();

    const plan = planDownloads(routeBundle(currentRoute(), state.bundle), await haveBlobIds());
    const total = plan.total;
    let done = plan.stored;

    const showProgress = () => renderDownload(state.ui, {
      busy: true,
      status: `Saving map thumbnails and photos (${done} of ${total})…`,
      done,
      total,
    });
    showProgress();

    // The download decision table (stored / skipped tile / session / failed)
    // lives in lib/plan.runDownloads and ONLY there (M2); these two hooks are
    // the whole shell-side contribution: the authenticated fetch, the IDB write.
    const transport = async (url) => {
      const response = await fetch(url, { headers: { Authorization: `Bearer ${state.token}` } });
      if (response.status === 200) return { status: 200, response };
      const parsed = await readJson(response);
      return {
        status: response.status,
        body: parsed.body,
        headers: parsed.headers,
        response,
      };
    };
    const store = async (entry, result) => {
      const blob = await result.response.blob();
      await putRecord(state.db, STORE.BLOBS, { blobId: entry.blobId, blob });
    };
    const onEntry = (entry, outcome) => {
      if (outcome.kind === 'stored') { done += 1; storedAny = true; }
      showProgress();
    };

    const result = await runDownloads(plan, transport, { store, onEntry });
    done = plan.stored + result.stored.length;

    if (result.aborted === 'session') {
      dispatch({ type: 'pause', message: 'session expired — sign in again' });
      renderDownload(state.ui, {
        status: `Session expired at ${done} of ${total}.`,
        message: 'Sign in again, then download the rest.',
        showContinue: routeStopList().length > 0,
      });
      return;
    }

    if (result.aborted === 'quota') {
      const nowEstimate = await estimateSpace();
      const free = nowEstimate && nowEstimate.quota
        ? ` About ${mb(Math.max(0, nowEstimate.quota - nowEstimate.usage))} MB free.`
        : '';
      renderDownload(state.ui, {
        status: `Not enough space — stopped at ${done} of ${total}.`,
        message: `Free up space on this device, then download again.${free}`,
        showContinue: routeStopList().length > 0,
      });
      return;
    }

    const skipped = result.skipped.length;
    const failed = result.failed.length;
    const incomplete = incompleteLabel(done, total);
    const notes = [
      skipped ? `${skipped} map thumbnail${skipped === 1 ? '' : 's'} unavailable` : null,
      failed ? `${failed} item${failed === 1 ? '' : 's'} failed` : null,
    ].filter(Boolean).join(' · ');

    if (incomplete) {
      renderDownload(state.ui, {
        status: incomplete,
        message: [`${done} of ${total} saved.`, notes].filter(Boolean).join(' '),
        showContinue: true,
      });
      return;
    }

    renderDownload(state.ui, {
      status: `Downloaded ${done} of ${total}.`,
      message: notes || 'The route is saved on this device for offline use.',
      showContinue: true,
    });
    setTimeout(() => {
      if (state.screen === 'download') showStops();
    }, 600);
  } catch (error) {
    renderDownload(state.ui, {
      status: 'Download failed.',
      message: isQuotaError(error)
        ? 'Not enough space on this device — free up space and try again.'
        : 'Check the signal and try again.',
      showContinue: routeStopList().length > 0,
    });
  } finally {
    state.busyDownload = false;
    if (state.ui) state.ui.download.start.disabled = false;
    // A download that stored blobs while the driver was NOT on the download
    // screen (they tapped "Continue offline" mid-download) leaves the visible
    // list drawn from the pre-download tile cache — every card reads "no map"
    // until the next render even though the blobs are in IDB. refreshScreen()
    // is a no-op on the download screen, where the auto-advance below re-renders.
    if (storedAny) {
      try { await refreshScreen(); } catch { /* cosmetic refresh; blobs are saved */ }
    }
  }
}

// ------------------------------------------------------------ sync / push ---

async function photoApiTransport(item) {
  const form = new FormData();
  form.append('file', item.blob, 'photo.jpg');
  form.append('client_uuid', item.client_uuid);
  if (item.caption) form.append('caption', item.caption);
  const response = await fetch(`/api/stops/${item.stop_id}/photos`, {
    method: 'POST',
    headers: { Authorization: `Bearer ${state.token}` },
    body: form,
  });
  const parsed = await readJson(response);
  return { status: response.status, body: parsed.body, headers: parsed.headers };
}

const photoStore = {
  getPhoto: (key) => getRecord(state.db, STORE.PHOTOS, key),
  putPhoto: (row) => putRecord(state.db, STORE.PHOTOS, row),
  deletePhoto: (key) => deleteRecord(state.db, STORE.PHOTOS, key),
  replacePhoto: (oldKey, row) => transact(state.db, {
    del: [{ store: STORE.PHOTOS, key: oldKey }],
    put: [{ store: STORE.PHOTOS, value: row }],
  }),
  moveBlob: async (from, to) => {
    const row = await getRecord(state.db, STORE.BLOBS, from);
    if (!row || !row.blob) return;
    await transact(state.db, {
      put: [{ store: STORE.BLOBS, value: { blobId: to, blob: row.blob } }],
      del: [{ store: STORE.BLOBS, key: from }],
    });
  },
};

async function blobForUuid(clientUuid) {
  for (const key of [`photo:uuid:${clientUuid}:full`, `photo:uuid:${clientUuid}:thumb`]) {
    const row = await getRecord(state.db, STORE.BLOBS, key);
    if (row && row.blob) return row;
  }
  return null;
}

async function pushEdit(item) {
  const res = await api(`/api/stops/${item.stop_id}`, {
    method: 'PATCH',
    body: item.fields,
  });
  const outcome = applyPatchResult(res.status, res.body, {
    now: Date.now(),
    attempts: item.attempts || 0,
    headers: res.headers,
  });

  if (outcome.outcome === 'applied') {
    const row = await getRecord(state.db, STORE.STOPS, item.stop_id);
    if (row) {
      await putRecord(state.db, STORE.STOPS, {
        ...row,
        ...item.fields,
        updated_at: outcome.updated_at || row.updated_at,
        pending: false,
      });
    }
  } else if (outcome.outcome === 'dropped') {
    const row = await getRecord(state.db, STORE.STOPS, item.stop_id);
    if (row && row.location_id !== null && row.location_id !== undefined) {
      await deleteRecord(state.db, STORE.BLOBS, `loc:${row.location_id}:thumb`);
    }
    await deleteRecord(state.db, STORE.STOPS, item.stop_id);
    if (state.detail.stopId === item.stop_id) state.detail = { stopId: null, photos: [], location: null };
  }
  return outcome;
}

async function pushQueue() {
  if (!state.token) return;
  const now = Date.now();
  const rows = await loadQueueRows();
  const ready = readyItems(rows, now);
  if (ready.length === 0) {
    updatePending();
    scheduleRetry();
    return;
  }

  const attempted = new Set(ready.map((row) => row.id));
  const remaining = rows.filter((row) => !attempted.has(row.id));
  let paused = false;

  for (const item of ready) {
    if (paused) {
      remaining.push(item);
      continue;
    }

    if (item.kind === 'edit') {
      const outcome = await pushEdit(item);
      if (outcome.keepEdit) {
        remaining.push({
          ...item,
          attempts: outcome.attempts ?? item.attempts,
          nextAttemptAt: outcome.nextAttemptAt ?? item.nextAttemptAt,
        });
      }
      if (outcome.outcome === 'paused') paused = true;
    } else if (item.kind === 'photo') {
      const blobRow = await blobForUuid(item.client_uuid);
      if (!blobRow) {
        // The local bytes are gone (cleared storage, a torn write). Keeping the
        // item would retry forever; drop it and its optimistic row honestly.
        await deleteRecord(state.db, STORE.PHOTOS, `uuid:${item.client_uuid}`);
        state.lastPhotoMessage = 'a photo could not be restored on this device and was removed';
        continue;
      }
      const result = await uploadPhoto(
        photoApiTransport,
        item.stop_id,
        blobRow.blob,
        item.caption ?? null,
        item.client_uuid,
        { store: photoStore, now },
      );
      if (result.action === 'success') {
        if (!result.moveBlobFailed) {
          for (const key of [`photo:uuid:${item.client_uuid}:full`, `photo:uuid:${item.client_uuid}:thumb`]) {
            try { await deleteRecord(state.db, STORE.BLOBS, key); } catch { /* moved by the adapter */ }
          }
        }
        state.lastPhotoMessage = result.message;
      } else if (result.action === 'retry') {
        remaining.push({
          ...item,
          attempts: result.attempts,
          nextAttemptAt: result.nextAttemptAt,
        });
      } else if (result.paused) {
        remaining.push(item);
        paused = true;
      } else {
        state.lastPhotoMessage = result.message;
      }
    }
  }

  await persistPushedQueue(attempted, remaining);
  await loadBundle();
  if (paused) dispatch({ type: 'pause', message: 'session expired — sign in again' });
  updatePending();
  scheduleRetry();
}

async function syncAll({ pull = true, push = true } = {}) {
  if (!state.token) return;
  if (navigator.onLine === false) {
    dispatch({ type: 'offline' });
    return;
  }
  if (state.syncing) return;
  state.syncing = true;
  dispatch({ type: 'sync-start' });

  try {
    if (pull) {
      const res = await api('/api/sync');
      const verdict = classifyResult(res.status, res.body, res.headers);
      if (verdict.action === ACTIONS.SESSION) {
        dispatch({ type: 'pause', message: errorMessage(401, res.body) });
        return;
      }
      if (verdict.action === ACTIONS.RETRY) {
        // 429 / 5xx / no answer: a pull is retryable, so back off instead of
        // painting a terminal error (Task 5 review M5).
        dispatch({ type: 'sync-fail', message: verdict.message });
        schedulePullRetry(verdict);
        return;
      }
      if (verdict.action !== ACTIONS.SUCCESS) {
        dispatch({ type: 'sync-fail', message: errorMessage(res.status, res.body) });
        return;
      }
      state.pullAttempts = 0;
      if (state.pullTimer) {
        clearTimeout(state.pullTimer);
        state.pullTimer = null;
      }
      await pullOnce(res.body);
      await markSynced();
    }

    if (push) await pushQueue();
    if (state.bar.phase !== 'paused') dispatch({ type: 'sync-ok', at: state.bar.lastSyncAt || Date.now() });
    await refreshScreen();
  } catch {
    dispatch({
      type: 'sync-fail',
      message: navigator.onLine === false
        ? 'offline — showing what is saved on this device'
        : 'sync failed — will retry',
    });
    schedulePullRetry();
  } finally {
    state.syncing = false;
    if (state.ui) renderSyncBar(state.ui, state.bar);
    updatePending();
    updateBanner();
    scheduleRetry();
  }
}

function scheduleRetry() {
  if (state.retryTimer) {
    clearTimeout(state.retryTimer);
    state.retryTimer = null;
  }
  if (!state.token) return;
  const times = state.bundle.queue
    .map((item) => Number(item.nextAttemptAt))
    .filter((value) => Number.isFinite(value));
  if (times.length === 0) return;
  const delay = Math.min(Math.max(0, Math.min(...times) - Date.now()), MAX_BACKOFF_MS);
  if (delay <= 0) {
    pushQueue().then(refreshScreen).catch(() => {});
    return;
  }
  state.retryTimer = setTimeout(() => {
    state.retryTimer = null;
    pushQueue().then(refreshScreen).catch(() => {});
  }, Math.max(1000, delay));
}

/**
 * schedulePullRetry(verdict) — back off a failed /api/sync pull.
 *
 * Same monotonic ladder the queue uses (lib/queue.nextAttemptAt, capped by
 * MAX_BACKOFF_MS), honouring Retry-After when the server sent one. One timer:
 * a newer failure replaces the pending attempt instead of stacking them.
 */
function schedulePullRetry(verdict = {}) {
  if (!state.token) return;
  if (state.pullTimer) {
    clearTimeout(state.pullTimer);
    state.pullTimer = null;
  }
  const attempts = (state.pullAttempts || 0) + 1;
  state.pullAttempts = attempts;
  const at = verdict && verdict.retryAfterMs != null
    ? Date.now() + verdict.retryAfterMs
    : nextAttemptAt(attempts, Date.now(), { maxMs: MAX_BACKOFF_MS });
  const delay = Math.min(Math.max(1000, at - Date.now()), MAX_BACKOFF_MS);
  state.pullTimer = setTimeout(() => {
    state.pullTimer = null;
    syncAll().catch(() => {});
  }, delay);
}

// ------------------------------------------------------------------ edit ----

async function saveNotes() {
  const stopId = state.detail.stopId;
  if (stopId === null || stopId === undefined) return;
  const stop = state.bundle.stops.find((row) => row.id === stopId);
  if (!stop) return;

  const fields = {};
  const notes = state.ui.detail.notes.value;
  const directions = state.ui.detail.directions.value;
  if (notes !== (stop.notes ?? '')) fields.notes = notes;
  if (directions !== (stop.directions_text ?? '')) fields.directions_text = directions;

  if (Object.keys(fields).length === 0) {
    state.saveStatus = 'nothing changed';
    state.ui.detail.saveStatus.textContent = state.saveStatus;
    return;
  }

  const queue = await loadQueueRows();
  queue.push({
    id: `edit:${stopId}:${Date.now()}`,
    kind: 'edit',
    stop_id: stopId,
    fields,
    queued_at: nowIso(),
  });
  await replaceQueue(queue);
  await putRecord(state.db, STORE.STOPS, { ...stop, ...fields, pending: true });
  await loadBundle();
  state.saveStatus = 'queued — will sync';
  await refreshScreen();
  updatePending();
  if (navigator.onLine !== false) {
    await pushQueue();
    const remaining = await loadQueueRows();
    const stillQueued = remaining.some((item) => item.kind === 'edit' && item.stop_id === stopId);
    state.saveStatus = stillQueued ? 'queued — will sync' : 'saved';
  }
  await refreshScreen();
}

// --------------------------------------------------------------- capture ----

async function handleCapturedFile(file) {
  const stopId = state.detail.stopId;
  if (!file || stopId === null || stopId === undefined) return;

  const clientUuid = uuid();
  const prepared = await prepareImage(file);
  const key = photoKey({ client_uuid: clientUuid });
  const row = {
    key,
    id: null,
    client_uuid: clientUuid,
    stop_id: stopId,
    uploaded_by: state.me ? state.me.id : null,
    thumb_path: null,
    caption: null,
    created_at: nowIso(),
    deleted: 0,
    pending: true,
  };

  try {
    await putRecord(state.db, STORE.PHOTOS, row);
    const [fullKey, thumbKey] = blobKeysForPhoto({ client_uuid: clientUuid });
    await putRecord(state.db, STORE.BLOBS, { blobId: fullKey, blob: prepared.blob });
    await putRecord(state.db, STORE.BLOBS, { blobId: thumbKey, blob: prepared.blob });
  } catch (error) {
    state.ui.detail.saveStatus.textContent = isQuotaError(error)
      ? 'not enough space for another photo'
      : 'could not save the photo on this device';
    return;
  }

  const queue = await loadQueueRows();
  queue.push({
    id: `photo:${clientUuid}`,
    kind: 'photo',
    stop_id: stopId,
    client_uuid: clientUuid,
    caption: null,
    queued_at: nowIso(),
  });
  await replaceQueue(queue);
  await loadBundle();

  state.saveStatus = navigator.onLine === false
    ? 'photo saved on this device — will upload when online'
    : 'photo saved — uploading';
  await openDetail(stopId, { keepStatus: true });
  updatePending();
  if (navigator.onLine !== false) {
    await pushQueue();
    const remaining = await loadQueueRows();
    const stillQueued = remaining.some(
      (item) => item.kind === 'photo' && item.client_uuid === clientUuid,
    );
    state.saveStatus = stillQueued
      ? 'photo saved on this device — will upload'
      : 'photo saved';
  }
  await openDetail(stopId, { keepStatus: true });
}

// ------------------------------------------------------------------ boot ----

/**
 * updateReady(registration) — the banner is honest only when BOTH hold: this
 * page is already controlled (`navigator.serviceWorker.controller`) and a
 * worker is actually WAITING. A first install has neither, so no spurious
 * banner appears (device-gate finding 3).
 */
function updateReady(registration) {
  return Boolean(
    registration
    && registration.waiting
    && navigator.serviceWorker
    && navigator.serviceWorker.controller,
  );
}

function refreshUpdateBanner() {
  if (!state.ui) return;
  renderUpdateBanner(state.ui, { visible: updateReady(state.swRegistration) });
}

function requestUpdate() {
  const registration = state.swRegistration;
  if (!updateReady(registration)) return;
  state.updateRequested = true;
  registration.waiting.postMessage({ type: 'SKIP_WAITING' });
}

function watchControllerChange() {
  if (!('serviceWorker' in navigator)) return;
  navigator.serviceWorker.addEventListener('controllerchange', () => {
    // One-shot: only a driver-requested promotion reloads, and only once.
    if (!state.updateRequested || state.reloading) return;
    state.reloading = true;
    window.location.reload();
  });
}

/**
 * watchForUpdates(registration) — offer a new VERSION, never force it.
 *
 * "Reload for update" posts SKIP_WAITING to the waiting worker (the only
 * skipWaiting path — it lives in sw.js); the promoted worker then fires
 * `controllerchange` and the page reloads ONCE behind a loop guard
 * (`state.reloading`). Nothing reloads on its own.
 */
function watchForUpdates(registration) {
  state.swRegistration = registration;
  refreshUpdateBanner(); // an update may already be waiting at boot
  registration.addEventListener('updatefound', () => {
    const installing = registration.installing;
    if (!installing) return;
    installing.addEventListener('statechange', () => {
      if (installing.state === 'installed') refreshUpdateBanner();
    });
  });
}

/** Register /sw.js. Failure is honest and harmless: the app works online. */
async function registerServiceWorker() {
  if (!('serviceWorker' in navigator)) return;
  watchControllerChange(); // once, whatever happens to registration below
  try {
    const registration = await navigator.serviceWorker.register('/sw.js', { scope: '/' });
    watchForUpdates(registration);
  } catch {
    // No service worker: the shell needs the network, and nothing else changes.
  }
}

// ------------------------------------------------------------------ fuel ----

async function loadFuelLocal() {
  const [tokenRow, snapshotRow, pendingRow] = await Promise.all([
    getRecord(state.db, STORE.META, FUEL_META_KEYS.token),
    getRecord(state.db, STORE.META, FUEL_META_KEYS.snapshot),
    getRecord(state.db, STORE.META, FUEL_META_KEYS.pending),
  ]);
  state.fuel.token = tokenRow && tokenRow.value ? tokenRow.value : null;
  state.fuel.snapshot = snapshotRow && snapshotRow.value ? snapshotRow.value : null;
  state.fuel.pending = Array.isArray(pendingRow && pendingRow.value) ? pendingRow.value : [];
}

function fuelSnapshot() {
  const snap = state.fuel.snapshot;
  return {
    me: snap && snap.me ? snap.me : null,
    trucks: snap && Array.isArray(snap.trucks) ? snap.trucks : [],
    entries: snap && Array.isArray(snap.entries) ? snap.entries : [],
  };
}

function apiFuel(path, { method = 'GET', body, token = state.fuel.token } = {}) {
  return api(`${FUEL_API_PREFIX}${path}`, { method, body, token });
}

async function persistFuelPending() {
  await putRecord(state.db, STORE.META, { key: FUEL_META_KEYS.pending, value: state.fuel.pending });
}

function activeTrucks(trucks) {
  return trucks.filter((t) => t.is_active !== 0 && t.is_active !== false);
}

function selectedFuelTruckId(trucks) {
  if (Number.isInteger(state.fuel.truckId) && trucks.some((t) => t.id === state.fuel.truckId)) {
    return state.fuel.truckId;
  }
  return trucks.length ? trucks[0].id : null;
}

function renderFuelNow() {
  const snap = fuelSnapshot();
  const trucks = activeTrucks(snap.trucks);
  const selectedId = selectedFuelTruckId(trucks);
  const now = Date.now();
  const allRows = fuelRows({
    entries: snap.entries, pending: state.fuel.pending, trucks: snap.trucks, limit: 0,
  });
  const recent = allRows.slice(0, 12).map((row) => ({
    key: row.key, pending: row.pending, text: fuelRowText(row, now),
  }));
  const week = fuelTotals(allRows, weekRange(now));
  const month = fuelTotals(allRows, monthRange(now));
  const totalsText = week.fills || month.fills
    ? `${totalsLine('This week', week)} · ${totalsLine('This month', month)}`
    : '';
  renderFuel(state.ui, {
    signedIn: !!state.fuel.token,
    signinBusy: state.fuel.signinBusy,
    signinError: state.fuel.signinError,
    me: snap.me,
    trucks,
    selectedTruckId: selectedId,
    lastOdoText: selectedId === null ? '' : lastOdometerText(allRows, selectedId),
    rows: recent,
    totalsText,
    status: state.fuel.status,
    statusIsError: state.fuel.statusIsError,
    confirm: state.fuel.confirm,
    saveBusy: state.fuel.busy,
  });
}

async function showFuel() {
  state.screen = 'fuel';
  setScreen(state.ui, 'fuel');
  state.ui.syncbar.hidden = !state.token;
  renderFuelNow();
  if (navigator.onLine !== false && state.fuel.token) {
    await pushPendingFuel();
    await refreshFuel();
    if (state.screen === 'fuel') renderFuelNow();
  }
}

async function refreshFuel() {
  if (!state.fuel.token) return;
  let res;
  try {
    res = await apiFuel('/sync');
  } catch {
    return; // offline: the cached snapshot stays
  }
  const outcome = fuelSyncOutcome(res.status, res.body);
  if (outcome.kind === 'reauth') {
    await fuelSessionExpired();
    return;
  }
  if (outcome.kind !== 'ok' || !res.body) {
    state.fuel.status = outcome.message || 'The fuel service had a problem — try again.';
    state.fuel.statusIsError = true;
    return;
  }
  state.fuel.snapshot = {
    me: res.body.me || null,
    trucks: res.body.trucks || [],
    entries: res.body.entries || [],
  };
  await putRecord(state.db, STORE.META, { key: FUEL_META_KEYS.snapshot, value: state.fuel.snapshot });
}

async function fuelSessionExpired() {
  state.fuel.token = null;
  state.fuel.snapshot = null;
  state.fuel.confirm = null;
  state.fuel.status = '';
  state.fuel.statusIsError = false;
  state.fuel.signinError = 'Fuel sign-in expired — sign in again.';
  await putRecord(state.db, STORE.META, { key: FUEL_META_KEYS.token, value: null });
  await putRecord(state.db, STORE.META, { key: FUEL_META_KEYS.snapshot, value: null });
}

async function pushPendingFuel() {
  if (state.fuel.pushing || state.fuel.confirm) return;
  if (!state.fuel.token || navigator.onLine === false) return;
  if (state.fuel.pending.length === 0) return;
  state.fuel.pushing = true;
  try {
    for (const item of [...state.fuel.pending]) {
      let res;
      try {
        res = await apiFuel('/entries', { method: 'POST', body: item });
      } catch {
        return; // no connection — the queue waits for the next online event
      }
      const outcome = fuelSaveOutcome(res.status, res.body);
      if (outcome.kind === 'saved') {
        state.fuel.pending = state.fuel.pending.filter((p) => p.client_uuid !== item.client_uuid);
        await persistFuelPending();
        state.fuel.confirm = null;
        state.fuel.status = outcome.duplicate ? 'That fill was already saved.' : 'Fill saved.';
        state.fuel.statusIsError = false;
        continue;
      }
      if (outcome.kind === 'confirm') {
        state.fuel.confirm = { clientUuid: item.client_uuid, reasons: outcome.reasons };
        state.fuel.status = '';
        state.fuel.statusIsError = false;
        return; // wait for the driver's decision; later fills queue behind it
      }
      if (outcome.kind === 'reauth') {
        await fuelSessionExpired();
        return;
      }
      state.fuel.status = outcome.message;
      state.fuel.statusIsError = true;
      return; // stop; the fill stays queued
    }
  } finally {
    state.fuel.pushing = false;
  }
}

async function fuelSignIn(event) {
  if (event) event.preventDefault();
  if (state.fuel.signinBusy) return;
  const ui = state.ui.fuel;
  const username = ui.username.value.trim();
  const password = ui.password.value;
  const displayName = ui.displayName.value.trim();
  const code = ui.signupCode.value.trim();
  if (!username || !password) {
    state.fuel.signinError = 'Enter your fuel username and password.';
    renderFuelNow();
    return;
  }
  state.fuel.signinBusy = true;
  state.fuel.signinError = null;
  renderFuelNow();
  try {
    const res = code
      ? await apiFuel('/register', {
        method: 'POST',
        token: null,
        body: { username, display_name: displayName || username, password, code },
      })
      : await apiFuel('/login', { method: 'POST', token: null, body: { username, password } });
    const outcome = fuelSignInOutcome(res.status, res.body);
    if (outcome.kind === 'ok') {
      state.fuel.token = outcome.token;
      await putRecord(state.db, STORE.META, { key: FUEL_META_KEYS.token, value: state.fuel.token });
      state.fuel.snapshot = { me: outcome.user, trucks: [], entries: [] };
      ui.password.value = '';
      ui.signupCode.value = '';
      state.fuel.status = '';
      state.fuel.statusIsError = false;
      await pushPendingFuel();
      await refreshFuel();
    } else {
      state.fuel.signinError = outcome.message;
    }
  } catch {
    state.fuel.signinError = 'Could not reach the fuel service — check the signal and try again.';
  } finally {
    state.fuel.signinBusy = false;
    renderFuelNow();
  }
}

async function saveFuel() {
  if (state.fuel.busy || !state.fuel.token) return;
  const ui = state.ui.fuel;
  const trucks = activeTrucks(fuelSnapshot().trucks);
  const draft = buildFuelDraft({
    truckId: selectedFuelTruckId(trucks),
    gallonsText: ui.gallons.value,
    odometerText: ui.odometer.value,
    noOdometer: ui.noOdometer.checked,
    isFull: ui.fullTank.checked,
    note: ui.note.value,
    loggedAt: Date.now(),
    clientUuid: uuid(),
  });
  if (!draft.ok) {
    state.fuel.status = draft.error;
    state.fuel.statusIsError = true;
    renderFuelNow();
    return;
  }
  state.fuel.pending = [...state.fuel.pending, draft.entry];
  await persistFuelPending();
  ui.gallons.value = '';
  ui.odometer.value = '';
  ui.note.value = '';
  state.fuel.status = 'Saving…';
  state.fuel.statusIsError = false;
  state.fuel.busy = true;
  renderFuelNow();
  if (navigator.onLine === false) {
    state.fuel.status = 'Saved on this device — will sync when online.';
    state.fuel.busy = false;
    renderFuelNow();
    return;
  }
  await pushPendingFuel();
  const stillQueued = state.fuel.pending.some((p) => p.client_uuid === draft.entry.client_uuid);
  if (state.fuel.token && !state.fuel.confirm) await refreshFuel();
  if (stillQueued && !state.fuel.confirm && state.fuel.token && !state.fuel.statusIsError) {
    state.fuel.status = 'Saved on this device — will sync when online.';
    state.fuel.statusIsError = false;
  }
  state.fuel.busy = false;
  if (state.screen === 'fuel') renderFuelNow();
}

async function confirmFuelSave() {
  const pendingConfirm = state.fuel.confirm;
  if (!pendingConfirm) return;
  const item = state.fuel.pending.find((p) => p.client_uuid === pendingConfirm.clientUuid);
  state.fuel.confirm = null;
  if (!item) {
    renderFuelNow();
    return;
  }
  item.confirm = true;
  await persistFuelPending();
  if (navigator.onLine === false) {
    state.fuel.status = 'Saved on this device — will sync when online.';
    state.fuel.statusIsError = false;
    renderFuelNow();
    return;
  }
  state.fuel.busy = true;
  renderFuelNow();
  await pushPendingFuel();
  if (!state.fuel.confirm) await refreshFuel();
  state.fuel.busy = false;
  if (state.screen === 'fuel') renderFuelNow();
}

async function cancelFuelConfirm() {
  const pendingConfirm = state.fuel.confirm;
  if (!pendingConfirm) return;
  state.fuel.confirm = null;
  state.fuel.pending = state.fuel.pending.filter((p) => p.client_uuid !== pendingConfirm.clientUuid);
  await persistFuelPending();
  state.fuel.status = 'Fill not saved.';
  state.fuel.statusIsError = false;
  renderFuelNow();
}

async function fuelSignOut() {
  const queued = state.fuel.pending.length;
  if (queued > 0) {
    const warning = `Sign out of Fuel and discard ${queued} unsaved fill${queued === 1 ? '' : 's'}?`;
    if (!window.confirm(warning)) return;
  }
  const token = state.fuel.token;
  try {
    if (token) await apiFuel('/logout', { method: 'POST', token });
  } catch {
    // Best effort — local fuel state is cleared either way.
  }
  state.fuel = freshFuelState();
  await putRecord(state.db, STORE.META, { key: FUEL_META_KEYS.token, value: null });
  await putRecord(state.db, STORE.META, { key: FUEL_META_KEYS.snapshot, value: null });
  await putRecord(state.db, STORE.META, { key: FUEL_META_KEYS.pending, value: [] });
  renderFuelNow();
}

function wireEvents() {
  const ui = state.ui;
  ui.login.form.addEventListener('submit', handleLogin);
  ui.tabs.routes.addEventListener('click', () => { showRoutes(); });
  ui.tabs.fuel.addEventListener('click', () => { showFuel(); });
  ui.fuel.signinForm.addEventListener('submit', fuelSignIn);
  ui.fuel.form.addEventListener('submit', (event) => {
    event.preventDefault();
    saveFuel();
  });
  ui.fuel.truck.addEventListener('change', () => {
    const id = Number(ui.fuel.truck.value);
    if (Number.isInteger(id) && id > 0) {
      state.fuel.truckId = id;
      renderFuelNow();
    }
  });
  ui.fuel.noOdometer.addEventListener('change', () => {
    ui.fuel.odometer.disabled = ui.fuel.noOdometer.checked;
  });
  ui.fuel.confirmSave.addEventListener('click', confirmFuelSave);
  ui.fuel.confirmCancel.addEventListener('click', cancelFuelConfirm);
  ui.fuel.signOut.addEventListener('click', fuelSignOut);
  ui.download.back.addEventListener('click', () => showRoutes());
  ui.download.start.addEventListener('click', startDownload);
  ui.download.continueButton.addEventListener('click', () => showStops());
  ui.stops.back.addEventListener('click', () => showRoutes());
  ui.stops.refresh.addEventListener('click', () => {
    showDownload('Download again to refresh the offline copy.');
  });
  ui.bar.syncButton.addEventListener('click', () => syncAll());
  ui.bar.signout.addEventListener('click', logout);
  ui.detail.back.addEventListener('click', () => showStops());
  ui.detail.maps.addEventListener('click', () => {
    const location = state.detail.location;
    if (location && location.maps_link) window.open(location.maps_link, '_blank', 'noopener');
  });
  ui.detail.save.addEventListener('click', saveNotes);

  const inputs = createCaptureInputs(document);
  inputs.camera.hidden = true;
  inputs.gallery.hidden = true;
  ui.screens.detail.append(inputs.camera, inputs.gallery);
  state.captureInputs = inputs;
  ui.detail.addCamera.addEventListener('click', () => inputs.camera.click());
  ui.detail.addGallery.addEventListener('click', () => inputs.gallery.click());
  for (const input of [inputs.camera, inputs.gallery]) {
    input.addEventListener('change', async (event) => {
      const file = event.target.files && event.target.files[0];
      event.target.value = '';
      if (file) await handleCapturedFile(file);
    });
  }

  ui.routes.list.addEventListener('click', (event) => {
    const card = event.target.closest('.route-card');
    if (!card) return;
    const id = Number(card.dataset.routeId);
    if (Number.isInteger(id)) openRoute(id);
  });

  ui.stops.list.addEventListener('click', (event) => {
    const card = event.target.closest('.stop-card');
    if (!card) return;
    const id = Number(card.dataset.stopId);
    if (Number.isInteger(id)) openDetail(id);
  });

  window.addEventListener('online', () => {
    dispatch({ type: 'online' });
    syncAll();
    if (state.token && state.fuel.token) {
      pushPendingFuel()
        .then(() => refreshFuel())
        .then(() => {
          if (state.screen === 'fuel') renderFuelNow();
        });
    }
  });
  window.addEventListener('offline', () => {
    dispatch({ type: 'offline' });
  });
  ui.updateBanner.button.addEventListener('click', requestUpdate);
}

async function boot() {
  state.ui = mountUi(document);
  wireEvents();
  registerServiceWorker();

  try {
    state.db = await openDb();
  } catch {
    showLogin('This browser cannot open device storage — private mode blocks offline use.');
    return;
  }

  const tokenRow = await getRecord(state.db, STORE.META, 'token');
  const persistedRow = await getRecord(state.db, STORE.META, 'persisted');
  state.token = tokenRow ? tokenRow.value : null;
  if (persistedRow) dispatch({ type: 'persisted', value: persistedRow.value === true });

  await loadBundle();
  await loadFuelLocal();
  if (state.bundle.lastSyncAt) {
    state.bar = { ...state.bar, lastSyncAt: state.bundle.lastSyncAt };
  }

  if (state.token) {
    state.ui.syncbar.hidden = false;
    await showRoutes();
    if (navigator.onLine !== false) await syncAll();
  } else {
    showLogin(navigator.onLine === false ? 'Offline — sign in needs the network once.' : null);
  }

  updatePending();
  renderSyncBar(state.ui, state.bar);
  updateBanner();
}

boot().catch(() => {
  if (state.ui) showLogin('Could not start the app — reload the page.');
});
