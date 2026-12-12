// Day 5, review-fix team (docs/IOS-PLAYBACK.md "Day 5: review fixes"): the two reviews of fb5f97f..ab97500. The real
// openPlayer in the shared harness (tests/player_harness.js), the stall watchdog on; the admin health view in headless
// Chrome (tests/sheet_browser.js).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d5_review.cjs
// R1  the encoder stopped: the spot named (and the second-stop rule) is where its playlist ended, not this buffer's end;
//     a playlist 404 leaves hls.js loading, a fragment it never wrote stops it
// R2  this device's copy_refused memory holds 30 days, then goes
// R3  F1: a seek outside what is held after the encoder stopped starts again there at once, never "Reconnecting…"
// R4  F3: recover's wait drops the reload only when the element is where the reload would start
// R5  F2: a seek still waiting at 15 s says "Still loading this part…", which goes when it lands
// R6  F8: after Confirm or Clear in Settings → Library health, the focus goes to the next button or the file's heading
const { test } = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');
const { launch, chrome, reply, DEFAULTS } = require('./sheet_browser.js');

const buffered = (from, to) => ({ length: 1, start: () => from, end: () => to });
const ENDED = { status: 404, getResponseHeader: (k) => (k.toLowerCase() === 'x-clearstream-ended' ? 'encoder' : null) };
const playlistEnded = () => ({ type: 'networkError', details: 'levelLoadError', fatal: true, response: { code: 404 }, networkDetails: ENDED });
const RESTART = /^Your library stopped preparing the film at (\d+:\d\d)\. Starting it again…/;

function player(options = {}) {
  const t = harness.player({ watchdog: true, ...options, context: { responses: new Map(), HEALTH_URL: '/api/health', ...options.context } });
  t.Hls.Events.LEVEL_LOADED = 'hlsLevelLoaded'; // hls.js's names; the shared fake has neither
  t.Hls.Events.FRAG_LOADING = 'hlsFragLoading';
  const api = t.ctx.api;
  t.reports = [];
  t.ctx.api = (url, opts = {}) => {
    if (/\/diagnostic$/.test(url)) t.reports.push(opts.json);
    return api(url, opts);
  };
  return t;
}
// hls.js loaded this load's event playlist, listed to `edge` seconds of its timeline (a live LevelDetails).
const listed = (t, edge) => t.client().fire('hlsLevelLoaded', { details: { live: true, edge, fragments: [{ start: edge - 2, duration: 2 }] } });
const spyStops = (t) => { const c = t.client(); c.stops = 0; c.stopLoad = () => { c.stops += 1; }; return c; };
async function playThrough(t, from, to) {
  const v = t.video(), notes = [];
  for (let at = from; at <= to; at += 1) {
    v.currentTime = at;
    v.emit('timeupdate');
    await t.advance(1000);
    notes.push(t.note());
  }
  return notes;
}

// ---------- R1

test('R1. a playlist 404 with 5 s held and the listing 40 s ahead: the damage names 1:30, where it stopped (the words, day 7: where it starts again)', async () => {
  const t = player({ position: 40 });
  await t.open();
  await t.answer();
  await t.plays(10); // 0:50
  listed(t, 50); // its playlist was listed to 1:30
  const c = spyStops(t);
  const v = t.video();
  v.readyState = 4;
  v.buffered = buffered(0, 15); // a slow link: to 0:55 only
  t.client().raise(playlistEnded());
  await t.flush();
  assert.equal(c.stops, 0, 'a playlist error leaves hls.js loading what it listed');
  await playThrough(t, 10, 14);
  v.currentTime = 14.8;
  await t.advance(1000);
  assert.equal(t.requests.length, 2);
  assert.equal(t.start(t.requests[1]), 54.8, 'it starts again where this load ran out');
  // Day 7 (U7-4, tests/d7_followup.cjs E1): the words name where the picture stopped and starts again; the damage below
  // is still named where the encoder stopped.
  assert.equal(RESTART.exec(t.note())?.[1], '0:54', `named where it starts again: ${t.note()}`);
  // The new session's encoder stops at the same spot: 35 s of film after where it started, past ENCODER_AGAIN of it.
  await t.answer();
  await t.plays(0);
  listed(t, 35.2); // to 1:30 again
  v.buffered = buffered(0, 35.2);
  await playThrough(t, 1, 34);
  v.currentTime = 34.9;
  t.client().raise(playlistEnded());
  await t.flush();
  assert.equal(t.requests.length, 3);
  assert.match(t.requests[2].path, /force=true/, 'damage: the re-encode');
  assert.ok(Math.abs(t.start(t.requests[2]) - 89.7) < 0.01, 'from where the film is');
  assert.match(t.note(), /^This copy is damaged at 1:30\./);
});

