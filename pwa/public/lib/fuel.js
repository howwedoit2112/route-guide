// fuel.js — the Fuel tab's pure core (2026-12-16).
//
// The Route Guide PWA gained a Fuel tab that talks to the fuel-log API through
// this server's same-origin proxy (`/api/fuel/*` -> 127.0.0.1:9120). Every
// decision the tab makes lives here so app.js stays glue and ui.js stays DOM:
//
//   parseGallons / parseOdometer / buildFuelDraft — input -> fuel-log's entry
//     payload (gallons are integer THOUSANDTHS, mileage 0 = no odometer).
//   fuelSaveOutcome / fuelErrorMessage — the fuel API's two envelopes: a save
//     is 200/201, a suspicious fill is 409 {error:{code:'confirm_required',
//     reasons:[...]}} which needs a "Save anyway" (the same confirm flag the
//     Android app sends), 401 is a dead fuel session, anything else is an error.
//   fuelRows / fuelRowText — the recent-fills list (server rows + queued
//     offline rows, tombstones excluded, newest first).
//   weekRange / monthRange / fuelTotals / totalsLine — "This week / This month".
//   lastOdometer — what the truck picker shows under the select.
//
// Mileage/gallons maths on the SERVER (miles, MPG) is not re-done here: rows
// read `mpg` and `interval_miles` straight from the server's entry views.

export const FUEL_API_PREFIX = '/api/fuel';
export const FUEL_META_KEYS = Object.freeze({
  token: 'fuelToken',
  snapshot: 'fuelSnapshot',
  pending: 'fuelPending',
});

// --------------------------------------------------------------- parsing ----

/** "62.4" -> 62400 (thousandths). Only a positive number with <=3 decimals. */
export function parseGallons(text) {
  const cleaned = String(text ?? '').trim();
  if (!/^(?:\d+(?:\.\d{0,3})?|\.\d{1,3})$/.test(cleaned)) return null;
  const value = Number(cleaned);
  if (!Number.isFinite(value) || value <= 0) return null;
  const milli = Math.round(value * 1000);
  return milli > 0 ? milli : null;
}

/** "184,209" / "184209" -> 184209. Digits only (commas allowed); null otherwise. */
export function parseOdometer(text) {
  const cleaned = String(text ?? '').trim().replace(/,/g, '');
  if (!/^\d+$/.test(cleaned)) return null;
  const value = Number(cleaned);
  if (!Number.isSafeInteger(value) || value <= 0) return null;
  return value;
}

/**
 * buildFuelDraft(...) -> {ok:true, entry} | {ok:false, error}.
 * `entry` is exactly the POST /api/fuel/entries body (client_uuid makes a
 * retry idempotent; mileage 0 = "no odometer", the tank-only convention).
 */
export function buildFuelDraft({
  truckId = null,
  gallonsText = '',
  odometerText = '',
  noOdometer = false,
  isFull = true,
  note = '',
  loggedAt = null,
  clientUuid = null,
} = {}) {
  if (!Number.isInteger(truckId) || truckId <= 0) {
    return { ok: false, error: 'Pick a truck first.' };
  }
  const gallonsMilli = parseGallons(gallonsText);
  if (gallonsMilli === null) {
    return { ok: false, error: 'Enter gallons like 62.4.' };
  }
  let mileage = 0;
  if (!noOdometer) {
    const odometer = parseOdometer(odometerText);
    if (odometer === null) {
      return { ok: false, error: 'Enter the odometer, or turn on No odometer.' };
    }
    mileage = odometer;
  }
  const entry = {
    truck_id: truckId,
    gallons_milli: gallonsMilli,
    mileage,
    is_full: !!isFull,
    note: String(note ?? '').trim() || null,
    logged_at: Number.isFinite(loggedAt) ? loggedAt : Date.now(),
    client_uuid: clientUuid || null,
  };
  return { ok: true, entry };
}

// ---------------------------------------------------------- save outcome ----

