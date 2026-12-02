'use strict';
// Day 15 review fixes, player (docs/IOS-PLAYBACK.md "Day 15 review fixes: player"). The real openPlayer in the shared
// harness, on the shared fake NAS, on the virtual clock.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d15_review_player.cjs
// R1  the gapless switch hands over only bytes all in: a warm fetch still on its way is stopped, and the greedy feed
//     (or hls.js) asks for that fragment itself, with its own signal, headers time and progress
// R2  a fragment's 5xx answer (the NAS busy: "Playback moved to another part", "This part is still preparing", the
//     start limit) is not "Nothing is arriving…": the NAS's slow-answer words; a timeout or no HTTP answer still is
// R3  Apple's own fullscreen player: its Play after a held Pause plays (seekHolds lets the hold go)
// R4  a load other than the switch's own (a seek's reload within GAPLESS_SPIN_MS) ends `is-switching`
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const QUIET = 'Nothing is arriving from your NAS. Waiting for the connection…';
const SLOW_ANSWER = 'Your NAS is taking a while to answer. Still loading…';

const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const bar = (t) => t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
const seekTo = async (t, to) => { const b = bar(t); b.value = to; b.emit('input'); b.emit('change'); await t.flush(); };
const playButton = (t) => t.elements.find((e) => e.tag === 'button' && /player-touch-hide/.test(e.attrs.class ?? ''));
const press = async (t) => { playButton(t).emit('click', { detail: 1 }); await t.flush(); };
const label = (t) => playButton(t).getAttribute('aria-label');
const notes = async (t, n, ms = 1000) => {
  const seen = [];
  for (let i = 0; i < n; i++) { await t.advance(ms, { answer: false }); seen.push(t.note()); }
  return seen;
};

// ---------- R1: the gapless switch hands over only bytes all in (tests/d15_gapless.cjs has the desktop cases)

const sizeOf = (url) => 1000 + [...String(url)].reduce((n, c) => n + c.charCodeAt(0), 0);
const answer = (status, text = '', url = '') => ({
  ok: status >= 200 && status < 300, status, headers: { get: () => null },
  text: async () => text, arrayBuffer: async () => new ArrayBuffer(sizeOf(url)),
});
const SEG = (i) => `/api/media/hls/s1/seg${String(i).padStart(5, '0')}.m4s?playback_token=T`;
const INIT = (i) => `/api/media/hls/s1/init${String(i).padStart(5, '0')}.mp4?playback_token=T`;

// The iPhone app (greedy feed, whole-film VOD timeline) playing at 9:14.8; the page's fetch answers the fake NAS's
// playlists and fragments (`t.gate(url)` may hold a fragment: a Promise).
async function iphoneApp() {
  const nas = harness.fakeNas({ others: [], timeline: 'vod', token: '?playback_token=T' });
  const feeds = [];
  const feed = { name: 'clearstream-frag:1', stored: 0, position() {}, start() {}, destroy() {}, ranges: () => [] };
  const t = harness.player({ apple: true, position: 554.8, info: { mode: 'transcode' }, nas,
    context: { greedyWanted: () => true, greedyFeed: (opts) => { feeds.push(opts); return feed; } } });
  t.ctx.window.ManagedMediaSource = class {};
  t.calls = [];
  t.ctx.fetch = async (url, opts = {}) => {
    const range = opts.headers?.Range ?? null;
    t.calls.push({ url, range, signal: opts.signal ?? null });
    const id = /\/hls\/(s\d+)\//.exec(url)?.[1];
    const s = id ? t.nas.status(id) : { status: 200 };
    if (s.status !== 200) return answer(s.status);
    if (/index\.m3u8/.test(url)) return answer(200, harness.playlists.vod(t.info.duration, '?playback_token=T'));
    if (/\/stats/.test(url)) return answer(200, '{}');
    if (range) return answer(206);
    await t.gate?.(url);
    return answer(200, '', url);
  };
  t.net = [];
  t.Hls.DefaultConfig.loader = class NetLoader {
    constructor() { this.stats = { loading: {}, loaded: 0, total: 0 }; }
    load(context) { t.net.push(context.url); }
    abort() {} destroy() {}
  };
  t.feeds = feeds;
  t.Element.prototype.getContext = function getContext() { return { drawImage() {}, getImageData: () => ({ data: [1, 2, 3, 255] }) }; };
  await t.open(); await t.answer(); await t.plays(554.8);
  const v = t.video();
  Object.assign(v, { videoWidth: 1920, videoHeight: 1080, readyState: 4, seeking: false });
  Object.assign(t.elements.find((e) => e.kids?.includes?.(v)), { clientWidth: 390, clientHeight: 844 });
  t.first = t.client();
  return t;
}
async function playOn(t, ms, until = () => false) {
  const v = t.video();
  for (let n = 0; n < ms / 10; n++) {
    v.currentTime += 0.01;
    await t.advance(10);
    if (until()) return;
  }
}

