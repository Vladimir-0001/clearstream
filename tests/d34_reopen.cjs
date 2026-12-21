'use strict';
// Day 34 P0 (docs/STREAMING.md "Day 34 P0: a reopened app"). The real openPlayer in the shared harness.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d34_reopen.cjs
// The owner's iPhone app, on reopening: audio and video cut out; sometimes a black empty player; and "it will pause
// for 5-7 seconds and then say reconnecting when we have more cached, that definitely shouldn't be a problem".
// 1. A film still downloading (Get & play) is event HLS, which the NAS reaped 75 s after a frozen page's last word. The
//    leave now says so (POST …/park) for event sessions too, and the NAS keeps them (tests/test_d34_event_park.py).
// 2. A session found gone while the film plays with seconds buffered said "Reconnecting…" at once, though the buffer
//    played on and the new session was picked up under it. The words wait until the buffer is nearly gone.
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const OK = { ok: true, status: 200 }, GONE = { ok: false, status: 404 };

function film({ timeline = 'event', apple = false } = {}) {
  const nas = { gone: new Set(), asks: [] };
  const t = harness.player({
    apple, position: 600, info: { mode: 'remux', duration: 5400 },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: +/start=([\d.]+)/.exec(r.path)[1], timeline }),
    intervals: (fn) => fn.toString().includes('probeSession'),
    playlist: (url) => {
      const id = /\/api\/media\/hls\/([^/?]+)\//.exec(url)?.[1];
      nas.asks.push({ at: t.ctx.Date.now(), url });
      return id && nas.gone.has(id) ? GONE : OK;
    },
  });
  t.nas = nas;
  return t;
}

// The element holds `ahead` s past `at` (this load's timeline), as hls.js's buffer does.
function buffer(t, at, ahead) {
  t.video().buffered = { length: 1, start: () => 0, end: () => at + ahead };
}

async function playingWithBuffer(t, ahead) {
  await t.open(); await t.answer(); await t.plays(0);
  await t.fragLoaded(0, 6);
  buffer(t, 0, ahead);
  await t.keepsPlaying(1);
}

test('day 34: a gone session found while the film plays with a deep buffer says nothing and loads the new one under it', async () => {
  const t = film();
  await playingWithBuffer(t, 30);
  t.nas.gone.add('s0'); // reaped while the page was frozen: the keepalive's probe (or the return's) hears the 404
  const words = [];
  for (let s = 2; s <= 40 && t.requests.length === 1; s++) {
    buffer(t, s, 30); // the buffer stays deep: plenty cached the whole time
    await t.keepsPlaying(s);
    await t.advance(1000);
    words.push(t.note());
  }
  assert.equal(t.requests.length, 2, 'a new session asked for (before: the same)');
  assert.deepEqual(words.filter((w) => /Reconnecting|connection/i.test(w)), [],
    'no "Reconnecting…" while more than 8 s are buffered ahead (before: said at the probe, with 30 s in hand)');
});

// Safari's own HLS player (the iPhone app on a film still downloading) has no hls.js: pickUp() can't play on under the
// buffer, so a gone session there reloads the element, and the viewer must be told (round 2 of #471).
test('day 34: native HLS (no hls.js) keeps "Reconnecting…" for a gone session even with a deep buffer', async () => {
  const t = film({ apple: true });
  await t.open(); await t.answer(); await t.plays(0);
  buffer(t, 0, 30);
  await t.keepsPlaying(1);
  t.nas.gone.add('s0');
  const v = t.video();
  v.error = { code: 2, message: 'network' }; // Apple's player reports its session's 404 (MEDIA_ERR_NETWORK) with seconds in hand
  v.emit('error');
  await t.flush();
  let said = null;
  // The clock stands still (Apple's player stuck on the gone session) with the buffer deep: the play-on wait ends and
  // recover() runs with more than 8 s buffered, where hls.js would have picked the new session up under it.
  for (let s = 2; s <= 60 && t.requests.length === 1; s++) {
    await t.advance(1000);
    said ??= /Reconnecting…/.test(t.note()) ? s : null;
  }
  assert.equal(t.requests.length, 2, 'the new session was asked for');
  assert.ok(said !== null, 'the words come: this player cannot play on under its buffer (before the gate: silent)');
});

test('day 34: the same 404 with the buffer nearly gone still says "Reconnecting…" (the viewer is about to see it)', async () => {
  const t = film();
  await playingWithBuffer(t, 2);
  t.nas.gone.add('s0');
  let said = null;
  for (let s = 2; s <= 40 && t.requests.length === 1; s++) {
    buffer(t, s, 2);
    await t.keepsPlaying(s);
    await t.advance(1000);
    said ??= /Reconnecting…/.test(t.note()) ? s : null;
  }
  assert.ok(said !== null, 'with 2 s buffered the words still come');
});

// What the page sends: its api() calls, and the document's leave/return, as tests/d9_close.cjs drives them.
function leaving(options) {
  const t = film(options);
  t.calls = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { t.calls.push({ url, method: opts.method ?? 'GET', keepalive: !!opts.keepalive }); return api(url, opts); };
  t.parks = () => t.calls.filter((c) => /\/park$/.test(c.url));
  t.backs = () => t.calls.filter((c) => /\/back$/.test(c.url));
  t.show = async () => { t.document.hidden = false; t.document.visibilityState = 'visible'; for (const fn of t.docListeners.get('visibilitychange') || []) fn({}); await t.flush(); };
  t.hide = async () => { t.document.hidden = true; t.document.visibilityState = 'hidden'; for (const fn of t.docListeners.get('visibilitychange') || []) fn({}); await t.flush(); };
  t.pauses = async () => { const v = t.video(); v.paused = true; v.emit('pause'); await t.flush(); };
  return t;
}

test('day 34: a paused film leaving the page parks its EVENT session too, once (before: only native VOD)', async () => {
  const t = leaving();
  await t.open(); await t.answer(); await t.plays(0);
  await t.fragLoaded(0, 6);
  await t.pauses();
  await t.hide();
  assert.deepEqual(t.parks(), [{ url: '/api/media/hls/s0/park', method: 'POST', keepalive: true }],
    'the NAS keeps an event session its page parked (app/transcode.py park_hls); before, the 75 s rule reaped it under the frozen page');
});

test('day 34: a film still playing out of sight parks nothing (a desktop tab, or iOS about to pause it)', async () => {
  const t = leaving();
  await t.open(); await t.answer(); await t.plays(0);
  await t.hide();
  assert.deepEqual(t.parks(), []);
});

test('day 34: a parked EVENT session is still asked by the paused page\'s 30 s probe (harmless: only the return\'s word ends the park)', async () => {
  const t = leaving();
  await t.open(); await t.answer(); await t.plays(0);
  await t.pauses();
  await t.hide();
  const before = t.fetched.filter((u) => /\/s0\/index\.m3u8$/.test(u)).length;
  await t.advance(95000);
  const asks = t.fetched.filter((u) => /\/s0\/index\.m3u8$/.test(u)).length - before;
  assert.ok(asks >= 2, `the probe goes on while the page runs (native VOD's parked session isn't probed: it would revive it): ${asks}`);
});

