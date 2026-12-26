// Day 2, hand-off (docs/PLAY-NOW.md "Day 2: hand-off"): Play's wait for a title that isn't downloaded, from the
// opening being on the NAS to the player starting. Three parts:
// 1. load()'s other start-failure path (the session ends before playing) keeps trying on a still-downloading file
//    instead of converting it (the stall watchdog's day-1 rule);
// 2. the long poll: a NAS that holds the availability ask (`wait`, `since`) is asked again at once, and the player
//    opens about 0.2 s after the opening is on disk instead of about 0.6 s;
// 3. the ready answer's plan (`plans`) starts the player without asking for playback-info and the resume point.
// Run: node --test tests/d2_handoff.cjs. PLAYNOW_SOURCE=<an older app.js> runs the same tests on that build (how
// the doc's "before" numbers were taken); the assertions are the "after" targets. PLAYNOW_REPORT=1 prints numbers.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { clockLimit } = require('./virtual_clock.js');
const { timerSorter, UNUSED_TIMERS } = require('./player_harness.js'); // day 8: retries are retries

const source = fs.readFileSync(process.env.PLAYNOW_SOURCE || 'app/static/app.js', 'utf8');
const MB = 1024 * 1024;

// ---------- 1 and 3: the real openPlayer (the harness of tests/p0_start_stall.cjs, with a playlist that can fail)

function player({ downloading = null, playlist = () => ({ ok: true, status: 200 }), position = 264.4 } = {}) {
  const elements = [], nodes = new Map(), requests = [], intervals = [], retries = [], asked = [];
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
  class Hls {
    constructor(config) { this.config = config; this.handlers = new Map(); }
    static isSupported() { return true; }
    on(name, fn) { this.handlers.set(name, [...(this.handlers.get(name) || []), fn]); }
    loadSource() {} attachMedia() {} stopLoad() {} startLoad() {} recoverMediaError() {} destroy() {}
  }
  Hls.Events = { ERROR: 'hlsError', FRAG_LOADED: 'hlsFragLoaded', FRAG_BUFFERED: 'hlsFragBuffered', MANIFEST_PARSED: 'hlsManifestParsed',
    LEVEL_LOADED: 'hlsLevelLoaded', BUFFER_APPENDED: 'hlsBufferAppended', FRAG_CHANGED: 'hlsFragChanged' };
  Hls.ErrorTypes = { NETWORK_ERROR: 'networkError', MEDIA_ERROR: 'mediaError', OTHER_ERROR: 'otherError' };
  Hls.DefaultConfig = { loader: class {} };
  const window = { MediaMetadata: class { constructor(data) { Object.assign(this, data); } }, Hls, addEventListener() {}, removeEventListener() {} };
  const storage = new Map();
  const localStorage = { getItem: (key) => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value), removeItem: (key) => storage.delete(key) };
  const info = { mode: 'remux', duration: 5657.12, audio: [{ codec: 'aac', channels: 6 }], convertible: true, downloading };
  const api = (path, options = {}) => {
    asked.push(`${options.method ?? 'GET'} ${path}`);
    if (path.split('?')[0].endsWith('/playback-info')) return Promise.resolve(info);
    if (path === '/api/playback/1') {
      if (options.method === 'PUT') return Promise.resolve(null);
      return Promise.resolve({ position, duration: 5657.12, updated_at: 0, server_time: Date.now() / 1000 });
    }
    if (path.startsWith('/api/media/1/hls?')) return new Promise((resolve, reject) => requests.push({ path, resolve, reject }));
    return Promise.resolve(null);
  };
  const ctx = vm.createContext({
    state: { player: null, username: 'viewer' }, $, api, document, localStorage, window,
    h: (tag, attrs, ...kids) => Object.assign(new Element(tag, attrs), { kids: kids.flat() }),
    navigator: { vendor: 'Apple Computer, Inc.', userAgent: 'iPhone test' }, Image: class { addEventListener() {} },
    icon() {}, toast() {}, stopCardPreview() {}, presentPlayer: (dialog) => dialog.showModal(), autoPip: () => false, takeWarmStart: () => null,
    greedyWanted: () => false, greedyPref: (key, fallback) => storage.get(key) ?? fallback, greedyPrefSet: (key, value) => storage.set(key, value),
    greedyKeys: { worked: 'w', failures: 'f', failed: 'x', noAltSource: 'n' },
    ensureHls: () => Promise.resolve(Hls), greedyFeed: () => ({}), greedyName: () => 'n', greedyLoader: () => class {},
    handoffLoader: () => class {}, GREEDY_BUFFER: {}, GREEDY_DEEP_BUFFER: {}, greedyForget() {},
    fmtClock: String, setInterval: (fn) => intervals.push(fn), clearInterval() {},
    setTimeout: timerSorter({ retries, named: UNUSED_TIMERS }).setTimeout,
    clearTimeout() {},
    fetch: async (url) => ({ ...playlist(url), text: async () => '#EXTM3U\n', arrayBuffer: async () => new ArrayBuffer(0), json: async () => ({}) }),
  });
  ctx.showOverlay = () => {};
  vm.runInContext('Date.now = () => globalThis.__clock.now;', Object.assign(ctx, { __clock: clock }));
  vm.runInContext(source.slice(source.indexOf('const languageNames = '), source.indexOf('// ---------- home ----------')), ctx);
  vm.runInContext(source.slice(source.indexOf('function trickplayTile('), source.indexOf('function presentPlayer(')), ctx);
  vm.runInContext(source.slice(source.indexOf('async function openPlayer('), source.indexOf('\n$("#reindex-library")')), ctx);
  const flush = async () => { for (let i = 0; i < 5; i++) await new Promise(setImmediate); };
  return {
    requests, asked, flush, note: () => $('#player-note').shown,
    open: async (options = {}) => { ctx.openPlayer({ id: 1, title: 'Quiet Lodger', kind: 'video', mtime: 1 }, null, null, options); await flush(); },
    respond: async (i) => { requests[i].resolve({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: 'event' }); await flush(); },
    retry: async () => { while (retries.length) retries.shift()(); await flush(); },
    start: (path) => +/start=([\d.]+)/.exec(path)[1],
  };
}

