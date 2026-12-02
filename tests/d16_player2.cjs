'use strict';
// Day 16, player 2 (docs/IOS-PLAYBACK.md "Day 16: player 2"): the mid-day user team's findings against production.
// The real openPlayer in the shared harness (tests/player_harness.js).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d16_player2.cjs
// B  (U16-1, P1) WebKit keeps nothing of a fragment appended behind the one before it (a seek back past where the
//    iPhone app's load started never landed; "Back 10 s" after a resume skipped a fragment as a hole): the parser is
//    reset (SourceBuffer abort, its append window kept) before such a fragment's first append; forward, and in Chrome,
//    nothing changes
// H  (U16-3) the hand-off while the phone still plays: the NAS hears the point every 5 s while it plays (was 15 s), so
//    the laptop opens at most 5 s behind; hiding the page still saves at once (keepalive); the rate stays bounded
// W  (U16-6) the waiting words say whose silence it is only when the player can tell: a /healthz probe tells a dropped
//    link (it fails), a slow NAS (it answers), a NAS that is down (the proxy's 502) and neither (no answer: "Nothing
//    has arrived for N s. Checking your connection and your NAS…"); a request that failed on the network is still the
//    connection's; the probe is asked at most every 5 s
// L  (U16-4) a direct-play resume never shows the film's first frame before the resume point's
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const QUIET = 'Nothing is arriving from your NAS. Waiting for the connection…';
const SLOW_ANSWER = 'Your NAS is taking a while to answer. Still loading…';
const NAS_DOWN = "Your NAS isn't answering right now. Waiting for it…";
const UNSURE = /^Nothing has arrived for (\d+) s\. Checking your connection and your NAS…$/;
const bar = (t) => t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
const seekTo = async (t, to) => { const b = bar(t); b.value = to; b.emit('input'); b.emit('change'); await t.flush(); };
const notes = async (t, n, ms = 1000) => {
  const seen = [];
  for (let i = 0; i < n; i++) { await t.advance(ms, { answer: false }); seen.push(t.note()); }
  return seen;
};
const APPLE = { vendor: 'Apple Computer, Inc.', userAgent: 'Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 clearstream-app' };

// The player's /healthz probe, as the test says the link and the NAS are: 'ok' (it answers), 'down' (the fetch fails:
// no route), 'late' (no answer at all: a held link or a frozen NAS), or an HTTP status (the proxy's 502). Its asks are
// counted in `t.probes`.
function probing(t, mode = 'ok') {
  const route = t.ctx.fetch;
  t.probe = mode;
  t.probes = [];
  t.ctx.fetch = (url, opts = {}) => {
    if (url !== '/healthz') return route(url, opts);
    t.probes.push(t.now());
    if (t.probe === 'ok') return Promise.resolve({ ok: true, status: 200 });
    if (t.probe === 'down') return Promise.reject(new TypeError('Load failed'));
    if (t.probe === 'late') return new Promise(() => {});
    return Promise.resolve({ ok: false, status: t.probe });
  };
}

// ---------- B (U16-1): a fragment appended behind the last one, in WebKit

// The iPhone app's greedy path (hls.js on the whole-film timeline), resumed at 3:20. `navigator`: whose engine. The
// SourceBuffer is a fake that logs its calls; hls.js's BUFFER_CREATED hands it over, as hls.js 1.6 does.
async function appending(navigator = APPLE) {
  const feed = { name: 'n', stored: 0, position() {}, start() {}, destroy() {}, ranges: () => [], asking: () => 0 };
  const t = harness.player({ position: 200, nas: harness.fakeNas({ others: [], timeline: 'vod' }),
    context: { navigator, greedyWanted: () => true, greedyFeed: () => feed } });
  t.ctx.window.ManagedMediaSource = class {};
  t.Hls.Events.BUFFER_CREATED = 'hlsBufferCreated';
  await t.open(); await t.answer();
  const calls = [];
  const sb = {
    updating: false, appendWindowStart: 0, appendWindowEnd: Infinity,
    appendBuffer(data) { calls.push(`append ${data}`); },
    abort() { calls.push('abort'); this.appendWindowStart = 0; this.appendWindowEnd = Infinity; },
  };
  const own = sb.appendBuffer;
  t.client().fire('hlsBufferCreated', { tracks: { audiovideo: { buffer: sb, container: 'video/mp4' } } });
  // hls.js asks for a fragment (FRAG_LOADING), then appends its init section and its media (each fragment of a
  // native-VOD playlist has its own #EXT-X-MAP, so hls.js appends the init section before each), and only then tells of
  // it (FRAG_LOADED: the sandbox's `b1` saw the init section appended before FRAG_LOADED's listeners ran).
  const fragment = (start, sn) => {
    const frag = { start, duration: 6, sn, type: 'main', stats: { loaded: 0, loading: { start: 0, first: 0, end: 0 } } };
    t.client().fire('hlsFragLoading', { frag });
    sb.appendBuffer(`init${sn}`);
    t.client().fire('hlsFragLoaded', { frag });
    sb.appendBuffer(`seg${sn}`);
  };
  return { t, sb, calls, own, fragment };
}