test('R1. iPhone app, the next fragment slower than GAPLESS_BYTES_MS: at the switch its warm fetch is stopped, and the feed\'s own fetch (its signal, its headers time) asks for it; what is all in comes from memory (before: the feed waited on the warm fetch, its whole download counted as the NAS not answering)', async () => {
  const t = await iphoneApp();
  const v = t.video();
  let held = 0;
  t.gate = (url) => (url === SEG(93) && !held++ ? new Promise(() => {}) : null); // the first fetch of 93 never finishes
  await t.choose('Quality', 'Lower');
  v.currentTime = 555.0;
  await t.answer();
  assert.equal(t.first.destroyed, false, 'fetching fragment 93 while the film plays on');
  await playOn(t, 3000, () => t.first.destroyed);
  assert.equal(t.first.destroyed, true, 'switched at GAPLESS_BYTES_MS');
  assert.equal(t.feeds.length, 2);
  const warm = t.calls.find((c) => c.url === SEG(93));
  assert.equal(warm.signal?.aborted, true, 'the warm fetch on its way is stopped');
  const before = t.calls.length;
  const init = await t.feeds[1].fetcher(INIT(93), { credentials: 'same-origin' });
  assert.equal((await init.arrayBuffer()).byteLength, sizeOf(INIT(93)), 'its init section, all in, from memory');
  assert.equal(t.calls.length, before, 'nothing over the link for it');
  const signal = new AbortController().signal;
  let got = null;
  t.feeds[1].fetcher(SEG(93), { credentials: 'same-origin', signal }).then((r) => { got = r; });
  await t.flush();
  assert.equal(t.calls.length, before + 1, 'the feed\'s own fetch (before: none; it waited on the stopped one)');
  assert.equal(t.calls.at(-1).signal, signal, 'with the feed\'s signal (a seek, hold or destroy stops it)');
  assert.equal(got?.ok, true, 'answered as its own fetch is');
});

test('R1. guard: iPhone app, every byte in before the switch: all from memory, nothing stopped that was needed', async () => {
  const t = await iphoneApp();
  await t.choose('Quality', 'Lower'); await t.answer();
  assert.equal(t.first.destroyed, true);
  const before = t.calls.length;
  const got = await t.feeds[1].fetcher(SEG(92), {});
  assert.equal((await got.arrayBuffer()).byteLength, sizeOf(SEG(92)));
  assert.equal(t.calls.length, before);
});

// ---------- R2: a 5xx answer is the NAS busy, not a link with nothing on it

async function playing({ live = false } = {}) {
  const nas = harness.fakeNas({ others: [] });
  const t = harness.player({ position: 600, info: { mode: 'transcode' }, watchdog: true, mediaEvents: true, nas });
  t.Hls.Events.LEVEL_LOADED = 'hlsLevelLoaded';
  await t.open(); await t.answer();
  const v = t.video();
  Object.assign(v, { readyState: 4, seeking: false, buffered: range(0, 12), seekable: range(0, 1100) });
  t.client().fire('hlsLevelLoaded', { details: { live, edge: live ? 20 : 1100, fragments: [] } });
  await t.fragLoaded(0, 6); await t.fragLoaded(6, 6);
  await t.plays(10);
  return { t, v };
}
// A far seek inside the session (not buffered): the element seeks and hls.js asks for that fragment (`opts`).
async function seekInside({ local = 848, opts = { headersMs: 120_000 } } = {}) {
  const { t, v } = await playing();
  await seekTo(t, 600 + local);
  assert.equal(t.requests.length, 1, 'no new session: the element seeks in this one');
  v.seeking = true; v.readyState = 1; v.emit('seeking'); v.emit('waiting'); await t.flush();
  const frag = t.fragment({ start: local - (local % 2), duration: 2, ...opts });
  return { t, v, frag };
}

