// Fuel tab (2026-12-16) — the pure core behind #screen-fuel.
//
// The Fuel tab posts to fuel-log through the route-guide server's same-origin
// proxy. These tests pin the payload shapes (gallons in thousandths, mileage 0
// = no odometer), the 409 confirm_required flow (never auto-confirm), the
// recent-list / totals formatting and the week/month range boundaries.

import test from 'node:test';
import assert from 'node:assert/strict';

import {
  FUEL_API_PREFIX,
  FUEL_META_KEYS,
  buildFuelDraft,
  formatGallons,
  formatWhen,
  fuelSignInOutcome,
  fuelSyncOutcome,
  fuelErrorMessage,
  fuelRowText,
  fuelRows,
  fuelSaveOutcome,
  fuelTotals,
  lastOdometer,
  lastOdometerText,
  monthRange,
  parseGallons,
  parseOdometer,
  totalsLine,
  weekRange,
} from '../public/lib/fuel.js';

const local = (y, mo, d, h = 0, mi = 0) => new Date(y, mo - 1, d, h, mi).getTime();

test('the Fuel tab uses the same-origin proxy prefix and its own meta keys', () => {
  assert.equal(FUEL_API_PREFIX, '/api/fuel');
  assert.deepEqual(FUEL_META_KEYS, {
    token: 'fuelToken',
    snapshot: 'fuelSnapshot',
    pending: 'fuelPending',
  });
});

test('parseGallons converts a decimal string to integer thousandths', () => {
  assert.equal(parseGallons('62.4'), 62400);
  assert.equal(parseGallons('62'), 62000);
  assert.equal(parseGallons('.5'), 500);
  assert.equal(parseGallons('62.45'), 62450);
  assert.equal(parseGallons(' 62.4 '), 62400);
  // rejects
  assert.equal(parseGallons('0'), null);
  assert.equal(parseGallons(''), null);
  assert.equal(parseGallons('abc'), null);
  assert.equal(parseGallons('-3'), null);
  assert.equal(parseGallons('62.4567'), null, 'more than 3 decimals is a typo, not precision');
  assert.equal(parseGallons('62,4'), null);
});

test('parseOdometer accepts digits with optional commas only', () => {
  assert.equal(parseOdometer('184,209'), 184209);
  assert.equal(parseOdometer('184209'), 184209);
  assert.equal(parseOdometer('0'), null, '0 means "no odometer" — never a typed reading');
  assert.equal(parseOdometer('184.5'), null);
  assert.equal(parseOdometer(''), null);
  assert.equal(parseOdometer('18 4209'), null);
});

test('buildFuelDraft builds the fuel-log entry payload or explains the fix', () => {
  const ok = buildFuelDraft({
    truckId: 3,
    gallonsText: '62.4',
    odometerText: '184,209',
    isFull: true,
    note: '  at the yard  ',
    loggedAt: 1700000000000,
    clientUuid: 'uuid-1',
  });
  assert.equal(ok.ok, true);
  assert.deepEqual(ok.entry, {
    truck_id: 3,
    gallons_milli: 62400,
    mileage: 184209,
    is_full: true,
    note: 'at the yard',
    logged_at: 1700000000000,
    client_uuid: 'uuid-1',
  });

  const tankOnly = buildFuelDraft({
    truckId: 3, gallonsText: '16.5', odometerText: '', noOdometer: true, isFull: false,
  });
  assert.equal(tankOnly.ok, true);
  assert.equal(tankOnly.entry.mileage, 0, 'no odometer is mileage 0 (the tank-only convention)');
  assert.equal(tankOnly.entry.is_full, false);
  assert.equal(tankOnly.entry.note, null, 'blank note is null, not an empty string');

  assert.match(buildFuelDraft({ truckId: null, gallonsText: '62', odometerText: '100' }).error, /truck/i);
  assert.match(buildFuelDraft({ truckId: 1, gallonsText: 'abc', odometerText: '100' }).error, /gallons/i);
  assert.match(buildFuelDraft({ truckId: 1, gallonsText: '62', odometerText: '' }).error, /odometer/i);
});

