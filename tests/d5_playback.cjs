// Day 5, playback team (docs/IOS-PLAYBACK.md "Day 5: the encoder stopped"): the server ends a session whose encoder
// stopped with an error after writing part of the film, and says so (404, X-Clearstream-Ended: encoder). Before, the
// player took that 404 for the network ("Reconnecting…"), or (sandbox, a killed conversion) froze 16 s and then said
// "The film stopped arriving here". The real openPlayer in the shared harness, the stall watchdog on.
// Run: node --test tests/d5_playback.cjs (LANG=en_US.UTF-8 TZ=UTC, as CI).
// E1  hls.js: what arrived plays to its end, then one start there in the same mode, with its own words
// E2  a second stop near the same spot is damage (day 3's repair; the health report says "encoder"); a 422 there too
// E3  a stop far from the last one starts again, as a first one
// E4  Apple's own player: the 10 s /stats check, a decode error and a network error ask, then the same rule
// E5  unchanged: another screen's stop restarts at once; a plain 404 (deploy, reaper) still reconnects; a download
const { test } = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const buffered = (from, to) => ({ length: 1, start: () => from, end: () => to });
const ENDED = { status: 404, getResponseHeader: (k) => (k.toLowerCase() === 'x-clearstream-ended' ? 'encoder' : null) };
const PLAIN_404 = { status: 404, getResponseHeader: () => null };
const STOPPED = { status: 404, getResponseHeader: (k) => (k.toLowerCase() === 'x-clearstream-stopped' ? 'account' : null) };
const encoderStopped = (networkDetails = ENDED) =>
  ({ type: 'networkError', details: 'levelLoadError', fatal: true, response: { code: 404 }, networkDetails });
const RESTART = /^Your library stopped preparing the film at (\d+:\d\d)\. Starting it again…/;

// Diagnostics posted are kept in `t.reports` (as tests/d4_player_frozen.cjs does).
function encoderPlayer(options = {}) {
  const t = harness.player({ watchdog: true, ...options, context: { responses: new Map(), HEALTH_URL: '/api/health' } });
  const api = t.ctx.api;
  t.reports = [];
  t.ctx.api = (url, opts = {}) => {
    if (/\/diagnostic$/.test(url)) t.reports.push(opts.json);
    return api(url, opts);
  };
  return t;
}

// Plays `from`..`to` seconds of this load's timeline, a second at a time (the watchdog runs each second).
async function playThrough(t, from, to, notes = []) {
  const v = t.video();
  for (let at = from; at <= to; at += 1) {
    v.currentTime = at;
    v.emit('timeupdate');
    await t.advance(1000);
    notes.push(t.note());
  }
  return notes;
}

test('E1. hls.js: the encoder stopped with 20 s buffered: that plays first, then one start there, same mode, never "Reconnecting…"', async () => {
  const t = encoderPlayer({ position: 40 });
  await t.open();
  await t.answer();
  await t.plays(10); // 0:50 in the film
  const v = t.video();
  v.readyState = 4;
  v.buffered = buffered(0, 30); // to 1:10
  t.client().raise(encoderStopped());
  await t.flush();
  assert.ok(t.client().stopped !== false);
  const notes = await playThrough(t, 10, 29);
  assert.equal(t.requests.length, 1, 'no new session while what arrived still plays');
  assert.ok(!notes.some((n) => /Reconnecting|stopped/.test(n)), notes.join(' | '));
  v.currentTime = 29.8; // the end of what it holds (it stalls there)
  await t.advance(1000);
  assert.equal(t.requests.length, 2, 'started again where it ran out');
  assert.equal(t.start(t.requests[1]), 69.8);
  assert.doesNotMatch(t.requests[1].path, /force=true/, 'the same mode: one stop is no damaged file');
  assert.match(t.note(), RESTART);
  assert.equal(RESTART.exec(t.note())[1], '1:09');
  await t.answer();
  await t.plays(0);
  assert.equal(t.note(), '', 'playing again: the note goes');
  assert.equal(t.reports.filter((r) => r.event === 'damaged').length, 0, 'nothing reported for one stop');
});

test('E1. nothing left to play when it says so: the start there is at once', async () => {
  const t = encoderPlayer({ position: 40 });
  await t.open();
  await t.answer();
  await t.plays(10);
  t.video().buffered = buffered(0, 10.2);
  t.client().raise(encoderStopped());
  await t.flush();
  assert.equal(t.requests.length, 2);
  assert.equal(t.start(t.requests[1]), 50);
  assert.match(t.note(), RESTART);
});

