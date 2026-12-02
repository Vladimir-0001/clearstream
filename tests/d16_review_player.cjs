'use strict';
// Day 16 review fixes: player (docs/IOS-PLAYBACK.md "Day 16 review fixes: player"). The independent reviewer's findings
// on the day-16 player work, on the real openPlayer in the shared harness (tests/player_harness.js).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d16_review_player.cjs
// R1  Pause (the button or the lock screen) during a slow-link hold: the stage shows paused (`is-paused`) and the hold's
//     spinner goes (`is-loading`); before, the spinner stayed and the stage never showed paused
// R2  hls.js keeps loading through a hold with nothing on its way (engineIdle's stopLoad froze the hold for 30 s);
//     the viewer's own Pause still stops it, as before
// R3  the /healthz probe goes with the page's cookies (a cookie-signed proxy answered a cookieless one with its sign-in);
//     a wait after a long pause doesn't read an answer from before the pause as its own
// R4  WebKit's back-append reset also works once the MediaSource is "ended" (hls.js's endOfStream: the film all in)
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const HOLD = /Building up (\d+) s so it stops less often: (\d+) s ready\./;
const playButton = (t) => t.elements.find((e) => e.tag === 'button' && /player-touch-hide/.test(e.attrs.class ?? ''));
const label = (t) => playButton(t).getAttribute('aria-label');
const press = async (t) => { playButton(t).emit('click', { detail: 1 }); await t.flush(); };
const mediaSession = () => {
  const handlers = {};
  return { handlers, metadata: null, playbackState: 'none', setActionHandler(action, fn) { handlers[action] = fn; }, setPositionState() {} };
};

// The harness's classList records nothing (contains() is always false); the stage gets one that does, so the test
// reads the classes the player set from here on (the hold's spinner, the paused state). The player's own stage is the
// last one made (the first is the "Preparing" one); called once it plays, so it starts with none of the state classes.
function stageClasses(t) {
  const stage = t.elements.filter((e) => /(^|\s)player-stage(\s|$)/.test(e.attrs.class ?? '')).at(-1);
  assert.ok(stage, 'the player\'s stage');
  const set = new Set();
  stage.classList = {
    add: (...c) => c.forEach((x) => set.add(x)), remove: (...c) => c.forEach((x) => set.delete(x)),
    toggle: (c, on = !set.has(c)) => (on ? set.add(c) : set.delete(c), on), contains: (c) => set.has(c),
  };
  return set;
}

// tests/d16_player.cjs's slow player: a converted film (event HLS, desktop hls.js) at 10:00 with the stall watchdog,
// no lower quality (so the hold comes), the element firing its own play/pause events.
async function slowPlayer({ session = null } = {}) {
  const t = harness.player({ watchdog: true, mediaEvents: true, position: 600, info: { mode: 'transcode', convertible: false }, limit: 7200,
    context: session ? { navigator: { vendor: 'Google Inc.', userAgent: 'Chrome test', mediaSession: session } } : {},
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: +/start=([\d.]+)/.exec(r.path)[1], timeline: 'event', quality: 'auto' }) });
  await t.open(); await t.answer();
  const v = t.video();
  v.readyState = 4; v.paused = false; v.emit('play'); v.emit('playing'); await t.flush();
  const classes = stageClasses(t);
  return { t, v, classes };
}
// 350 kbit/s against a 1.1 Mbit/s film until the hold's words show.
const toHold = async (t) => {
  await t.slowLink({ kbps: 350, bytes: 275_000, seconds: 60, until: (u) => HOLD.test(u.note()) });
  assert.match(t.note(), HOLD, 'held');
};

// ---------- R1: Pause during a hold shows paused

test('R1. Pause pressed during a hold: the stage shows paused and the spinner goes, and stays so (before: spinner, no is-paused, 3 s later too)', async () => {
  const { t, v, classes } = await slowPlayer();
  await toHold(t);
  assert.ok(classes.has('is-loading') && !classes.has('is-paused'), `the hold shows as a wait: ${[...classes]}`);
  await press(t);
  assert.equal(label(t), 'Play');
  assert.ok(classes.has('is-paused'), `paused: ${[...classes]}`);
  assert.ok(!classes.has('is-loading'), `no spinner over a paused film: ${[...classes]}`);
  await t.advance(3000, { answer: false });
  assert.equal(v.paused, true, 'nothing plays unasked');
  assert.ok(classes.has('is-paused') && !classes.has('is-loading'), `3 s later: ${[...classes]}`);
  assert.doesNotMatch(t.note(), HOLD, 'the hold\'s words went');
  await press(t);
  assert.equal(v.paused, false, 'Play plays');
  assert.ok(!classes.has('is-paused'), 'and the stage no longer shows paused');
});

test('R1. Pause from the lock screen during a hold: the same (it goes through the same toggle)', async () => {
  const session = mediaSession();
  const { t, v, classes } = await slowPlayer({ session });
  await toHold(t);
  session.handlers.pause();
  await t.flush();
  await t.advance(1000, { answer: false });
  assert.equal(v.paused, true);
  assert.ok(classes.has('is-paused') && !classes.has('is-loading'), `${[...classes]}`);
  assert.equal(label(t), 'Play');
});