export function fuelErrorMessage(status, body = null) {
  const err = body && typeof body === 'object' ? body.error : null;
  if (err && typeof err === 'object' && typeof err.message === 'string' && err.message) {
    return err.message;
  }
  const code = typeof err === 'string' ? err : (err && typeof err.code === 'string' ? err.code : null);
  if (code) {
    const human = code.replaceAll('_', ' ').trim();
    if (human) return human;
  }
  if (status === 401) return 'Fuel sign-in expired — sign in again.';
  if (status === 403) return 'not allowed';
  if (status === 429) return 'Too many tries — wait 15 minutes.';
  if (status === 404) return 'that item no longer exists';
  if (status >= 500) return 'The fuel service had a problem — try again.';
  if (status === null || status === undefined || status === 0) {
    return 'No connection — the fill is queued and will sync when you are online.';
  }
  return `Request failed (${status})`;
}

/**
 * fuelSaveOutcome(status, body) -> {kind:'saved'|'confirm'|'reauth'|'error', ...}
 * The 409 confirm_required flow is fuel-log's odometer-jump / odometer-back /
 * big-gallons warning: show the reasons and let the driver decide — never
 * auto-confirm.
 */
export function fuelSaveOutcome(status, body = null) {
  if (status === 200 || status === 201) {
    return {
      kind: 'saved',
      duplicate: !!(body && body.duplicate),
      id: body && typeof body === 'object' ? body.id ?? null : null,
    };
  }
  if (
    status === 409
    && body && typeof body === 'object'
    && body.error && typeof body.error === 'object'
    && body.error.code === 'confirm_required'
  ) {
    const reasons = Array.isArray(body.error.reasons)
      ? body.error.reasons.filter((r) => typeof r === 'string' && r.trim())
      : [];
    return { kind: 'confirm', reasons };
  }
  if (status === 401) return { kind: 'reauth', message: fuelErrorMessage(401, body) };
  return { kind: 'error', message: fuelErrorMessage(status, body) };
}

/** GET /api/fuel/sync -> {kind:'ok'} | {kind:'reauth'} | {kind:'error', message}. */
export function fuelSyncOutcome(status, body = null) {
  if (status === 200) return { kind: 'ok' };
  if (status === 401) return { kind: 'reauth', message: fuelErrorMessage(401, body) };
  return { kind: 'error', message: fuelErrorMessage(status, body) };
}

/** POST /api/fuel/login or /register -> {kind:'ok', token, user} | {kind:'error', message}. */
export function fuelSignInOutcome(status, body = null) {
  if (
    (status === 200 || status === 201)
    && body && typeof body === 'object'
    && typeof body.token === 'string' && body.token
  ) {
    return { kind: 'ok', token: body.token, user: body.user || null };
  }
  return { kind: 'error', message: fuelErrorMessage(status, body) };
}

// ------------------------------------------------------------- formatting ----

/** 62400 -> "62.4", 62000 -> "62", 62450 -> "62.45". */
export function formatGallons(milli) {
  const value = Math.round(Number(milli) || 0) / 1000;
  return value.toFixed(3).replace(/\.?0+$/, '');
}

function pad2(n) {
  return String(n).padStart(2, '0');
}

