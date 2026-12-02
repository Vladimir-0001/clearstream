'use strict';
// Day 18 review fixes: player (docs/IOS-PLAYBACK.md "Day 18 review fixes: player"). The real openPlayer in the shared
// harness (tests/player_harness.js) on the virtual clock.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d18_review_player.cjs
// R1  a seek while the film plays on from its buffer (day 18's playOnThenRecover): the reload starts at the seek's
//     target, and the save says so (before: back at the trouble's point, the viewer's seek undone, a hand-off early)
// R2  a scrub in Apple's own fullscreen player while a seek of ours waits: left where the viewer put it (before: the
//     60 s seekAimed window sent it back to our old target)
// R3  Chrome frozen with data while the next fragment arrives (day 16's a700): the watchdog's nudge frees it (before:
//     no nudge until that fragment landed); WebKit on the feed keeps day 18's wait (U18-2)
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const APPLE = { vendor: 'Apple Computer, Inc.', userAgent: 'Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 clearstream-app' };
const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const key = (t, k) => t.dialog().emit('keydown', { key: k, target: t.dialog() });
const bar = (t) => t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
const seekTo = async (t, to) => { const b = bar(t); b.value = to; b.emit('input'); b.emit('change'); await t.flush(); };
const withSaves = (t) => {
  const api = t.ctx.api;
  t.saves = [];
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && /^\/api\/playback\//.test(url)) t.saves.push({ at: t.now(), ...(opts.json ?? {}) });
    return api(url, opts);
  };
};

// ---------- R1: a seek while playing on

// tests/d18_player.cjs's cutFilm: a converted film playing at 10:25 (25 s into its load) with 30 s buffered, its event
// session's 30 s seekable; `down()` cuts the link.
async function cutFilm() {
  let cut = false;
  const t = harness.player({ watchdog: true, mediaEvents: true, recordClasses: true, position: 600, limit: 7200, info: { mode: 'transcode' },
    item: { id: 1, title: 'Sandbox Long MKV', kind: 'video', mtime: 7, has_poster: true },
    session: (r, i) => (cut ? Object.assign(new TypeError('Failed to fetch'), { status: 0 })
      : { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: t.start(r), timeline: 'event' }) });
  await t.open(); await t.answer();
  const fetch = t.ctx.fetch;
  t.ctx.fetch = (url, opts) => (cut ? Promise.reject(new TypeError('Failed to fetch')) : fetch(url, opts));
  const v = t.video();
  Object.assign(v, { videoWidth: 1280, videoHeight: 720, readyState: 4, seeking: false, buffered: range(0, 30), seekable: range(0, 30) });
  t.Element.prototype.getContext = function getContext() { return { drawImage() {}, getImageData: () => ({ data: [1, 2, 3, 255] }) }; };
  const stage = t.elements.find((e) => e.kids?.includes?.(v));
  Object.assign(stage, { clientWidth: 1280, clientHeight: 720 });
  await t.fragLoaded(0, 6);
  await t.plays(25);
  withSaves(t);
  const load = v.load.bind(v);
  v.loads = 0;
  v.load = () => { v.loads++; load(); Object.assign(v, { readyState: 0, currentTime: 0, buffered: { length: 0 } }); };
  return { t, v, down: () => { cut = true; } };
}
// The element plays its buffer in 250 ms ticks while it isn't paused or seeking and has some, then waits.
async function playBuffer(t, v, seconds) {
  for (let ms = 0; ms < seconds * 1000; ms += 250) {
    if (!v.paused && !v.seeking && v.readyState >= 3 && v.buffered.length && v.currentTime + 0.25 <= v.buffered.end(0) + 1e-9) {
      v.currentTime += 0.25; v.emit('timeupdate');
    } else if (!v.paused && !v.seeking && v.readyState >= 3) {
      v.readyState = 2; v.emit('waiting');
    }
    await t.advance(250, { answer: false });
  }
}
// hls.js gives up (the cut), the film plays on 2 s from its buffer (10:27), then the viewer's seek (`press`).
async function seekWhilePlayingOn(press, { lands = false } = {}) {
  const { t, v, down } = await cutFilm();
  down();
  t.client().raise({ type: 'networkError', details: 'levelLoadError', fatal: true });
  await t.flush();
  await playBuffer(t, v, 2);
  assert.ok(v.currentTime >= 26.9 && v.loads === 0, `playing on from the buffer: ${v.currentTime}`);
  const asks = t.requests.length, saved = t.saves.length;
  await press(t);
  const target = v.currentTime;
  v.seeking = true; v.emit('seeking'); await t.flush();
  if (lands) { v.seeking = false; v.emit('seeked'); await t.flush(); }
  await playBuffer(t, v, 3);
  const asked = t.requests.slice(asks).filter((r) => /\/hls\?/.test(r.path));
  return { t, v, target, asked, saved };
}