// Round 3 of #471: the NAS ends a park only on the page's own word that it is visible again (POST …/back); a request,
// even the page's own, never does (a hidden page's hls.js and keepalive still ask).
test('day 34: the page says it is back (POST …/back, keepalive) when it is visible again after a park, once', async () => {
  const t = leaving();
  await t.open(); await t.answer(); await t.plays(0);
  await t.fragLoaded(0, 6);
  await t.pauses();
  await t.hide();
  assert.deepEqual(t.backs(), [], 'nothing is said while the page is away');
  await t.advance(95000); // its probes go on, as a running hidden tab\'s do: not a return
  assert.deepEqual(t.backs(), [], 'a probe from a hidden page is not the page\'s word that it is back');
  await t.show();
  assert.deepEqual(t.backs(), [{ url: '/api/media/hls/s0/back', method: 'POST', keepalive: true }],
    'before: the NAS took the first request after the park for the return, and so any leftover ended the hold');
  await t.show(); // another event (pageshow after visibilitychange) says nothing more
  assert.equal(t.backs().length, 1);
});

test('day 34: a page that was never parked sends no return signal, and neither does a native VOD session (it revives on its next request)', async () => {
  const t = leaving();
  await t.open(); await t.answer(); await t.plays(0);
  await t.hide(); // playing out of sight: no park
  await t.show();
  assert.deepEqual(t.backs(), []);
  const v = leaving({ timeline: 'vod' });
  await v.open(); await v.answer(); await v.plays(0);
  await v.fragLoaded(0, 6);
  await v.pauses();
  await v.hide();
  assert.equal(v.parks().length, 1, 'the VOD session is parked (the NAS frees its places)');
  await v.show();
  assert.deepEqual(v.backs(), []);
});

// ============================================================================
// Ungraceful Close & Reopen Slices 2 + 3 (2026-12-08 audit: P0-3..P0-5, P1-1..P1-5, P2-5)
// ============================================================================
const fs = require('node:fs');
const vm = require('node:vm');
const APP_SRC = fs.readFileSync(require('node:path').join(__dirname, '..', 'app', 'static', 'app.js'), 'utf8');
const BOOT_SRC = fs.readFileSync(require('node:path').join(__dirname, '..', 'app', 'static', 'boot.js'), 'utf8');
const sliceApp = (from, to) => harness.between(from, to, APP_SRC);
const flush = async () => { for (let i = 0; i < 12; i++) await new Promise(setImmediate); };

function wakePlayer(options = {}) {
  const winListeners = new Map();
  const calls = [];
  const t = harness.player({
    position: 600,
    recordClasses: true,
    info: { mode: 'remux', duration: 5400, ...options.info },
    session: (r, i) => ({
      session: `s${i}`,
      playlist: `/api/media/hls/s${i}/index.m3u8`,
      start: +(/start=([\d.]+)/.exec(r.path)?.[1] ?? 0),
      timeline: options.timeline ?? 'event',
    }),
    ...options,
    context: { ...options.context },
  });
  t.ctx.window.addEventListener = (name, fn) => winListeners.set(name, [...(winListeners.get(name) || []), fn]);
  t.ctx.window.removeEventListener = (name, fn) => winListeners.set(name, (winListeners.get(name) || []).filter((f) => f !== fn));
  t.winListeners = winListeners;
  const origApi = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    calls.push({ url, method: opts.method ?? 'GET', keepalive: !!opts.keepalive, headers: opts.headers ?? null, json: opts.json ?? null });
    return origApi(url, opts);
  };
  t.calls = calls;
  t.fireDoc = async (name, ev = {}) => { for (const fn of [...(t.docListeners.get(name) || [])]) fn(ev); await t.flush(); };
  t.fireWin = async (name, ev = {}) => { for (const fn of [...(t.winListeners.get(name) || [])]) fn(ev); await t.flush(); };
  t.hide = async () => { t.document.hidden = true; t.document.visibilityState = 'hidden'; await t.fireDoc('visibilitychange'); };
  t.show = async () => { t.document.hidden = false; t.document.visibilityState = 'visible'; await t.fireDoc('visibilitychange'); };
  return t;
}

test('P0-3: local decoder/buffer eviction on iOS/Chrome wake recovers immediately (readyState 0, error, closed MediaSource, evicted buffer)', async () => {
  // 1. iOS ManagedMediaSource / hls.js: readyState drops to 0 after background -> immediate recoverMediaError on wake (0 s, not Firefox-only)
  const feedA = { name: 'n', stored: 30, complete: false, position() {}, start() {}, destroy() {}, ranges: () => [] };
  const a = wakePlayer({
    apple: true, timeline: 'vod',
    context: {
      navigator: { userAgent: 'Mozilla/5.0 (iPhone) AppleWebKit/605.1.15', vendor: 'Apple Computer, Inc.' },
      greedyWanted: () => true, greedyFeed: () => feedA,
    },
  });
  a.ctx.window.ManagedMediaSource = class {};
  await a.open(); await a.answer();
  const av = a.video();
  av.readyState = 4; av.videoWidth = 1920; av.videoHeight = 1080;
  av.buffered = { length: 1, start: () => 0, end: () => 30 };
  await a.plays(10);
  await a.hide();
  av.readyState = 0; // OS evicted video decoder surface silently (no error event)
  await a.show();
  assert.equal(a.client().recovered, 1, 'readyState === 0 triggers immediate reattach on iOS wake');

  // 2. Closed ManagedMediaSource / MediaSource on wake -> immediate reattach
  const b = wakePlayer({ context: { navigator: { userAgent: 'Mozilla/5.0 Chrome/130.0', vendor: 'Google Inc.' } } });
  await b.open(); await b.answer();
  const bv = b.video();
  bv.readyState = 4; bv.buffered = { length: 1, start: () => 0, end: () => 30 };
  await b.plays(10);
  await b.hide();
  b.client().mediaSource = { readyState: 'closed' };
  await b.show();
  assert.equal(b.client().recovered, 1, 'closed MediaSource triggers immediate reattach on wake');

  // 3. Evicted buffer (had buffered data before sleep, buffered.length === 0 on wake) -> immediate reattach
  const c = wakePlayer({ context: { navigator: { userAgent: 'Mozilla/5.0 Chrome/130.0', vendor: 'Google Inc.' } } });
  await c.open(); await c.answer();
  const cv = c.video();
  cv.readyState = 4; cv.buffered = { length: 1, start: () => 0, end: () => 30 };
  await c.plays(10);
  await c.hide();
  cv.buffered = { length: 0 };
  await c.show();
  assert.equal(c.client().recovered, 1, 'evicted buffered.length === 0 triggers immediate reattach on wake');

  // 4. Direct MP4 with el.error on wake -> reloads immediately (0 s)
  const d = wakePlayer({ info: { mode: 'direct', duration: 5400 } });
  await d.open();
  const dv = d.video();
  dv.readyState = 4; dv.buffered = { length: 1, start: () => 0, end: () => 30 };
  dv.emit('loadedmetadata');
  await d.plays(610);
  let loads = 0;
  const origLoad = dv.load.bind(dv);
  dv.load = () => { loads++; return origLoad(); };
  await d.hide();
  dv.error = { code: 3, message: 'decode' };
  await d.show();
  assert.ok(loads >= 1, 'Direct MP4 with el.error reloads immediately on wake');
});