function clock12(ms) {
  const d = new Date(ms);
  const hours = d.getHours() % 12 || 12;
  const ampm = d.getHours() < 12 ? 'AM' : 'PM';
  return `${hours}:${pad2(d.getMinutes())} ${ampm}`;
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/** "Today 10:42 AM" / "Yesterday 9:05 AM" / "Dec 14, 8:15 AM" (device-local). */
export function formatWhen(ms, now = Date.now()) {
  const then = new Date(ms);
  const today = new Date(now);
  const startOfToday = new Date(today.getFullYear(), today.getMonth(), today.getDate()).getTime();
  const startOfYesterday = startOfToday - 24 * 60 * 60 * 1000;
  if (ms >= startOfToday) return `Today ${clock12(ms)}`;
  if (ms >= startOfYesterday) return `Yesterday ${clock12(ms)}`;
  return `${MONTHS[then.getMonth()]} ${then.getDate()}, ${clock12(ms)}`;
}

const NUMBER_FMT = new Intl.NumberFormat('en-US');

// -------------------------------------------------------------- the list ----

/**
 * fuelRows(...) -> normalized rows for the recent-fills list, newest first.
 * Server rows are the /api/fuel/sync entry views (tombstones skipped); pending
 * rows are the offline queue (client_uuid + payload). `limit: 0` = no limit.
 */
export function fuelRows({ entries = [], pending = [], trucks = [], limit = 12 } = {}) {
  const truckNumbers = new Map((trucks || []).map((t) => [t.id, t.number]));
  const rows = [];
  for (const e of entries || []) {
    if (!e || e.deleted_at) continue;
    rows.push({
      key: `server-${e.id}`,
      pending: false,
      truckId: e.truck_id,
      truck: e.truck_number || truckNumbers.get(e.truck_id) || '?',
      gallonsMilli: e.gallons_milli,
      mileage: Number.isFinite(e.mileage) ? e.mileage : 0,
      isFull: !!e.is_full,
      mpg: typeof e.mpg === 'number' ? e.mpg : null,
      miles: typeof e.interval_miles === 'number' ? e.interval_miles : null,
      loggedAt: e.logged_at,
      note: e.note || '',
      driver: e.user_name || '',
    });
  }
  for (const p of pending || []) {
    rows.push({
      key: `pending-${p.client_uuid}`,
      pending: true,
      truckId: p.truck_id,
      truck: truckNumbers.get(p.truck_id) || `#${p.truck_id}`,
      gallonsMilli: p.gallons_milli,
      mileage: Number.isFinite(p.mileage) ? p.mileage : 0,
      isFull: !!p.is_full,
      mpg: null,
      miles: null,
      loggedAt: p.logged_at,
      note: p.note || '',
      driver: '',
    });
  }
  rows.sort((a, b) => (b.loggedAt || 0) - (a.loggedAt || 0));
  return limit > 0 ? rows.slice(0, limit) : rows;
}

export function fuelRowText(row, now = Date.now()) {
  const parts = [formatWhen(row.loggedAt, now), row.truck, `${formatGallons(row.gallonsMilli)} gal`];
  parts.push(row.mileage > 0 ? `${NUMBER_FMT.format(row.mileage)} mi` : 'no odometer');
  if (row.mpg !== null && row.mpg !== undefined) parts.push(`${Number(row.mpg).toFixed(1)} mpg`);
  if (row.pending) parts.push('queued — will sync');
  return parts.join(' · ');
}

// ---------------------------------------------------------------- totals ----

/** Local Mon 00:00 -> next Mon 00:00, in ms. */
export function weekRange(now = Date.now()) {
  const d = new Date(now);
  const mondayOffset = (d.getDay() + 6) % 7; // Mon=0 … Sun=6
  const from = new Date(d.getFullYear(), d.getMonth(), d.getDate() - mondayOffset).getTime();
  const to = new Date(d.getFullYear(), d.getMonth(), d.getDate() - mondayOffset + 7).getTime();
  return { from, to };
}

/** Local 1st of the month 00:00 -> 1st of next month 00:00, in ms. */
export function monthRange(now = Date.now()) {
  const d = new Date(now);
  const from = new Date(d.getFullYear(), d.getMonth(), 1).getTime();
  const to = new Date(d.getFullYear(), d.getMonth() + 1, 1).getTime();
  return { from, to };
}

export function fuelTotals(rows = [], { from = -Infinity, to = Infinity } = {}) {
  let gallonsMilli = 0;
  let fills = 0;
  let miles = 0;
  for (const row of rows || []) {
    if (!(row.loggedAt >= from && row.loggedAt < to)) continue;
    gallonsMilli += row.gallonsMilli || 0;
    fills += 1;
    if (Number.isFinite(row.miles)) miles += row.miles;
  }
  return { gallonsMilli, gallons: gallonsMilli / 1000, fills, miles };
}

export function totalsLine(label, totals) {
  const fills = `${totals.fills} ${totals.fills === 1 ? 'fill' : 'fills'}`;
  const miles = totals.miles > 0 ? ` · ${NUMBER_FMT.format(totals.miles)} mi` : '';
  return `${label}: ${formatGallons(totals.gallonsMilli)} gal · ${fills}${miles}`;
}

/** Highest odometer on file for one truck (0/no-odometer rows ignored). */
export function lastOdometer(rows = [], truckId = null) {
  let max = null;
  for (const row of rows || []) {
    if (row.truckId !== truckId) continue;
    if (!Number.isFinite(row.mileage) || row.mileage <= 0) continue;
    if (max === null || row.mileage > max) max = row.mileage;
  }
  return max;
}

export function lastOdometerText(rows = [], truckId = null) {
  const last = lastOdometer(rows, truckId);
  return last === null ? 'no odometer on file' : `last odometer ${NUMBER_FMT.format(last)}`;
}