test('B1. WebKit: a seek back past where the load started resets the parser before that fragment\'s init section (before: never landed, 3/3)', async () => {
  const { sb, calls, fragment } = await appending();
  fragment(198, 33); fragment(204, 34); fragment(210, 35); // the resume's fragments, forward
  assert.deepEqual(calls, ['append init33', 'append seg33', 'append init34', 'append seg34', 'append init35', 'append seg35'], 'forward: nothing added');
  sb.appendWindowStart = 12; // an append window hls.js set (abort resets it)
  calls.length = 0;
  fragment(54, 9); // the seek to 1:00
  fragment(60, 10);
  assert.deepEqual(calls, ['abort', 'append init9', 'append seg9', 'append init10', 'append seg10'],
    'the reset goes before the earlier fragment\'s first append (its init section), once');
  assert.equal(sb.appendWindowStart, 12, 'its append window kept');
  calls.length = 0;
  fragment(200, 33); // the seek forward again to 3:20 (buffered: no append) and on, then "Back 10 s" from 3:24
  fragment(192, 32);
  assert.deepEqual(calls, ['append init33', 'append seg33', 'abort', 'append init32', 'append seg32'], '"Back 10 s" after a resume: the fragment before it lands too');
});

test('B1. guards: a step back under half a second, hls.js\'s init-section and audio loads, and an append while updating add nothing', async () => {
  const { t, sb, calls, fragment } = await appending();
  fragment(198, 33);
  fragment(197.8, 33); // the same fragment again (hls.js reloading it): 0.2 s back
  t.client().fire('hlsFragLoading', { frag: { start: 0, sn: 'initSegment', type: 'main' } });
  t.client().fire('hlsFragLoading', { frag: { start: 0, duration: 6, sn: 0, type: 'audio' } });
  sb.appendBuffer('more');
  assert.ok(!calls.includes('abort'), JSON.stringify(calls));
  t.client().fire('hlsFragLoading', { frag: { start: 54, duration: 6, sn: 9, type: 'main' } });
  sb.updating = true; // never called by hls.js while updating; the reset waits for a buffer at rest
  sb.appendBuffer('init9');
  assert.ok(!calls.includes('abort'));
});

test('B1. guard: Chrome\'s buffers are left as they are (its MediaSource lands an earlier fragment itself)', async () => {
  const { sb, calls, own, fragment } = await appending({ vendor: 'Google Inc.', userAgent: 'Chrome test' });
  assert.equal(sb.appendBuffer, own, 'not wrapped');
  fragment(198, 33); fragment(54, 9);
  assert.ok(!calls.includes('abort'));
});

test('B2. WebKit: the engine ending our seek elsewhere (1 of 6 sandbox runs: seeked at 194.81 for 60) is sent back to the target once', async () => {
  const { t } = await appending();
  const v = t.video();
  await t.plays(233.7);
  await seekTo(t, 60);
  assert.equal(v.currentTime, 60);
  Object.assign(v, { currentTime: 194.81, buffered: { length: 2, start: (i) => [54.1, 222.1][i], end: (i) => [60.016, 258][i] } });
  v.emit('seeked'); await t.flush();
  assert.equal(v.currentTime, 60, 'back to where the viewer asked (its fragment is in)');
  v.currentTime = 61; v.emit('seeked'); await t.flush();
  assert.equal(v.currentTime, 61, 'once');
});