test('P0-5: Direct MP4 and downloading Native HLS dead sockets on wake recover in 2.5 s instead of waiting 15 s', async () => {
  const t = wakePlayer({ info: { mode: 'direct', duration: 5400 } });
  await t.open();
  const v = t.video();
  v.readyState = 4; v.buffered = { length: 1, start: () => 0, end: () => 620 };
  v.emit('loadedmetadata');
  await t.plays(610);
  let reloads = 0;
  const origLoad = v.load.bind(v);
  v.load = () => { reloads++; return origLoad(); };
  await t.hide();
  await t.show(); // socket is half-open: readyState still 4, no error event, currentTime frozen at 610
  await t.advance(2000);
  assert.equal(reloads, 0, 'does not reload before 2.5 s');
  await t.advance(600);
  assert.equal(reloads, 1, 'reloads Direct MP4 at 2.5 s when currentTime did not move after wake');

  // Downloading Native HLS with frozen clock after wake also recovers at 2.5 s
  const h = wakePlayer({ apple: true, info: { mode: 'remux', duration: 5400, downloading: true } });
  await h.open(); await h.answer();
  const hv = h.video();
  hv.readyState = 4; hv.buffered = { length: 1, start: () => 0, end: () => 30 };
  await h.plays(15);
  const statsBefore = h.fetched.filter((u) => /\/stats$/.test(u)).length;
  await h.hide();
  await h.show();
  await h.advance(2600);
  assert.ok(h.fetched.filter((u) => /\/stats$/.test(u)).length > statsBefore || h.requests.length > 1,
    'downloading Native HLS triggers wake recovery at 2.5 s instead of stalling 15 s');
});

test('P0-5: Native HLS wake recovery when holdStill fails never leaves .is-landing hiding <video> (no black player)', async () => {
  const t = wakePlayer({
    apple: true,
    info: { mode: 'remux', duration: 5400, downloading: true, has_poster: false },
  });
  await t.open({ art: '/api/entertainment/art/backdrop.jpg' });
  await t.answer();
  const v = t.video();
  const stage = t.elements.find((e) => e.kids?.includes?.(v));
  stage.clientWidth = 390; stage.clientHeight = 844;
  v.readyState = 4; v.videoWidth = 1920; v.videoHeight = 1080;
  v.buffered = { length: 1, start: () => 0, end: () => 30 };
  await t.plays(10);
  // GPU surface evicted: holdStill fails (getContext returns alpha=0), readyState drops to 0, session 404s so load() runs
  t.Element.prototype.getContext = () => ({ drawImage() {}, getImageData: () => ({ data: [0, 0, 0, 0] }) });
  t.ctx.fetch = async () => ({ ok: false, status: 404, headers: { get: () => null }, text: async () => '' });
  await t.hide();
  v.readyState = 0;
  await t.show();
  assert.equal(t.requests.length, 2, 'Native HLS recovery requested a fresh session');
  assert.equal(v.classList.contains('is-landing'), false, 'never hides <video> with .is-landing when holdStill fails on Native HLS wake');
  const seekFrame = t.elements.find((e) => e.attrs?.class === 'player-seekframe');
  assert.equal(seekFrame.hidden, false, 'falls back immediately to backdrop art instead of a black box');
  assert.match(seekFrame.style.backgroundImage, /backdrop\.jpg/);
});

test('P1-5: greedy wake 404 recovers immediately on low buffer and preserves feed.complete locally-cached playback', async () => {
  // 1. feed.complete === true: 404 on wake or Play never tears down locally cached film
  let goneA = false;
  const feedA = { name: 'n', stored: 600, complete: true, position() {}, start() {}, destroy() {}, ranges: () => [] };
  const a = wakePlayer({
    apple: true, timeline: 'vod',
    context: { greedyWanted: () => true, greedyFeed: () => feedA },
    playlist: () => (goneA ? GONE : OK),
  });
  a.ctx.window.ManagedMediaSource = class {};
  await a.open(); await a.answer();
  const av = a.video();
  av.readyState = 4; av.buffered = { length: 1, start: () => 0, end: () => 600 };
  await a.plays(100);
  await a.hide();
  goneA = true;
  await a.show();
  assert.equal(a.requests.length, 1, 'feed.complete keeps playing from CacheStorage on 404 without tearing down');
  av.paused = true; av.emit('pause'); await a.flush();
  av.paused = false; av.emit('play'); await a.flush();
  assert.equal(a.requests.length, 1, 'pressing Play on feed.complete never forces a new NAS session');

  // 2. !feed.complete with low buffer on wake: single 404 recovers immediately (not 90 s / 3 probes)
  let goneB = false;
  const feedB = { name: 'n', stored: 4, complete: false, position() {}, start() {}, destroy() {}, ranges: () => [] };
  const b = wakePlayer({
    apple: true, timeline: 'vod',
    context: { greedyWanted: () => true, greedyFeed: () => feedB },
    playlist: () => (goneB ? GONE : OK),
  });
  b.ctx.window.ManagedMediaSource = class {};
  await b.open(); await b.answer();
  const bv = b.video();
  bv.readyState = 4; bv.buffered = { length: 1, start: () => 0, end: () => 12 }; // only 2 s ahead at t=10
  await b.plays(10);
  await b.hide();
  goneB = true;
  await b.show();
  await b.advance(1100);
  assert.equal(b.requests.length, 2, 'low-buffer greedy wake 404 recovers immediately instead of swallowing 2 probes (90 s)');
});

test('P2-5 & #493: freeze parks active desktop stream; app-suspend flushes without parking visible playing video; app-resume wakes', async () => {
  // Desktop playing stream parked by browser freeze event
  const a = wakePlayer({ timeline: 'event' });
  await a.open(); await a.answer();
  const av = a.video(); av.readyState = 4;
  await a.plays(10);
  await a.fireDoc('freeze');
  assert.equal(a.calls.filter((c) => /\/park$/.test(c.url)).length, 1, 'freeze parks playing desktop session');

  // #493 Control Center / Face ID: app-suspend while !document.hidden && !el.paused saves checkpoint without parking
  const b = wakePlayer({ timeline: 'event' });
  await b.open(); await b.answer();
  const bv = b.video(); bv.readyState = 4; bv.buffered = { length: 1, start: () => 0, end: () => 30 };
  await b.plays(25);
  const putsBefore = b.calls.filter((c) => c.method === 'PUT').length;
  await b.fireWin('clearstream:app-suspend');
  assert.equal(b.calls.filter((c) => /\/park$/.test(c.url)).length, 0, 'Control Center / Face ID overlay never parks visible playing video');
  assert.ok(b.calls.filter((c) => c.method === 'PUT' && c.keepalive).length > putsBefore, 'app-suspend flushes keepalive checkpoint synchronously');

  // #493 app-resume recovers evicted decoder immediately even before document.hidden flips
  b.document.hidden = true;
  bv.readyState = 0;
  await b.fireWin('clearstream:app-resume');
  assert.equal(b.client().recovered, 1, 'clearstream:app-resume triggers immediate wake recovery');
});