// The session ended before its first segment (the encoder stopped, the NAS restarted it): its playlist answers 404.
const ended = () => ({ ok: false, status: 404 });

test('a still-downloading file whose session ends before playing keeps trying at the same point, never converting', async () => {
  const t = player({ downloading: { playable_seconds: 600, fraction: 0.1 }, playlist: ended });
  await t.open();
  for (let n = 0; n < 5; n++) {
    await t.respond(n);
    await t.retry();
  }
  assert.equal(t.requests.length, 6, 'five ended sessions, five new ones');
  assert.ok(!t.requests.some((r) => /force=true/.test(r.path)), 'before the fix the third failure forced a re-encode');
  assert.ok(t.requests.every((r) => t.start(r.path) === 264.4), 'at the resume point every time');
  // The honest status: trying again, not converting (note() says "Trying again…" before the first frame).
  const words = JSON.stringify(t.note());
  assert.ok(!/Convert/.test(words), words);
});

test('a library file whose session ends before playing still converts after two retries', async () => {
  const t = player({ playlist: ended });
  await t.open();
  for (let n = 0; n < 3; n++) {
    await t.respond(n);
    await t.retry();
  }
  assert.match(t.requests.at(-1).path, /force=true/, 'the third failure re-encodes, as before');
});

test('the plan handed over with the ready answer starts the session without asking for it or the resume point', async () => {
  const plan = { info: { mode: 'remux', duration: 5657.12, audio: [{ codec: 'aac' }], convertible: true, downloading: { fraction: 0.02, playable_seconds: 90 } },
    progress: { position: 0, duration: 0, updated_at: 0, server_time: Date.now() / 1000 } };
  const t = player();
  await t.open({ plan });
  assert.equal(t.requests.length, 1, 'the session is asked for at once');
  assert.ok(!t.asked.some((a) => a.includes('/playback-info') || a === 'GET /api/playback/1'), t.asked.join('\n'));
  assert.equal(t.start(t.requests[0].path), 0);
  // Without one, both are asked for, as before.
  const old = player();
  await old.open();
  // Day 27 review (M1): the player's own ask says `play` (a press: the NAS may resume a paused download for it).
  assert.ok(old.asked.includes('GET /api/media/1/playback-info?play=1') && old.asked.includes('GET /api/playback/1'));
});