test('B2. guards: a target not buffered (hls.js stepped over a hole), and Chrome, are left where they ended', async () => {
  const { t } = await appending();
  const v = t.video();
  await t.plays(233.7);
  await seekTo(t, 60);
  Object.assign(v, { currentTime: 63.3, buffered: { length: 1, start: () => 63.3, end: () => 70 } });
  v.emit('seeked'); await t.flush();
  assert.equal(v.currentTime, 63.3);
  const chrome = (await appending({ vendor: 'Google Inc.', userAgent: 'Chrome test' })).t;
  const c = chrome.video();
  await chrome.plays(233.7);
  await seekTo(chrome, 60);
  Object.assign(c, { currentTime: 194.81, buffered: { length: 1, start: () => 54.1, end: () => 60.016 } });
  c.emit('seeked'); await chrome.flush();
  assert.equal(c.currentTime, 194.81);
});

// ---------- H (U16-3): the hand-off while the phone still plays

// A converted film playing from the start on the phone; every PUT /api/playback is kept with its time and options.
async function phone() {
  const t = harness.player({ position: 0, info: { mode: 'transcode' } });
  t.saves = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && url === '/api/playback/1') t.saves.push({ at: t.elapsed(), keepalive: opts.keepalive, ...opts.json });
    return api(url, opts);
  };
  await t.open(); await t.answer();
  await t.plays(0);
  t.elapsedAt = t.elapsed();
  return t;
}
// It plays on for `seconds` (the element's timeupdate every 250 ms); returns, for each whole second, how far the last
// point the NAS heard was behind the film on screen: what a laptop opening at that moment would lose.
async function playsOn(t, seconds, from = 0) {
  const v = t.video(), behind = [];
  for (let n = 1; n <= seconds * 4; n++) {
    v.currentTime = from + n / 4; v.emit('timeupdate');
    await t.advance(250);
    if (n % 4 === 0) behind.push(v.currentTime - (t.saves.at(-1)?.position ?? 0));
  }
  return behind;
}

test('H1. while the phone plays, the NAS hears its point every 5 s: a laptop opening at any moment starts at most 5 s behind (before: up to 15 s)', async () => {
  const t = await phone();
  const behind = await playsOn(t, 60);
  const worst = Math.max(...behind.slice(5));
  assert.ok(worst <= 5.3, `at most 5 s behind (worst ${worst.toFixed(2)} s; 15 s before)`);
  // The load on the NAS: one small upsert per playing screen every 5 s, 12 a minute against a sign-in's 120 mutations.
  const playing = t.saves.filter((s) => s.at > t.elapsedAt);
  assert.ok(playing.length >= 11 && playing.length <= 13, `${playing.length} saves in 60 s of playing`);
});

test('H1. favourite path: the laptop opened while the phone plays resumes within 5 s of the phone\'s picture', async () => {
  const t = await phone();
  await playsOn(t, 37.75);
  const live = t.video().currentTime, last = t.saves.at(-1);
  assert.ok(live - last.position <= 5.3, `the NAS's point ${last.position} vs the phone's ${live}`);
  const laptop = harness.player({ info: { mode: 'transcode' },
    saved: { position: last.position, duration: last.duration, updated_at: last.observed_at, server_time: last.observed_at + 1 } });
  await laptop.open();
  assert.equal(laptop.requests.length, 1);
  assert.ok(live - laptop.start(laptop.requests[0]) <= 5.3, `the laptop's session starts at ${laptop.start(laptop.requests[0])} (phone at ${live})`);
  await laptop.answer(); await laptop.plays(0);
  assert.match(laptop.resumed() ?? '', /^Resumed at 0:3\d$/);
});

test('H1. hiding the page (a lock, an app switch) saves the point at once, with keepalive; paused, nothing more is sent', async () => {
  const t = await phone();
  await playsOn(t, 7.5);
  const before = t.saves.length;
  t.document.hidden = true;
  for (const fn of t.docListeners.get('visibilitychange') || []) fn({});
  await t.flush();
  assert.equal(t.saves.length, before + 1, 'saved on hide');
  assert.equal(t.saves.at(-1).keepalive, true, 'a request the page\'s suspension doesn\'t cut off');
  assert.ok(Math.abs(t.saves.at(-1).position - 7.5) < 0.3, `the frame on screen (${t.saves.at(-1).position})`);
  const v = t.video();
  v.paused = true; v.emit('pause'); await t.flush();
  const paused = t.saves.length;
  await t.advance(30_000);
  assert.equal(t.saves.length, paused, 'paused: no timeupdate, no saves');
});

// ---------- W (U16-6): whose silence