test('Slice 2: X-Clearstream-Client-Id header sent on /hls starts (sessionStorage per window, localStorage fallback in the one-window iPhone app)', async () => {
  const ss = new Map(), ls = new Map();
  const mkStore = (m) => ({ getItem: (k) => m.get(k) ?? null, setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k) });

  // Browser tab -> sessionStorage
  const tab = wakePlayer({ context: { inAppShell: () => false, sessionStorage: mkStore(ss), localStorage: mkStore(ls) } });
  await tab.open();
  const tabAsk = tab.calls.find((c) => /\/api\/media\/1\/hls\?/.test(c.url));
  const tabId = tabAsk?.headers?.['X-Clearstream-Client-Id'];
  assert.match(tabId || '', /^[A-Za-z0-9_-]{8,64}$/, 'browser tab sends valid X-Clearstream-Client-Id');
  assert.equal(ss.get('clearstream.client-id'), tabId, 'stored in sessionStorage for browser tabs');
  assert.equal(ls.has('clearstream.client-id'), false, 'not stored in localStorage for browser tabs');

  // Single-WebView iPhone app -> sessionStorage, and localStorage for a killed app's reopen (day 37 audit, item 2)
  const appSs = new Map(), appLs = new Map();
  const app = wakePlayer({ context: { inAppShell: () => true, ReactNativeWebView: {}, sessionStorage: mkStore(appSs), localStorage: mkStore(appLs) } });
  await app.open();
  const appAsk = app.calls.find((c) => /\/api\/media\/1\/hls\?/.test(c.url));
  const appId = appAsk?.headers?.['X-Clearstream-Client-Id'];
  assert.match(appId || '', /^[A-Za-z0-9_-]{8,64}$/, 'app shell sends valid X-Clearstream-Client-Id');
  assert.equal(appLs.get('clearstream.client-id'), appId, 'stored in localStorage in the one-window iPhone app');
});

test('P0-4: boot.js caps a hung /api/auth/session (40 s, day 37 audit) and a wake outruns a hung check without aborting it', async () => {
  // 1. boot.js caps /api/auth/session (day 37 audit: 40 s, REACH_GIVE_UP_MS; 8 s aborted slow NASes into a loop)
  let bootSignal = null, bootTimeoutMs = 0, bootTimerFn = null;
  const bootCtx = vm.createContext({
    AbortController, Map, Date, URLSearchParams,
    sessionStorage: {}, location: { hash: '' }, window: {},
    document: { documentElement: { classList: { add() {} } } },
    setTimeout: (fn, ms) => { bootTimerFn = fn; bootTimeoutMs = ms; return 1; },
    clearTimeout() {},
    fetch: (_path, opts) => { bootSignal = opts?.signal; return new Promise(() => {}); },
  });
  vm.runInContext(BOOT_SRC, bootCtx);
  assert.equal(bootTimeoutMs, 40000, 'boot.js arms a 40 s cap on /api/auth/session');
  assert.equal(bootSignal?.aborted, false);
  bootTimerFn();
  assert.equal(bootSignal?.aborted, true, 'boot.js aborts a hung /api/auth/session at its cap');

  // 2. A wedged /api/auth/session is outrun by a second check at 8 s and at once on online / visibilitychange /
  // clearstream:app-resume; day 37 audit (item 4): the hung one is never aborted by them (a slow NAS may yet answer).
  for (const trigger of ['timeout', 'online', 'visibilitychange', 'clearstream:app-resume']) {
    const docEv = new Map(), winEv = new Map(), timers = [];
    let tid = 0, settled = null, entered = 0, askCount = 0;
    const signals = [];
    const main = { inert: true }, appbar = { inert: true }, tabbar = { inert: true };
    const ctx = vm.createContext({
      AbortController, Promise, Math, Array,
      document: {
        hidden: false, body: { append() {} },
        addEventListener: (k, f) => docEv.set(k, [...(docEv.get(k) || []), f]),
        removeEventListener: (k, f) => docEv.set(k, (docEv.get(k) || []).filter((x) => x !== f)),
      },
      window: {
        addEventListener: (k, f) => winEv.set(k, [...(winEv.get(k) || []), f]),
        removeEventListener: (k, f) => winEv.set(k, (winEv.get(k) || []).filter((x) => x !== f)),
      },
      navigator: { onLine: true },
      $: (s) => ({ '#main': main, '#appbar': appbar, '#tabbar': tabbar }[s] ?? null),
      h: (_t, a, ...kids) => ({ attrs: a || {}, children: kids, setAttribute() {}, removeAttribute() {}, remove() {} }),
      setTimeout: (fn, ms) => { const id = ++tid; timers.push({ id, fn, ms }); return id; },
      clearTimeout: (id) => { const i = timers.findIndex((t) => t.id === id); if (i >= 0) timers.splice(i, 1); },
      identitySeq: 0, setIdentity() {}, heard() {}, owedWipe() {}, // r10 LOW 4: an owed sign-out (d41 r10 tests it); day 32 r3: startApp installs the identity itself, once its ticket holds
      refreshSession: (signal) => {
        askCount++;
        signals.push(signal);
        if (askCount === 1) {
          return new Promise((_res, rej) => {
            signal.addEventListener('abort', () => rej(Object.assign(new Error('Aborted'), { name: 'AbortError' })), { once: true });
          });
        }
        return Promise.resolve({ authenticated: true, username: 'owner', csrf_token: 'tok' });
      },
      settleSnapshot: (_painted, user) => { settled = user; main.inert = appbar.inert = tabbar.inert = false; },
      restoreLastScreen() {},
      enterApp: () => { entered++; },
      showAuth() {},
      authMessage: () => '',
      bootPainted: 'owner',
    });
    vm.runInContext(sliceApp('const REACH_RETRY_MS', '// ---------- dialogs ----------'), ctx);
    ctx.startApp();
    assert.equal(askCount, 1);
    assert.equal(signals[0].aborted, false);
    if (trigger === 'timeout') {
      const slow = timers.find((t) => t.ms === 8000);
      assert.ok(slow, 'startApp arms its 8 s still-connecting step');
      slow.fn();
      await flush();
    } else {
      if (trigger === 'visibilitychange') {
        for (const fn of [...(docEv.get('visibilitychange') || [])]) fn({ type: 'visibilitychange' });
      } else {
        for (const fn of [...(winEv.get(trigger) || [])]) fn({ type: trigger });
      }
      await flush();
    }
    assert.equal(askCount, 2, `${trigger}: a second check goes out beside the hung one`);
    assert.equal(signals[0].aborted, true, `${trigger}: the hung one is dropped once the second answers`);
    assert.equal(entered, 1, `${trigger}: app enters cleanly after retry`);
    assert.equal(settled, 'owner');
    assert.equal(main.inert, false, `${trigger}: #main is no longer stuck inert`);
  }
});