test('E2. stopped again near the same spot: damage there (a copy: re-encode it; the report says "encoder")', async () => {
  const t = encoderPlayer({ position: 40 });
  await t.open();
  await t.answer();
  await t.plays(10);
  t.video().buffered = buffered(0, 10.2);
  t.client().raise(encoderStopped());
  await t.flush();
  await t.answer(); // started again at 0:50
  await t.plays(0);
  t.video().buffered = buffered(0, 4.2);
  await playThrough(t, 1, 4);
  t.client().raise(encoderStopped()); // and stopped at 0:54
  await t.flush();
  assert.equal(t.requests.length, 3);
  assert.equal(t.start(t.requests[2]), 54);
  assert.match(t.requests[2].path, /force=true/, 'step 1 of the repair: a re-encode from the spot');
  assert.match(t.note(), /^This copy is damaged at 0:54\. Re-encoding it to play past the damage…/);
});

test('E2. a converted film stopped twice: skip past it, and the skip reports trigger "encoder"', async () => {
  const t = encoderPlayer({ position: 40, info: { mode: 'transcode' } });
  await t.open();
  await t.answer();
  await t.plays(10);
  t.video().buffered = buffered(0, 10.2);
  t.client().raise(encoderStopped());
  await t.flush();
  await t.answer();
  await t.plays(0);
  t.video().buffered = buffered(0, 0.2);
  t.client().raise(encoderStopped()); // nothing more at 0:50
  await t.flush();
  assert.equal(t.start(t.requests[2]), 65, 'skips 15 s (it was converting already)');
  assert.match(t.note(), /^This copy is damaged at 0:50\. Skipping past it…/);
  await t.answer();
  await t.plays(0);
  t.video().buffered = buffered(0, 30);
  await playThrough(t, 1, 4);
  const damaged = t.reports.filter((r) => r.event === 'damaged');
  assert.equal(damaged.length, 1);
  assert.deepEqual([damaged[0].damaged_at, damaged[0].reason, damaged[0].trigger], [50, 'skipped', 'encoder']);
});