// A converted film (event HLS, desktop hls.js) playing at 10:10 on the fake NAS; the probe as `mode`.
async function playing(mode = 'ok') {
  const nas = harness.fakeNas({ others: [] });
  const t = harness.player({ position: 600, info: { mode: 'transcode' }, watchdog: true, mediaEvents: true, nas });
  t.Hls.Events.LEVEL_LOADED = 'hlsLevelLoaded';
  probing(t, mode);
  await t.open(); await t.answer();
  const v = t.video();
  Object.assign(v, { readyState: 4, seeking: false, buffered: { length: 1, start: () => 0, end: () => 12 } });
  t.client().fire('hlsLevelLoaded', { details: { live: false, edge: 1100, fragments: [] } });
  await t.fragLoaded(0, 6); await t.fragLoaded(6, 6);
  await t.plays(10);
  return { t, v };
}

test('W1. a far seek during a Wi-Fi drop (the session ask and the probe fail): the connection\'s words, not the NAS\'s (before: "taking a while" for 55 s, w4)', async () => {
  const { t } = await playing('down');
  await seekTo(t, 1500);
  assert.equal(t.requests.length, 2, 'a new session asked for; the dead link leaves it unanswered');
  const seen = await notes(t, 6);
  assert.ok(seen.slice(0, 3).every((n) => n === 'Loading…'), JSON.stringify(seen));
  assert.equal(seen[4], QUIET, `at 5 s: ${JSON.stringify(seen)}`);
  assert.ok(!seen.includes(SLOW_ANSWER), 'never the NAS\'s words');
});

test('W1. the same seek while the NAS hangs and its liveness page answers: "taking a while", as before', async () => {
  const { t } = await playing('ok');
  await seekTo(t, 1500);
  const seen = await notes(t, 6);
  assert.equal(seen[4], SLOW_ANSWER, JSON.stringify(seen));
});

test('W1. a held link or a frozen NAS (no answer to anything): "Nothing has arrived for N s. Checking your connection and your NAS…", counting', async () => {
  const { t } = await playing('late');
  await seekTo(t, 1500);
  const seen = await notes(t, 12);
  const said = seen.map((n) => UNSURE.exec(n)?.[1]).filter(Boolean).map(Number);
  assert.ok(UNSURE.test(seen[4]), `at 5 s: ${JSON.stringify(seen)}`);
  assert.ok(said.length >= 7 && said.every((n, i) => i === 0 || n > said[i - 1]), `the count goes on: ${said}`);
  assert.ok(!seen.includes(QUIET) && !seen.includes(SLOW_ANSWER), 'no claim either way');
  assert.ok(t.probes.length <= 3, `the probe at most every 5 s (${t.probes.length} in 12 s)`);
});

test('W1. the NAS\'s app is down (the proxy answers the probe 502): "Your NAS isn\'t answering right now"', async () => {
  const { t } = await playing(502);
  await seekTo(t, 1500);
  const seen = await notes(t, 6);
  assert.equal(seen[4], NAS_DOWN, JSON.stringify(seen));
});

// The next fragment (12–18) of an ended playlist is asked for with no answer; the picture waits at 12 (b1's shape).
async function hung(mode) {
  const { t, v } = await playing(mode);
  const frag = t.fragment({ start: 12, duration: 6, headersMs: 120_000 });
  await t.advance(1500, { answer: false });
  v.currentTime = 11.5; v.emit('timeupdate');
  await t.advance(500, { answer: false });
  await t.waits(12);
  return { t, frag };
}

test('W2. a frozen NAS: hls.js\'s 10 s timeout is no word about the link (before: "Waiting for the connection…" at +10.4 s, b1)', async () => {
  const { t, frag } = await hung('late');
  const seen = await notes(t, 16);
  assert.equal(frag.timeouts >= 1, true, 'hls.js timed out');
  assert.ok(!seen.includes(QUIET), JSON.stringify(seen));
  assert.ok(seen.slice(3).every((n) => UNSURE.test(n)), `honest from the start: ${JSON.stringify(seen)}`);
});

test('W2. the link really drops during that wait (the probe fails): the connection\'s words', async () => {
  const { t } = await hung('late');
  await notes(t, 6);
  t.probe = 'down';
  const seen = await notes(t, 7);
  assert.equal(seen.at(-1), QUIET, JSON.stringify(seen));
});

test('W2. guard: an answer\'s bytes that stopped mid-fragment stay the connection\'s (day 15, E1), whatever the probe', async () => {
  const { t, v } = await playing('ok');
  t.fragment({ start: 12, duration: 6, headersMs: 100, kbps: 800, stallAt: 100_000 });
  await t.advance(1500, { answer: false });
  v.currentTime = 11.5; v.emit('timeupdate');
  await t.advance(500, { answer: false });
  await t.waits(12);
  const seen = await notes(t, 4);
  assert.ok(seen.includes(QUIET), JSON.stringify(seen));
});