test('P1-1: save(true) fires keepalive PUT while inFlight, and enterApp() flushes only signed-in user checkpoints (cleared on sign-out)', async () => {
  // 1. save(true) while periodic save is inFlight fires immediate keepalive PUT
  const t = wakePlayer();
  const puts = [];
  const origApi = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && url === '/api/playback/1') {
      return new Promise((resolve) => puts.push({ json: opts.json, keepalive: !!opts.keepalive, resolve }));
    }
    return origApi(url, opts);
  };
  await t.open(); await t.answer();
  const v = t.video(); v.readyState = 4;
  await t.plays(100); // triggers first periodic save -> inFlight === true
  assert.equal(puts.length, 1);
  v.currentTime = 142;
  t.ctx.state.player.save(true); // forced save while PUT #1 is still in flight
  await t.flush();
  assert.equal(puts.length, 2, 'save(true) fires keepalive PUT immediately without waiting for inFlight');
  assert.equal(puts[1].keepalive, true);
  assert.equal(puts[1].json.position, 742);

  // 2. enterApp() flushes only current user's checkpoints to PUT /api/playback/{id}, refreshes Continue Watching; forgetHomeSnapshot clears on sign-out
  const store = new Map([
    ['clearstream:resume:alice:42', JSON.stringify({ position: 320, duration: 3600, updated_at: Date.now() / 1000 - 10 })],
    ['clearstream:resume:bob:99', JSON.stringify({ position: 500, duration: 3600, updated_at: Date.now() / 1000 - 10 })],
  ]);
  const ls = {
    get length() { return store.size; },
    key: (i) => [...store.keys()][i] ?? null,
    getItem: (k) => store.get(k) ?? null,
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  };
  const flushed = [];
  let forgotHome = 0, loadedContinue = 0;
  const bootCtx = vm.createContext({
    Date, Array, Number, encodeURIComponent, localStorage: ls,
    state: { username: 'alice', csrf: 'tok', view: 'home' },
    sessionGeneration: 1,
    api: async (url, opts) => { flushed.push({ url, opts }); return null; },
    forgetHome: () => { forgotHome++; },
    loadContinue: () => { loadedContinue++; },
    SNAPSHOT_KEY: 'clearstream.home', LAST_SCREEN_KEY: 'clearstream.last-screen',
    clearTimeout() {},
  });
  vm.runInContext(sliceApp('async function flushResumeCheckpoints(', 'function enterApp(')
    + sliceApp('async function putCheckpoint(', '// Day 29 P0 (docs/STREAMING.md'), bootCtx);
  vm.runInContext(sliceApp('let lastScreenTimer = 0;', '// The page the person is on'), bootCtx);
  await bootCtx.flushResumeCheckpoints();
  assert.equal(flushed.length, 1, 'only alice checkpoint flushed (bob untouched by alice session)');
  assert.equal(flushed[0].url, '/api/playback/42');
  assert.equal(flushed[0].opts.method, 'PUT');
  assert.equal(flushed[0].opts.keepalive, true);
  assert.equal(flushed[0].opts.json.position, 320);
  assert.equal(store.has('clearstream:resume:alice:42'), false, 'flushed checkpoint removed');
  assert.equal(store.has('clearstream:resume:bob:99'), true, 'other user checkpoint not touched by flush');
  assert.deepEqual([forgotHome, loadedContinue], [1, 1], 'Continue Watching refreshed after boot checkpoint flush');

  // Sign-out / switch clears remaining checkpoints cleanly
  bootCtx.forgetResumeCheckpoints(); // day 37 audit, item 3: sign-out/switch only (not forgetHomeSnapshot, which a 401 runs)
  assert.equal(store.size, 0, 'forgetResumeCheckpoints clears resume checkpoints on sign-out/switch');
});

test('P1-4 & B1: true pageshow (persisted: true) bfcache restore clears pending, refreshes session/CSRF, transitions cleanly on cross-account switch, and resets player p.closing', async () => {
  // 1. Global bfcache handler — same account
  const winListeners = new Map();
  const pending = new Map([['/api/playback', new Promise(() => {})]]);
  let reachChecks = 0, aborted = 0, sessionsAsked = 0, forgot = 0, continued = 0, showAuths = 0, entered = 0, identityCalls = [];
  const replaced = [];
  const ctx = vm.createContext({
    Map, Promise, pending,
    state: { csrf: 'old-csrf', username: 'alice', view: 'home' },
    reach: { stops: new Set([{}]) }, startApp: () => { reachChecks++; },
    identitySeq: 0, heard() {}, owedWipe() {}, // r10 LOW 4: an owed sign-out (d41 r10 tests it); day 32 r3: a switch check meanwhile wins (tests/d32_remembered_accounts.cjs)
    abortRouteRequests: () => { aborted++; },
    api: async (url) => {
      assert.equal(url, '/api/auth/session');
      sessionsAsked++;
      return { authenticated: true, username: 'alice', csrf_token: 'fresh-csrf' };
    },
    setIdentity: (s) => { identityCalls.push(s); ctx.state.csrf = s.csrf_token; ctx.state.username = s.username; },
    showAuth: () => { showAuths++; ctx.state.csrf = null; ctx.state.username = null; },
    enterApp: () => { entered++; },
    history: { replaceState: (...a) => replaced.push(a) },
    location: { pathname: '/' },
    forgetHome: () => { forgot++; },
    loadContinue: () => { continued++; },
    startDownloadsPolling() {},
    window: { addEventListener: (k, f) => winListeners.set(k, [...(winListeners.get(k) || []), f]) },
  });
  vm.runInContext(sliceApp('async function onBfcache(', "\n// The viewer id's duplicate check"), ctx);
  for (const fn of winListeners.get('pageshow') || []) await fn({ persisted: false });
  assert.equal(pending.size, 1, 'non-persisted pageshow leaves pending untouched');
  for (const fn of winListeners.get('pageshow') || []) await fn({ persisted: true });
  await flush();
  assert.equal(pending.size, 0, 'bfcache restore clears stale pending promises');
  assert.equal(aborted, 1, 'bfcache restore aborts stale route requests');
  assert.equal(reachChecks, 1, 'bfcache restore sends a reach check beside the one from before (day 37: never aborts it)');
  assert.equal(sessionsAsked, 1, 'bfcache restore queries /api/auth/session directly');
  assert.equal(ctx.state.csrf, 'fresh-csrf');
  assert.equal(showAuths, 0, 'same user does not sign out');
  assert.deepEqual([forgot, continued], [1, 1], 'Continue Watching refreshed on bfcache restore');

  // 2. B1: cross-account switch (alice -> kid) in another tab before bfcache restore runs full clean transition
  ctx.api = async () => ({ authenticated: true, username: 'kid', csrf_token: 'kid-csrf', ratings: 'pg' });
  const order = [];
  ctx.history.replaceState = (...a) => { order.push('replaceState'); replaced.push(a); };
  ctx.showAuth = () => { order.push('showAuth'); showAuths++; ctx.state.csrf = null; ctx.state.username = null; };
  ctx.setIdentity = (s) => { order.push(`setIdentity:${s.username}`); ctx.state.csrf = s.csrf_token; ctx.state.username = s.username; };
  ctx.enterApp = () => { order.push('enterApp'); entered++; };
  for (const fn of winListeners.get('pageshow') || []) await fn({ persisted: true });
  await flush();
  assert.deepEqual(order, ['replaceState', 'showAuth', 'setIdentity:kid', 'enterApp'],
    'B1: cross-account bfcache restore tears down previous account DOM/caches/player before entering new account');
  assert.equal(ctx.state.username, 'kid');

  // 3. Player surviving pagehide + pageshow (persisted: true): resets p.closing and recovers cleanly
  const p = wakePlayer();
  await p.open(); await p.answer();
  const v = p.video(); v.readyState = 4; v.buffered = { length: 1, start: () => 0, end: () => 30 };
  await p.plays(45);
  await p.fireWin('pagehide', { persisted: false }); // surviving WebKit pagehide sets p.closing = true & calls endHls(true)
  assert.equal(p.requests.length, 1);
  await p.fireWin('pageshow', { persisted: true });
  assert.equal(p.requests.length, 2, 'pageshow resets p.closing and rebuilds detached player at saved spot');
  assert.ok(Math.abs(p.start(p.requests[1]) - 645) < 1, `reloads at saved spot 645, got ${p.start(p.requests[1])}`);
});

