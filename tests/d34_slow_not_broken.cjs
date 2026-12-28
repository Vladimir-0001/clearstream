// Day 34, UI team (lead, batch 6; docs/UI.md "Day 34: slow is not broken"): the iPhone said "This file couldn’t be
// converted" while the library was only slow (sandbox, a busy desktop: the part wasn't made in time). The start's tries
// ran out at the re-encode and the last card blamed the file with no proof. That card now needs proof (a 422 from the
// NAS's conversion, or the browser refusing what arrived); a slow library gets the calm wait line and one more start,
// then a calm card with Try again. Round 2 (the desk's review): an encoder that failed before the first frame and a
// missing file (404) have honest cards of their own, any other fatal hls.js error than the network's is the format, and
// the calm retry starts the light way (no forced re-encode). Run: node --test tests/d34_slow_not_broken.cjs (LANG=en_US.UTF-8 TZ=UTC, as CI).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { player } = require('./player_harness.js');

const CONVERTED = /couldn.t be converted/;
const CALM = 'Your library is slow to answer — it’ll keep going.';

function reporting(t) {
  const reports = [], api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'POST' && /\/diagnostic$/.test(url) && opts.json?.damaged_at !== undefined) reports.push(opts.json);
    return api(url, opts);
  };
  return reports;
}

const SLOW_END = { title: 'Your library is slow right now', text: 'It’s taking longer than usual. Try again in a moment, or come back to it later.', buttons: ['Try again', 'Close'] };
const NO_404 = { ok: false, status: 404 };

// Sessions start, but the first `bad` sessions' playlists answer 404 with no word on why (no x-clearstream-ended: the
// part wasn't made in time); later ones answer.
function slowPlaylists(bad = Infinity) {
  let made = 0;
  const t = player({ position: 600, session: (r) => ({ session: `s${++made}`, playlist: `/api/media/hls/s${made}/index.m3u8`, start: t.start(r), timeline: 'event' }),
    playlist: (u) => (/\/stats/.test(u) || made <= bad ? NO_404 : { ok: true, status: 200 }) });
  return t;
}

async function until(t, done, rounds = 60) {
  for (let i = 0; i < rounds && !done(); i++) { await t.answer(); await t.advance(1000); }
}

// Runs `t` to its card, noting how many sessions were asked for when the calm line first showed.
async function slowRun(t, rounds) {
  const run = { reports: reporting(t), pressed: [], calmAt: null };
  t.ctx.pressPlay = (...args) => { run.pressed.push(args); };
  await t.open();
  t.watchNote(() => { if (run.calmAt === null && t.say() === CALM) run.calmAt = t.requests.length; });
  await until(t, () => t.card(), rounds);
  return run;
}

function calmEnd(t, run) {
  assert.notEqual(run.calmAt, null, 'the calm wait line came first');
  const after = t.requests.slice(run.calmAt);
  assert.ok(after.length > 0, 'a retry: a new session after the calm line');
  assert.ok(after.every((r) => t.start(r) === 600), 'at the same spot');
  assert.ok(after.every((r) => !/force=true/.test(r.path)), `the retry starts the light way, never a forced re-encode: ${after.map((r) => r.path)}`);
  assert.deepEqual(t.card(), SLOW_END);
  assert.ok(!CONVERTED.test(t.card().title));
  assert.equal(run.pressed.length, 0, 'no fresh copy: the copy is fine');
  assert.deepEqual(run.reports.filter((r) => r.reason === 'unplayable'), [], 'no mark in Library health');
}

test('slow: playlists that keep answering 404 with no word on why get the calm line, one light retry, then the calm card', async () => {
  const t = slowPlaylists();
  calmEnd(t, await slowRun(t));
});

test('slow: a start whose data never comes (the stall watchdog) ends on the same calm card, never "couldn’t be converted"', async () => {
  const t = player({ position: 600, watchdog: true });
  calmEnd(t, await slowRun(t, 600)); // the watchdog's own waits: a virtual second a round
});