test('R1. a fragment it never wrote: hls.js stops loading, and that fragment is the spot', async () => {
  const t = player({ position: 40 });
  await t.open();
  await t.answer();
  await t.plays(10);
  const c = spyStops(t);
  t.video().buffered = buffered(0, 10.2);
  t.client().raise({ type: 'networkError', details: 'fragLoadError', fatal: false, frag: { start: 47.5, duration: 2 }, response: { code: 404 }, networkDetails: ENDED });
  await t.flush();
  assert.equal(c.stops, 1);
  assert.equal(t.start(t.requests[1]), 50, 'nothing more held: at once, where the film is');
  assert.equal(RESTART.exec(t.note())?.[1], '0:50'); // day 7: where it starts again (the spot, 1:27, is for damage)
});

test('R1. no listing known (Apple\'s player, an older hls.js): the spot is where it ran out, as before', async () => {
  const t = player({ position: 40 });
  await t.open();
  await t.answer();
  await t.plays(10);
  t.video().buffered = buffered(0, 10.2);
  t.client().raise(playlistEnded());
  await t.flush();
  assert.equal(RESTART.exec(t.note())?.[1], '0:50');
});

// ---------- R2

const REFUSED_KEY = 'clearstream.player.copy-refused:1:1';
test('R2. this device\'s copy_refused memory: a fresh one starts converted, one 31 days old (or the old "1") is dropped', async () => {
  for (const [age, converted] of [[1, true], [29, true], [31, false]]) {
    const t = harness.player({ apple: true, info: { mode: 'remux' } });
    t.storage.set(REFUSED_KEY, String(t.now() - age * 86400000));
    await t.open();
    assert.equal(/force=true/.test(t.requests[0].path), converted, `${age} days`);
    assert.equal(t.storage.has(REFUSED_KEY), converted, `${age} days: kept only while it counts`);
  }
  const t = harness.player({ apple: true, info: { mode: 'remux' } });
  t.storage.set(REFUSED_KEY, '1'); // the first day-5 build's value (never deployed): no time, so expired
  await t.open();
  assert.doesNotMatch(t.requests[0].path, /force=true/);
});

// ---------- R3

test('R3. F1: after the encoder stopped, a seek outside what is held starts again there at once; one inside waits', async () => {
  const t = player({ position: 40 });
  await t.open();
  await t.answer();
  await t.plays(10);
  const v = t.video();
  v.readyState = 4;
  v.buffered = buffered(0, 30);
  t.client().raise(playlistEnded());
  await t.flush();
  v.currentTime = 20; // inside: it lands in what arrived
  v.seeking = true;
  v.emit('seeking');
  await t.advance(2000);
  assert.equal(t.requests.length, 1, 'a seek inside what is held waits for it');
  v.seeking = false;
  v.emit('seeked');
  v.currentTime = 50; // 1:30, outside
  v.seeking = true;
  v.emit('seeking');
  await t.advance(1000);
  assert.equal(t.requests.length, 2, 'started again at once');
  assert.equal(t.start(t.requests[1]), 90);
  assert.match(t.note(), RESTART);
  assert.doesNotMatch(t.note(), /Reconnecting/);
});

// ---------- R4

test('R4. F3: a seek given up lands during recover\'s wait, but somewhere else: the reload still goes', async () => {
  for (const [landsAt, reloads] of [[30, false], [0, true]]) {
    const t = player({ position: 60, info: { mode: 'transcode' } });
    await t.open();
    await t.answer();
    await t.plays(0);
    const v = t.video();
    v.readyState = 4;
    v.paused = true;
    v.currentTime = 30; // the viewer's seek to 1:30 that gets nothing
    v.seeking = true;
    v.emit('seeking');
    let landed = false;
    for (let i = 0; i < 80 && !landed; i++) {
      await t.advance(250);
      if (/Reconnecting/.test(t.note())) {
        v.seeking = false;
        v.currentTime = landsAt;
        v.emit('seeked');
        landed = true;
      }
    }
    assert.ok(landed, 'the seek rule gave up');
    await t.advance(20000);
    assert.equal(t.requests.length, reloads ? 2 : 1, `landed at ${60 + landsAt}`);
    if (reloads) assert.equal(t.start(t.requests[1]), 90, 'at the seek\'s target');
  }
});

// ---------- R5

