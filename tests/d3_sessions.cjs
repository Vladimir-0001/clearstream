// Day 3, sessions (docs/PLAY-NOW.md "Day 3: screens"): what the web player says when one account's screens stop each
// other (user team U3), on the real openPlayer. Run: node --test tests/d3_sessions.cjs (LANG=en_US.UTF-8 TZ=UTC).
// 1  a stopped session (404 with X-Clearstream-Stopped) starts again at once, never "Reconnecting…": hls.js reports it,
//    and Apple's own player is asked every 10 s while it plays; the start's 409 then shows as the card.
// 2  a start that stopped another screen says which, for 12 s once the picture plays.
// 3  day 50 (docs/IOS-PLAYBACK.md "Day 50: two screens"): a paused or hidden player that hears it was stopped starts
//    nothing by itself (it stopped the screen in use, with no tap); a quiet line, and Play takes the place back. Not for
//    another account's re-encode ("share"), nor a hidden film still watched in Picture in Picture or over AirPlay.
// 3  a 409 for a conversion another account needed isn't called "too many screens".
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { timerSorter, IGNORED } = require('./player_harness.js'); // day 8: the shared timer sorter

const source = fs.readFileSync('app/static/app.js', 'utf8');
const between = (from, to) => {
  const at = source.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  return source.slice(at, source.indexOf(to, at));
};

