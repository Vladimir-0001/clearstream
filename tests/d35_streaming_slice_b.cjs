'use strict';
// Streaming Slice B: Client Player P0 Recovery, Local Cache Unthrottling & <1.5 s Binge Handoff.
// Deterministic fail-before + pass-after tests against real app/static/app.js slices.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d35_streaming_slice_b.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const APP_JS = fs.readFileSync('app/static/app.js', 'utf8');
const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const IGNORE = ['audioCheck', 'slowStart', 'hideResumed', 'deferredFallback', 'hideChrome'];

// ---------- P0-13: 15-minute infinite 0.1 s watchdog nudge freeze ----------

for (const [label, opts] of [
  ['Safari Native HLS', { apple: true, info: { mode: 'remux', duration: 3000 } }],
  ['Direct Play', { info: { mode: 'direct', duration: 3000 } }],
  ['Downloading Event HLS', { info: { mode: 'remux', duration: 3000, downloading: { fraction: 0.4, playable_seconds: 1200, speed: 500000, arriving: true } } }],
]) {
  test(`P0-13 (${label}): frozen decoder over 30 s buffer escalates to recovery within <=10 s instead of creeping +0.1 s forever`, async () => {
    const t = harness.player({ watchdog: true, ignore: IGNORE, ...opts });
    await t.open();
    if (t.requests.length) await t.answer();
    const v = t.video();
    let loads = 0;
    const origLoad = v.load.bind(v);
    v.load = () => { loads++; return origLoad(); };
    v.readyState = 4;
    v.buffered = range(0, 40);
    await t.plays(10);
    await t.advance(1000, { answer: false }); // establish steady watchTime at 10 s before freeze begins
    const reqsBefore = t.requests.length;
    // Simulate a frozen decoder: currentTime does NOT advance on its own, only moves when watchdog nudges it.
    // On tick 4 (right after nudge #1), also simulate brief el.seeking=true at nudge.to (Round 2 nit: nudge must survive).
    let recoveredAt = null;
    for (let s = 1; s <= 12; s++) {
      v.seeking = s === 4;
      await t.advance(1000, { answer: false });
      v.seeking = false;
      const acted = t.requests.length > reqsBefore || loads > 0 || /stopped|Reconnecting|Trying again/i.test(t.note());
      if (acted) { recoveredAt = s; break; }
    }
    assert.ok(recoveredAt !== null && recoveredAt <= 10,
      `expected recovery within <=10 s on ${label}, got recoveredAt=${recoveredAt}, t=${v.currentTime}, note="${t.note()}"`);
  });
}

// ---------- P0-14: playOnLook 5 s recovery abort livelock ----------

test('P0-14: playOnLook does not call startLoad() while a slow recovering fragment is actively moving (flightMoving)', async () => {
  const t = harness.player({ watchdog: true, mediaEvents: true, ignore: IGNORE, info: { mode: 'remux', duration: 3000 } });
  await t.open(); await t.answer();
  const v = t.video();
  v.readyState = 4;
  v.buffered = range(0, 60);
  await t.plays(0);

  const client = t.client();
  let startLoads = 0;
  const origStartLoad = client.startLoad.bind(client);
  client.startLoad = (...args) => { startLoads++; return origStartLoad(...args); };

  // Trigger fatal network error while buffer is playing so playOnLook activates.
  client.raise({ type: t.Hls.ErrorTypes.NETWORK_ERROR, details: 'fragLoadError', fatal: true, response: { code: 0 } });
  // Play forward 2.5 s so playOnLook issues its FIRST retry startLoad().
  for (let i = 0; i < 10; i++) {
    v.currentTime += 0.25; v.emit('timeupdate');
    await t.advance(250);
  }
  assert.equal(startLoads, 1, 'initial playOnLook retry fired');

  // Now simulate a slow fragment taking 6.5 s whose bytes are actively streaming (flightMoving() === true).
  const frag = { sn: 10, start: 60, duration: 6, stats: { loading: { start: t.now(), first: t.now() + 100, end: 0 }, loaded: 100_000, total: 1_500_000 } };
  client.fire(t.Hls.Events.FRAG_LOADING, { frag });
  for (let i = 0; i < 26; i++) { // 6.5 s of active streaming (> 5 s mine.retry window!)
    v.currentTime += 0.25; v.emit('timeupdate');
    frag.stats.loaded += 50_000;
    await t.advance(250);
  }
  assert.equal(startLoads, 1, `expected 0 mid-flight startLoad aborts while fragment moves, got ${startLoads}`);
  // Fragment finishes -> resumeWait clears play-on cleanly.
  frag.stats.loading.end = t.now();
  frag.stats.loaded = frag.stats.total;
  client.fire(t.Hls.Events.FRAG_LOADED, { frag });
  await t.flush();
});

// ---------- P0-15: guardedFragments throttling local CacheStorage/RAM hits ----------

