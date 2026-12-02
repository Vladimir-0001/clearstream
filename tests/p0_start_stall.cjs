// P0 2026-11-21 (docs/IOS-PLAYBACK.md, "Resume that never started (2026-11-21)"): the owner resumed a film at
// 4:24 on the iPhone; fragments 40-54 arrived, nothing played, the player sat at 0:00 "Preparing playback…",
// then the stall watchdog reloaded the film at 0:00 (not 4:24), and the fallbacks saved 0:00 as the resume point.
// These drive the real openPlayer with a native-HLS element and a fake hls.js, with a clock the test moves.
// Run: node --test tests/p0_start_stall.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { timerSorter, UNUSED_TIMERS } = require('./player_harness.js'); // day 8: retries are retries

const source = fs.readFileSync('app/static/app.js', 'utf8');

function setup({ greedy = false, position = 264.4, worked = '1', downloading = null } = {}) {
  const elements = [], nodes = new Map(), requests = [], intervals = [], retries = [], posted = [], writes = [], clients = [], forgotten = [];
  const clock = { now: Date.now() };
  class Element {
    constructor(tag, attrs = {}) {
      this.tag = tag; this.attrs = { ...attrs }; this.listeners = new Map();
      this.paused = true; this.currentTime = 0; this.duration = NaN; this.readyState = 0;
      this.seekable = this.buffered = { length: 0 };
      this.classList = { add() {}, remove() {}, toggle() {}, contains: () => false };
      this.style = { setProperty() {} };
      Object.assign(this, attrs); elements.push(this);
    }
    addEventListener(name, fn, options = {}) {
      if (options.once) { const original = fn; fn = (event) => { this.removeEventListener(name, fn); original(event); }; }
      this.listeners.set(name, [...(this.listeners.get(name) || []), fn]);
    }
    removeEventListener(name, fn) { this.listeners.set(name, (this.listeners.get(name) || []).filter((f) => f !== fn)); }
    emit(name) { for (const fn of [...(this.listeners.get(name) || [])]) fn({ target: this }); }
    setAttribute(name, value) { this.attrs[name] = value; }
    getAttribute(name) { return this.attrs[name] ?? null; }
    removeAttribute(name) { delete this.attrs[name]; }
    set src(value) { this.attrs.src = value; }
    get src() { return this.attrs.src || ''; }
    replaceChildren(...kids) { this.shown = kids; }
    get children() { return (this.shown ?? this.kids ?? []).filter(child => child instanceof Element); }
    get lastChild() { return this.kids?.at(-1); }
    append() {}
    appendChild() {}
    showModal() { this.open = true; }
    canPlayType(type) { return type.includes('mpegurl') ? 'probably' : ''; }
    play() { this.paused = false; return Promise.resolve(); }
    pause() { this.paused = true; }
    load() { this.currentTime = 0; }
    focus() {}
  }
  const $ = (selector) => {
    if (!nodes.has(selector)) nodes.set(selector, new Element('div'));
    return nodes.get(selector);
  };
  const document = { hidden: false, createElement: (tag) => new Element(tag), addEventListener() {}, removeEventListener() {} };
  // hls.js as far as the player uses it; `fire` plays back its events.
  class Hls {
    constructor(config) { this.config = config; this.handlers = new Map(); clients.push(this); }
    static isSupported() { return true; }
    on(name, fn) { this.handlers.set(name, [...(this.handlers.get(name) || []), fn]); }
    fire(name, data) { for (const fn of this.handlers.get(name) || []) fn(name, data); }
    loadSource(url) { this.url = url; }
    attachMedia(media) { this.media = media; }
    stopLoad() {}
    startLoad() {}
    recoverMediaError() {}
    destroy() { this.destroyed = true; }
  }
  Hls.Events = { ERROR: 'hlsError', FRAG_LOADED: 'hlsFragLoaded', FRAG_BUFFERED: 'hlsFragBuffered', MANIFEST_PARSED: 'hlsManifestParsed',
    LEVEL_LOADED: 'hlsLevelLoaded', BUFFER_APPENDED: 'hlsBufferAppended', FRAG_CHANGED: 'hlsFragChanged' };
  Hls.ErrorTypes = { NETWORK_ERROR: 'networkError', MEDIA_ERROR: 'mediaError', OTHER_ERROR: 'otherError' };
  Hls.DefaultConfig = { loader: class {} };
  const window = { MediaMetadata: class { constructor(data) { Object.assign(this, data); } }, Hls, addEventListener() {}, removeEventListener() {} };
  if (greedy) window.ManagedMediaSource = class {};
  const storage = new Map([['clearstream.cache.worked', worked]]);
  const localStorage = { getItem: (key) => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value), removeItem: (key) => storage.delete(key) };
  const api = (path, options = {}) => {
    if (path.split('?')[0].endsWith('/playback-info'))
      return Promise.resolve({ mode: 'remux', duration: 5657.12, audio: [{ codec: 'aac', channels: 6 }], convertible: true, downloading });
    if (path === '/api/playback/1') {
      if (options.method === 'PUT') { writes.push(options.json); return Promise.resolve(null); }
      return Promise.resolve({ position, duration: 5657.12, updated_at: 0, server_time: Date.now() / 1000 });
    }
    if (path.startsWith('/api/media/1/hls?')) return new Promise((resolve, reject) => requests.push({ path, resolve, reject }));
    if (path.endsWith('/diagnostic')) posted.push(options.json);
    return Promise.resolve(null);
  };
  const feed = { name: 'clearstream-frag:1', position() {}, start() {}, destroy() {}, release() {}, ranges: () => [], stored: 20, segments: [] };
  const ctx = vm.createContext({
    state: { player: null, username: 'viewer' }, $, api, document, localStorage, window, h: (tag, attrs, ...kids) => Object.assign(new Element(tag, attrs), { kids: kids.flat() }),
    navigator: { vendor: 'Apple Computer, Inc.', userAgent: 'iPhone test' }, Image: class { addEventListener() {} },
    icon() {}, toast() {}, stopCardPreview() {}, presentPlayer: (dialog) => dialog.showModal(), autoPip: () => false, takeWarmStart: () => null,
    greedyWanted: () => greedy, greedyPref: (key, fallback) => storage.get(key) ?? fallback, greedyPrefSet: (key, value) => storage.set(key, value),
    greedyKeys: { worked: 'clearstream.cache.worked', failures: 'clearstream.cache.failures', failed: 'clearstream.cache.failed', noAltSource: 'n' },
    ensureHls: () => Promise.resolve(Hls), greedyFeed: () => feed, greedyName: () => 'clearstream-frag:1', greedyLoader: () => class {},
    handoffLoader: () => class {}, GREEDY_BUFFER: {}, GREEDY_DEEP_BUFFER: {}, greedyForget: (name) => forgotten.push(name),
    fmtClock: String, setInterval: (fn) => intervals.push(fn), clearInterval() {},
    setTimeout: timerSorter({ retries, named: UNUSED_TIMERS }).setTimeout,
    clearTimeout() {},
    fetch: async () => ({ ok: true, status: 200, text: async () => '#EXTM3U\n', arrayBuffer: async () => new ArrayBuffer(0), json: async () => ({}) }),
  });
  ctx.showOverlay = () => {};
  vm.runInContext('Date.now = () => globalThis.__clock.now;', Object.assign(ctx, { __clock: clock }));
  vm.runInContext(source.slice(source.indexOf('const languageNames = '), source.indexOf('// ---------- home ----------')), ctx);
  vm.runInContext(source.slice(source.indexOf('function trickplayTile('), source.indexOf('function presentPlayer(')), ctx);
  vm.runInContext(source.slice(source.indexOf('async function openPlayer('), source.indexOf('\n$("#reindex-library")')), ctx);
  const flush = async () => { for (let i = 0; i < 5; i++) await new Promise(setImmediate); };
  const media = () => elements.find((el) => el.tag === 'video' && el.attrs.playsinline);
  return {
    ctx, clock, requests, retries, posted, writes, clients, forgotten, media, flush,
    open: async () => { ctx.openPlayer({ id: 1, title: 'Quiet Lodger', kind: 'video', mtime: 1 }); await flush(); },
    // The server's answer for a native-VOD session: the movie clock, so the session starts at 0.
    respond: async (i) => { requests[i].resolve({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: 'vod' }); await flush(); },
    // One watchdog pass after `ms` more milliseconds.
    tick: async (ms = 1000) => { clock.now += ms; intervals.forEach((fn) => fn()); await flush(); },
    retry: async () => { while (retries.length) retries.shift()(); await flush(); },
    start: (path) => +/start=([\d.]+)/.exec(path)[1],
  };
}