// ---------- 2: pressPlay and refreshAvailability against a NAS that holds the ask

// The client side of refreshAvailability: the ask it builds, with and without a version to hold on.
function refresher(avail, failed = false, hevc = false) {
  const asked = [];
  const sheet = { title: { kind: 'movie', id: 'tt1' }, tracked: new Set(['a'.repeat(40)]), avail, failed, listeners: new Set() };
  const ctx = vm.createContext({
    URLSearchParams, AbortController, state: { sheet }, $: () => ({ hidden: true }), toast() {}, refreshStatus() {}, loadFollowStatus() {},
    hevcParam: () => (hevc ? '?hevc=true' : ''), setTimeout: () => 0, clearTimeout() {}, document: { hidden: false },
    api: async (path) => { asked.push(path); return { local: [], downloads: [] }; },
  });
  vm.runInContext(source.slice(source.indexOf('async function refreshAvailability('), source.indexOf('function localFor(')), ctx);
  return { ctx, sheet, asked };
}

test('Play’s ask names the answer it has and how long it may be held; the sheet’s own ask stays as it was', async () => {
  const r = refresher({ local: [], downloads: [], version: '0123456789abcdef' }, false, true);
  await r.ctx.refreshAvailability(r.sheet, { quiet: true, wait: 1.1, plan: true });
  const ask = new URL(r.asked.at(-1), 'http://x').searchParams;
  assert.equal(ask.get('wait'), '1.1');
  assert.equal(ask.get('since'), '0123456789abcdef');
  assert.equal(ask.get('plan'), 'true');
  assert.equal(ask.get('hevc'), 'true');
  await r.ctx.refreshAvailability(r.sheet);
  assert.deepEqual([...new URL(r.asked.at(-1), 'http://x').searchParams.keys()], ['hashes'], 'the title sheet never holds');
  // Nothing to hold on (an older NAS's answer, the library-only one, or a failed ask): answered at once.
  for (const [avail, failed] of [[{ local: [], downloads: [] }, false], [{ local: [], downloads: [], version: 'ab' }, true]]) {
    const o = refresher(avail, failed);
    await o.ctx.refreshAvailability(o.sheet, { wait: 1.1 });
    assert.ok(!o.asked.at(-1).includes('wait='), o.asked.at(-1));
  }
});