test('fuelSaveOutcome classifies saved / confirm / reauth / error', () => {
  assert.deepEqual(fuelSaveOutcome(201, { id: 9, odometer_reset: false }), {
    kind: 'saved', duplicate: false, id: 9,
  });
  assert.deepEqual(fuelSaveOutcome(200, { id: 9, duplicate: true }), {
    kind: 'saved', duplicate: true, id: 9,
  });
  assert.deepEqual(
    fuelSaveOutcome(409, {
      error: { code: 'confirm_required', reasons: ['Odometer reads 180,000, but last fill was at 184,209.'] },
    }),
    { kind: 'confirm', reasons: ['Odometer reads 180,000, but last fill was at 184,209.'] },
  );
  assert.equal(fuelSaveOutcome(409, { error: { code: 'other' } }).kind, 'error');
  assert.equal(fuelSaveOutcome(401, { error: { code: 'unauthorized', message: 'Session expired' } }).kind, 'reauth');
  const err = fuelSaveOutcome(422, { error: { code: 'bad_truck', message: 'Unknown truck.' } });
  assert.deepEqual(err, { kind: 'error', message: 'Unknown truck.' });
});

test('fuelSyncOutcome and fuelSignInOutcome classify the fuel session calls', () => {
  assert.deepEqual(fuelSyncOutcome(200, { trucks: [], entries: [] }), { kind: 'ok' });
  assert.equal(fuelSyncOutcome(401, { error: { code: 'unauthorized', message: 'Session expired' } }).kind, 'reauth');
  assert.deepEqual(fuelSyncOutcome(502, { error: { code: 'fuel_api_unreachable', message: 'Fuel service is not reachable right now.' } }), {
    kind: 'error', message: 'Fuel service is not reachable right now.',
  });

  assert.deepEqual(
    fuelSignInOutcome(200, { token: 't1', user: { id: 1, username: 'derek' } }),
    { kind: 'ok', token: 't1', user: { id: 1, username: 'derek' } },
  );
  assert.deepEqual(fuelSignInOutcome(201, { token: 't2', user: null }), { kind: 'ok', token: 't2', user: null });
  assert.equal(
    fuelSignInOutcome(401, { error: { code: 'bad_credentials', message: 'Wrong username or password.' } }).kind,
    'error',
  );
  assert.equal(fuelSignInOutcome(200, { ok: true }).kind, 'error', 'a 200 without a token is not a sign-in');
});

test('fuelErrorMessage prefers the server sentence, then status fallbacks', () => {
  assert.equal(
    fuelErrorMessage(401, { error: { code: 'bad_credentials', message: 'Wrong username or password.' } }),
    'Wrong username or password.',
  );
  assert.equal(fuelErrorMessage(401, null), 'Fuel sign-in expired — sign in again.');
  assert.equal(fuelErrorMessage(429, null), 'Too many tries — wait 15 minutes.');
  assert.equal(fuelErrorMessage(502, null), 'The fuel service had a problem — try again.');
  assert.match(fuelErrorMessage(0, null), /queued/i);
  assert.equal(fuelErrorMessage(418, null), 'Request failed (418)');
});

test('fuelRows merges server rows and the offline queue, newest first', () => {
  const entries = [
    { id: 1, truck_id: 1, truck_number: '171', gallons_milli: 62000, mileage: 184209, is_full: 1, logged_at: 5000, mpg: 7.1, interval_miles: 410, user_name: 'Derek' },
    { id: 2, truck_id: 1, truck_number: '171', gallons_milli: 10000, mileage: 0, is_full: 0, logged_at: 1000, deleted_at: 123, user_name: 'Derek' },
    { id: 3, truck_id: 2, truck_number: '190', gallons_milli: 48000, mileage: 102311, is_full: 1, logged_at: 3000, mpg: null, interval_miles: null, user_name: 'Jeff' },
  ];
  const pending = [
    { client_uuid: 'p1', truck_id: 2, gallons_milli: 41500, mileage: 102400, is_full: 1, logged_at: 4000 },
  ];
  const rows = fuelRows({ entries, pending, trucks: [{ id: 1, number: '171' }, { id: 2, number: '190' }] });
  assert.deepEqual(rows.map((r) => r.key), ['server-1', 'pending-p1', 'server-3']);
  assert.equal(rows[1].pending, true);
  assert.equal(rows[1].truck, '190');
  assert.equal(rows[0].truck, '171');
  assert.equal(rows[0].mpg, 7.1);
  assert.equal(fuelRows({ entries, pending, trucks: [], limit: 2 }).length, 2, 'limit applies after sorting');
  assert.equal(fuelRows({ entries, pending, trucks: [], limit: 0 }).length, 3, 'limit 0 = no limit');
});