test('R5. F2: a seek still waiting (data arriving) says so at 15 s, and the words go when it lands', async () => {
  const t = player({ position: 60, info: { mode: 'transcode' } });
  await t.open();
  await t.answer();
  await t.plays(0);
  const v = t.video();
  v.readyState = 4;
  v.currentTime = 30;
  v.seeking = true;
  v.emit('seeking');
  for (let i = 0; i < 7; i++) { v.emit('progress'); await t.advance(2000); }
  assert.equal(t.note(), '', 'nothing at 14 s');
  v.emit('progress');
  await t.advance(2000);
  assert.equal(t.note(), 'Still loading this part…');
  assert.equal(t.requests.length, 1, 'still the same session');
  v.seeking = false;
  v.emit('seeked');
  await t.flush();
  assert.equal(t.note(), '', 'landed: the words go');
});

test('R5. F2: before the first frame the start keeps its own words', async () => {
  const t = player({ position: 60, info: { mode: 'transcode' } });
  await t.open();
  await t.answer();
  const v = t.video();
  v.seeking = true;
  v.emit('seeking');
  for (let i = 0; i < 9; i++) { v.emit('progress'); await t.advance(2000); }
  assert.doesNotMatch(t.note(), /Still loading this part/);
});

// ---------- R6

const skip = !chrome() && 'no Chrome or Chromium';
const ADMIN = { ...DEFAULTS['/api/auth/session'], username: 'admin', admin: true, csrf_token: 'csrf-admin' };
const at = Date.now() / 1000;
const health = (played) => ({
  counts: { ok: 3, warning: 1, bad: 0, unreadable: 0, unchecked: 0 }, total: 4, version: 1, checking: null,
  items: [{
    id: 42, title: 'Sandbox Film', subtitle: null, media_kind: 'video', size: 1000, status: 'warning', checked_at: at - 50,
    rel_path: 'Films/Sandbox.Film.mkv', issues: [{ code: 'played_damage', severity: 'warning', message: 'This copy may glitch', at_seconds: 600 }],
    replace: { kind: 'movie', title_id: null, season: null, episode: null, query: 'Sandbox Film' }, played,
  }],
});

test('R6. F8: Confirm moves the focus to that spot\'s Clear, Clear to the next spot, the last Clear to the file\'s heading', { skip }, async () => {
  let spots = [
    { at_seconds: 600, reporters: 1, reports: 1, confirmed: false, reported_at: at - 60 },
    { at_seconds: 2829, reporters: 1, reports: 1, confirmed: false, reported_at: at - 60 },
  ];
  const b = await launch({
    answers: {
      '/api/auth/session': ADMIN,
      '/api/health': () => health(spots),
      '/api/media/42/health/played/confirm': (req) => {
        spots = spots.map((s) => (s.at_seconds === req.body.at_seconds ? { ...s, confirmed: true } : s));
        return reply(204);
      },
      '/api/media/42/health/played?at=600': () => { spots = spots.filter((s) => s.at_seconds !== 600); return reply(204); },
      '/api/media/42/health/played?at=2829': () => { spots = spots.filter((s) => s.at_seconds !== 2829); return reply(204); },
    },
  });
  const focused = () => b.evaluate(() => document.activeElement?.getAttribute('aria-label') || document.activeElement?.textContent || '');
  try {
    await b.open('#/settings');
    await b.waitFor(() => document.querySelectorAll('.health-spot').length === 2, { what: 'two spot rows' });
    await b.click('.health-list summary'); // day 30: the rows sit behind "Files to look at"
    await b.click('[data-at="600"] button[aria-label^="Confirm"]');
    await b.waitFor(() => document.querySelector('[data-at="600"].is-confirmed'), { what: 'confirmed' });
    await b.waitFor(() => document.activeElement?.getAttribute('aria-label') === 'Clear the spot at 10:00', { what: `focus on its Clear (${await focused()})` });
    await b.click('[data-at="600"] button[aria-label^="Clear"]');
    await b.waitFor(() => document.querySelectorAll('.health-spot').length === 1, { what: 'one spot left' });
    await b.waitFor(() => document.activeElement?.getAttribute('aria-label') === 'Confirm the spot at 47:09', { what: `focus on the next spot (${await focused()})` });
    await b.click('[data-at="2829"] button[aria-label^="Clear"]');
    await b.waitFor(() => document.querySelectorAll('.health-spot').length === 0, { what: 'no spot left' });
    await b.waitFor(() => document.activeElement?.tagName === 'STRONG' && document.activeElement.textContent === 'Sandbox Film', { what: `focus on the heading (${await focused()})` });
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});