test('slow: the calm retry that then starts plays on, with no card', async () => {
  const t = slowPlaylists(4); // the copy's three tries and the re-encode fail; the calm retry's session answers
  await t.open();
  await until(t, () => t.card() || t.requests.length > 4);
  await t.answer();
  assert.equal(t.card(), undefined, JSON.stringify(t.card()));
  assert.equal(t.requests.length, 5, 'the retry asked for one session');
  assert.ok(!/force=true/.test(t.requests[4].path), t.requests[4].path);
  assert.equal(t.say(), CALM);
  await t.plays(1.2);
  assert.equal(t.card(), undefined);
});

test('broken: an encoder that fails before the first frame (x-clearstream-ended: encoder) is a conversion failure, as before', async () => {
  const t = player({ position: 600, playlist: (u) => (/\/stats/.test(u) ? NO_404 : { ...NO_404, headers: { 'x-clearstream-ended': 'encoder' } }) });
  const reports = reporting(t);
  await t.open();
  await until(t, () => t.card());
  const card = t.card();
  assert.equal(card?.title, 'This file couldn’t be converted');
  assert.deepEqual(card.buttons, ['Try again', 'Close', 'Download file']);
  assert.equal(t.requests.length, 4, 'the steps as before: three tries of the copy, then the re-encode');
  assert.deepEqual(reports.filter((r) => r.reason === 'unplayable'), [], 'no proof from the NAS: no mark');
});

test('broken: a file the NAS can’t find (404 "File is missing") says so at once, never slow or "couldn’t be converted"', async () => {
  const t = player({ position: 600, session: () => Object.assign(new Error('File is missing; try re-indexing'), { status: 404 }) });
  await t.open();
  await until(t, () => t.card());
  assert.deepEqual(t.card(), { title: 'This file isn’t in your library any more', text: 'It may have been moved or deleted.', buttons: ['Close'] });
  assert.equal(t.requests.length, 1, 'no conversion steps for a file that isn’t there');
});

test('broken: any other 4xx from the session ask blames the library with its number, never slow', async () => {
  const t = player({ position: 600, session: () => Object.assign(new Error('Bad request'), { status: 400 }) });
  await t.open();
  await until(t, () => t.card());
  assert.equal(t.card()?.title, 'Something went wrong with your library');
  assert.match(t.card().text, /\(error 400\)/);
});

test('broken: the NAS refusing the conversion (422) is still proof', async () => {
  const t = player({ position: 600, session: () => Object.assign(new Error('This file couldn’t be converted for playback'), { status: 422 }) });
  const reports = reporting(t);
  await t.open();
  await until(t, () => t.card());
  assert.ok(t.card(), 'a card');
  assert.notEqual(t.card().title, 'Your library is slow right now');
  assert.equal(reports.filter((r) => r.reason === 'unplayable').length, 1, 'marked in Library health');
});

test('broken: the browser refusing what the re-encode sent still hears "This file couldn’t be converted"', async () => {
  const t = player();
  await t.open();
  await t.answer();
  for (let i = 0; i < 2; i++) t.client().raise({ fatal: true, type: 'mediaError', details: 'bufferAddCodecError' });
  await t.answer();
  for (let i = 0; i < 6 && !t.card(); i++) {
    t.client().raise({ fatal: true, type: 'mediaError', details: 'bufferAddCodecError' });
    await t.answer();
  }
  assert.equal(t.card()?.title, 'This file couldn’t be converted');
});

test('broken: hls.js\'s other fatal errors (its transmuxer\'s internalException) are the format, never slow', async () => {
  const t = player();
  await t.open();
  await t.answer();
  for (let i = 0; i < 6 && !t.card(); i++) {
    t.client().raise({ fatal: true, type: 'otherError', details: 'internalException' });
    await t.answer();
  }
  assert.equal(t.card()?.title, 'This file couldn’t be converted');
});
