// The TV web app's harness for node tests (not a test file itself; clearstream-nas/docs/SANDBOX.md "Day 5: the TV
// app harness"). The apps and review-fix teams wished for it on day 4: www/js/app.js runs only on a TV page, so its
// player logic had no tests but cut-outs of one function (tests/app_restart.test.js).
//
// It runs the WHOLE real app (www/js/core.js, then www/js/app.js, as index.html loads them) in a vm with:
// - a small fake DOM (elements with classList, textContent, children, attributes, listeners, a video element), so
//   the app's own h(), focus, screens, modal and key handling run as they are;
// - every request answered by the test (`answers`, as tests/sheet_browser.js), and the player's session asks
//   (`/api/media/ID/hls?…`) held until the test answers them, as tests/player_harness.js does for the web player;
// - a fake hls.js the test raises events on (`raise`, `fire`, `manifest()`);
// - a virtual clock (setTimeout, setInterval, Date) that only moves when the test says, with the shared clock limit
//   (clearstream-nas/tests/virtual_clock.js), so a wait that never ends fails with its message.
//
// The one change to the source is a line added before "// ---------- boot ----------" that hands the test the
// app's own objects (player, screens, nav, show, back, lib, cache). A marker that moved fails here, naming it.
//
//   const { tv } = require('./tv_harness.js');
//   const t = await tv({ library: [film], position: 600 });
//   await t.open(1); await t.answer(); await t.manifest(); await t.plays(0);
//   await t.key('back');  assert.equal(t.screen(), 'home');
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { clockLimit } = require('../../../tests/virtual_clock.js');

const WWW = path.join(__dirname, '..', 'www', 'js');
const BOOT_MARKER = '  // ---------- boot ----------';
const HOOK = '  window.__tvHarness = { player: player, screens: screens, nav: nav, show: show, back: back, lib: lib, ' +
  'cache: cache, currentScreen: currentScreen, stack: stack, setUser: function (u) { if (u !== username) newSession(); username = u; }, ' +
  'who: who, askWho: askWho, user: function () { return username; }, openModal: openModal, focus: focus };\n';
let sources = null;
function source() {
  if (sources) return sources;
  const app = fs.readFileSync(path.join(WWW, 'app.js'), 'utf8');
  assert.equal(app.split(BOOT_MARKER).length, 2, `app.js has "${BOOT_MARKER.trim()}" once`);
  sources = { core: fs.readFileSync(path.join(WWW, 'core.js'), 'utf8'), channels: fs.readFileSync(path.join(WWW, 'channels.js'), 'utf8'), app: app.replace(BOOT_MARKER, HOOK + BOOT_MARKER) };
  return sources;
}

// Remote keys by name, as webOS sends them (core.js keyAction reads keyCode first).
const KEYS = { left: 37, up: 38, right: 39, down: 40, ok: 13, back: 461, play: 415, pause: 19, playpause: 10252,
  stop: 413, ff: 417, rw: 412, next: 10233, info: 457 };

// ----- a small DOM