// The harness of tests/d3_playback.cjs, with starts the test can refuse, intervals it runs, a /stats it answers and
// Apple's player when asked (`apple`).
function player({ apple = false, stats = () => ({ status: 200, headers: {} }) } = {}) {
  const elements = [], nodes = new Map(), requests = [], retries = [], clients = [], intervals = [], fetched = [];
  let clock = 1_700_000_000_000;
  class Element {
    constructor(tag, attrs = {}) {
      this.tag = tag; this.attrs = { ...attrs }; this.listeners = new Map();
      this.paused = true; this.currentTime = 0; this.duration = NaN; this.readyState = 0;
      this.seekable = this.buffered = { length: 0 };
      this.classList = { add() {}, remove() {}, toggle() {}, contains: () => false };
      this.style = { setProperty() {} };
      Object.assign(this, attrs); elements.push(this);
    }
    addEventListener(name, fn, opts) {
      const once = opts?.once ? (e) => { this.removeEventListener(name, once); fn(e); } : fn;
      this.listeners.set(name, [...(this.listeners.get(name) || []), once]);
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
    append(...kids) { this.appended = [...(this.appended || []), ...kids]; }
    appendChild() {}
    showModal() { this.open = true; }
    close() { this.open = false; }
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
    constructor() { this.handlers = new Map(); this.destroyed = false; clients.push(this); }
    static isSupported() { return true; }
    on(name, fn) { this.handlers.set(name, [...(this.handlers.get(name) || []), fn]); }
    raise(data) { for (const fn of this.handlers.get(Hls.Events.ERROR) || []) fn('hlsError', data); }
    loadSource() {} attachMedia() {} stopLoad() { this.stopped = true; } startLoad() {} recoverMediaError() {}
    destroy() { this.destroyed = true; }
  }
  Hls.Events = { ERROR: 'hlsError', FRAG_LOADED: 'hlsFragLoaded' };
  Hls.ErrorTypes = { NETWORK_ERROR: 'networkError', MEDIA_ERROR: 'mediaError', OTHER_ERROR: 'otherError' };
  Hls.DefaultConfig = { loader: class {} };
  const window = { MediaMetadata: class {}, Hls, addEventListener() {}, removeEventListener() {} };
  const storage = new Map();
  const info = { mode: 'remux', duration: 5657.12, audio: [{ codec: 'aac', channels: 6 }], convertible: true, downloading: null };
  const api = (path, options = {}) => {
    if (path.split('?')[0].endsWith('/playback-info')) return Promise.resolve(info);
    if (path === '/api/playback/1') return Promise.resolve(options.method === 'PUT' ? null : { position: 0, duration: 0, updated_at: 0, server_time: clock / 1000 });
    if (path.startsWith('/api/media/1/hls?')) return new Promise((resolve, reject) => requests.push({ path, resolve, reject }));
    return Promise.resolve(null);
  };
  class FakeDate extends Date {
    constructor(...args) { super(...(args.length ? args : [clock])); }
    static now() { return clock; }
  }
  const headers = (h) => ({ get: (k) => h[k.toLowerCase()] ?? null });
  const ctx = vm.createContext({
    state: { player: null, username: 'viewer' }, $, api, document, window, Date: FakeDate, AbortController,
    localStorage: { getItem: (k) => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, v), removeItem: (k) => storage.delete(k) },
    h: (tag, attrs, ...kids) => Object.assign(new Element(tag, attrs), { kids: kids.flat() }),
    navigator: apple ? { vendor: 'Apple Computer, Inc.', userAgent: 'iPhone Safari' } : { vendor: 'Google Inc.', userAgent: 'Chrome test' },
    Image: class { addEventListener() {} },
    icon: () => new Element('svg'), toast() {}, stopCardPreview() {}, presentPlayer: (dialog) => dialog.showModal(), autoPip: () => false, takeWarmStart: () => null,
    greedyWanted: () => false, greedyPref: (key, fallback) => storage.get(key) ?? fallback, greedyPrefSet: (key, value) => storage.set(key, value),
    greedyKeys: { worked: 'w', failures: 'f', failed: 'x', noAltSource: 'n' },
    ensureHls: () => Promise.resolve(Hls), greedyFeed: () => ({}), greedyName: () => 'n', greedyLoader: () => class {},
    handoffLoader: () => class {}, GREEDY_BUFFER: {}, GREEDY_DEEP_BUFFER: {}, greedyForget() {}, canSaveFiles: () => true,
    fmtClock: String, setInterval: (fn) => intervals.push(fn), clearInterval() {},
    // Its step runs every waiting timer (a recover's wait, a note that clears itself), so the rest join the retries.
    setTimeout: timerSorter({ retries, other: retries, withMs: true, named: Object.fromEntries(IGNORED.map((n) => [n, null])) }).setTimeout,
    clearTimeout() {},
    fetch: async (url) => {
      fetched.push(url);
      if (url.endsWith('/stats')) { const r = stats(url); return { ...r, headers: headers(r.headers) }; }
      return { ok: true, status: 200, headers: headers({}), text: async () => '#EXTM3U\n' };
    },
  });
  ctx.showOverlay = () => {};
  vm.runInContext(between('const languageNames = ', '// ---------- home ----------'), ctx);
  vm.runInContext(between('function trickplayTile(', 'function presentPlayer('), ctx);
  vm.runInContext(between('async function openPlayer(', '\n$("#reindex-library")'), ctx);
  vm.runInContext(between('const ERROR_COPY = {', 'class ApiError'), ctx); // a refusal reads as api() makes it
  const flush = async () => { for (let i = 0; i < 5; i++) await new Promise(setImmediate); };
  const text = (n) => (typeof n === 'string' ? n : [...(n?.kids ?? [])].map(text).join(''));
  const alert = () => elements.find((e) => e.attrs?.role === 'alert');
  const notes = [];
  const t = {
    requests, clients, alert, fetched, retries, notes, document,
    video: () => elements.find((e) => e.tag === 'video' && e.attrs.preload === 'auto'),
    client: () => clients.at(-1),
    note: () => ($('#player-note').shown ?? []).map(text).join(''),
    card: () => alert() && { title: text(alert().kids.find((k) => k.tag === 'h3')), text: text(alert().kids.find((k) => k.tag === 'p')) },
    open: async () => { ctx.openPlayer({ id: 1, title: 'Sandbox HEVC Film', kind: 'video', mtime: 1 }, null, null, {}); await flush(); },
    // Answer the newest start (a session, or `refuse` as the api() error), then let the playlist wait run.
    answer: async (more = {}, refuse = null) => {
      const r = requests.find((x) => !x.answered);
      r.answered = true;
      const n = requests.indexOf(r);
      if (refuse) r.reject(Object.assign(new Error(), refuse, { message: ctx.friendlyError(refuse.status, refuse.message, r.path) }));
      else r.resolve({ session: `s${n}`, playlist: `/api/media/hls/s${n}/index.m3u8`, start: 0, timeline: 'event', ...more });
      await flush();
      t.watch();
    },
    playing: async () => { const v = t.video(); v.paused = false; v.emit('playing'); await flush(); t.watch(); },
    // Run what is waiting (a recover's wait, a timer), moving the clock by the longest of them.
    step: async () => {
      const now = retries.splice(0);
      clock += Math.max(1000, ...now.map((r) => r.ms));
      for (const r of now) r.fn();
      await flush();
      t.watch();
    },
    tick: async (ms = 1000) => { // the film plays on: its clock moves (the stall watchdog sees no stall)
      clock += ms;
      const v = t.video();
      if (v && !v.paused) v.currentTime += ms / 1000;
      intervals.forEach((fn) => fn());
      await flush();
      t.watch();
    },
    watch: () => { const n = t.note(); if (n && n !== notes.at(-1)) notes.push(n); },
  };
  return t;
}