test('P0-15: greedyLoader local CacheStorage/RAM hits are never throttled to 6 req/s or repeat-backed-off on scrubs', async () => {
  const block = APP_JS.slice(APP_JS.indexOf('const greedyKeys'), APP_JS.indexOf('// The player is a full-viewport dialog'));
  const gCtx = vm.createContext({
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    URL, Response, AbortController, Promise, Math, JSON, Date, Set, Map, Error, Number, Uint8Array, DataView,
    location: { href: 'https://nas.test/' },
    navigator: { userAgent: 'test', standalone: true, storage: { persist: async () => true } },
    document: { addEventListener() {} },
    performance: { now: () => Date.now() },
    setTimeout,
  });
  gCtx.globalThis = gCtx;
  vm.runInContext(`${block}; this.greedyLoader = greedyLoader;`, gCtx);
  const feed = {
    name: 'clearstream-frag:local',
    segments: Array.from({ length: 160 }, (_, i) => ({ start: i * 6, duration: 6 })),
    stored: 160,
    position() {}, start() {}, destroy() {}, release() {}, ranges: () => [[0, 960]],
    get: async () => new Uint8Array(100).buffer,
  };
  const t = harness.player({
    apple: true, info: { mode: 'remux', duration: 960 },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: 'vod' }),
    context: { greedyWanted: () => true, greedyFeed: () => feed, greedyLoader: gCtx.greedyLoader },
  });
  t.ctx.window.ManagedMediaSource = class {};
  t.Hls.DefaultConfig.loader = class { constructor() { this.stats = { loading: {} }; } load() {} abort() {} destroy() {} };
  await t.open(); await t.answer();
  const Loader = t.client().config.fLoader;

  // 1) Read 150 local fragments (init + seg = 300 calls) without advancing virtual clock by seconds!
  let done = 0;
  for (let i = 0; i < 150; i++) {
    const id = String(i).padStart(5, '0');
    for (const kind of [`init${id}.mp4`, `seg${id}.m4s`]) {
      const l = new Loader({});
      l.load({ url: `/api/media/hls/s0/${kind}` }, {}, { onSuccess: () => { done++; }, onError: () => {} });
    }
  }
  await t.flush();
  assert.equal(done, 300, `all 300 local CacheStorage/RAM reads complete immediately without guard timers (got ${done})`);

  // 2) Repeat-scrub the same cached fragment 6 times in a row: 0 ms backoff delay.
  let repeated = 0;
  for (let k = 0; k < 6; k++) {
    const l = new Loader({});
    l.load({ url: '/api/media/hls/s0/seg00010.m4s' }, {}, { onSuccess: () => { repeated++; }, onError: () => {} });
  }
  await t.flush();
  assert.equal(repeated, 6, `all 6 repeated cached scrubs complete with 0 ms backoff (got ${repeated})`);
});

// ---------- P0-16: pickUp() dead stall in Lower quality + direct-play SEEK_MAX_MS cap ----------

test('P0-16a: pickUp() in Lower quality falls back cleanly to auto when NAS refuses low after 404 session death', async () => {
  const nas = { statsStatus: 200, refuseLow: false };
  const t = harness.player({
    watchdog: true, ignore: IGNORE,
    info: { mode: 'transcode', duration: 3000, convertible: true },
    session: (r, i) => {
      const wantsLow = /quality=low/.test(r.path);
      if (wantsLow && nas.refuseLow) return { session: null, quality: 'auto', quality_code: 'gpu_busy', quality_reason: 'Busy' };
      return { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: +/start=([\d.]+)/.exec(r.path)[1], quality: wantsLow ? 'low' : 'auto' };
    },
    playlist: (url) => {
      if (/\/s1\/stats/.test(url)) return { ok: nas.statsStatus === 200, status: nas.statsStatus, json: async () => ({}) };
      return { ok: true, status: 200 };
    },
  });
  await t.open(); await t.answer(); await t.plays(10);
  // Switch to Lower quality (s1).
  await t.choose('Quality', 'Lower');
  await t.answer(); await t.plays(12);
  const v = t.video();
  v.buffered = range(0, 40);

  // Now NAS restarts: s1 is 404 AND NAS temporarily refuses low!
  nas.statsStatus = 404;
  nas.refuseLow = true;
  t.client().raise({ type: t.Hls.ErrorTypes.NETWORK_ERROR, details: 'fragLoadError', fatal: false, response: { code: 404 } });
  await t.flush();
  // pickUp() asks for low with only_low=true -> refused!
  await t.answer();
  await t.flush();
  // Must IMMEDIATELY fall back to an auto session ask (no 15 s dead stall with hlsSession === null!).
  const autoAsk = t.requests.slice(2).find((r) => !/quality=low/.test(r.path));
  assert.ok(autoAsk, `expected immediate auto fallback request after low refusal in pickUp(), got: ${t.requests.map((r) => r.path).join(', ')}`);
});

test('P0-16b: direct-play startArriving() is capped by SEEK_MAX_MS so trickling/corrupt MP4s retry and fall back', async () => {
  const t = harness.player({ watchdog: true, ignore: IGNORE, info: { mode: 'direct', duration: 3000, convertible: true } });
  await t.open();
  const v = t.video();
  v.paused = false;
  let reloads = 0;
  const proto = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(v), 'src');
  Object.defineProperty(v, 'src', { configurable: true, get() { return proto.get.call(this); }, set(x) { reloads++; proto.set.call(this, x); } });

  // Emit `progress` every 2 s for 80 s with no frame ever decoded: must NOT spin forever past SEEK_MAX_MS (60 s)!
  for (let s = 0; s < 80; s += 2) {
    v.emit('progress');
    await t.advance(2000, { answer: false });
    if (reloads > 0 || t.requests.length > 0) break;
  }
  assert.ok(reloads > 0 || t.requests.length > 0, 'direct-play startArriving must stop waiting after SEEK_MAX_MS and recover');
});