test('R1. guard: the hold itself still shows as a wait (is-loading, no is-paused) and its release plays without is-paused', async () => {
  const { t, classes } = await slowPlayer();
  const seen = [];
  await t.slowLink({ kbps: 350, bytes: 275_000, seconds: 70, onTick: (u) => { if (HOLD.test(u.note())) seen.push(classes.has('is-paused')); } });
  assert.ok(seen.length > 0 && seen.every((p) => !p), 'never shown paused while held');
});

// ---------- R2: engineIdle doesn't stop loading under a hold

test('R2. a hold with nothing on its way (an event playlist\'s wait): hls.js isn\'t stopped, the hold goes on loading (before: stopLoad ~5 s in, "N s ready" frozen to 30 s)', async () => {
  const { t } = await slowPlayer();
  await toHold(t);
  const client = t.client();
  // The fragment on its way lands; then nothing more is asked (the playlist lists nothing new yet). The link is still
  // measured slow from its history.
  for (let i = 0; i < 80 && client.fragments.some((f) => f.state === 'loading'); i++) await t.advance(250, { answer: false });
  const stops = client.loads.stops;
  for (let s = 0; s < 3; s++) await t.advance(1000, { answer: false });
  assert.match(t.note(), HOLD, 'still held (its goal not in)');
  // Day 17 (item 3, docs/IOS-PLAYBACK.md "Day 17: player"): nothing asked for or arriving for 4 s, the hold lets go
  // (before this, it held to 30 s). hls.js is still never stopped, during the hold or after.
  for (let s = 0; s < 7; s++) await t.advance(1000, { answer: false });
  assert.doesNotMatch(t.note(), HOLD, 'let go: nothing was arriving');
  assert.equal(client.loads.stops, stops, 'hls.js not stopped during the hold');
  // What then lands counts: the hold reaches its goal and plays.
  const v = t.video();
  v.buffered = range(0, v.currentTime + 9); v.emit('progress');
  await t.advance(1000, { answer: false });
  assert.equal(v.paused, false, 'the goal in: it plays');
});

test('R2. guard: the viewer\'s Pause during that hold is a pause: hls.js stops loading once nothing comes, as before', async () => {
  const { t } = await slowPlayer();
  await toHold(t);
  const client = t.client();
  for (let i = 0; i < 80 && client.fragments.some((f) => f.state === 'loading'); i++) await t.advance(250, { answer: false });
  const stops = client.loads.stops;
  await press(t);
  await t.advance(12_000, { answer: false });
  assert.ok(client.loads.stops > stops, 'stopped while the viewer pauses');
});

// ---------- R3: the probe

const SLOW_ANSWER = 'Your NAS is taking a while to answer. Still loading…';
const UNSURE = /^Nothing has arrived for (\d+) s\. Checking your connection and your NAS…$/;
function probing(t, mode = 'ok') {
  const route = t.ctx.fetch;
  t.probe = mode;
  t.probes = [];
  t.ctx.fetch = (url, opts = {}) => {
    if (url !== '/healthz') return route(url, opts);
    t.probes.push({ at: t.now(), opts });
    if (t.probe === 'ok') return Promise.resolve({ ok: true, status: 200 });
    if (t.probe === 'down') return Promise.reject(new TypeError('Load failed'));
    if (t.probe === 'late') return new Promise(() => {});
    return Promise.resolve({ ok: false, status: t.probe });
  };
}
// A converted film (event HLS, its playlist still growing: hls.js's reloads are the heartbeat) playing at 10:10; the
// link then goes quiet and the picture waits at 10:10.5 (tests/d14_player2.cjs's `dropped`).
async function quiet(mode) {
  const nas = harness.fakeNas({ others: [] });
  const t = harness.player({ position: 600, info: { mode: 'transcode' }, watchdog: true, mediaEvents: true, nas });
  t.Hls.Events.LEVEL_LOADED = 'hlsLevelLoaded';
  probing(t, mode);
  await t.open(); await t.answer();
  const v = t.video();
  Object.assign(v, { readyState: 4, seeking: false, buffered: range(0, 12) });
  t.client().fire('hlsLevelLoaded', { details: { live: true, edge: 20, fragments: [] } });
  await t.fragLoaded(0, 6); await t.fragLoaded(6, 6);
  await t.plays(10);
  await t.waits(10.5);
  return { t, v };
}
const notes = async (t, n, ms = 1000) => {
  const seen = [];
  for (let i = 0; i < n; i++) { await t.advance(ms, { answer: false }); seen.push(t.note()); }
  return seen;
};

test('R3. the /healthz probe goes with the page\'s own cookies (same-origin), never cross-site', async () => {
  const { t } = await quiet('ok');
  await notes(t, 4);
  assert.ok(t.probes.length >= 1, 'asked');
  for (const p of t.probes) assert.equal(p.opts.credentials, 'same-origin', JSON.stringify(p.opts));
});