const STOPPED_404 = { status: 404, getResponseHeader: (k) => (k.toLowerCase() === 'x-clearstream-stopped' ? 'share' : null) };
const ACCOUNT_404 = { status: 404, getResponseHeader: (k) => (k.toLowerCase() === 'x-clearstream-stopped' ? 'account' : null) };
const PLAIN_404 = { status: 404, getResponseHeader: () => null };
const LIMIT = 'Your account is already playing on 2 other screens, as many as one account can at once. Playback here stopped when one of them started; stop one to watch here. A screen closed without stopping frees its place within about 1–3 minutes.';

test('1. hls.js: a session another screen stopped starts again at once, no "Reconnecting…", and the 409 is the card', async () => {
  const t = player();
  await t.open();
  await t.answer();
  await t.playing();
  t.client().raise({ fatal: true, type: 'networkError', details: 'levelLoadError', response: { code: 404 }, networkDetails: STOPPED_404 });
  await new Promise(setImmediate);
  assert.equal(t.requests.length, 2, 'a new start at once (before: "Reconnecting…", then a start after a 1 s wait)');
  assert.ok(t.clients[0].destroyed);
  await t.answer({}, { status: 409, message: LIMIT });
  assert.deepEqual(t.card(), { title: 'Playing on too many screens', text: LIMIT });
  assert.ok(!t.notes.some((n) => /Reconnecting|Trying again/.test(n)), JSON.stringify(t.notes));
});

test('1. hls.js: a plain 404 (a deploy, the idle reaper) still says "Reconnecting…" and waits, as before', async () => {
  const t = player();
  await t.open();
  await t.answer();
  await t.playing();
  t.client().raise({ fatal: true, type: 'networkError', details: 'levelLoadError', response: { code: 404 }, networkDetails: PLAIN_404 });
  await new Promise(setImmediate);
  t.watch();
  assert.equal(t.requests.length, 1, 'no start before the wait');
  assert.match(t.note(), /Reconnecting…/);
});

test('1. Apple\'s player: while it plays, a stopped session is noticed within 10 s and the reason shown', async () => {
  let gone = false;
  const t = player({ apple: true, stats: () => (gone ? { status: 404, headers: { 'x-clearstream-stopped': 'share' } } : { status: 200, headers: {} }) });
  await t.open();
  await t.answer({ timeline: 'vod' });
  await t.playing();
  for (let i = 0; i < 12; i++) await t.tick();
  assert.equal(t.fetched.filter((u) => u.endsWith('/stats')).length, 1, 'asked once in 10 s, while playing');
  assert.equal(t.requests.length, 1);
  gone = true; // a third screen took this session's place; Safari plays on from its buffer
  for (let i = 0; i < 10; i++) await t.tick();
  assert.equal(t.requests.length, 2, 'started again without waiting for Safari to run dry');
  await t.answer({}, { status: 409, message: LIMIT });
  assert.equal(t.card().text, LIMIT);
  assert.ok(!t.notes.some((n) => /Reconnecting|Trying again/.test(n)), JSON.stringify(t.notes));
});

test('1. Apple\'s player: nothing is asked while paused (the keepalive does that) or before the first frame', async () => {
  const t = player({ apple: true });
  await t.open();
  await t.answer({ timeline: 'vod' });
  for (let i = 0; i < 25; i++) await t.tick();
  assert.equal(t.fetched.filter((u) => u.endsWith('/stats')).length, 0);
});

test('2. a start that stopped another screen says which, once the picture plays, for 12 s', async () => {
  const t = player();
  await t.open();
  const words = 'Started here. Playback on your other screen (Safari on iPhone) was stopped: one account can play on 2 screens at once.';
  await t.answer({ replaced: words });
  assert.doesNotMatch(t.note(), /Started here/, 'the start\'s own status comes first');
  await t.playing();
  assert.equal(t.note(), words);
  await t.step(); // 12 s later
  assert.equal(t.note(), '');
});

test('3. a conversion another account needed: its own title, the server\'s words', async () => {
  const t = player();
  await t.open();
  const words = 'Your library converts 2 films at once, and another account needed one, so the film converting here was stopped. Your account keeps the one on its other screen. Stop that to watch here, or try again when another film stops converting.';
  await t.answer({}, { status: 409, message: words });
  assert.deepEqual(t.card(), { title: 'Your library is converting other films', text: words });
});