// ---------- P1-14: hls.js config & rolling desktop buffer estimate ----------

test('P1-14: hls.js disables lowLatencyMode, sets liveSyncDurationCount & timeoutRetry, and smooths desktop buffer rate', async () => {
  const t = harness.player({ info: { mode: 'remux', duration: 3000 }, ignore: IGNORE });
  t.Hls.DefaultConfig.fragLoadPolicy = { default: harness.HLS_FRAG_POLICY };
  t.Hls.DefaultConfig.playlistLoadPolicy = { default: { maxTimeToFirstByteMs: 10000, maxLoadTimeMs: 20000,
    timeoutRetry: { maxNumRetry: 2, retryDelayMs: 0, maxRetryDelayMs: 0 },
    errorRetry: { maxNumRetry: 2, retryDelayMs: 1000, maxRetryDelayMs: 8000 } } };
  await t.open(); await t.answer();
  const c = t.client().config;
  assert.equal(c.lowLatencyMode, false, 'lowLatencyMode must be false');
  assert.equal(c.liveSyncDurationCount, 1, 'liveSyncDurationCount must be 1 for Event HLS');
  assert.ok(c.fragLoadPolicy.default.timeoutRetry.retryDelayMs >= 500, 'frag timeoutRetry must back off');
  assert.ok(c.playlistLoadPolicy.default.timeoutRetry.maxNumRetry >= 4, 'playlist timeoutRetry must survive blackholed link');

  // Desktop 180 s buffer: one short 0.5 s high-rate GOP (40 Mbit/s = 2.5 MB in 0.5 s) among normal 4 Mbit/s 6 s frags
  // must NOT permanently collapse maxBufferLength to 30 s!
  t.fragment({ start: 0, duration: 0.5, sn: 1, bytes: 2_500_000, kbps: 1e6 });
  await t.advance(1000);
  for (let sn = 2; sn <= 10; sn++) {
    t.fragment({ start: sn * 6, duration: 6, sn, bytes: 3_000_000, kbps: 1e6 }); // 4 Mbit/s
    await t.advance(1000);
  }
  assert.ok(c.maxBufferLength >= 150, `expected rolling buffer to recover near 180 s after 1 short GOP, got ${c.maxBufferLength}`);
});

// ---------- P1-15: Next-episode warmPlayback + fast-path + non-mutating sheetFor ----------