test('P1-2: eager keepLastScreen() persists on overlay/route/scroll inAppShell and stays silent on shared desktop browsers', () => {
  for (const inApp of [true, false]) {
    const store = new Map();
    const ls = { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, String(v)), removeItem: (k) => store.delete(k) };
    let queuedFn = null;
    const ctx = vm.createContext({
      Date, Math, URLSearchParams, localStorage: ls,
      inAppShell: () => inApp,
      state: { csrf: 'tok', username: 'alice', view: 'movies', browse: { items: [1, 2, 3] } },
      location: { hash: '#/movies?genre=Drama&title=movie/603&watch=99' },
      window: { scrollY: 420, addEventListener() {} },
      document: { hidden: false, addEventListener() {} },
      setTimeout: (fn) => { queuedFn = fn; return 1; },
      clearTimeout() {},
      SNAPSHOT_KEY: 'clearstream.home', LAST_SCREEN_KEY: 'clearstream.last-screen',
    });
    vm.runInContext(sliceApp('const ROUTES = {', '// Opening the sheet or player pushes'), ctx);
    vm.runInContext(sliceApp('let lastScreenTimer = 0;', '// Where a return should open'), ctx);
    ctx.queueLastScreen();
    if (queuedFn) queuedFn();
    if (inApp) {
      const saved = JSON.parse(store.get('clearstream.last-screen'));
      assert.equal(saved.user, 'alice');
      assert.equal(saved.hash, '#/movies?genre=Drama&title=movie/603', 'strips watch= while keeping route & title overlay');
      assert.equal(saved.y, 420);
      assert.equal(saved.shown, 3);
    } else {
      assert.equal(store.has('clearstream.last-screen'), false, 'shared desktop browser stays clean (inAppShell privacy guard)');
    }
  }
});

test('P1-3: pressPlay sends pagehide keepalive cleanup and reattaches sheet.tracked for active live races on reopen', async () => {
  const hash = 'a'.repeat(40);
  const winEv = new Map();
  const apiCalls = [];
  const sheet = {
    title: { kind: 'movie', id: 'tt0111161', title: 'Test Film', episodes: [] },
    avail: {
      downloads: [{ hash, kept: true, ahead: false, phase: 'downloading', progress: 0.2, dlspeed: 500000, stream: { ready: false } }],
      version: 1,
    },
    tracked: new Set(),
    listeners: new Set(),
  };
  const dialog = { open: true, close() { this.open = false; } };
  const fakeEl = () => ({ textContent: '', hidden: false, value: 0, replaceChildren() {}, classList: { remove() {}, add() {} } });
  const ctx = vm.createContext({
    Map, Set, Promise, Date, Math, URLSearchParams,
    window: {
      addEventListener: (k, f) => winEv.set(k, [...(winEv.get(k) || []), f]),
      removeEventListener: (k, f) => winEv.set(k, (winEv.get(k) || []).filter((x) => x !== f)),
    },
    state: { sheet, playerToken: null, player: null, bad: new Set(), admin: false },
    $: (s) => (s === '#player-dialog' ? dialog : fakeEl()),
    h: () => fakeEl(),
    stopCardPreview() {}, preloadPlayerEngine() {}, presentPlayer() {}, primeVideo() {}, epShort: () => '',
    localFor: () => null,
    downloadFor: (av) => av.downloads[0],
    downloadDead: () => false,
    rightsAcknowledged: async () => true,
    rightsRemembered: () => true,
    confidentOffer: () => false,
    prepAnnouncer: () => Object.assign(() => {}, { region: fakeEl() }),
    prepStatus: () => ({ step: 'Downloading…', words: [] }),
    copyHasData: () => true,
    copyMoving: () => true,
    episodeView: (x) => x,
    playPollMs: () => 2000,
    openingLeft: () => 10,
    PLAY_SWAP_AFTER: 45000, PLAY_MIN_RATE: 150000, STUCK_STAGES: ['stalled'],
    PLAY_AWAY_WORDS: 'Away', FRESH_WORDS: 'Fresh',
    api: (url, opts = {}) => { apiCalls.push({ url, method: opts.method ?? 'GET', keepalive: !!opts.keepalive }); return Promise.resolve({}); },
    refreshAvailability: async (s, opts) => {
      apiCalls.push({ url: 'refreshAvailability', tracked: [...s.tracked], plan: !!opts?.plan });
      // Trigger pagehide while waiting mid-race, then close dialog so loop exits cleanly
      for (const fn of [...(winEv.get('pagehide') || [])]) fn({ persisted: false });
      dialog.open = false;
    },
    setTimeout: () => 0, clearTimeout() {},
  });
  vm.runInContext(sliceApp('async function pressPlay(', '\n// Admin only, at the foot'), ctx);
  await ctx.pressPlay(sheet, null, null, null);
  assert.equal(sheet.tracked.has(hash), true, 'reattaches active race hash to sheet.tracked on reopen');
  const poll = apiCalls.find((c) => c.url === 'refreshAvailability');
  assert.deepEqual(poll?.tracked, [hash], 'refreshAvailability(plan=true) receives reattached hash');
  assert.equal(poll?.plan, true);
  const keep = apiCalls.find((c) => c.url === `/api/torrents/${hash}/keep`);
  assert.ok(keep, 'pagehide sends /keep for copy with data');
  assert.equal(keep.keepalive, true, 'pagehide cleanup uses keepalive: true');
  assert.equal((winEv.get('pagehide') || []).length, 0, 'pagehide listener cleaned up in finally');
});