// The timeline harness of tests/playnow_timeline.cjs (production timings: availability 13 ms on the server, the add
// 150 ms, RTT 80 ms, qBittorrent's 1 s reuse), with the real refreshAvailability and a NAS that, when `held`, holds
// an ask naming its current version until the answer changes or `wait` runs out, looking every 250 ms with piece maps
// that fresh (watch.held_availability, Pieces.fresh). The torrent list (stage, phase) keeps its 1 s reuse.
function run({ rtt = 80, metaAfter = 2500, readyAfter = 8000, size = 2000 * MB, dlspeed = 4 * MB, held = true, look = 13 } = {}) {
  let clock = 0;
  const later = clockLimit();
  const t = { addedAt: null, openAt: null, opened: null, polls: 0, looks: 0, holds: [] };
  const node = (tag = 'div', props = {}, ...children) => ({
    tag, props, children, textContent: children.length === 1 && typeof children[0] === 'string' ? children[0] : '', handlers: {},
    classList: { add() {}, remove() {} }, replaceChildren(...c) { this.children = c; }, addEventListener(name, fn) { this.handlers[name] = fn; },
  });
  const dialog = { open: false, showModal() { this.open = true; }, close() { this.open = false; } };
  const nodes = { '#player-dialog': dialog, '#player-title': node(), '#player-sub': node(), '#player-slot': node(), '#player-note': node(), '#health-badge': { hidden: false } };
  const title = { kind: 'movie', id: 'tt1', title: 'Film', episodes: [], backdrop: '/art/backdrop.jpg' };
  // The sheet's full answer from before Play (a NAS that holds gives it a version).
  const sheet = { key: 'movie/tt1', title, avail: { local: [], downloads: [], ...(held ? { version: 'v-empty' } : {}) }, tracked: new Set(), listeners: new Set() };
  const state = { username: 'ana', sheet, playerToken: null, player: null, admin: false };
  const release = { title: 'A', provider: 'catalog_local_index', magnet_url: 'magnet:?xt=urn:btih:' + 'a'.repeat(40), availability: { level: 'good' }, member_label: 'Full HD 1080p' };
  let listed = null, pieces = null; // [fetchedAt, ...]: the torrent list's and the piece map's last reads
  const row = (at) => {
    if (t.addedAt === null) return null;
    if (!listed || at - listed[0] >= 1000) listed = [at];
    const seen = listed[0] - t.addedAt; // phase and stage as of the torrent list's last read
    if (seen < 0) return null; // qBittorrent hasn't listed the magnet yet
    if (!pieces || at - pieces[0] >= (t.holding ? 250 : 1000)) pieces = [at];
    const age = pieces[0] - t.addedAt;
    const wait = { stage: seen < metaAfter ? 'metadata' : 'downloading', connected: true, age: Math.round(seen / 1000) };
    if (seen < metaAfter) return { hash: 'a'.repeat(40), phase: 'preparing', label: 'Getting file details', progress: 0, dlspeed: 0, stream: null, wait, media_ids: [] };
    const head = Math.min(size, Math.max(0, (age - metaAfter) / (readyAfter - metaAfter)) * 24 * MB);
    return { hash: 'a'.repeat(40), phase: 'downloading', label: 'Downloading', progress: head / size, dlspeed, wait, media_ids: [],
      stream: { media: { id: 9, size, kind: 'video' }, fraction: head / size, ready: age >= readyAfter } };
  };
  const version = (d) => (d ? `${d.phase}|${d.wait.stage}|${!!d.stream}|${!!d.stream?.ready}` : 'v-empty');
  const answer = (at) => {
    t.looks++;
    const d = row(at);
    const a = { local: [], downloads: d ? [d] : [] };
    if (!held) return a;
    a.version = version(d);
    if (d?.stream?.ready) a.plans = { 9: { info: { mode: 'remux' }, progress: { position: 0 } } };
    return a;
  };
  const api = async (path, opts = {}) => {
    if (path.includes('/releases/')) {
      clock += rtt + 5;
      return { complete: true, settled: true, sources: 1, errors: [], choices: [{ recommended: true, release, alternates: [] }] };
    }
    if (path === '/api/torrents/from-result') {
      clock += rtt / 2 + 150;
      t.addedAt = clock + 300; // qBittorrent lists a magnet a moment after the add
      clock += rtt / 2;
      return { info_hash: 'a'.repeat(40), joined: false };
    }
    if (path.startsWith('/api/entertainment/availability/')) {
      t.polls++;
      const q = new URL(path, 'http://x').searchParams;
      clock += rtt / 2 + look;
      const wait = Number(q.get('wait') || 0) * 1000, since = q.get('since');
      // A held ask brings the tracked downloads' piece maps to 250 ms old before every look, its first included.
      t.holding = held && wait > 0 && !!since;
      let a = answer(clock);
      if (t.holding && since === a.version) {
        const until = clock - look + wait;
        while (clock < until && a.version === since) {
          clock = Math.min(until, clock + 250) + look;
          a = answer(clock);
        }
        t.holds.push(a.version === since ? 'timeout' : 'change');
      }
      t.holding = false;
      clock += rtt / 2;
      return JSON.parse(JSON.stringify(a));
    }
    return null;
  };
  const context = vm.createContext({
    state, api, URLSearchParams, URL, AbortController, navigator: { vendor: '' }, toast() {}, console: { warn: (...a) => process.env.PLAYNOW_DEBUG && console.error(...a) },
    presentPlayer: d => d.showModal(), refreshStatus() {}, loadFollowStatus() {}, hevcParam: () => '',
    document: { hidden: false, body: { append() {} }, createElement: () => ({ canPlayType: () => '' }) },
    Date: { now: () => clock },
    setTimeout: (fn, ms) => { clock += ms ?? 0; later(fn, clock); return 0; }, clearTimeout() {},
    localStorage: { getItem: () => '1', setItem() {} }, responses: new Map(),
    releaseUrl: () => '/api/entertainment/releases/movie/tt1?',
    epShort: (s, e) => `S${s} · E${e}`, fmtSpeed: n => `${(n / MB).toFixed(1)} MB/s`, fmtBytes: n => `${n} B`,
    h: node, icon: () => node(), $: sel => nodes[sel] ?? null, stopCardPreview() {},
    greedyWanted: () => false, ensureHls: () => Promise.resolve({}),
    openPlayer: (item, opener, series, options) => { t.openAt = clock; t.opened = { item, options }; },
  });
  vm.runInContext(source.slice(source.indexOf('async function refreshAvailability('), source.indexOf('// "Resume" / "Stopped at"')), context);
  vm.runInContext(source.slice(source.indexOf('// ---------- press play ----------'), source.indexOf('\nfunction renderTitle(')), context);
  context.schedulePoll = () => {}; // the sheet's own 4 s poll: Play's loop asks well before it would fire
  return { t, start: () => context.pressPlay(sheet, null, null) };
}