test('P1-15: render() warms next media at card.at - 30 (both displayNext.media & ?library=true without mutating state.sheet), fast-paths displayNext.media, and preserves multi-episode last', async () => {
  const duration = 3000, credits = 2940;
  // Multi-episode S1 E2-3 file to verify displayNext.ep.last is preserved when merging into catalog upNext.
  const named = {
    title: 'Brannock', subtitle: 'S1 E1 · Welcome to Dunmore', kind: 'series', title_id: 'tt8100010', season: 1, episode: 1,
    next: { media_id: 22, season: 1, episode: 2, last: 3, title: 'Brannock', subtitle: 'S1 E2–3 · Second Wind', episode_title: 'Second Wind' },
    next_status: { season: 1, episode: 2, title: 'Second Wind', state: 'ready', media_id: 22, progress: 1 },
  };
  const title = { kind: 'series', id: 'tt8100010', title: 'Brannock', episodes: [
    { season: 1, episode: 1, title: 'Welcome to Dunmore', released: '2022-02-04' },
    { season: 1, episode: 2, title: 'Second Wind', released: '2022-02-04' },
    { season: 1, episode: 3, title: 'Spoonful', released: '2022-02-04' },
    { season: 1, episode: 4, title: 'In a Tree', released: '2022-02-04' },
  ] };
  const warmed = [], opened = [], availCalls = [];
  const t = harness.player({
    info: { duration },
    context: {
      titleUrl: (x) => `/api/entertainment/title/${x.kind}/${x.id}`,
      cachedApi: async () => title,
      epShort: (s, e) => `S${s} E${e}`,
      warmPlayback: (m) => warmed.push(m),
      sheetFor: () => { throw new Error('must not call sheetFor during background prefetch'); },
      refreshAvailability: async () => availCalls.push(1),
      localFor: () => null, downloadFor: () => null,
      pressPlay: async () => { throw new Error('should not call pressPlay when displayNext.media is ready'); },
    },
  });
  vm.runInContext(harness.between('const UP_NEXT_SECONDS', '// A show\'s episodes on disk in words'), t.ctx);
  vm.runInContext(harness.between('// Season, then episode order', '// An episode row'), t.ctx);
  const api = t.ctx.api;
  t.ctx.api = (url, opts) => url.endsWith('/display') ? Promise.resolve(named)
    : url.endsWith('/credits') ? Promise.resolve({ start: credits, duration }) : api(url, opts);
  const realOpen = t.ctx.openPlayer;
  t.ctx.openPlayer = (...args) => args[0].id === 1 ? realOpen(...args) : void opened.push(args);

  await t.open(); await t.answer(); await t.plays(60);
  // Advance to card.at - 25 (inside the 30 s pre-warm window): warmPlayback(nextMedia) must fire!
  t.video().currentTime = credits - 25; t.video().emit('timeupdate'); await t.flush();
  assert.equal(warmed.length, 1, 'warmPlayback called once at card.at - 30');
  assert.equal(warmed[0].id, 22);
  assert.equal(availCalls.length, 0, 'no qBit refreshAvailability needed when displayNext.media is already known');

  // Click Play now -> fast-paths openPlayer directly with series AND multi-episode last=3 preserved!
  const go = t.elements.find((e) => String(e.attrs?.class ?? '').split(/\s+/).includes('upnext-go'));
  go.emit('click'); await t.flush();
  assert.equal(opened.length, 1, 'playNext opened displayNext.media directly');
  assert.equal(opened[0][0].id, 22);
  assert.equal(opened[0][2]?.season, 1);
  assert.equal(opened[0][2]?.episode, 3, 'multi-episode last=3 must be preserved so E3 is not re-offered');

  // Branch 2 (!displayNext.media): fetches ?library=true directly (no qBit, no state.sheet mutation) and calls warmPlayback!
  const warmed2 = [], libAsks = [];
  const u = harness.player({
    info: { duration },
    context: {
      titleUrl: (x) => `/api/entertainment/title/${x.kind}/${x.id}`,
      cachedApi: async () => title,
      epShort: (s, e) => `S${s} E${e}`,
      savedKey: (x) => `${x.kind}:${x.id}`,
      warmPlayback: (m) => warmed2.push(m),
      sheetFor: () => { throw new Error('must not call sheetFor during !displayNext.media pre-warm'); },
      refreshAvailability: async () => { throw new Error('must not call qBit refreshAvailability for library pre-warm'); },
      localFor: (avail, ep) => avail?.local?.find((x) => x.season === ep.season && x.episode === ep.episode) || null,
      downloadFor: () => null,
    },
  });
  u.ctx.state.sheet = { key: 'movie:99', avail: null, timer: 123 };
  vm.runInContext(harness.between('const UP_NEXT_SECONDS', '// A show\'s episodes on disk in words'), u.ctx);
  vm.runInContext(harness.between('// Season, then episode order', '// An episode row'), u.ctx);
  const apiU = u.ctx.api;
  u.ctx.api = (url, opts) => {
    if (url.endsWith('/display')) return Promise.resolve({ ...named, next: null, next_status: null });
    if (url.endsWith('/credits')) return Promise.resolve({ start: credits, duration });
    if (url.includes('/availability/')) {
      libAsks.push(url);
      return Promise.resolve({ local: [{ season: 1, episode: 2, media: { id: 44, kind: 'video' } }] });
    }
    return apiU(url, opts);
  };
  await u.open(); await u.answer(); await u.plays(60);
  u.video().currentTime = credits - 25; u.video().emit('timeupdate'); await u.flush();
  assert.deepEqual(libAsks, ['/api/entertainment/availability/series/tt8100010?library=true'], 'fetches library-only availability');
  assert.equal(u.ctx.state.sheet.key, 'movie:99', 'global state.sheet stays untouched');
  assert.equal(warmed2.length, 1, 'warmPlayback called for local episode found via ?library=true');
  assert.equal(warmed2[0].id, 44);
});

// ---------- P1-16: greedyFeed init immediate resolve, Safari single playlist fetch, Chrome direct no ensureHls ----------

test('P1-16a: greedyFeed resolves init waiters the instant init arrives without waiting for media', async () => {
  const block = APP_JS.slice(APP_JS.indexOf('const greedyKeys'), APP_JS.indexOf('// The player is a full-viewport dialog'));
  const ctx = vm.createContext({
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    URL, Response, AbortController, Promise, Math, JSON, Date, Set, Map, Error, Number, Uint8Array,
    location: { href: 'https://nas.test/' },
    navigator: { userAgent: 'test', standalone: true, storage: { persist: async () => true } },
    document: { addEventListener() {} },
    performance: { now: () => Date.now() },
    setTimeout,
  });
  ctx.globalThis = ctx;
  vm.runInContext(`${block}; this.greedyFeed = greedyFeed;`, ctx);

  let releaseMedia;
  const fetcher = (url) => {
    if (url.includes('init00000')) {
      return Promise.resolve({ ok: true, status: 200, headers: { get: () => '10' }, arrayBuffer: async () => new Uint8Array(10).fill(1).buffer });
    }
    return new Promise((resolve) => {
      releaseMedia = () => resolve({ ok: true, status: 200, headers: { get: () => '100' }, arrayBuffer: async () => new Uint8Array(100).fill(2).buffer });
    });
  };
  const text = '#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXT-X-MAP:URI="init00000.mp4"\n#EXTINF:6.0,\nseg00000.m4s\n#EXT-X-ENDLIST';
  const flush = async () => { for (let i = 0; i < 8; i++) await new Promise(setImmediate); };
  const feed = ctx.greedyFeed({ playlist: '/api/media/hls/s0/index.m3u8', text, name: 'c:1', store: null, fetcher });
  let got = 'blocked_on_media';
  feed.get(0, 'init').then((v) => { got = v; });
  await flush();
  assert.notEqual(got, 'blocked_on_media', 'init waiter must resolve immediately when init arrives, before media finishes');
  assert.equal(got.byteLength, 10);
  // A second get(0, 'init') while media is still in flight also resolves immediately!
  let again = 'blocked';
  feed.get(0, 'init').then((v) => { again = v; });
  await flush();
  assert.equal(again.byteLength, 10);
  const mediaPromise = feed.get(0, 'media');
  releaseMedia();
  assert.equal((await mediaPromise).byteLength, 100);
  feed.destroy();
});