test('B2: clearstream:app-resume before document.hidden flips retries startApp() cleanly instead of wedging #main inert', async () => {
  const docEv = new Map(), winEv = new Map(), timers = [];
  let tid = 0, entered = 0, askCount = 0;
  const signals = [];
  const main = { inert: true }, appbar = { inert: true }, tabbar = { inert: true };
  const ctx = vm.createContext({
    AbortController, Promise, Math, Array,
    document: {
      hidden: true, // iOS AppState -> "active" arrived BEFORE WebKit flipped document.hidden to false!
      body: { append() {} },
      addEventListener: (k, f) => docEv.set(k, [...(docEv.get(k) || []), f]),
      removeEventListener: (k, f) => docEv.set(k, (docEv.get(k) || []).filter((x) => x !== f)),
    },
    window: {
      addEventListener: (k, f) => winEv.set(k, [...(winEv.get(k) || []), f]),
      removeEventListener: (k, f) => winEv.set(k, (winEv.get(k) || []).filter((x) => x !== f)),
    },
    navigator: { onLine: true },
    $: (s) => ({ '#main': main, '#appbar': appbar, '#tabbar': tabbar }[s] ?? null),
    h: (_t, a, ...kids) => ({ attrs: a || {}, children: kids, setAttribute() {}, removeAttribute() {}, remove() {} }),
    setTimeout: (fn, ms) => { const id = ++tid; timers.push({ id, fn, ms }); return id; },
    clearTimeout: (id) => { const i = timers.findIndex((t) => t.id === id); if (i >= 0) timers.splice(i, 1); },
    identitySeq: 0, setIdentity() {}, heard() {}, owedWipe() {}, // r10 LOW 4: an owed sign-out (d41 r10 tests it); day 32 r3: startApp installs the identity itself, once its ticket holds
    refreshSession: (signal) => {
      askCount++;
      signals.push(signal);
      if (askCount === 1) {
        return new Promise((_res, rej) => {
          signal.addEventListener('abort', () => rej(Object.assign(new Error('Aborted'), { name: 'AbortError' })), { once: true });
        });
      }
      return Promise.resolve({ authenticated: true, username: 'owner', csrf_token: 'tok' });
    },
    settleSnapshot: () => { main.inert = appbar.inert = tabbar.inert = false; },
    restoreLastScreen() {},
    enterApp: () => { entered++; },
    showAuth() {},
    authMessage: () => '',
    bootPainted: 'owner',
  });
  vm.runInContext(sliceApp('const REACH_RETRY_MS', '// ---------- dialogs ----------'), ctx);
  ctx.startApp();
  assert.equal(askCount, 1);
  // Fire clearstream:app-resume while document.hidden is STILL true
  for (const fn of [...(winEv.get('clearstream:app-resume') || [])]) fn({ type: 'clearstream:app-resume' });
  await flush();
  // Day 37 audit (item 4): a check goes out beside the wedged one at once, even while document.hidden is still true
  // (before B2: reachAgain returned early and wedged forever); the wedged one is dropped once it answers.
  assert.equal(askCount, 2, 'B2: a check goes out even while document.hidden is still true');
  assert.equal(signals[0].aborted, true, 'the wedged pre-sleep fetch is dropped');
  assert.equal(entered, 1);
  assert.equal(main.inert, false, 'B2: #main unblocked cleanly');
});

test('M3: appResume skips duplicate wake during in-flight load and skips Control Center no-op overlay pop', async () => {
  // 1. Double-wake: visibilitychange visible starts recovery load(); clearstream:app-resume 50 ms later must NOT abort it
  const a = wakePlayer({ info: { mode: 'remux', duration: 5400 } });
  await a.open(); await a.answer();
  const av = a.video();
  av.readyState = 4; av.buffered = { length: 1, start: () => 0, end: () => 30 };
  await a.plays(15);
  await a.hide();
  // Detach element (e.g. surviving pagehide) so visibilitychange triggers a fresh load() that stays pending (p.asking === loadSeq)
  await a.fireWin('pagehide', { persisted: false });
  await a.show();
  assert.equal(a.requests.length, 2, 'visibilitychange started fresh recovery load');
  await a.advance(50);
  await a.fireWin('clearstream:app-resume');
  assert.equal(a.requests.length, 2, 'M3: duplicate clearstream:app-resume within 1 s does not abort/duplicate in-flight load');

  // 2. Control Center / Face ID dismiss while visible & healthy: app-suspend then app-resume is a no-op (no probe, no reattach)
  const b = wakePlayer({ timeline: 'event' });
  await b.open(); await b.answer();
  const bv = b.video();
  bv.readyState = 4; bv.buffered = { length: 1, start: () => 0, end: () => 30 };
  await b.plays(20);
  await b.advance(5000);
  const fetchedBefore = b.fetched.length;
  await b.fireWin('clearstream:app-suspend');
  await b.advance(2000);
  await b.fireWin('clearstream:app-resume');
  assert.equal(b.fetched.length, fetchedBefore, 'M3: Control Center dismiss while visible & healthy triggers no probe or wake');
  assert.equal(b.client().recovered ?? 0, 0, 'M3: healthy visible player untouched');

  // 3. Healthy paused wake: no spurious reattach/reload
  const c = wakePlayer({ timeline: 'event' });
  await c.open(); await c.answer();
  const cv = c.video();
  cv.readyState = 4; cv.buffered = { length: 1, start: () => 0, end: () => 30 };
  await c.plays(30);
  cv.paused = true; cv.emit('pause'); await c.flush();
  await c.hide();
  await c.show();
  assert.equal(c.requests.length, 1, 'healthy paused wake does not reload');
  assert.equal(c.client().recovered ?? 0, 0, 'healthy paused wake does not reattach');
});

test('M4: showAuth() with open player leaves zero clearstream:resume:* checkpoints and sends zero post-signout PUTs', async () => {
  const store = new Map();
  const ls = {
    get length() { return store.size; },
    key: (i) => [...store.keys()][i] ?? null,
    getItem: (k) => store.get(k) ?? null,
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  };
  const t = wakePlayer({ context: { localStorage: ls } });
  t.ctx.state.csrf = 'tok';
  t.ctx.state.username = 'alice';
  await t.open(); await t.answer();
  const v = t.video(); v.readyState = 4;
  await t.plays(50);
  // Seed an unacknowledged checkpoint in localStorage
  assert.ok([...store.keys()].some((k) => k.startsWith('clearstream:resume:alice:')) || t.calls.some((c) => c.method === 'PUT'));
  // Simulate showAuth(): forgetHomeSnapshot() clears storage, state.csrf & state.username become null, then dialog closes & destroys player
  const putsBefore = t.calls.filter((c) => c.method === 'PUT').length;
  store.set('clearstream:resume:alice:1', JSON.stringify({ position: 650, duration: 5400, updated_at: Date.now() / 1000 }));
  for (let i = ls.length - 1; i >= 0; i--) { const k = ls.key(i); if (k?.startsWith('clearstream:resume:')) ls.removeItem(k); }
  t.ctx.state.csrf = null;
  t.ctx.state.username = null;
  v.currentTime = 55;
  t.ctx.state.player.destroy();
  await t.flush();
  assert.deepEqual([...store.keys()].filter((k) => k.startsWith('clearstream:resume:')), [],
    'M4: destroy() during showAuth() never re-writes clearstream:resume:* after sign-out');
  assert.equal(t.calls.filter((c) => c.method === 'PUT').length, putsBefore,
    'M4: destroy() during showAuth() sends zero PUT requests after sign-out');
});