test('R3. a wait after a long pause: an answer from before the pause is not this wait\'s (before: the stale "taking a while", and "Nothing has arrived for 3xx s")', async () => {
  const { t, v } = await quiet('ok');
  const first = await notes(t, 4);
  assert.ok(first.includes(SLOW_ANSWER), `the first wait's words, from its probe: ${JSON.stringify(first)}`);
  await press(t); // the viewer pauses for five minutes; the heartbeat stays silent
  assert.equal(v.paused, true);
  await t.advance(300_000, { answer: false });
  t.probe = 'late'; // now nothing answers at all
  await press(t);
  assert.equal(v.paused, false);
  v.readyState = 2; v.emit('waiting'); await t.flush();
  const seen = await notes(t, 4, 750);
  assert.ok(!seen.includes(SLOW_ANSWER), `no answer was heard in this wait: ${JSON.stringify(seen)}`);
  const counts = seen.map((n) => UNSURE.exec(n)?.[1]).filter(Boolean).map(Number);
  assert.ok(counts.length >= 1, `the honest words: ${JSON.stringify(seen)}`);
  assert.ok(counts.every((n) => n <= 5), `this wait's seconds, not the pause's: ${counts}`);
});

test('R3. guard: within one wait the answer to its own probe still speaks at once ("taking a while", as day 16 player 2)', async () => {
  const { t } = await quiet('ok');
  const seen = await notes(t, 4);
  assert.equal(seen.at(-1), SLOW_ANSWER, JSON.stringify(seen));
});

// ---------- R4: the back-append reset once the MediaSource is "ended"

const APPLE = { vendor: 'Apple Computer, Inc.', userAgent: 'Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 clearstream-app' };
// tests/d16_player2.cjs's `appending`, with a MediaSource whose readyState the test sets: abort() throws
// InvalidStateError unless it is "open"; setting timestampOffset on an "ended" one reopens it (MSE).
async function appending() {
  const feed = { name: 'n', stored: 0, position() {}, start() {}, destroy() {}, ranges: () => [], asking: () => 0 };
  const t = harness.player({ position: 200, nas: harness.fakeNas({ others: [], timeline: 'vod' }),
    context: { navigator: APPLE, greedyWanted: () => true, greedyFeed: () => feed } });
  t.ctx.window.ManagedMediaSource = class {};
  t.Hls.Events.BUFFER_CREATED = 'hlsBufferCreated';
  await t.open(); await t.answer();
  const calls = [], ms = { readyState: 'open' };
  const invalid = () => Object.assign(new Error('The object is in an invalid state.'), { name: 'InvalidStateError' });
  let offset = 0;
  const sb = {
    updating: false, appendWindowStart: 0, appendWindowEnd: Infinity,
    get timestampOffset() { return offset; },
    set timestampOffset(x) { if (ms.readyState === 'ended') { ms.readyState = 'open'; calls.push('reopen'); } offset = x; },
    appendBuffer(data) { if (ms.readyState === 'ended') { ms.readyState = 'open'; calls.push('reopen'); } calls.push(`append ${data}`); },
    abort() { if (ms.readyState !== 'open') throw invalid(); calls.push('abort'); this.appendWindowStart = 0; this.appendWindowEnd = Infinity; },
  };
  t.client().fire('hlsBufferCreated', { tracks: { audiovideo: { buffer: sb, container: 'video/mp4' } } });
  const fragment = (start, sn) => {
    const frag = { start, duration: 6, sn, type: 'main', stats: { loaded: 0, loading: { start: 0, first: 0, end: 0 } } };
    t.client().fire('hlsFragLoading', { frag });
    sb.appendBuffer(`init${sn}`);
    t.client().fire('hlsFragLoaded', { frag });
    sb.appendBuffer(`seg${sn}`);
  };
  return { t, sb, ms, calls, fragment };
}

test('R4. WebKit, the film all in (MediaSource "ended" after endOfStream): a seek back still resets the parser first (before: abort threw, no reset, the U16-1 loop)', async () => {
  const { sb, ms, calls, fragment } = await appending();
  fragment(198, 33); fragment(204, 34);
  sb.appendWindowStart = 12;
  ms.readyState = 'ended'; // hls.js's endOfStream
  calls.length = 0;
  fragment(54, 9);
  assert.deepEqual(calls, ['reopen', 'abort', 'append init9', 'append seg9'], 'reopened, reset, then the earlier fragment');
  assert.equal(sb.appendWindowStart, 12, 'its append window kept');
  assert.equal(sb.timestampOffset, 0, 'its offset unchanged');
});

test('R4. guard: an open MediaSource resets as before (no reopen step), and a buffer that left its MediaSource is left to its append', async () => {
  const { sb, ms, calls, fragment } = await appending();
  fragment(198, 33);
  calls.length = 0;
  fragment(54, 9);
  assert.deepEqual(calls, ['abort', 'append init9', 'append seg9']);
  ms.readyState = 'closed'; // removed: abort throws, and so would the offset in a browser
  Object.defineProperty(sb, 'timestampOffset', { get: () => 0, set: () => { throw new Error('removed'); } });
  calls.length = 0;
  assert.doesNotThrow(() => fragment(30, 5));
  assert.deepEqual(calls, ['append init5', 'append seg5']);
});