class Node {
  constructor(document, tag, ns) {
    this.ownerDocument = document; this.tagName = String(tag).toUpperCase(); this.localName = tag; this.namespaceURI = ns || null;
    this.nodeType = 1; this.childNodes = []; this.parentNode = null; this.attrs = {}; this.listeners = new Map();
    this.style = {}; this._class = new Set(); this._text = '';
    const self = this;
    this.classList = {
      add: (...c) => c.forEach((x) => self._class.add(x)),
      remove: (...c) => c.forEach((x) => self._class.delete(x)),
      toggle: (c, on) => { const want = on === undefined ? !self._class.has(c) : !!on; if (want) self._class.add(c); else self._class.delete(c); return want; },
      contains: (c) => self._class.has(c),
    };
  }
  get className() { return [...this._class].join(' '); }
  set className(v) { this._class = new Set(String(v).split(/\s+/).filter(Boolean)); }
  get children() { return this.childNodes.filter((n) => n.nodeType === 1); }
  get firstChild() { return this.childNodes[0] || null; }
  get lastChild() { return this.childNodes[this.childNodes.length - 1] || null; }
  get nextSibling() { const p = this.parentNode; return p ? p.childNodes[p.childNodes.indexOf(this) + 1] || null : null; }
  // Bug 161: the Home redraw compares a new card with the one on the screen by its markup, as a browser serializes it.
  get outerHTML() {
    if (this.nodeType === 3) return this._text;
    const css = Object.entries(this.style).map(([k, v]) => `${k}: ${v};`).join(' ');
    const at = Object.entries(Object.assign(this.className ? { class: this.className } : {}, this.attrs, css ? { style: css } : {}))
      .map(([k, v]) => ` ${k}="${v}"`).join('');
    return `<${this.localName}${at}>${this.childNodes.map((n) => n.outerHTML).join('')}</${this.localName}>`;
  }
  get textContent() { return this.nodeType === 3 ? this._text : this.childNodes.map((n) => n.textContent).join(''); }
  set textContent(v) { for (const n of this.childNodes) n.parentNode = null; this.childNodes = []; if (v !== '' && v != null) this.appendChild(this.ownerDocument.createTextNode(String(v))); }
  appendChild(n) { if (n.parentNode) n.parentNode.removeChild(n); n.parentNode = this; this.childNodes.push(n); return n; }
  insertBefore(n, ref) { if (!ref) return this.appendChild(n); if (n.parentNode) n.parentNode.removeChild(n); n.parentNode = this; this.childNodes.splice(this.childNodes.indexOf(ref), 0, n); return n; }
  replaceChild(n, old) { this.insertBefore(n, old); return this.removeChild(old); }
  removeChild(n) { const i = this.childNodes.indexOf(n); if (i >= 0) this.childNodes.splice(i, 1); n.parentNode = null; return n; }
  remove() { if (this.parentNode) this.parentNode.removeChild(this); }
  contains(n) { for (let x = n; x; x = x.parentNode) if (x === this) return true; return false; }
  setAttribute(k, v) { if (k === 'class') this.className = v; else this.attrs[k] = String(v); }
  setAttributeNS(_ns, k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k === 'class' ? this.className : (k in this.attrs ? this.attrs[k] : null); }
  hasAttribute(k) { return k in this.attrs; }
  removeAttribute(k) { delete this.attrs[k]; }
  addEventListener(name, fn) { this.listeners.set(name, [...(this.listeners.get(name) || []), fn]); }
  removeEventListener(name, fn) { this.listeners.set(name, (this.listeners.get(name) || []).filter((f) => f !== fn)); }
  dispatchEvent(event) { this.emit(event.type, event); return true; } // day 38: the native plane's events
  emit(name, event) { for (const fn of [...(this.listeners.get(name) || [])]) fn(Object.assign({ target: this, preventDefault() {} }, event)); }
  // Laid out and visible while attached to the document (the focus code asks offsetParent and the rect).
  get isConnected() { let x = this; while (x.parentNode) x = x.parentNode; return x === this.ownerDocument.documentElement; }
  get offsetParent() { return this.isConnected && !this._class.has('hidden') ? this.parentNode : null; }
  get offsetTop() { return 0; } get offsetWidth() { return 100; } get offsetHeight() { return 50; }
  getBoundingClientRect() { const i = this.parentNode ? this.parentNode.childNodes.indexOf(this) : 0; return { left: i * 110, top: 0, width: 100, height: 50 }; }
  matches(sel) { return sel.split(',').some((one) => matches(this, one.trim())); }
  querySelectorAll(sel) { const out = []; const walk = (n) => { for (const c of n.children) { if (c.matches(sel)) out.push(c); walk(c); } }; walk(this); return out; }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  focus() { this.ownerDocument.activeElement = this; }
  blur() { if (this.ownerDocument.activeElement === this) this.ownerDocument.activeElement = this.ownerDocument.body; }
}
function matches(el, sel) { // ".a.b", "tag", "tag.a", "#id"
  const m = /^([a-z0-9-]*)((?:[.#][\w-]+)*)$/i.exec(sel);
  if (!m) return false;
  if (m[1] && el.localName !== m[1].toLowerCase()) return false;
  return (m[2].match(/[.#][\w-]+/g) || []).every((p) => (p[0] === '.' ? el._class.has(p.slice(1)) : el.attrs.id === p.slice(1)));
}
class Text extends Node {
  constructor(document, text) { super(document, '#text'); this.nodeType = 3; this._text = text; }
}
class Video extends Node {
  constructor(document) {
    super(document, 'video');
    Object.assign(this, { paused: true, currentTime: 0, duration: NaN, readyState: 0, seeking: false, ended: false, error: null, plays: 0 });
    this.ranges = []; // what it holds, [[start, end], …] in element time (day 6): `buffered` reads it
  }
  get buffered() { const r = this.ranges; return { length: r.length, start: (i) => r[i][0], end: (i) => r[i][1] }; }
  get src() { return this.attrs.src || ''; }
  set src(v) { this.attrs.src = String(v); }
  play() { this.plays += 1; if (this.paused) { this.paused = false; this.emit('play'); } return Promise.resolve(); }
  pause() { if (!this.paused) { this.paused = true; this.emit('pause'); } }
  load() { this.readyState = 0; this.error = null; }
  canPlayType(type) { return this.ownerDocument.nativeHls && /mpegurl/i.test(type) ? 'maybe' : ''; }
}

function fakeDocument() {
  const document = { activeElement: null, nativeHls: false };
  document.createElement = (tag) => (tag === 'video' ? new Video(document) : new Node(document, tag));
  document.createElementNS = (ns, tag) => new Node(document, tag, ns);
  document.createTextNode = (text) => new Text(document, text);
  document.documentElement = new Node(document, 'html');
  document.head = document.documentElement.appendChild(new Node(document, 'head')); // day 34: the idle screen's files go here
  document.body = document.documentElement.appendChild(new Node(document, 'body'));
  const app = document.body.appendChild(new Node(document, 'div'));
  app.attrs.id = 'app';
  const boot = app.appendChild(new Node(document, 'div'));
  boot.attrs.id = 'boot';
  boot.appendChild(new Node(document, 'p')).attrs.id = 'boot-msg';
  document.getElementById = (id) => document.body.querySelector('#' + id) || null;
  document.listeners = new Map();
  document.addEventListener = (name, fn) => document.listeners.set(name, [...(document.listeners.get(name) || []), fn]);
  document.removeEventListener = (name, fn) => document.listeners.set(name, (document.listeners.get(name) || []).filter((f) => f !== fn));
  return document;
}

// ----- a fake hls.js: every instance is kept; the test raises its events

function hlsClass(clients) {
  class Hls {
    constructor(config) { this.config = config; this.handlers = new Map(); this.destroyed = false; this.recovered = 0; clients.push(this); }
    static isSupported() { return Hls.supported; }
    on(name, fn) { this.handlers.set(name, [...(this.handlers.get(name) || []), fn]); }
    fire(name, data) { for (const fn of this.handlers.get(name) || []) fn(name, data); }
    raise(data) { this.fire(Hls.Events.ERROR, data); }
    loadSource(url) { this.source = url; }
    attachMedia(video) { this.media = video; }
    recoverMediaError() { this.recovered += 1; }
    stopLoad() { this.stoppedLoad = (this.stoppedLoad || 0) + 1; }
    destroy() { this.destroyed = true; }
  }
  Hls.supported = true;
  Hls.Events = { ERROR: 'hlsError', MANIFEST_PARSED: 'hlsManifestParsed', FRAG_LOADING: 'hlsFragLoading', FRAG_LOADED: 'hlsFragLoaded',
    LEVEL_LOADED: 'hlsLevelLoaded' }; // FRAG_LOADING: day 9 (the slow-link measure)
  Hls.ErrorTypes = { NETWORK_ERROR: 'networkError', MEDIA_ERROR: 'mediaError', OTHER_ERROR: 'otherError' };
  Hls.DefaultConfig = { loader: class {} };
  return Hls;
}

// Round 5: `broken` answers with a body whose read fails (res.json()/res.text() reject), as a dropped connection does;
// a promise: the read fails once it settles (the answer's head came, its body is cut later).
function reply(status, body, headers = {}, broken = false) { return { __reply: true, status, body, headers, broken }; }

// A film the library lists (one file), and a series with its episodes, in /api/library's shape.
function film(id = 1, title = 'Sandbox Test Film', extra = {}) {
  return { kind: 'movie', name: title, year: '2024', title: { id: 'tt0000001', title }, files: [{ media: { id, title, kind: 'video', rel_path: `${title}/${title}.mp4`, size: 1 } }], ...extra };
}
function series(firstId = 11, count = 3, name = 'Sandbox Show') {
  const files = [];
  for (let i = 0; i < count; i++) {
    const n = String(i + 1).padStart(2, '0');
    files.push({ season: 1, episodes: [i + 1], media: { id: firstId + i, title: `${name} S01E${n}`, kind: 'video', rel_path: `${name}/Season 01/${name} S01E${n}.mkv`, size: 1 } });
  }
  return { kind: 'series', name, title: { id: 'tt0000002', title: name }, files };
}

// The whole TV app, booted and signed in. Options:
//   library    /api/library items (film(), series()); answers   { path: body | reply(...) | (req) => either }
//   info       playback-info fields over the default (an event-HLS conversion of 1:34:17, two audio tracks)
//   position   the saved point (seconds)
//   session    (request, index) => the session answer (default: s<index>, its playlist, start from the ask) or Error
//   playlist   (url, index) => {status, headers?}: the player's playlist checks (default 200)
//   mse        hls.js supported (true); `native` for the TV's own player
//   ua         navigator.userAgent (a webOS TV)
//   limit      the virtual clock's limit in seconds (3600)
async function tv(options = {}) {
  const {
    library = [], answers = {}, info: infoOverride = {}, position = 0, session = null, playlist = null,
    mse = true, ua = 'Mozilla/5.0 (Web0S; Linux/SmartTV) AppleWebKit/537.36 Chrome/53.0 Safari/537.36', limit = 3600,
    username = 'viewer',
    // Day 20, Who's watching?: what the TV remembers ("cs-tv:who"). By default `username` was chosen just now, so the
    // TV opens on Home as before; null for a TV nobody chose (it asks), or { user, at } of your own.
    who: whoKept = undefined,
    // Day 26: the page's query (`?launcher=android`) and window objects a launcher adds (the Android shell's bridge).
    search = '', globals = {},
    // Day 27: media ids the fake server also plays though the library doesn't list them (a Get & play's new file).
    media = [],
  } = options;
  const START = 1_700_000_000_000;
  let clock = START, nextId = 1, firstDue = null;
  const later = clockLimit(limit);
  const timers = [], requests = [], sessions = [], clients = [], storage = new Map();
  const kept = whoKept === undefined ? { user: username, at: START } : whoKept;
  if (kept) storage.set('cs-tv:who', JSON.stringify(kept));
  const document = fakeDocument();
  const Hls = hlsClass(clients);
  Hls.supported = mse;
  const info = { mode: 'transcode', duration: 5657.12, audio: [{ language: 'eng', default: true }, { language: 'spa' }], convertible: true, downloading: null, ...infoOverride };
  const defaults = {
    '/api/auth/session': { authenticated: true, username, csrf_token: 'csrf-test' },
    '/api/library': { items: library, total: library.length },
    '/api/playback': [], '/api/entertainment/watchlist': [], '/api/entertainment/recommendations': { rows: [] },
  };
  // Day 26: and the files still downloading this account may play (`downloading`, library.downloading_files).
  const ids = new Set(library.flatMap((it) => it.files.concat(it.downloading || []).map((f) => f.media.id)).concat(media));
  const respond = (status, body, headers = {}, broken = false) => ({
    status, ok: status >= 200 && status < 300, headers: { get: (k) => headers[k.toLowerCase()] ?? headers[k] ?? null },
    json: async () => { if (broken) { await broken; throw new TypeError('body stream broken'); } return typeof body === 'string' ? JSON.parse(body) : body; },
    text: async () => { if (broken) { await broken; throw new TypeError('body stream broken'); } return typeof body === 'string' ? body : JSON.stringify(body ?? null); },
  });
  const answerOf = session ?? ((r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: +/start=([\d.]+)/.exec(r.query)[1], timeline: 'event' }));
  let playlists = 0;
  async function fetchFake(url, opts = {}) {
    const method = (opts.method || 'GET').toUpperCase();
    const [p, q = ''] = String(url).split('?');
    const req = { method, path: p, query: q, url: String(url), body: opts.body ? JSON.parse(opts.body) : null, headers: opts.headers || {}, at: clock - START };
    requests.push(req);
    let got = answers[`${p}?${q}`] ?? answers[p];
    if (typeof got === 'function') got = await got(req);
    if (got !== undefined) return got && got.__reply ? respond(got.status, got.body, got.headers, got.broken) : respond(200, got);
    const media = /^\/api\/media\/(\d+)\/(\w[\w-]*)$/.exec(p);
    if (media && ids.has(+media[1])) {
      if (media[2] === 'hls') {
        return new Promise((resolve) => sessions.push({ ...req, resolve }));
      }
      if (media[2] === 'playback-info') return respond(200, info);
      if (media[2] === 'subtitles') return respond(200, []);
      if (media[2] === 'health') return respond(200, { status: 'ok', issues: [] });
      if (media[2] === 'diagnostic') return respond(204, null);
      // Credits found 25 s from the end, where the card came before 12-23: without credits found it never covers the
      // story (apps19.test.js answers none). The episode's own length when a test answers its playback-info.
      if (media[2] === 'credits') {
        const own = answers[`/api/media/${media[1]}/playback-info`], d = (own && !own.__reply && own.duration) || info.duration;
        return respond(200, { start: d - 25, duration: d });
      }
    }
    const saved = /^\/api\/playback\/(\d+)$/.exec(p);
    if (saved) return method === 'PUT' ? respond(204, null) : respond(200, { position, duration: info.duration, updated_at: 0, server_time: clock / 1000 });
    if (/^\/api\/media\/hls\/[^/]+\/index\.m3u8$/.test(p)) {
      const r = playlist ? playlist(String(url), playlists++) : { status: 200 };
      return respond(r.status, r.body ?? '#EXTM3U\n#EXT-X-TARGETDURATION:4\n', r.headers || {});
    }
    if (/^\/api\/media\/hls\/[^/]+(\/stats)?$/.test(p)) return respond(method === 'DELETE' ? 204 : 200, {});
    if (p in defaults) return respond(200, defaults[p]);
    return respond(404, { detail: 'Not Found' });
  }
  class FakeDate extends Date {
    constructor(...args) { super(...(args.length ? args : [clock])); }
    static now() { return clock; }
  }
  const schedule = (fn, ms, every = 0) => { const id = nextId++; timers.push({ id, fn, due: clock + Math.max(0, +ms || 0), every }); return id; };
  const cancel = (id) => { const at = timers.findIndex((x) => x.id === id); if (at >= 0) timers.splice(at, 1); };
  const ctx = {
    document, Hls, localStorage: { getItem: (k) => (storage.has(k) ? storage.get(k) : null), setItem: (k, v) => storage.set(k, String(v)), removeItem: (k) => storage.delete(k),
      key: (i) => [...storage.keys()][i] ?? null, get length() { return storage.size; } },
    location: { search, host: 'nas.test', href: 'http://nas.test/tv/' + search, protocol: 'http:' }, history: { back() {} },
    navigator: { userAgent: ua, deviceMemory: 2 }, innerWidth: 1920, innerHeight: 1080, fetch: fetchFake, Date: FakeDate,
    setTimeout: (fn, ms) => schedule(fn, ms), clearTimeout: cancel, setInterval: (fn, ms) => schedule(fn, ms, Math.max(1, +ms || 1)), clearInterval: cancel,
    console, Promise, JSON, Math, Object, Array, Error, Map, Set, WeakMap, encodeURIComponent, decodeURIComponent, isFinite, parseFloat, parseInt, String, Number, Boolean, RegExp,
    addEventListener() {}, removeEventListener() {}, close() {},
    Event: class { constructor(type) { this.type = type; } },
  };
  Object.assign(ctx, globals);
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(source().core, ctx, { filename: 'core.js' });
  vm.runInContext(source().channels, ctx, { filename: 'channels.js' }); // #257, before app.js as index.html loads it
  vm.runInContext(source().app, ctx, { filename: 'app.js' });
  const flush = async () => { for (let i = 0; i < 8; i++) await new Promise(setImmediate); };
  const fire = async (timer) => { firstDue ??= timer.due; later(timer.fn, clock); await flush(); };
  const tripped = () => clock - (firstDue ?? clock) > limit * 1000;
  await flush();
  const H = ctx.__tvHarness;
  assert.ok(H, 'the app handed over its objects (the boot marker line ran)');
  const playerEl = () => H.screens.player.el;
  const byClass = (cls) => playerEl().querySelector('.' + cls);
  const shown = (el) => !!el && !el.classList.contains('hidden');
  const t = {
    ctx, document, Hls, H, timers, requests, sessions, clients, storage, info, flush,
    now: () => clock, elapsed: () => clock - START,
    screen: () => Object.keys(H.screens).find((k) => H.screens[k] === H.currentScreen()),
    // Open a library file in the player as the app's own cards do (player.open with its library group).
    open: async (mediaId, extra = {}) => {
      const group = H.lib.byMedia[mediaId] || library.find((it) => it.files.some((f) => f.media.id === mediaId)) || null;
      const file = group ? group.files.find((f) => f.media.id === mediaId) : { media: { id: mediaId, title: 'Film', kind: 'video' } };
      H.player.open({ media: file.media, group, ...extra });
      await flush();
    },
    // Answer every session ask so far (an Error answers it with a failure: { status } for an HTTP one).
    answer: async () => {
      let n = 0;
      for (const r of sessions) {
        if (r.answered) continue;
        r.answered = true; n += 1;
        const got = answerOf(r, sessions.indexOf(r));
        r.resolve(got instanceof Error ? respond(got.status ?? 500, { detail: got.message }, got.headers || {}) : respond(200, got));
      }
      await flush();
      return n;
    },
    pending: () => sessions.filter((r) => !r.answered),
    // Move the clock `ms` on, running every timer due on the way in order (session asks are answered unless told).
    advance: async (ms, { answer = true } = {}) => {
      const end = clock + ms;
      while (!tripped()) {
        if (answer) await t.answer();
        timers.sort((a, b) => a.due - b.due || a.id - b.id);
        const next = timers[0];
        if (!next || next.due > end) break;
        timers.shift();
        clock = Math.max(clock, next.due);
        if (next.every) timers.push({ ...next, due: clock + next.every });
        await fire(next);
      }
      clock = Math.max(clock, end);
      if (answer) await t.answer();
    },
    client: () => clients[clients.length - 1],
    video: () => playerEl().querySelector('video'),
    // hls.js parsed the playlist (the app then plays), and the picture plays at `at` seconds of this load.
    manifest: async () => { t.client().fire(Hls.Events.MANIFEST_PARSED, {}); await flush(); },
    plays: async (at = 0) => {
      const v = t.video();
      Object.assign(v, { paused: false, currentTime: at, readyState: 4 });
      v.emit('playing'); v.emit('timeupdate');
      await flush();
    },
    // A remote key (a name from KEYS, or a keyCode), through the app's own keydown handler.
    key: async (name, extra = {}) => {
      const keyCode = typeof name === 'number' ? name : KEYS[name];
      assert.ok(keyCode, `tv_harness knows no key ${name}`);
      for (const fn of document.listeners.get('keydown') || []) fn({ keyCode, key: '', repeat: false, preventDefault() {}, ...extra });
      await flush();
    },
    // Day 18: the key's release (`keyup`), as a TV sends after every press; t.key alone is a TV that sends none.
    keyup: async (name) => {
      const keyCode = typeof name === 'number' ? name : KEYS[name];
      assert.ok(keyCode, `tv_harness knows no key ${name}`);
      for (const fn of document.listeners.get('keyup') || []) fn({ keyCode, key: '', preventDefault() {} });
      await flush();
    },
    // A press and its release.
    tap: async (name) => { await t.key(name); await t.keyup(name); },
    note: () => (shown(byClass('player-note')) ? byClass('player-note').textContent : ''),
    title: () => playerEl().querySelector('h1').textContent,
    subtitle: () => byClass('sub').textContent,
    spinner: () => shown(byClass('spinner')),
    upnext: () => (shown(byClass('upnext')) ? byClass('upnext').textContent : ''),
    focused: () => H.nav.current && { text: H.nav.current.textContent, class: H.nav.current.className },
    saves: () => requests.filter((r) => r.method === 'PUT' && /^\/api\/playback\/\d+$/.test(r.path)),
    asked: (re) => requests.filter((r) => re.test(r.url)),
  };
  return t;
}

module.exports = { tv, reply, film, series, KEYS, BOOT_MARKER };