test('R2. a far seek inside the session, its fragment answered 503 (the NAS busy): "taking a while" at 4 s, never "Nothing is arriving…" (before: the connection blamed at 4 s)', async () => {
  const { t, frag } = await seekInside({ opts: { status: 503, headersMs: 100 } });
  const seen = await notes(t, 10);
  assert.ok(frag.errors >= 3, `hls.js retried the 503 (${frag.errors})`);
  assert.ok(seen.slice(3, 5).includes(SLOW_ANSWER), `at 4–5 s: ${JSON.stringify(seen)}`);
  assert.ok(!seen.includes(QUIET), `the link is fine: ${JSON.stringify(seen)}`);
});

test('R2. ended playlist, the next fragment answered 503 as the picture stops: no "Nothing is arriving…" (before: within 3 s)', async () => {
  const { t, v } = await playing();
  t.fragment({ start: 12, duration: 6, status: 503, headersMs: 100 });
  await t.advance(1500, { answer: false });
  v.currentTime = 11.5; v.emit('timeupdate');
  await t.advance(500, { answer: false });
  await t.waits(12);
  const seen = await notes(t, 5);
  assert.ok(!seen.includes(QUIET), JSON.stringify(seen));
  assert.ok(seen.includes(SLOW_ANSWER), `the NAS's words: ${JSON.stringify(seen)}`);
});

test('R2. guard: a 503, then a request with no HTTP answer (code 0, a dropped link): "Nothing is arriving…"', async () => {
  const { t, frag } = await seekInside({ opts: { status: 503, headersMs: 100 } });
  const first = await notes(t, 5);
  assert.ok(first.includes(SLOW_ANSWER), JSON.stringify(first));
  frag.cancel(); // its retries stop: the next request fails with no answer
  t.client().raise({ type: 'networkError', details: 'fragLoadError', fatal: false, frag: frag.frag, response: { code: 0, text: '' } });
  const seen = await notes(t, 2);
  assert.ok(seen.includes(QUIET), JSON.stringify(seen));
});

// Day 16, player 2 (U16-6): a timeout is no claim about the link; the NAS's /healthz answers (the fake NAS's): its words.
test('R2. guard: a 503, then hls.js\'s request timeout: the NAS\'s words (day 16; before: "Nothing is arriving…")', async () => {
  const { t, frag } = await seekInside({ opts: { status: 503, headersMs: 100 } });
  await notes(t, 5);
  frag.cancel();
  t.client().raise({ type: 'networkError', details: 'fragLoadTimeOut', fatal: false, frag: frag.frag });
  const seen = await notes(t, 2);
  assert.ok(seen.includes(SLOW_ANSWER) && !seen.includes(QUIET), JSON.stringify(seen));
});

// ---------- R3: Apple's own fullscreen player's Play

const lands = async (t, v) => {
  Object.assign(v, { seeking: false, readyState: 4, buffered: range(846, 852) });
  v.emit('seeked');
  if (!v.paused) v.emit('playing');
  await t.flush();
};
// WebKit (pl15b `b2`): a pause made while the element seeks is undone by its own `play` 14 ms later.
const webkitSeeking = (t, v) => {
  const pause = v.pause.bind(v);
  v.pause = function webkitPause() {
    pause();
    if (v.seeking) setImmediate(() => { if (v.seeking && v.paused) { v.paused = false; v.emit('play'); v.emit('waiting'); } });
  };
  const load = v.load.bind(v);
  v.load = function webkitLoad() { Object.assign(v, { seeking: false, paused: true }); load(); };
};
// The viewer's Pause during the seek's wait, which holds as the seek lands (day 15, player 2's H3).
async function heldPause() {
  const { t, v } = await seekInside();
  webkitSeeking(t, v);
  await t.advance(5000, { answer: false });
  await press(t);
  assert.equal(label(t), 'Play');
  await t.advance(2000, { answer: false });
  await lands(t, v);
  assert.equal(v.paused, true, 'held as the seek lands');
  return { t, v };
}