test('R1. Back 10 while playing on from the buffer: the reload starts at 10:17, the seek\'s target (before: at 10:25, the trouble\'s point, the viewer\'s seek undone)', async () => {
  const { t, target, asked, saved } = await seekWhilePlayingOn((u) => { key(u, 'ArrowLeft'); return u.flush(); });
  assert.ok(Math.abs(target - 17) < 0.3, `the element seeks to 0:17 of its load: ${target}`);
  assert.ok(asked.length >= 1, 'it reconnects');
  const start = t.start(asked.at(-1));
  assert.ok(Math.abs(start - 617) < 0.6, `the reload starts at the target (10:17): ${start}`);
  // The hand-off: no save after the seek goes back to 10:25 or past the target by more than it could play.
  const after = t.saves.slice(saved).map((s) => s.position).filter(Number.isFinite);
  for (const s of after) assert.ok(s >= 616.5 && s <= 620, `saved at the target, not 10:25: ${after}`);
  t.ctx.state.player.save(true); await t.flush();
  const last = t.saves.map((s) => s.position).filter(Number.isFinite).at(-1);
  assert.ok(last >= 616.5 && last <= 620, `the next screen resumes at 10:17: ${last}`);
});

test('R1. a scrub back that lands in the buffer while playing on: the reload starts where the film got to after it (before: 10:25, a jump forward)', async () => {
  const { t, v, asked } = await seekWhilePlayingOn((u) => seekTo(u, 612), { lands: true });
  assert.ok(asked.length >= 1, 'it reconnects');
  const start = t.start(asked.at(-1));
  assert.ok(start >= 611.9 && start <= 613.5, `from the scrub's spot (10:12 and what it played): ${start}; element ${v.currentTime}`);
});

test('R1. guard: no seek, the play-on as before (the reload from where the buffer ran out, 10:29–10:30)', async () => {
  const { t, v, down } = await cutFilm();
  down();
  t.client().raise({ type: 'networkError', details: 'levelLoadError', fatal: true });
  await t.flush();
  const asks = t.requests.length;
  await playBuffer(t, v, 8);
  await t.advance(3000, { answer: false });
  const asked = t.requests.slice(asks).filter((r) => /\/hls\?/.test(r.path));
  assert.ok(asked.length >= 1);
  const start = t.start(asked[0]);
  assert.ok(start >= 629 && start <= 630.1, `from the frame it reached: ${start}`);
});

// ---------- R2: Apple's own fullscreen player

// The iPhone app on its greedy path (d18_player2.cjs's iphoneApp): WebKit, hls.js on the whole-film timeline.
async function iphoneApp({ position = 300 } = {}) {
  const t = harness.player({ watchdog: true, mediaEvents: true, recordClasses: true, position, limit: 7200,
    info: { mode: 'remux', convertible: true, duration: 600 },
    nas: harness.fakeNas({ others: [], timeline: 'vod' }),
    context: { navigator: APPLE, greedyWanted: () => true,
      greedyFeed: (options) => (t.feed = { name: 'n', stored: 0, options, position() {}, start() {}, destroy() {}, ranges: () => [],
        asking: () => 0 }) } });
  t.ctx.window.ManagedMediaSource = class {};
  await t.open(); await t.answer();
  assert.ok(t.feed, 'the greedy path');
  withSaves(t);
  const v = t.video();
  v.currentTime = position;
  v.readyState = 4; v.paused = false; v.emit('play'); v.emit('playing'); await t.flush();
  return { t, v };
}

// Its part arrives at 350 kbit/s meanwhile (d18_player2.cjs's feedWire, shortened): fragments of 525 kB, 12 s each,
// told through the feed's onBytes and handed to hls.js, so the seek's wait is a slow link's, not a dead one.
async function arriving(t, seconds, from = 20) {
  const perf = () => t.ctx.performance.now(), on = (got) => t.feed.options.onBytes?.(got), began = t.now();
  let i = from, flight = null;
  while (t.now() - began < seconds * 1000) {
    if (!flight) {
      const frag = { start: i * 6, duration: 6, sn: i, type: 'main', stats: { loaded: 0, total: 525_000, loading: { start: perf(), first: 0, end: 0 } } };
      flight = { i: i++, frag, first: perf(), loaded: 0 };
      t.client().fire(t.Hls.Events.FRAG_LOADING, { frag });
    }
    flight.loaded = Math.min(525_000, flight.loaded + Math.floor((350 * 250) / 8));
    const done = flight.loaded >= 525_000 ? perf() : 0;
    on({ i: flight.i, kind: 'media', first: flight.first, loaded: flight.loaded, size: 525_000, done, duration: 6 });
    if (done) {
      Object.assign(flight.frag.stats, { loaded: 525_000, loading: { start: flight.frag.stats.loading.start, first: perf(), end: perf() } });
      t.client().fire(t.Hls.Events.FRAG_LOADED, { frag: flight.frag });
      flight = null;
    }
    await t.advance(250, { answer: true });
  }
}