// The Home Screen app's greedy feed, playing at 10:00 (tests/d15_player.cjs G4's): its fetch on its way hangs.
async function greedy(mode) {
  const made = [];
  const perf = { now: () => 0 };
  const t = harness.player({ watchdog: true, position: 600, nas: harness.fakeNas({ others: [], timeline: 'vod' }),
    context: { greedyWanted: () => true, performance: perf,
      greedyFeed: (options) => {
        const feed = { name: 'n', stored: 0, position() {}, start() {}, destroy() {}, ranges: () => [], options,
          asking: () => (t.hang === null ? 0 : t.now() - t.hang) };
        made.push(feed);
        return feed;
      } } });
  t.hang = null;
  perf.now = () => 100000 + t.elapsed();
  probing(t, mode);
  await t.open(); await t.answer();
  await t.plays(600);
  t.hang = t.now();
  const v = t.video();
  Object.assign(v, { currentTime: 610, readyState: 2, buffered: { length: 1, start: () => 0, end: () => 610 } });
  v.emit('timeupdate'); v.emit('waiting'); await t.flush();
  return t;
}

test('W3. the iPhone app\'s feed: a fetch with no answer is the NAS\'s when the probe answers, nobody\'s when it doesn\'t', async () => {
  const ok = await greedy('ok');
  assert.equal((await notes(ok, 5)).at(-1), SLOW_ANSWER);
  const late = await greedy('late');
  const seen = await notes(late, 6);
  assert.ok(UNSURE.test(seen.at(-1)), JSON.stringify(seen));
  assert.ok(!seen.includes(SLOW_ANSWER) && !seen.includes(QUIET), JSON.stringify(seen));
});

// ---------- L (U16-4): a direct-play resume

// Desktop Chrome playing the file itself (direct), resumed at `position`. The element's classes are tracked here (the
// harness's classList is a no-op): a classList accessor on the fake Element's prototype takes its constructor's
// assignment.
function tracked(t) {
  Object.defineProperty(t.Element.prototype, 'classList', {
    configurable: true,
    get() {
      if (!this.classes) {
        const set = this.classes = new Set();
        this.classSet = { add: (...c) => c.forEach((x) => set.add(x)), remove: (...c) => c.forEach((x) => set.delete(x)),
          toggle: (c, on = !set.has(c)) => (on ? set.add(c) : set.delete(c), on), contains: (c) => set.has(c) };
      }
      return this.classSet;
    },
    set() {},
  });
}

test('L1. a laptop resume at 0:30 (direct play): the picture stays hidden until the frame at 0:30 (before: 0:00 showed ~100 ms first, 2/2)', async () => {
  const t = harness.player({ position: 30, info: { mode: 'direct', duration: 600 } });
  tracked(t);
  await t.open();
  const v = t.video();
  assert.ok(v.classList.contains('is-landing'), 'hidden from the start');
  Object.assign(v, { readyState: 2, duration: 600 }); v.emit('loadedmetadata'); // the player seeks there
  assert.equal(v.currentTime, 30);
  v.seeking = true; v.emit('loadeddata'); await t.flush(); // the file's first frame (0:00) decoded meanwhile
  assert.ok(v.classList.contains('is-landing'), 'still hidden: that frame is 0:00');
  v.seeking = false; v.emit('seeked'); await t.flush();
  assert.ok(!v.classList.contains('is-landing'), 'shown at the resume point\'s frame');
});

test('L1. guards: from the start nothing is hidden; a seek that never lands still shows the picture within 1.5 s of a frame', async () => {
  const fresh = harness.player({ position: 0, info: { mode: 'direct', duration: 600 } });
  tracked(fresh);
  await fresh.open();
  assert.ok(!fresh.video().classList.contains('is-landing'));
  const t = harness.player({ position: 30, info: { mode: 'direct', duration: 600 } });
  tracked(t);
  await t.open();
  const v = t.video();
  Object.assign(v, { readyState: 2, duration: 600 }); v.emit('loadedmetadata');
  v.seeking = true; v.emit('loadeddata'); await t.flush();
  await t.advance(1600);
  assert.ok(!v.classList.contains('is-landing'), 'LANDING_MAX_MS: a picture rather than none');
});