test('fuelRowText shows the small detail line', () => {
  const now = local(2026, 12, 16, 12, 0);
  const row = {
    loggedAt: local(2026, 12, 16, 10, 42), truck: '171', gallonsMilli: 62400,
    mileage: 184209, mpg: 7.1, pending: false,
  };
  assert.equal(
    fuelRowText(row, now),
    'Today 10:42 AM · 171 · 62.4 gal · 184,209 mi · 7.1 mpg',
  );
  const yesterday = { ...row, loggedAt: local(2026, 12, 15, 9, 5), mpg: null, mileage: 0 };
  assert.equal(
    fuelRowText(yesterday, now),
    'Yesterday 9:05 AM · 171 · 62.4 gal · no odometer',
  );
  const older = { ...row, loggedAt: local(2026, 12, 14, 20, 15), pending: true };
  assert.equal(
    fuelRowText(older, now),
    'Dec 14, 8:15 PM · 171 · 62.4 gal · 184,209 mi · 7.1 mpg · queued — will sync',
  );
});

test('weekRange is Monday 00:00 -> next Monday 00:00 (local)', () => {
  // 2026-12-16 is a Wednesday.
  const { from, to } = weekRange(local(2026, 12, 16, 22, 10));
  assert.equal(from, local(2026, 12, 14, 0, 0));
  assert.equal(to, local(2026, 12, 21, 0, 0));
  // Sunday belongs to the week that started the Monday before.
  const sunday = weekRange(local(2026, 12, 20, 23, 59));
  assert.equal(sunday.from, local(2026, 12, 14, 0, 0));
  // Monday 00:00 belongs to the new week.
  const monday = weekRange(local(2026, 12, 21, 0, 0));
  assert.equal(monday.from, local(2026, 12, 21, 0, 0));
});

test('monthRange is the 1st -> the 1st of next month (local)', () => {
  const dec = monthRange(local(2026, 12, 16, 22, 10));
  assert.equal(dec.from, local(2026, 12, 1, 0, 0));
  assert.equal(dec.to, local(2027, 1, 1, 0, 0));
});

test('fuelTotals sums the range and totalsLine formats it', () => {
  const rows = [
    { loggedAt: local(2026, 12, 16, 10, 0), gallonsMilli: 62400, miles: 410 },
    { loggedAt: local(2026, 12, 15, 10, 0), gallonsMilli: 48000, miles: null },
    { loggedAt: local(2026, 11, 30, 10, 0), gallonsMilli: 100000, miles: 300 },
  ];
  const week = fuelTotals(rows, weekRange(local(2026, 12, 16, 12, 0)));
  assert.equal(week.fills, 2);
  assert.equal(week.gallonsMilli, 110400);
  assert.equal(week.gallons, 110.4);
  assert.equal(week.miles, 410, 'null miles (partial / no odometer) count as zero');
  assert.equal(totalsLine('This week', week), 'This week: 110.4 gal · 2 fills · 410 mi');

  const month = fuelTotals(rows, monthRange(local(2026, 12, 16, 12, 0)));
  assert.equal(month.fills, 2, 'November falls outside December');

  const one = fuelTotals(rows.slice(1, 2), weekRange(local(2026, 12, 16, 12, 0)));
  assert.equal(totalsLine('This week', one), 'This week: 48 gal · 1 fill');
});

test('formatGallons trims trailing zeros', () => {
  assert.equal(formatGallons(62400), '62.4');
  assert.equal(formatGallons(62000), '62');
  assert.equal(formatGallons(62450), '62.45');
  assert.equal(formatGallons(505), '0.505');
});

test('formatWhen says Today / Yesterday / a dated time (local)', () => {
  const now = local(2026, 12, 16, 12, 0);
  assert.equal(formatWhen(local(2026, 12, 16, 0, 5), now), 'Today 12:05 AM');
  assert.equal(formatWhen(local(2026, 12, 15, 23, 59), now), 'Yesterday 11:59 PM');
  assert.equal(formatWhen(local(2026, 12, 15, 0, 0), now), 'Yesterday 12:00 AM');
  assert.equal(formatWhen(local(2026, 12, 13, 8, 15), now), 'Dec 13, 8:15 AM');
});

test('lastOdometer is the highest real odometer for that truck only', () => {
  const rows = fuelRows({
    entries: [
      { id: 1, truck_id: 1, truck_number: '171', gallons_milli: 1, mileage: 184209, logged_at: 1 },
      { id: 2, truck_id: 1, truck_number: '171', gallons_milli: 1, mileage: 180000, logged_at: 2 },
      { id: 3, truck_id: 1, truck_number: '171', gallons_milli: 1, mileage: 0, logged_at: 3 },
      { id: 4, truck_id: 2, truck_number: '190', gallons_milli: 1, mileage: 999999, logged_at: 4 },
    ],
    pending: [],
  });
  assert.equal(lastOdometer(rows, 1), 184209);
  assert.equal(lastOdometerText(rows, 1), 'last odometer 184,209');
  assert.equal(lastOdometerText(rows, 3), 'no odometer on file');
});