test('P1-16b: Safari Native VOD skips redundant fetch(index.m3u8) on start and uses /stats on reattach', async () => {
  const t = harness.player({
    apple: true, info: { mode: 'remux', duration: 3000 },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8?playback_token=T`, start: 0, timeline: 'vod' }),
  });
  await t.open(); await t.answer();
  const playlistFetches = t.fetched.filter((u) => /index\.m3u8/.test(u));
  assert.equal(playlistFetches.length, 0, `Safari Native VOD must not pre-fetch index.m3u8 before el.src (got ${playlistFetches})`);
  assert.equal(t.video().src, '/api/media/hls/s0/index.m3u8?playback_token=T');
});

test('P1-16c: Chrome Direct Play MP4 on fast/unknown line does not eagerly call ensureHls()', async () => {
  let hlsCalls = 0;
  const t = harness.player({
    item: { id: 1, title: 'Movie.mp4', rel_path: 'Films/Movie.mp4', mime: 'video/mp4', kind: 'video', mtime: 1 },
    info: { mode: 'direct', duration: 3000 },
  });
  const orig = t.ctx.ensureHls;
  t.ctx.ensureHls = () => { hlsCalls++; return orig(); };
  await t.open();
  assert.equal(hlsCalls, 0, `Chrome Direct Play must not eagerly fetch hls.light.min.js (called ${hlsCalls} times)`);
});

// ---------- P1-17: Day 34 mobile resume gaps ----------

test('P1-17: Safari Event HLS reattach works, reattachLate starts after fetch with 8 s budget, lock-screen play clears parkedFor, and iOS playing hide parks Event HLS', async () => {
  // 1) Safari Event HLS (downloading film) reattach + cellular-safe 8 s timer starting AFTER fetch finishes.
  let releaseStats;
  const calls = [];
  const t = harness.player({
    apple: true, position: 100,
    info: { mode: 'remux', duration: 3000, downloading: { fraction: 0.4, playable_seconds: 1200, speed: 500000, arriving: true } },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 100, timeline: 'event' }),
    context: { navigator: { vendor: 'Apple Computer, Inc.', userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)' } },
  });
  const apiOrig = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { calls.push({ url, method: opts.method ?? 'GET' }); return apiOrig(url, opts); };
  const fetchOrig = t.ctx.fetch;
  let holdStats = false, statsN = 0;
  t.ctx.fetch = (url, opts) => {
    if (holdStats && /\/s0\/stats/.test(url) && ++statsN === 2) {
      return new Promise((resolve) => { releaseStats = () => resolve({ ok: true, status: 200, headers: { get: () => null }, json: async () => ({}) }); });
    }
    if (/\/s0\/stats/.test(url)) return Promise.resolve({ ok: true, status: 200, headers: { get: () => null }, json: async () => ({}) });
    return fetchOrig(url, opts);
  };
  await t.open(); await t.answer(); await t.plays(20);
  const v = t.video();
  v.videoWidth = 1920; v.videoHeight = 1080; v.readyState = 4;

  // Hide while STILL PLAYING on iPhone (before iOS fires async pause): Event HLS must be parked!
  t.document.hidden = true;
  for (const fn of t.docListeners.get('visibilitychange') || []) fn({});
  await t.flush();
  // Day 37 audit (#508): still playing, it says so (park?playing=1): held for its return, paused only once its player
  // stops fetching (transcode.parked).
  assert.ok(calls.some((c) => c.url === '/api/media/hls/s0/park?playing=1' && c.method === 'POST'), 'iOS hide before pause parks Event HLS');

  // Lock-screen Play while hidden must send /back and clear p.parkedFor!
  v.paused = false; v.emit('play'); await t.flush();
  assert.ok(calls.some((c) => c.url === '/api/media/hls/s0/back' && c.method === 'POST'), 'lock-screen play while hidden unparks Event HLS');

  // Return to app -> decode error on Event HLS -> reattach() runs (NOT cold restart)!
  holdStats = true;
  t.document.hidden = false;
  for (const fn of t.docListeners.get('visibilitychange') || []) fn({});
  await t.flush();
  await t.decodeError();
  assert.equal(t.requests.length, 1, 'Safari Event HLS must reattach, not cold-start a new session immediately');
  // Hold /stats fetch for 5 s (would have tripped old 4 s reattachLate timer started BEFORE fetch!).
  await t.advance(5000);
  assert.equal(t.requests.length, 1, 'reattachLate must not fire while alive-check fetch is in flight');
  releaseStats();
  await t.flush();
  // Still within 8 s post-fetch cellular budget at +6 s!
  await t.advance(6000);
  assert.equal(t.requests.length, 1, '8 s cellular budget holds through 6 s load after fetch');
  // At +2.5 s more (8.5 s post-fetch) with no picture shown -> falls back to load again.
  await t.advance(2500);
  assert.equal(t.requests.length, 2, 'reattachLate falls back to new session after 8 s post-fetch');

  // 2) Pruned Event HLS session (requested >= 90 or floor > 0): reattach() bails immediately without 8 s stall!
  for (const prunedStats of [{ timeline: 'event', requested: 95 }, { timeline: 'event', floor: 4 }]) {
    const p2 = harness.player({
      apple: true, position: 300,
      info: { mode: 'remux', duration: 3000, downloading: { fraction: 0.4, playable_seconds: 1200, speed: 500000, arriving: true } },
      session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 300, timeline: 'event' }),
      context: { navigator: { vendor: 'Apple Computer, Inc.', userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)' } },
    });
    const f2 = p2.ctx.fetch;
    p2.ctx.fetch = (url, opts) => (/\/s0\/stats/.test(url)
      ? Promise.resolve({ ok: true, status: 200, headers: { get: () => null }, json: async () => prunedStats })
      : f2(url, opts));
    await p2.open(); await p2.answer(); await p2.plays(200);
    p2.video().videoWidth = 1920; p2.video().videoHeight = 1080; p2.video().readyState = 4;
    p2.document.hidden = true; for (const fn of p2.docListeners.get('visibilitychange') || []) fn({}); await p2.flush();
    p2.document.hidden = false; for (const fn of p2.docListeners.get('visibilitychange') || []) fn({}); await p2.flush();
    await p2.decodeError();
    assert.equal(p2.requests.length, 2, `pruned Event HLS (${JSON.stringify(prunedStats)}) must reload immediately with 0 ms stall`);
  }

  // 3) Unpruned Event HLS that hits a post-reset error (e.g. 410 after reset) bails fast instead of stalling 8 s!
  const p3 = harness.player({
    apple: true, position: 100,
    info: { mode: 'remux', duration: 3000, downloading: { fraction: 0.4, playable_seconds: 1200, speed: 500000, arriving: true } },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 100, timeline: 'event' }),
    context: { navigator: { vendor: 'Apple Computer, Inc.', userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)' } },
  });
  const f3 = p3.ctx.fetch;
  p3.ctx.fetch = (url, opts) => (/\/s0\/stats/.test(url)
    ? Promise.resolve({ ok: true, status: 200, headers: { get: () => null }, json: async () => ({ timeline: 'event', requested: 10 }) })
    : f3(url, opts));
  await p3.open(); await p3.answer(); await p3.plays(20);
  p3.video().videoWidth = 1920; p3.video().videoHeight = 1080; p3.video().readyState = 4;
  p3.document.hidden = true; for (const fn of p3.docListeners.get('visibilitychange') || []) fn({}); await p3.flush();
  p3.document.hidden = false; for (const fn of p3.docListeners.get('visibilitychange') || []) fn({}); await p3.flush();
  await p3.decodeError();
  assert.equal(p3.requests.length, 1, 'reattach started on unpruned Event HLS');
  p3.video().error = { code: 3, message: '410 gone' };
  p3.video().emit('error');
  await p3.flush();
  assert.equal(p3.requests.length, 2, 'post-reset error bails immediately without waiting 8 s');
});

// ---------- P1-18: Audio switch, warmPlayback, here() skips/subs & slowLine ----------

test('P1-18a: audio switch preserves paused state and here() position, and Safari native HLS switches cleanly without all_audio=true', async () => {
  const TRACKS = [
    { codec: 'aac', channels: 2, language: 'eng', title: 'English', default: true },
    { codec: 'aac', channels: 2, language: 'spa', title: 'Español', default: false },
  ];
  // 1) Paused audio switch stays paused at here().
  const t = harness.player({ mediaEvents: true, position: 600, info: { mode: 'remux', duration: 3000, audio: TRACKS } });
  await t.open(); await t.answer(); await t.plays(15);
  t.video().pause(); await t.flush();
  assert.equal(t.video().paused, true);
  await t.choose('Audio track', 'Spanish · Stereo');
  assert.equal(t.requests.length, 2);
  assert.equal(t.start(t.requests[1]), 615);
  await t.answer(); await t.flush();
  assert.equal(t.video().paused, true, 'paused audio switch must NOT unpause playback');

  // 2) Pre-ready resume audio switch uses here() (600), not now() (0).
  const u = harness.player({ position: 600, info: { mode: 'remux', duration: 3000, audio: TRACKS } });
  await u.open(); // session 0 still pending, positionReady === false, p.target === 600
  await u.choose('Audio track', 'Spanish · Stereo');
  assert.equal(u.start(u.requests.at(-1)), 600, 'pre-ready audio switch must keep resume target (600), not reset to 0');

  // 3) Safari Native VOD omits all_audio=true (no track-0 lock-in) and switches via warmSwitch with audio=1!
  const s = harness.player({
    apple: true, position: 100, info: { mode: 'remux', duration: 3000, audio: TRACKS },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: 'vod' }),
  });
  await s.open(); await s.answer(); await s.plays(100);
  assert.doesNotMatch(s.requests[0].path, /all_audio=true/, 'Safari Native VOD must not request all_audio=true');
  await s.choose('Audio track', 'Spanish · Stereo');
  assert.equal(s.requests.length, 2, 'Safari switches via warmSwitch with explicit audio=1');
  assert.match(s.requests[1].path, /audio=1/);
  assert.match(s.requests[1].path, /warm=true/);
});

test('P1-18b: warmPlayback omits ?play=1 (Day 27 M1) and never caches downloading or unreadable plans', async () => {
  const asked = [];
  let planResp = { mode: 'remux', downloading: { fraction: 0.3, playable_seconds: 600 } };
  const ctx = vm.createContext({
    Map, Set, Promise, Date,
    api: (url) => {
      asked.push(url);
      if (url.includes('/playback-info')) return Promise.resolve(planResp);
      return Promise.resolve({ position: 0, duration: 1000 });
    },
    hevcParam: () => '?hevc=true', preloadPlayerEngine() {},
    sessionGeneration: 1,
    state: { resumeSeq: 0 }, // P0 cold reopen R1 (docs/PHONE-REOPEN.md): a warm start numbers its ask
  });
  vm.runInContext(`${harness.between('const warmedPlayback', '// Day 6 (docs/IOS-PLAYBACK.md')}; this.warmedPlayback = warmedPlayback; this.warmPlayback = warmPlayback; this.takeWarmStart = takeWarmStart;`, ctx);
  ctx.warmPlayback({ id: 7 });
  for (let i = 0; i < 6; i++) await new Promise(setImmediate);
  assert.ok(asked.some((u) => u === '/api/media/7/playback-info?hevc=true'), `expected passive /playback-info without play=1, got ${asked}`);
  assert.ok(!asked.some((u) => /play=1/.test(u)), `passive warmPlayback must never send play=1: ${asked}`);
  assert.equal(ctx.warmedPlayback.has(7), false, 'downloading plan must not stay cached in warmedPlayback for 5 min');
  assert.equal(ctx.takeWarmStart(7), null, 'downloading plan must not stay cached in warmStarts');

  // Unreadable plans are also dropped so Play always re-checks with ?play=1!
  planResp = { mode: 'unreadable', reason: 'Still starting' };
  ctx.warmPlayback({ id: 8 });
  for (let i = 0; i < 6; i++) await new Promise(setImmediate);
  assert.equal(ctx.warmedPlayback.has(8), false, 'unreadable plan must not stay cached in warmedPlayback');
  assert.equal(ctx.takeWarmStart(8), null, 'unreadable plan must not stay cached in warmStarts');

  // Once finished and playable, it IS cached cleanly.
  planResp = { mode: 'remux', downloading: null };
  ctx.warmPlayback({ id: 7 });
  for (let i = 0; i < 6; i++) await new Promise(setImmediate);
  assert.equal(ctx.warmedPlayback.has(7), true, 'finished plan is cached');
});

test('P1-18c: +-10 s skips and askSubs use here() instead of now() before positionReady', async () => {
  const t = harness.player({
    position: 600,
    info: { mode: 'direct', duration: 3000, subtitle_streams: [{ id: 's1' }] },
  });
  const apiOrig = t.ctx.api;
  t.ctx.api = (url, opts) => url === '/api/media/1/subtitles'
    ? Promise.resolve([{ id: 's1', language: 'eng', label: 'English' }])
    : apiOrig(url, opts);
  await t.open();
  // Direct play before loadedmetadata: el.currentTime === 0, p.positionReady === false, p.target === 600.
  const fwd = t.elements.find((e) => e.attrs?.['aria-label'] === 'Forward 10 seconds');
  fwd.emit('click'); await t.flush();
  // Should seek to ~610, NOT 10!
  const bar = t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
  assert.ok(Number(bar.value) >= 600 || t.video().currentTime >= 600 || t.requests.some((r) => t.start(r) >= 600),
    `expected +10 s skip from resume 600 (not 0:10), bar.value=${bar.value}, currentTime=${t.video().currentTime}`);

  // Also askSubs uses here() (600+), not 0.0!
  const subsAsked = [];
  const origFetch = t.ctx.fetch;
  t.ctx.fetch = (url, opts) => {
    if (url.includes('/subtitles/')) { subsAsked.push(url); return Promise.resolve({ ok: true, status: 200, text: async () => 'WEBVTT\n\n' }); }
    return origFetch(url, opts);
  };
  await t.choose('Subtitles', 'English');
  assert.ok(subsAsked.length >= 1 && !/at=0\.0\b/.test(subsAsked[0]), `expected askSubs at here() (~600), got ${subsAsked[0]}`);
});

test('P1-18d: slowLine ignores <256 kB proxied art responses and expires old slow samples', () => {
  let clock = 1_700_000_000_000, obsCb = null;
  const ctx = vm.createContext({
    Date: { now: () => clock },
    performance: { now: () => 10_000 },
    Math,
    PerformanceObserver: class { constructor(cb) { obsCb = cb; } observe() {} },
  });
  vm.runInContext(`${harness.between('const line = { got:', '// Day 15 (docs/IOS-PLAYBACK.md')}; this.slowLine = slowLine;`, ctx);
  // 1) Tiny 60 kB proxied poster taking 500 ms -> must be ignored (< 256 kB floor)!
  obsCb({ getEntries: () => [{ transferSize: 60_000, responseStart: 1000, responseEnd: 1500 }] });
  assert.equal(ctx.slowLine(4e6), false, 'tiny <256 kB art response must not poison slowLine');

  // 2) Real 300 kB slow transfer taking 1000 ms (2.4 Mbit/s) -> slowLine(4e6) is true!
  obsCb({ getEntries: () => [{ transferSize: 300_000, responseStart: 2000, responseEnd: 3000 }] });
  assert.equal(ctx.slowLine(4e6), true, 'large slow transfer triggers slowLine');

  // 3) Advance clock past TTL (3 min) -> old slow sample expires!
  clock += 180_000;
  assert.equal(ctx.slowLine(4e6), false, 'slowLine must expire old samples instead of sticking for the whole SPA session');
});

test('Slice B follow-up: !shut() guards upPrefetched library callback and reattach failedReset/reattachLate', async () => {
  // 1) Closing the player before ?library=true resolves must not trigger warmPlayback().
  const duration = 3000, credits = 2940;
  let releaseAvail;
  const warmed = [];
  const title = { kind: 'series', id: 'tt9992222', title: 'Signal Horizon', episodes: [
    { season: 1, episode: 1, title: 'Pilot', released: '2022-01-01' },
    { season: 1, episode: 2, title: 'Next', released: '2022-01-08' },
  ] };
  const u = harness.player({
    info: { duration },
    context: {
      titleUrl: (x) => `/api/entertainment/title/${x.kind}/${x.id}`,
      cachedApi: async () => title,
      epShort: (s, e) => `S${s} E${e}`,
      savedKey: (x) => `${x.kind}:${x.id}`,
      warmPlayback: (m) => warmed.push(m),
      localFor: (avail, ep) => avail?.local?.find((x) => x.season === ep.season && x.episode === ep.episode) || null,
      downloadFor: () => null,
    },
  });
  vm.runInContext(harness.between('const UP_NEXT_SECONDS', '// A show\'s episodes on disk in words'), u.ctx);
  vm.runInContext(harness.between('// Season, then episode order', '// An episode row'), u.ctx);
  const apiU = u.ctx.api;
  u.ctx.api = (url, opts) => {
    if (url.endsWith('/display')) return Promise.resolve({ title: 'Signal Horizon', kind: 'series', title_id: 'tt9992222', season: 1, episode: 1, next: null, next_status: null });
    if (url.endsWith('/credits')) return Promise.resolve({ start: credits, duration });
    if (url.includes('/availability/')) return new Promise((r) => { releaseAvail = () => r({ local: [{ season: 1, episode: 2, media: { id: 55, kind: 'video' } }] }); });
    return apiU(url, opts);
  };
  await u.open(); await u.answer(); await u.plays(60);
  u.video().currentTime = credits - 25; u.video().emit('timeupdate'); await u.flush();
  assert.equal(typeof releaseAvail, 'function', '?library=true request started');
  // Shut the player dialog (without setting p.destroyed) before availability resolves.
  u.ctx.state.playerToken += 1;
  releaseAvail();
  await u.flush();
  assert.equal(warmed.length, 0, 'shut player must not call warmPlayback when ?library=true resolves late');

  // 2) Shutting the player after native reattach resets el.src must stop failedReset and reattachLate from calling load().
  const p = harness.player({
    apple: true, position: 100,
    info: { mode: 'remux', duration: 3000, downloading: { fraction: 0.4, playable_seconds: 1200, speed: 500000, arriving: true } },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 100, timeline: 'event' }),
    context: { navigator: { vendor: 'Apple Computer, Inc.', userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)' } },
  });
  const fp = p.ctx.fetch;
  p.ctx.fetch = (url, opts) => (/\/s0\/stats/.test(url)
    ? Promise.resolve({ ok: true, status: 200, headers: { get: () => null }, json: async () => ({ timeline: 'event', requested: 10, floor: 0 }) })
    : fp(url, opts));
  await p.open(); await p.answer(); await p.plays(20);
  p.video().videoWidth = 1920; p.video().videoHeight = 1080; p.video().readyState = 4;
  p.document.hidden = true; for (const fn of p.docListeners.get('visibilitychange') || []) fn({}); await p.flush();
  p.document.hidden = false; for (const fn of p.docListeners.get('visibilitychange') || []) fn({}); await p.flush();
  await p.decodeError();
  assert.equal(p.requests.length, 1, 'reattach started on unpruned Event HLS');
  // Shut the player (token replaced) before post-reset error and 8 s reattachLate timer fire.
  p.ctx.state.playerToken += 1;
  p.video().error = { code: 3, message: '410 gone' };
  p.video().emit('error');
  await p.advance(9000);
  assert.equal(p.requests.length, 1, 'shut player must not start a new session from failedReset or reattachLate');
});