test('Minors 6-8: checkpoint cleanup/cap, strictly monotonic save(true) + ackedAt guard, and pressPlay pagehide before first poll', async () => {
  // Minor 6: malformed JSON & permanent 403/404/422 deleted; newest 20 capped
  const store = new Map([
    ['clearstream:resume:alice:bad', '{not-json'],
    ['clearstream:resume:alice:404', JSON.stringify({ position: 10, duration: 100, updated_at: Date.now() / 1000 - 1 })],
    ['clearstream:resume:alice:503', JSON.stringify({ position: 20, duration: 100, updated_at: Date.now() / 1000 - 2 })],
  ]);
  for (let i = 1; i <= 25; i++) {
    store.set(`clearstream:resume:alice:${1000 + i}`, JSON.stringify({ position: i * 10, duration: 3600, updated_at: Date.now() / 1000 - 100 + i }));
  }
  const ls = {
    get length() { return store.size; },
    key: (i) => [...store.keys()][i] ?? null,
    getItem: (k) => store.get(k) ?? null,
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  };
  const putIds = [];
  const bootCtx = vm.createContext({
    Date, Array, Number, encodeURIComponent, localStorage: ls,
    state: { username: 'alice', csrf: 'tok', view: 'home' },
    sessionGeneration: 1,
    api: async (url) => {
      const id = url.split('/').pop();
      putIds.push(id);
      if (id === '404') throw Object.assign(new Error('404'), { status: 404 });
      if (id === '503') throw Object.assign(new Error('503'), { status: 503 });
      return null;
    },
    forgetHome() {}, loadContinue() {},
  });
  vm.runInContext(sliceApp('async function flushResumeCheckpoints(', 'function enterApp(')
    + sliceApp('async function putCheckpoint(', '// Day 29 P0 (docs/STREAMING.md'), bootCtx);
  await bootCtx.flushResumeCheckpoints();
  assert.equal(store.has('clearstream:resume:alice:bad'), false, 'malformed checkpoint removed');
  assert.equal(store.has('clearstream:resume:alice:404'), false, 'permanent 404 checkpoint removed');
  assert.equal(store.has('clearstream:resume:alice:503'), true, 'transient 503 checkpoint retained');
  assert.equal(putIds.length, 20, 'flush capped at newest 20 checkpoints');

  // Minor 7: strictly monotonic observed_at within same millisecond + stale reject cannot overwrite newer ack
  const t = wakePlayer();
  const puts = [];
  const origApi = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && url === '/api/playback/1') {
      return new Promise((resolve, reject) => puts.push({ json: opts.json, resolve, reject }));
    }
    return origApi(url, opts);
  };
  await t.open(); await t.answer();
  const v = t.video(); v.readyState = 4;
  await t.plays(100); // PUT #0 in flight at same virtual clock ms
  v.currentTime = 120;
  t.ctx.state.player.save(true); // PUT #1 fired in SAME ms
  await t.flush();
  assert.equal(puts.length, 2);
  assert.ok(puts[1].json.observed_at > puts[0].json.observed_at, 'observed_at is strictly monotonic within same ms');
  puts[1].resolve(); await t.flush(); // newer PUT succeeds first
  puts[0].reject(new Error('stale fail')); await t.flush(); // older PUT fails after
  // Next non-forced save should NOT re-send the stale failed position 700
  await t.advance(6000);
  assert.equal(puts.length, 2, 'stale rejected PUT does not re-queue over newer succeeded PUT');

  // Minor 8: pressPlay pagehide BEFORE first refreshAvailability poll still sends /keep (not /cancel) for kept dl with data
  const hash = 'b'.repeat(40);
  const winEv = new Map(), apiCalls = [];
  const sheet = {
    title: { kind: 'movie', id: 'tt0111161', title: 'Test Film', episodes: [] },
    avail: {
      downloads: [{ hash, kept: true, ahead: false, phase: 'downloading', progress: 0.35, dlspeed: 500000, stream: { ready: false } }],
      version: 1,
    },
    tracked: new Set(), listeners: new Set(),
  };
  const dialog = { open: true, close() { this.open = false; } };
  const fakeEl = () => ({ textContent: '', hidden: false, value: 0, replaceChildren() {}, classList: { remove() {}, add() {} } });
  const pCtx = vm.createContext({
    Map, Set, Promise, Date, Math, URLSearchParams,
    window: {
      addEventListener: (k, f) => winEv.set(k, [...(winEv.get(k) || []), f]),
      removeEventListener: (k, f) => winEv.set(k, (winEv.get(k) || []).filter((x) => x !== f)),
    },
    state: { sheet, playerToken: null, player: null, bad: new Set(), admin: false },
    $: (s) => (s === '#player-dialog' ? dialog : fakeEl()),
    h: () => fakeEl(),
    stopCardPreview() {}, preloadPlayerEngine() {}, presentPlayer() {}, primeVideo() {}, epShort: () => '',
    localFor: () => null,
    downloadFor: (av) => av.downloads[0],
    downloadDead: () => false,
    rightsAcknowledged: async () => true, rightsRemembered: () => true, confidentOffer: () => false,
    prepAnnouncer: () => Object.assign(() => {}, { region: fakeEl() }),
    prepStatus: () => ({ step: 'Downloading…', words: [] }),
    copyHasData: (d) => !!(d && d.progress > 0),
    copyMoving: () => true, episodeView: (x) => x, playPollMs: () => 2000, openingLeft: () => 10,
    PLAY_SWAP_AFTER: 45000, PLAY_MIN_RATE: 150000, STUCK_STAGES: ['stalled'],
    PLAY_AWAY_WORDS: 'Away', FRESH_WORDS: 'Fresh',
    api: (url, opts = {}) => { apiCalls.push({ url, keepalive: !!opts.keepalive }); return Promise.resolve({}); },
    refreshAvailability: async () => {
      // pagehide fires DURING the very first poll (before poll returns!)
      for (const fn of [...(winEv.get('pagehide') || [])]) fn({ persisted: false });
      dialog.open = false;
    },
    setTimeout: () => 0, clearTimeout() {},
  });
  vm.runInContext(sliceApp('async function pressPlay(', '\n// Admin only, at the foot'), pCtx);
  await pCtx.pressPlay(sheet, null, null, null);
  assert.ok(apiCalls.some((c) => c.url === `/api/torrents/${hash}/keep` && c.keepalive),
    'Minor 8: pagehide before first poll keeps download with data via seeded rows.set(dl.hash, dl)');
  assert.equal(apiCalls.some((c) => c.url === `/api/torrents/${hash}/cancel`), false,
    'Minor 8: never cancels kept download with data when pagehide fires before first poll');
});