test('R2. a scrub to 7:30 in Apple\'s fullscreen player while our seek to 2:00 still waits: it stays at 7:30, and 7:30 is saved (before: sent back to 2:00)', async () => {
  const { t, v } = await iphoneApp({ position: 300 });
  Object.assign(v, { currentTime: 306, buffered: range(294.1, 312) });
  await seekTo(t, 120); // our seek (seekAim 2:00), its part slow to come
  assert.ok(Math.abs(v.currentTime - 120) < 0.01);
  Object.assign(v, { seeking: true, readyState: 1 });
  v.emit('seeking'); v.emit('waiting'); await t.flush();
  await arriving(t, 20);
  // Apple's own player: the viewer scrubs there (no seek() of ours), and it lands with 2:00 also buffered by now.
  v.webkitDisplayingFullscreen = true; v.emit('webkitbeginfullscreen'); await t.flush();
  v.currentTime = 450; v.emit('seeking'); await t.flush();
  const before = t.saves.length;
  Object.assign(v, { seeking: false, readyState: 4, buffered: range(100, 460) });
  v.emit('seeked'); v.emit('timeupdate'); await t.flush();
  assert.ok(Math.abs(v.currentTime - 450) < 0.01, `left at the viewer's 7:30: ${v.currentTime}`);
  const saved = t.saves.slice(before).map((s) => s.position);
  assert.ok(saved.length >= 1 && saved.every((s) => Math.abs(s - 450) < 0.3), `saved at 7:30: ${saved}`);
});

test('R2. guard: our own seek\'s late landing past its target (U18-6, no seeking of its own) is still sent back', async () => {
  const { t, v } = await iphoneApp({ position: 300 });
  Object.assign(v, { currentTime: 306, buffered: range(294.1, 312) });
  await seekTo(t, 120);
  Object.assign(v, { seeking: true, readyState: 1 });
  v.emit('seeking'); v.emit('waiting'); await t.flush();
  await arriving(t, 40);
  Object.assign(v, { seeking: false, readyState: 2, currentTime: 126.09, buffered: range(119.98, 132) });
  v.emit('seeked'); await t.flush();
  assert.ok(Math.abs(v.currentTime - 120) < 0.01, `sent back to 2:00: ${v.currentTime}`);
});

// ---------- R3: the nudge while a fragment arrives

// Frozen at 0:25 of its load with 5 s buffered past it, not paused (Chrome's a700 stop, or WebKit's U18-2 hold), while
// the next fragment arrives slowly (6 s of film at 700 kbit/s: ~17 s). Returns when the player moved the clock (s).
async function frozenWhileArriving(t, v, { seconds = 8, arrives = true } = {}) {
  Object.assign(v, { currentTime: 25, buffered: range(0, 30), readyState: 4, paused: false, seeking: false });
  if (arrives) t.fragment({ start: 30, duration: 6, bytes: 1_500_000, kbps: 700, headersMs: 200 });
  v.emit('waiting'); await t.flush();
  const began = t.now();
  while (t.now() - began < seconds * 1000) {
    await t.advance(250, { answer: false });
    if (Math.abs(v.currentTime - 25) > 0.01) return (t.now() - began) / 1000;
  }
  return null;
}

const chrome = async () => {
  const t = harness.player({ watchdog: true, mediaEvents: true, position: 0, limit: 7200, info: { mode: 'transcode' } });
  await t.open(); await t.answer();
  await t.fragLoaded(0, 6);
  await t.plays(25);
  return { t, v: t.video() };
};

test('R3. Chrome frozen with 5 s buffered while the next fragment arrives: the watchdog\'s nudge frees it as with nothing arriving (before: none until that fragment landed, ~17 s)', async () => {
  const control = await chrome();
  const plain = await frozenWhileArriving(control.t, control.v, { arrives: false });
  assert.ok(plain !== null && plain <= 4.5, `the nudge with nothing arriving: at ${plain} s (the watchdog's 1 s looks, 1.5 s stuck)`);
  const { t, v } = await chrome();
  const nudged = await frozenWhileArriving(t, v);
  assert.ok(nudged !== null && nudged <= plain + 0.5, `nudged at ${nudged} s (with nothing arriving: ${plain} s)`);
  assert.ok(v.currentTime > 25 && v.currentTime < 25.5, `a small nudge: ${v.currentTime}`);
  assert.ok(!/damaged/i.test(t.note() ?? ''), 'no damage verdict');
});

test('R3. guard: WebKit on the greedy feed (U18-2) waits for the part on its way: no nudge', async () => {
  const { t, v } = await iphoneApp({ position: 300 });
  Object.assign(v, { currentTime: 300, buffered: range(294.1, 306.02), readyState: 4, paused: false });
  const perf = () => t.ctx.performance.now(), on = (got) => t.feed.options.onBytes?.(got);
  const frag = { start: 306, duration: 6, sn: 51, type: 'main', stats: { loaded: 0, total: 525_000, loading: { start: perf(), first: 0, end: 0 } } };
  t.client().fire(t.Hls.Events.FRAG_LOADING, { frag });
  const first = perf();
  let loaded = 0;
  for (let ms = 0; ms < 8000; ms += 250) {
    loaded = Math.min(525_000, loaded + Math.floor((350 * 250) / 8));
    on({ i: 51, kind: 'media', first, loaded, size: 525_000, done: 0, duration: 6 });
    await t.advance(250, { answer: true });
  }
  assert.ok(Math.abs(v.currentTime - 300) < 0.01, `no nudge while the part arrives: ${v.currentTime}`);
});