test('review fix: while the picture moves, the 10 s check says playing=1 (the server counts it as watching)', async () => {
  const t = player({ apple: true, stats: () => ({ status: 200, headers: {} }) });
  await t.open();
  await t.answer({ timeline: 'vod' });
  await t.playing();
  t.video().readyState = 4; // playing with data: the picture moves
  for (let i = 0; i < 11; i++) await t.tick();
  assert.deepEqual(t.fetched.filter((u) => u.includes('/stats')), ['/api/media/hls/s0/stats?playing=1']);
  t.video().readyState = 2; // stalled, waiting for data: not "playing" for the server
  for (let i = 0; i < 11; i++) await t.tick();
  assert.equal(t.fetched.filter((u) => u.includes('/stats')).at(-1), '/api/media/hls/s0/stats');
});

const ELSEWHERE = /Playing on another screen\. Press Play to watch here\./;

test('3. day 50: paused, a stopped session starts nothing by itself; a quiet line, and Play takes the place back', async () => {
  const t = player();
  await t.open();
  await t.answer();
  await t.playing();
  const v = t.video();
  v.pause();
  v.emit('pause'); // the viewer's Pause (an element an error paused is no viewer's: day 3 still restarts it)
  t.client().raise({ fatal: true, type: 'networkError', details: 'levelLoadError', response: { code: 404 }, networkDetails: ACCOUNT_404 });
  for (let i = 0; i < 30; i++) await t.tick();
  assert.equal(t.requests.length, 1, 'no start without a tap (before: one at once, which stopped the screen in use)');
  assert.match(t.note(), ELSEWHERE);
  assert.ok(!t.notes.some((n) => /Reconnecting|Trying again/.test(n)), JSON.stringify(t.notes));
  v.paused = false;
  v.emit('play');
  await t.tick();
  assert.equal(t.requests.length, 2, 'Play starts the session where it stands');
  await t.answer();
  await t.playing();
  assert.doesNotMatch(t.note(), ELSEWHERE);
});

test('3. day 50: Apple\'s player on a hidden page (playing) is stopped quietly too, and paused', async () => {
  let gone = false;
  const t = player({ apple: true, stats: () => (gone ? { status: 404, headers: { 'x-clearstream-stopped': 'account' } } : { status: 200, headers: {} }) });
  await t.open();
  await t.answer({ timeline: 'vod' });
  await t.playing();
  Object.assign(t.document, { visibilityState: 'hidden', hidden: true });
  gone = true;
  for (let i = 0; i < 25; i++) await t.tick();
  assert.ok(t.fetched.some((u) => u.endsWith('/stats')), 'it was asked');
  assert.equal(t.requests.length, 1, 'no start from a page nobody sees');
  assert.equal(t.video().paused, true);
  assert.match(t.note(), ELSEWHERE);
});

// #1083 review: another account's re-encode ("share") starts again at once, as the copy. The newest press wins (#1119,
// after #1083) took the rest of day 50's wait over: another screen of the account (`account`) pushed this one out, so
// even a film watched in Picture in Picture or over AirPlay waits for a Play there and never takes the film back.
for (const [name, why, watched] of [
  ['another account\'s re-encode ("share") on a hidden page: starts again at once, as the copy', 'share', null],
  ['in Picture in Picture on a hidden page (a locked phone): the newest press wins, it waits', 'account', (v) => { v.webkitPresentationMode = 'picture-in-picture'; }],
  ['over AirPlay on a hidden page: the newest press wins, it waits', 'account', (v) => { v.webkitCurrentPlaybackTargetIsWireless = true; }],
]) {
  test(`3. day 50: Apple's player, ${name}`, async () => {
    let gone = false;
    const t = player({ apple: true, stats: () => (gone ? { status: 404, headers: { 'x-clearstream-stopped': why } } : { status: 200, headers: {} }) });
    await t.open();
    await t.answer({ timeline: 'vod' });
    await t.playing();
    watched?.(t.video());
    Object.assign(t.document, { visibilityState: 'hidden', hidden: true });
    gone = true;
    for (let i = 0; i < 25; i++) await t.tick();
    assert.ok(t.fetched.some((u) => u.endsWith('/stats')), 'it was asked');
    if (why === 'share') {
      assert.equal(t.requests.length, 2, 'a new start at once (day 3)');
      assert.doesNotMatch(t.note() ?? '', ELSEWHERE);
    } else {
      assert.equal(t.requests.length, 1, 'no start: the other screen pressed last');
      assert.equal(t.video().paused, true);
      assert.match(t.note(), ELSEWHERE);
    }
  });
}