test('R3. iPhone: a held Pause, then Apple\'s own fullscreen and its Play within 3 s of the seek landing: it plays (before: paused again)', async () => {
  const { t, v } = await heldPause();
  v.webkitDisplayingFullscreen = true; v.emit('webkitbeginfullscreen'); await t.flush();
  v.paused = false; v.emit('play'); v.emit('playing'); await t.flush(); // Apple's Play: no toggle, no play() of the page
  await t.advance(1000, { answer: false });
  assert.equal(v.paused, false, 'the viewer\'s Play holds');
});

test('R3. iPhone: already in Apple\'s fullscreen when its Play comes (no begin event seen since the hold): it plays', async () => {
  const { t, v } = await heldPause();
  v.webkitDisplayingFullscreen = true;
  v.paused = false; v.emit('play'); await t.flush();
  await t.advance(1000, { answer: false });
  assert.equal(v.paused, false);
});

test('R3. guard: inline (no fullscreen), WebKit\'s own play within 3 s of landing is still paused (H3)', async () => {
  const { t, v } = await heldPause();
  v.paused = false; v.emit('play'); await t.flush();
  assert.equal(v.paused, true);
});

// ---------- R4: a seek's reload right after a switch is a wait the viewer is shown

async function converted() {
  const nas = harness.fakeNas({ others: [] });
  const t = harness.player({ position: 600, info: { mode: 'transcode' }, nas });
  t.ctx.fetch = async (url, opts = {}) => {
    const id = /\/hls\/(s\d+)\//.exec(url)?.[1];
    const s = id ? t.nas.status(id) : { status: 200 };
    if (s.status !== 200) return answer(s.status);
    if (/index\.m3u8/.test(url)) return answer(200, harness.playlists.event(600));
    if (/\/stats/.test(url)) return answer(200, '{}');
    return answer(opts.headers?.Range ? 206 : 200, '', url);
  };
  t.Hls.DefaultConfig.loader = class NetLoader {
    constructor() { this.stats = { loading: {}, loaded: 0, total: 0 }; }
    load() {} abort() {} destroy() {}
  };
  await t.open(); await t.answer();
  const v = t.video();
  Object.assign(v, { videoWidth: 1920, videoHeight: 1080, readyState: 4, seeking: false });
  await t.plays(3);
  t.Element.prototype.getContext = function getContext() { return { drawImage() {}, getImageData: () => ({ data: [1, 2, 3, 255] }) }; };
  const stage = t.elements.find((e) => e.kids?.includes?.(v));
  Object.assign(stage, { clientWidth: 1280, clientHeight: 720 });
  const classes = t.classes = new Set();
  stage.classList = { add: (c) => classes.add(c), remove: (c) => classes.delete(c), toggle: (c, on) => (on ?? !classes.has(c) ? classes.add(c) : classes.delete(c)), contains: (c) => classes.has(c) };
  t.first = t.client();
  return t;
}

test('R4. a seek 0.2 s after the switch: its reload drops `is-switching` at once, so the spinner and controls show its wait (before: hidden until 0.6 s)', async () => {
  const t = await converted();
  await t.choose('Quality', 'Lower'); await t.answer();
  assert.equal(t.first.destroyed, true, 'switched');
  assert.equal(t.classes.has('is-switching'), true);
  await t.advance(200, { answer: false });
  await seekTo(t, 1500);
  assert.equal(t.classes.has('is-switching'), false, 'the seek\'s load is a wait the viewer sees');
  assert.equal(t.classes.has('is-loading'), true);
});

test('R4. guard: the switch\'s own load keeps `is-switching` (until it plays or 0.6 s)', async () => {
  const t = await converted();
  await t.choose('Quality', 'Lower'); await t.answer();
  await t.advance(300, { answer: false });
  assert.equal(t.classes.has('is-switching'), true);
});