test('a resume that never starts on Apple\'s player is reloaded at the resume point, not at 0:00', async () => {
  const t = setup();
  await t.open();
  assert.equal(t.start(t.requests[0].path), 264.4);
  await t.respond(0); // fragments arrive; the element never reports metadata and stays at 0:00
  const v = t.media();
  assert.equal(v.paused, false);
  for (let i = 0; i < 18; i++) await t.tick(); // 15 s without the clock moving
  await t.retry();
  assert.equal(t.requests.length, 2, 'the watchdog reloaded the stalled start');
  assert.equal(t.start(t.requests[1].path), 264.4, 'before the fix this reload asked for start=0.00');
  assert.ok(!t.writes.some((w) => w.position < 1), 'a start that never played never saves 0:00 as the resume point');
});

test('a start that never plays is converted after two reconnects, still at the resume point', async () => {
  const t = setup();
  await t.open();
  for (let n = 0; n < 3; n++) {
    await t.respond(n);
    for (let i = 0; i < 18; i++) await t.tick(); // 15 s without the clock moving
    await t.retry();
  }
  const last = t.requests.at(-1).path;
  assert.match(last, /force=true/, 'the third stalled start re-encodes instead of reconnecting again');
  assert.equal(t.start(last), 264.4);
});

test('greedy: fragments delivered but nothing playing for 8 s plays the file the normal way at the resume point', async () => {
  const t = setup({ greedy: true });
  await t.open();
  await t.respond(0);
  const hls = t.clients.at(-1);
  assert.ok(hls, 'the greedy path runs hls.js');
  assert.equal(hls.config.startPosition, 264.4);
  // Day-1 review: the clock starts at the second fragment (or a second buffered), not the first.
  for (let n = 0; n < 2; n++) hls.fire('hlsFragLoaded', { frag: { stats: { loaded: 3866887, loading: { start: 0, end: 50 } }, duration: 6.6 } });
  for (let i = 0; i < 6; i++) await t.tick();
  assert.equal(t.requests.length, 1, 'no verdict while the first fragments are still being appended');
  for (let i = 0; i < 4; i++) await t.tick();
  const report = t.posted.at(-1);
  assert.equal(report?.event, 'greedy_failed', 'reported once, as on 2026-11-21');
  assert.equal(report.trigger, 'stall');
  assert.equal(report.reason, 'no picture, readyState 0', 'the log now says what failed');
  assert.equal(report.position, 264.4, 'the diagnostic said position 0.0 on 2026-11-21');
  assert.deepEqual(t.forgotten, [], 'a stall keeps what the phone stored (day-1 review); only a media error drops it');
  assert.equal(t.requests.length, 2, 'one new session, the normal (non-greedy) way');
  assert.equal(t.start(t.requests[1].path), 264.4, 'before the fix: nothing until 15 s, then a reload at 0:00');
  assert.ok(t.clients.at(-1).destroyed || t.clients.length === 1, 'the greedy hls.js instance is released');
});