test('E2. the start again answers 422 (that spot can\'t be converted at all): damage, not "Reconnecting…"', async () => {
  const t = encoderPlayer({ position: 40, playlist: (url) => (/\/s1\//.test(url) ? { ok: false, status: 422 } : { ok: true, status: 200 }) });
  await t.open();
  await t.answer();
  await t.plays(10);
  t.video().buffered = buffered(0, 10.2);
  t.client().raise(encoderStopped());
  await t.flush();
  await t.answer(); // s1: its playlist answers 422
  await t.flush();
  assert.equal(t.requests.length, 3);
  assert.match(t.requests[2].path, /force=true/);
  assert.match(t.note(), /^This copy is damaged at 0:50\./);
});

test('E3. played on well past a stop: a later stop elsewhere starts again as a first one', async () => {
  const t = encoderPlayer({ position: 40 });
  await t.open();
  await t.answer();
  await t.plays(10);
  t.video().buffered = buffered(0, 10.2);
  t.client().raise(encoderStopped());
  await t.flush();
  await t.answer();
  await t.plays(0);
  t.video().buffered = buffered(0, 60);
  await playThrough(t, 1, 45); // to 1:35
  t.video().buffered = buffered(0, 45.2);
  t.client().raise(encoderStopped());
  await t.flush();
  assert.equal(t.requests.length, 3);
  assert.equal(t.start(t.requests[2]), 95);
  assert.doesNotMatch(t.requests[2].path, /force=true/);
  assert.match(t.note(), RESTART);
});

// ---------- E4: Apple's own player

const ended = { ok: false, status: 404, headers: { 'x-clearstream-ended': 'encoder' } };

test('E4. Apple\'s player: the 10 s check hears the encoder stopped; what it holds plays, then one start there', async () => {
  let gone = false;
  const t = encoderPlayer({
    apple: true, position: 40,
    intervals: (fn) => fn.toString().includes('stuckSince') || fn.toString().includes('stoppedAsked'),
    playlist: (url) => (gone && url.includes('/s0/stats') ? ended : { ok: true, status: 200 }), // the new one runs
  });
  await t.open();
  await t.answer();
  await t.plays(10);
  const v = t.video();
  v.readyState = 4;
  v.buffered = buffered(0, 30);
  gone = true;
  const notes = await playThrough(t, 10, 28);
  assert.ok(t.fetched.some((u) => u.includes('/stats')), 'asked');
  assert.equal(t.requests.length, 1);
  assert.ok(!notes.some((n) => /Reconnecting/.test(n)));
  v.currentTime = 29.9;
  await t.advance(1000);
  assert.equal(t.requests.length, 2);
  assert.equal(t.start(t.requests[1]), 69.9);
  assert.match(t.note(), RESTART);
});

test('E4. Apple\'s player: a decode error (code 3) or a network error (code 2) whose session\'s encoder stopped: a start there, no damage, no "Reconnecting…"', async () => {
  for (const code of [3, 2]) {
    const t = encoderPlayer({ apple: true, position: 40, playlist: (url) => (url.includes('/stats') ? ended : { ok: true, status: 200 }) });
    await t.open();
    await t.answer();
    await t.plays(10);
    const v = t.video();
    v.error = { code };
    v.paused = true;
    v.emit('error');
    await t.flush();
    assert.equal(t.requests.length, 2, `code ${code}`);
    assert.doesNotMatch(t.requests[1].path, /force=true/, `code ${code}: not the damage repair at once`);
    assert.match(t.note(), RESTART, `code ${code}`);
  }
});

// ---------- E5: unchanged paths

test('E5. another screen\'s stop still restarts at once, and a plain 404 (a deploy, the reaper) still reconnects', async () => {
  const t = encoderPlayer({ position: 40 });
  await t.open();
  await t.answer();
  await t.plays(10);
  t.video().buffered = buffered(0, 30);
  t.client().raise(encoderStopped(STOPPED));
  await t.flush();
  assert.equal(t.requests.length, 2, 'X-Clearstream-Stopped: at once, buffer or not');
  assert.doesNotMatch(t.note(), RESTART);
  const u = encoderPlayer({ position: 40 });
  await u.open();
  await u.answer();
  await u.plays(10);
  u.client().raise(encoderStopped(PLAIN_404));
  await u.flush();
  assert.equal(u.note(), 'Reconnecting…');
});

test('E5. a file still downloading starts again with the encoder\'s words, and is never called damaged', async () => {
  const t = encoderPlayer({ position: 40, info: { downloading: { playable_seconds: 4000 } } });
  await t.open();
  await t.answer();
  for (let i = 0; i < 3; i++) {
    await t.plays(1);
    t.video().buffered = buffered(0, 1.1);
    t.client().raise(encoderStopped());
    await t.flush();
    assert.match(t.note(), RESTART);
    await t.advance(20000);
  }
  assert.ok(t.requests.every((r) => !/force=true/.test(r.path)));
});

for (const apple of [false, true]) {
  test((apple ? 'Apple' : 'web') + ': repeated encoder exits before the first frame stop at Try again', async () => {
    let failing = true;
    const t = encoderPlayer({ apple, info: { downloading: { playable_seconds: 300 } },
      playlist: () => failing ? ended : { ok: true, status: 200 } });
    await t.open();
    await t.advance(600000);
    assert.equal(t.requests.length, 3);
    assert.deepEqual(t.card()?.buttons, ['Try again', 'Close']);
    assert.doesNotMatch(t.card().text, /damage|broken|convert/i);
    assert.equal(t.reports.filter(r => r.event === 'damaged').length, 0);
    assert.ok(t.requests.every(r => !/force=true/.test(r.path)));
    failing = false;
    t.document.activeElement.attrs.onclick();
    await t.flush();
    await t.answer();
    assert.equal(t.requests.length, 4);
    assert.ok(apple ? t.elements.some(e => e.tag === 'video' && e.src) : t.client());
  });
}

test('Apple: startup network errors after playlist preflight respect the terminal gate', async () => {
  const t = encoderPlayer({ apple: true, info: { downloading: { playable_seconds: 300 } },
    playlist: url => url.endsWith('/stats') ? ended : { ok: true, status: 200 } });
  await t.open();
  await t.answer();
  const v = t.video();
  for (let i = 0; i < 3; i++) {
    assert.ok(v.src.includes('/s' + i + '/'), 'Apple has the successful playlist');
    v.error = { code: 2 };
    v.emit('error');
    if (i === 2) v.emit('error'); // two notices for the last load need only one probe
    await t.flush();
    await t.advance(i === 2 ? 30000 : 1000);
  }
  assert.equal(t.requests.length, 3);
  assert.deepEqual(t.card()?.buttons, ['Try again', 'Close']);
  assert.equal(t.fetched.filter(url => url.endsWith('/stats')).length, 3);
  assert.equal(t.reports.filter(r => r.event === 'damaged').length, 0);
});

for (const apple of [false, true]) {
  test((apple ? 'Apple' : 'web') + ': Media Session cannot seek past the terminal gate', async () => {
    const actions = {};
    const t = encoderPlayer({ apple, info: { downloading: { playable_seconds: 300 } }, playlist: () => ended });
    t.ctx.navigator.mediaSession = { setActionHandler(name, fn) { actions[name] = fn; } };
    await t.open();
    const seek = actions.seekto;
    await t.advance(3000);
    assert.deepEqual(t.card()?.buttons, ['Try again', 'Close']);
    seek({ seekTime: 123 });
    await t.advance(30000);
    assert.equal(t.requests.length, 3);
    assert.deepEqual(t.card()?.buttons, ['Try again', 'Close']);
  });
}