// Openings arriving at every moment of an ask cycle (6-14 s after the add, every 10 ms).
async function sweep(options = {}) {
  const lags = [], polls = [], looks = [];
  for (let readyAfter = 6000; readyAfter < 14000; readyAfter += 10) {
    const r = run({ ...options, readyAfter });
    await r.start();
    lags.push(r.t.openAt - (r.t.addedAt + readyAfter));
    polls.push(r.t.polls);
    looks.push(r.t.looks);
  }
  lags.sort((a, b) => a - b);
  const mean = xs => xs.reduce((a, b) => a + b, 0) / xs.length;
  return { lag: mean(lags), p90: lags[Math.floor(lags.length * 0.9)], worst: lags.at(-1), polls: mean(polls), looks: mean(looks) };
}

test('with a NAS that holds the ask, the player opens about 0.2 s after the opening is on disk (was 0.6 s)', async () => {
  const s = await sweep();
  if (process.env.PLAYNOW_REPORT) console.log('held NAS: ready -> openPlayer', s);
  // Worst: the opening lands just after one held ask ended at its deadline; the next one's first look reads a map up
  // to 250 ms old, one round trip later (older NAS: 1,133 ms).
  assert.ok(s.lag < 250, `mean ${s.lag.toFixed(0)} ms`);
  assert.ok(s.p90 < 350, `90th percentile ${s.p90} ms`);
  assert.ok(s.worst < 500, `worst ${s.worst.toFixed(0)} ms`);
  // About one ask a second, as before (each is held up to 1.1 s), not a busy loop.
  assert.ok(s.polls < 15, `${s.polls} asks`);
});

test('with an older NAS (no version in its answers) Play paces its asks exactly as before', async () => {
  const s = await sweep({ held: false });
  if (process.env.PLAYNOW_REPORT) console.log('older NAS: ready -> openPlayer', s);
  assert.ok(s.lag > 400 && s.lag < 700, `mean ${s.lag.toFixed(0)} ms`); // tests/playnow_timeline.cjs: 588 ms
  assert.ok(s.polls < 15, `${s.polls} asks`);
});

test('the ready answer’s plan goes to the player with the backdrop; an older NAS sends none and the player asks', async () => {
  const r = run({ readyAfter: 8000 });
  await r.start();
  assert.deepEqual(r.t.opened.options.plan, { info: { mode: 'remux' }, progress: { position: 0 } });
  assert.equal(r.t.opened.options.art, '/art/backdrop.jpg');
  assert.ok(r.t.holds.includes('change') && r.t.holds.includes('timeout'), `${r.t.holds}`);
  // The older NAS sends no plan: the player asks for it, as before.
  const old = run({ readyAfter: 8000, held: false });
  await old.start();
  assert.equal(old.t.opened.options.plan ?? null, null);
});