test('greedy: a start that is merely slow (no fragment yet) is not failed early', async () => {
  const t = setup({ greedy: true });
  await t.open();
  await t.respond(0);
  for (let i = 0; i < 10; i++) await t.tick();
  assert.equal(t.requests.length, 1);
  assert.ok(!t.posted.some((d) => d.event === 'greedy_failed'));
});

test('greedy: a film that played once is left to the gap and nudge repairs, not failed', async () => {
  const t = setup({ greedy: true });
  await t.open();
  await t.respond(0);
  const hls = t.clients.at(-1), v = t.media();
  hls.fire('hlsFragLoaded', { frag: { stats: { loaded: 1, loading: { start: 0, end: 1 } }, duration: 6 } });
  v.currentTime = 264.4; v.emit('playing');
  for (let i = 0; i < 10; i++) await t.tick();
  assert.ok(!t.posted.some((d) => d.event === 'greedy_failed'));
});

// Day-1 review fixes (docs/PLAY-NOW.md "Day 1 review").
test('greedy: one fragment on a slow network is not failed after 8 s; the start-stall clock waits for the second', async () => {
  const t = setup({ greedy: true });
  await t.open();
  await t.respond(0);
  const hls = t.clients.at(-1);
  hls.fire('hlsFragLoaded', { frag: { stats: { loaded: 3866887, loading: { start: 0, end: 9000 } }, duration: 6.6 } });
  for (let i = 0; i < 12; i++) await t.tick(); // 12 s: the second fragment is still on its way
  assert.ok(!t.posted.some((d) => d.event === 'greedy_failed'), 'before the fix: greedy_failed at 9 s, film forgotten');
  assert.equal(t.requests.length, 1);
  assert.deepEqual(t.forgotten, []);
});

test('greedy: a second buffered past the playhead without playing for 8 s does fail the greedy start', async () => {
  const t = setup({ greedy: true });
  await t.open();
  await t.respond(0);
  const v = t.media();
  v.currentTime = 264.4;
  v.buffered = { length: 1, start: () => 264.4, end: () => 270.9 };
  for (let i = 0; i < 10; i++) await t.tick();
  assert.equal(t.posted.at(-1)?.event, 'greedy_failed');
  assert.equal(t.posted.at(-1).trigger, 'stall');
});

test('greedy: a media error still drops what the phone stored of the film', async () => {
  const t = setup({ greedy: true });
  await t.open();
  await t.respond(0);
  const v = t.media();
  v.error = { code: 4 };
  v.emit('error');
  await t.flush();
  assert.deepEqual(t.forgotten, ['clearstream-frag:1']);
});

test('a still-downloading file that stalls at the start keeps reconnecting instead of converting', async () => {
  const t = setup({ downloading: { playable_seconds: 600, progress: 0.1 } });
  await t.open();
  for (let n = 0; n < 4; n++) {
    await t.respond(n);
    for (let i = 0; i < 18; i++) await t.tick(); // 15 s without the clock moving: the gate is waiting for pieces
    await t.retry();
  }
  assert.equal(t.requests.length, 5, 'four stalls, four reconnects');
  assert.ok(!t.requests.some((r) => /force=true/.test(r.path)), 'before the fix the third stall forced a re-encode');
  assert.ok(t.requests.every((r) => /mode=remux/.test(r.path) || !/mode=/.test(r.path)), 'same mode throughout');
});
