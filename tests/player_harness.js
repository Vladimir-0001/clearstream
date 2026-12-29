// The shared web-player harness for node tests (not a test file itself; docs/SANDBOX.md "Day 4: the player
// harness"). Day-3 teams each copied a 150-line harness into their files (d2_playweb, d3_playback, d3_player_errors);
// this is that harness once, with what each copy added:
//
// - `slice(name)` / `load(ctx, ...names)`: app.js's real source slices (`openPlayer`, `pressPlay`, `fmtClock`,
//   `languages`, `trickplay`), cut by the same markers the tests used, run in a vm context;
// - `Element`: a fake DOM node and video element (listeners with `once`, `emit`, `error`, play/pause/load, focus);
// - `Hls`: a fake hls.js whose events and errors the test raises (`raise`, `fire`, `recovered`, `destroyed`);
// - a virtual clock the test moves: timers run in order of their due time (intervals too, when asked), with
//   tests/virtual_clock.js's limit, so a wait that never ends fails with its message instead of spinning;
// - the player's session asks (`/api/media/ID/hls?…`) held until the test answers them: `answer()` once,
//   `answerAll()` until nothing is pending, or `step()` (answer, then run every timer now waiting);
// - day 8: `fragment()` (hls.js's fragment loader on the virtual clock) and `timerSorter` for hand-run harnesses;
// - day 9: children and textContent tied together (`menu()`, `choose()`, `buttons()`), the page's `console`
//   (`t.logs`), `toEnd()`/`replay()`, `stepDown()` (Auto on a slow link), and hls.js's `stopLoad`/`startLoad`
//   (`client.loads`) chained to `fragment()` and `loadAhead()`;
// - day 13: player({ mediaEvents: true }), a video whose play()/pause() fire their events as a browser's do, and
//   `restarting()`/`restarted()`, a mid-film restart stopped with its new session asked and not answered;
// - day 14: `fakeNas()` and player({ nas }), a NAS that applies its own account rules (the screens share and its
//   own-session replacement, the start limit's 429, only_low refusals, VOD fragment probes with their status);
// - day 15: `t.holdFetch()`, the page's fetch held open until the test lets it go, and fakeNas's plan-stage
//   refusals, reused copies, parked sessions and DELETEs;
// - day 16: `fakePage()`, the one fake page (player()'s own: one Element, `$`, `h()`) for tests of other parts of
//   app.js, and `appConstants()` / `switchTimings()`, app.js's numbers read from its source (the switch timings with
//   app/transcode.py's WARM_KEEP_SECONDS), so no test copies them;
// - day 23: `fragment({ loader: true })`, each try through the player's own fLoader (its guard) as hls.js sends it,
//   and `status: 0`, a try the NAS never answers (a dropped link: hls.js's "HTTP Error 0").
//
//   const { player } = require('./player_harness.js');
//   const t = player({ info: { mode: 'transcode' } });
//   await t.open(); await t.answer(); await t.plays(30); await t.decodeError();
//   assert.equal(t.card()?.title, 'This copy is damaged');
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { clockLimit } = require('./virtual_clock.js');
const { pinnedDate } = require('./fixed_locale.js');

const APP_JS = path.join(__dirname, '..', 'app', 'static', 'app.js');
let cached = null;
const source = () => (cached ??= fs.readFileSync(APP_JS, 'utf8'));

// The cuts the player tests make, by name. A marker that moves fails here, naming it, not deep in a test.
const SLICES = {
  fmtClock: ['function fmtClock(', 'function sheetFor('],
  languages: ['const languageNames = ', '// ---------- home ----------'],
  trickplay: ['function trickplayTile(', 'function presentPlayer('],
  openPlayer: ['async function openPlayer(', '\n$("#reindex-library")'],
  pressPlay: ['// ---------- press play ----------', '\nfunction renderTitle('],
};

function between(from, to, text = source()) {
  const at = text.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  const end = text.indexOf(to, at);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return text.slice(at, end);
}

function slice(name) {
  assert.ok(SLICES[name], `player_harness knows no slice ${name} (one of ${Object.keys(SLICES).join(', ')})`);
  return between(...SLICES[name]);
}

// Day 32: the slices' `import("/static/…")` (a lazy module) goes to the context's `__import` when it
// has one: a vm context can't import without node's --experimental-vm-modules, which CI doesn't pass.
function load(ctx, ...names) {
  for (const name of names) vm.runInContext(ctx.__import ? slice(name).replace(/\bimport\(/g, '__import(') : slice(name), ctx);
  return ctx;
}

// Timers the player sets that the day-3 tests had no use for (a timer named here is never run).
const IGNORED = ['audioCheck', 'slowStart', 'hideResumed', 'deferredFallback', 'subtitlesAgain', 'hideChrome'];

// ----- Day 8: one timer sorter for the hand-run harnesses (docs/SANDBOX.md "Day 8: one timer sorter")
// mobile_player.cjs, d2_handoff.cjs, d2_playweb.cjs, d3_sessions.cjs and p0_start_stall.cjs collect the player's
// timers and run them by hand (`retries.shift()()`, `retries.at(-1)()`). Each had its own list of names to leave out
// and took every other timer for a playback retry, so a new, innocent timer (day 6's headingFallback, a note that
// clears itself) took a retry's place: a test ran it instead of the retry it meant, or a self-renewing one spun a
// `while (retries.length)` loop. Here a timer is a retry by what it does, whatever its name:
// - the session ask's pause before it asks again (`await new Promise((resolve) => setTimeout(resolve, pause))`);
// - a reload of the film at a point (`load(at, …)`, `resumeOrLoad(at, …)`: the backoff after a lost load, the
//   NAS's "slow down", the fragment guard's wait).
// Any other timer goes to `other` (kept, run only when a test asks), or to the list its name is given in `named`.
const RETRY_LOAD = /\b(?:resumeOrLoad|load)\(\s*(?:at|context)\b/;
function timerKind(fn) {
  const src = Function.prototype.toString.call(fn);
  if (!fn.name && /^function\s*\(\)\s*\{\s*\[native code\]\s*\}$/.test(src)) return 'retry';
  return RETRY_LOAD.test(src) ? 'retry' : 'other';
}
// `named`: { fnName: list | null } (null: never kept, never run). `withMs`: keep { fn, ms } instead of fn. `other`: the
// list for the rest (a harness that runs every waiting timer passes its retries list here, as d3_sessions does).
function timerSorter({ retries = [], named = {}, other = [], withMs = false } = {}) {
  const kept = { retry: retries, other };
  const setTimeout = (fn, ms) => {
    const list = Object.prototype.hasOwnProperty.call(named, fn.name) ? named[fn.name] : kept[timerKind(fn)];
    if (list) list.push(withMs ? { fn, ms: ms ?? 0 } : fn);
    return 0;
  };
  return { setTimeout, retries, other, kindOf: timerKind };
}
// The names the day-2/3 hand-run harnesses left out, for `named` (each never run).
const UNUSED_TIMERS = Object.fromEntries([...IGNORED, 'headingFallback'].map((n) => [n, null]));

const text = (n) => (typeof n === 'string' ? n : [...(n?.kids ?? [])].map(text).join(''));

// A fake document: `activeElement` follows focus(); document listeners are kept (keydown tests call them).
function fakeDocument() {
  const listeners = new Map();
  const document = {
    hidden: false, body: { tag: 'body' }, documentElement: { tag: 'html' }, activeElement: null,
    createElement: (tag) => new document.Element(tag),
    addEventListener: (name, fn) => listeners.set(name, [...(listeners.get(name) || []), fn]),
    removeEventListener: (name, fn) => listeners.set(name, (listeners.get(name) || []).filter((f) => f !== fn)),
  };
  return { document, listeners };
}

// Day 9: one simple selector, as the player's own code asks (`[aria-checked="true"]`, `[role]`, `.class`, `#id`, tag).
function matches(node, selector) {
  const attr = /^\[([\w-]+)(?:="([^"]*)")?\]$/.exec(selector);
  if (attr) return attr[2] === undefined ? node.getAttribute(attr[1]) !== null : String(node.getAttribute(attr[1])) === attr[2];
  if (selector.startsWith('.')) return String(node.attrs.class ?? node.className ?? '').split(/\s+/).includes(selector.slice(1));
  if (selector.startsWith('#')) return node.attrs.id === selector.slice(1);
  return node.tag === selector;
}

// Day 13 (docs/SANDBOX.md "Day 13: the harness"): `mediaEvents`, a media element whose play()/pause() fire their events
// as a browser does (HTML's play() and pause() steps), for player({ mediaEvents: true }):
// - play() on a paused element: `paused` false at once, then (as a task) `play`, and `playing` when readyState is 3 or
//   more, else `waiting`. Its promise resolves at `playing` (the element's own or a test's emit('playing'), as
//   t.plays() sends), and is rejected with an AbortError by a pause() first. play() on a playing element fires nothing.
// - pause() on a playing element: `paused` true at once, then (as a task) `timeupdate` and `pause`. pause() on a paused
//   element fires nothing (W2 of tests/d12_review_web.cjs: an el.pause() that did nothing).
// Tasks are setImmediate, so t.flush() delivers them. `dispatched` lists the events the element fired itself.
// Off (the default), play()/pause() only set `paused`: every test before day 13 fires its events by hand.
const abortError = () => Object.assign(new Error('The play() request was interrupted by a call to pause().'), { name: 'AbortError' });

// Day 17 (docs/SANDBOX.md "Day 17"): `recordClasses`, a classList that works and is recorded, for
// player({ recordClasses: true }). The element's classes are its `attrs.class` (what h() set and `matches` reads);
// `className` reads and sets the same string. add/remove/toggle(name, force)/replace/contains behave as the DOM's, and
// every change is logged in order in `log` ({ ms, el, op, name, on }: ms on the harness's clock, `on` whether the class
// is there afterwards). Off (the default), classList records nothing and contains() is false, as before day 17.
function recordedClasses(el, log, now) {
  const read = () => String(el.attrs.class ?? '').split(/\s+/).filter(Boolean);
  const write = (list) => { el.attrs.class = list.join(' '); };
  const note = (op, name, on) => log.push({ ms: now(), el, op, name, on });
  const list = {
    add(...names) { const l = read(); for (const n of names) { if (!l.includes(n)) l.push(n); note('add', n, true); } write(l); },
    remove(...names) { write(read().filter((n) => !names.includes(n))); for (const n of names) note('remove', n, false); },
    toggle(name, force) {
      const on = force === undefined ? !read().includes(name) : !!force;
      write(on ? [...new Set([...read(), name])] : read().filter((n) => n !== name));
      note('toggle', name, on);
      return on;
    },
    replace(from, to) {
      if (!read().includes(from)) return false;
      write([...new Set(read().map((n) => (n === from ? to : n)))]);
      note('replace', from, false); note('replace', to, true);
      return true;
    },
    contains: (name) => read().includes(name),
    get length() { return read().length; },
    get value() { return read().join(' '); },
    [Symbol.iterator]() { return read()[Symbol.iterator](); },
  };
  Object.defineProperty(el, 'className', { configurable: true, enumerable: true, get: () => el.attrs.class ?? '',
    set: (value) => { const was = read(); write(String(value).split(/\s+/).filter(Boolean)); const is = read();
      for (const n of was) if (!is.includes(n)) note('className', n, false);
      for (const n of is) if (!was.includes(n)) note('className', n, true); } });
  return list;
}

// Day 32: callbacks for a change of the status line's facts (the line's nodes stay while its numbers move: t.watchNote).
const factsHooks = [];

function elementClass(document, elements, { mediaEvents = false, recordClasses = false, classLog = [], now = Date.now } = {}) {
  return class Element {
    constructor(tag, attrs = {}) {
      this._kids = [];
      this.dispatched = []; this._plays = [];
      this.tag = tag; this.attrs = { ...attrs }; this.listeners = new Map();
      this.paused = true; this.currentTime = 0; this.duration = NaN; this.readyState = 0; this.error = null;
      this.seekable = this.buffered = { length: 0 };
      if (recordClasses && attrs.className !== undefined && attrs.class === undefined) this.attrs.class = String(attrs.className);
      this.classList = recordClasses ? recordedClasses(this, classLog, now)
        : { add() {}, remove() {}, toggle() {}, contains: () => false };
      this.style = { setProperty() {} };
      if (recordClasses) { const { className: _, ...rest } = attrs; delete this.attrs.className; Object.assign(this, rest); } else Object.assign(this, attrs);
      elements.push(this);
    }
    addEventListener(name, fn, options = {}) {
      if (options?.once) { const original = fn; fn = (event) => { this.removeEventListener(name, fn); original(event); }; }
      this.listeners.set(name, [...(this.listeners.get(name) || []), fn]);
    }
    removeEventListener(name, fn) { this.listeners.set(name, (this.listeners.get(name) || []).filter((f) => f !== fn)); }
    dispatchEvent(event) { this.emit(event.type); return true; } // day 48: the player's own `ended` (endWatch)
    emit(name, event = {}) {
      if (name === 'playing' && this._plays.length) for (const p of this._plays.splice(0)) p.resolve();
      for (const fn of [...(this.listeners.get(name) || [])]) fn({ target: this, preventDefault() { this.prevented = true; }, ...event });
    }
    // Day 13: an event the element fires itself, as a task (mediaEvents).
    queue(name) { this.dispatched.push(name); setImmediate(() => this.emit(name)); }
    setAttribute(name, value) { this.attrs[name] = value; }
    getAttribute(name) { return this.attrs[name] ?? null; }
    // The desk's BLOCKER on #366 (menuItems picks by tag): a list of simple selectors, each maybe a tag with one more
    // (`button,a[href]`).
    matches(list) {
      return list.split(',').some((s) => {
        const [, tag, rest] = /^(\w*)(.*)$/.exec(s.trim());
        return (!tag || this.tag === tag) && (!rest || matches(this, rest));
      });
    }
    removeAttribute(name) { delete this.attrs[name]; }
    set src(value) { this.attrs.src = value; }
    get src() { return this.attrs.src || ''; }
    // Day 9 (docs/SANDBOX.md "Day 9: the harness"): children and text are one thing, as in the DOM. `kids` is what
    // `h()`, `append`, `appendChild` and `replaceChildren` put in (null, undefined and false dropped, as app.js's h()
    // does; numbers as text); `textContent` reads them and replaces them; `children` are the elements among them.
    // So the menu's checked state (markChoice walks `menu.children`) and a button's label (`label.textContent = …`)
    // are what the test reads back. `shown` (the last replaceChildren) and `appended` stay for the older tests.
    get kids() { return this._kids; }
    set kids(list) {
      this._kids = [...(list ?? [])].flat().filter((k) => k !== null && k !== undefined && k !== false)
        .map((k) => (typeof k === 'number' ? String(k) : k));
    }
    get textContent() { return this._kids.map(text).join(''); }
    set textContent(value) { this.kids = value === null || value === undefined || value === '' ? [] : [String(value)]
      if ((this.attrs.class ?? this.className) === 'player-facts') for (const fn of factsHooks) fn(); } // day 32: the status's facts moved
    get children() { return this._kids.filter((k) => k instanceof Element); }
    get childElementCount() { return this.children.length; }
    get firstElementChild() { return this.children[0] ?? null; }
    get lastElementChild() { return this.children.at(-1) ?? null; }
    replaceChildren(...kids) { this.shown = kids; this.kids = kids; }
    get lastChild() { return this.kids.at(-1); }
    append(...kids) { this.appended = [...(this.appended || []), ...kids]; this.kids = [...this._kids, ...kids]; }
    appendChild(kid) { this.kids = [...this._kids, kid]; return kid; }
    remove() { this.removed = true; } // bug 234: a closed sheet (no parent link: d32 JSON-encodes elements)
    contains(node) { return node === this || (this.focusables || []).includes(node); }
    closest() { return null; }
    getClientRects() { return [{}]; }
    // The first element under this one that matches one simple selector (depth first), or null.
    querySelector(selector) {
      for (const kid of this.children) {
        if (matches(kid, selector)) return kid;
        const deeper = kid.querySelector(selector);
        if (deeper) return deeper;
      }
      return null;
    }
    querySelectorAll() { return this.focusables || []; }
    showModal() { this.open = true; }
    close() { this.open = false; }
    canPlayType(type) { return /mpegurl|avc1/.test(type) ? 'probably' : ''; } // day 26: H.264, as every family browser
    play() {
      if (!mediaEvents) { this.paused = false; return Promise.resolve(); }
      const promise = new Promise((resolve, reject) => this._plays.push({ resolve, reject }));
      if (this.paused) {
        this.paused = false;
        this.queue('play');
        this.queue(this.readyState >= 3 ? 'playing' : 'waiting');
      } else if (this.readyState >= 3) {
        setImmediate(() => { for (const p of this._plays.splice(0)) p.resolve(); });
      }
      return promise;
    }
    pause() {
      if (!mediaEvents) { this.paused = true; return; }
      if (this.paused) return; // nothing fires
      this.paused = true;
      this.queue('timeupdate');
      this.queue('pause');
      const pending = this._plays.splice(0);
      if (pending.length) setImmediate(() => { for (const p of pending) p.reject(abortError()); });
    }
    load() { this.currentTime = 0; this.error = null; }
    focus() { document.activeElement = this; }
  };
}

// A fake hls.js. Every instance is kept in `clients`; the test raises its events.
function hlsClass(clients) {
  class Hls {
    constructor(config) {
      this.config = config; this.handlers = new Map(); this.destroyed = false; clients.push(this);
      // Day 9: hls.js's loading switch, as the player drives it. `stops`/`starts` count the calls, `startAt` keeps
      // each startLoad's position; `fragments` are t.fragment()'s handles for this client (a stop cancels the one on
      // its way, and none loads until startLoad: hls.js asks for nothing while stopped).
      this.loads = { stops: 0, starts: 0, stopped: false, startAt: [] };
      this.fragments = [];
      this.bufferingEnabled = true;
    }
    static isSupported() { return true; }
    on(name, fn) { this.handlers.set(name, [...(this.handlers.get(name) || []), fn]); }
    fire(name, data) { for (const fn of this.handlers.get(name) || []) fn(name, data); }
    raise(data) { this.fire(Hls.Events.ERROR, data); }
    loadSource(url) { this.source = url; } attachMedia() {}
    stopLoad() {
      this.loads.stops += 1; this.loads.stopped = true;
      for (const f of this.fragments) if (f.state === 'loading') f.cancel();
    }
    startLoad(at = -1) { this.loads.starts += 1; this.loads.stopped = false; this.loads.startAt.push(at); }
    recoverMediaError() { this.recovered = (this.recovered ?? 0) + 1; }
    // Day 25: hls.js 1.6's buffering switch, which its buffer controller calls on ManagedMediaSource's `endstreaming`
    // and `startstreaming` (a test calls them as it does); `bufferingEnabled` as hls.js reports it.
    pauseBuffering() { this.bufferingEnabled = false; }
    resumeBuffering() { this.bufferingEnabled = true; }
    destroy() { this.destroyed = true; }
  }
  // FRAG_LOADING (day 8): the player marks the fragment on its way (p.inFlight); only `fragment()` below fires it.
  Hls.Events = { ERROR: 'hlsError', FRAG_LOADED: 'hlsFragLoaded', FRAG_LOADING: 'hlsFragLoading' };
  Hls.ErrorTypes = { NETWORK_ERROR: 'networkError', MEDIA_ERROR: 'mediaError', OTHER_ERROR: 'otherError' };
  // hls.js's own loader under the player's fLoader: a request made through it starts fragment()'s try (day 23).
  Hls.DefaultConfig = { loader: class HarnessLoader {
    load(context, config, callbacks) { context.harnessTry?.(callbacks); }
    abort() {} destroy() {}
  } };
  return Hls;
}

// ----- Day 8: fragments as hls.js loads them (docs/SANDBOX.md "Day 8: fragments as hls.js loads them")
// Teams hand-built `frag.stats` objects to test the slow-link and arriving rules (d7_followup, d7_review_client). This
// is hls.js 1.6's own sequence, on the harness's virtual clock, so a test says how the link behaves instead:
//   FRAG_LOADING at once, with fresh stats ({ loaded: 0, loading: { start, first: 0, end: 0 } });
//   the answer's headers after `headersMs` (`loading.first`; hls.js has no separate first-byte time);
//   then the body at `kbps` (`stats.loaded` grows every `tickMs`), until `bytes`, or until `stallAt` bytes, where it
//   stops (a link that died mid-body); done: `loading.end`, `loaded = total = bytes`, FRAG_LOADED.
// Its timeouts, from fragLoadPolicy (the player's hls.js config, else hls.js 1.6.13's defaults below): no headers
// within maxTimeToFirstByteMs, or not done within maxLoadTimeMs of the request: a non-fatal ERROR (networkError,
// fragLoadTimeOut), and after the timeout retry's delay a new attempt, a new FRAG_LOADING with new stats (the player
// reads a new stats object as a new attempt). After maxNumRetry of them, the same ERROR, fatal.
// `status`: an HTTP error instead (fragLoadError after `headersMs`, the error retry's delays and count); 0: no answer.
// `loader` (day 23): each try through the player's fLoader, whose waits and callbacks then count, as in hls.js.
// `growing` (day 23, default true): the playlist still grows, so a no-answer try hls.js won't retry is skipped ('gap').
const PERF_ORIGIN = 100000; // ms: the harness's performance.now() at the start
const HLS_FRAG_POLICY = { // hls.js 1.6.13 (app/static/vendor/hls.light.min.js) fragLoadPolicy.default
  maxTimeToFirstByteMs: 10000, maxLoadTimeMs: 120000,
  timeoutRetry: { maxNumRetry: 4, retryDelayMs: 0, maxRetryDelayMs: 0 },
  errorRetry: { maxNumRetry: 6, retryDelayMs: 1000, maxRetryDelayMs: 8000 },
};
// hls.js's retry delay: retryDelayMs doubled per retry already made (its default exponential backoff), capped;
// `backoff: 'linear'` keeps it flat (hls.js 1.6.13's getRetryDelay).
const retryDelay = (retry, n) => Math.min(retry.retryDelayMs * (retry.backoff === 'linear' ? 1 : 2 ** n), retry.maxRetryDelayMs || Infinity);

function fragmentLoad(t, schedule, now, opts = {}) {
  const { start = 0, duration = 6, bytes = 1_500_000, headersMs = 100, kbps = 8000, stallAt = null, tickMs = 250,
    status = null, sn = Math.round(start / (duration || 1)), policy = null, loader = false, growing = true } = opts;
  const client = t.client();
  assert.ok(client, 'fragment(): no hls.js instance yet (open and answer first)');
  const rules = { ...HLS_FRAG_POLICY, ...(client.config?.fragLoadPolicy?.default ?? {}), ...(policy ?? {}) };
  const frag = { start, duration, sn, stats: null };
  const handle = { frag, attempts: 0, timeouts: 0, errors: 0, state: 'loading', cancel() { handle.state = 'cancelled'; } };
  client.fragments?.push(handle);
  // Day 9: a client that was told to stop loading (stopLoad, not started again) asks for nothing.
  if (client.loads?.stopped) { handle.state = 'stopped'; return handle; }
  const live = (stats) => handle.state === 'loading' && frag.stats === stats && !client.destroyed;
  const fail = (details, retry, count, code) => {
    const fatal = count > retry.maxNumRetry, response = code === undefined || code === null ? undefined : { code, text: '' };
    // Day 23, hls.js 1.6.13 (shouldRetry, onFragmentOrKeyLoadError): no answer (HTTP 0) is retried only while
    // navigator.onLine is false or the policy's shouldRetry says so; else, on a growing playlist, the fragment is skipped.
    const would = count - 1 < retry.maxNumRetry && t.ctx?.navigator?.onLine === false;
    if (!fatal && code === 0 && growing && !(retry.shouldRetry ? retry.shouldRetry(retry, count - 1, false, response, would) : would)) {
      client.fire(t.Hls.Events.ERROR, { type: t.Hls.ErrorTypes.NETWORK_ERROR, details, fatal: false, frag, response, error: new Error(details) });
      handle.state = 'gap';
      return;
    }
    client.fire(t.Hls.Events.ERROR, { type: t.Hls.ErrorTypes.NETWORK_ERROR, details, fatal, frag,
      response, error: new Error(details) });
    if (fatal) { handle.state = 'failed'; return; }
    schedule(function hlsFragmentRetry() { if (handle.state === 'loading' && !client.destroyed) attempt(); }, retryDelay(retry, count - 1));
  };
  const attempt = () => {
    handle.attempts += 1;
    let asked = now();
    const stats = { loaded: 0, total: 0, retry: handle.attempts - 1, loading: { start: asked, first: 0, end: 0 } };
    frag.stats = stats;
    client.fire(t.Hls.Events.FRAG_LOADING, { frag });
    let bodyFrom = null, context = null, sent = null; // sent: the callbacks the player's fLoader gave its base (`loader`)
    const hlsError = () => { handle.errors += 1; fail('fragLoadError', rules.errorRetry, handle.errors, status); };
    const hlsTimeout = () => { handle.timeouts += 1; fail('fragLoadTimeOut', rules.timeoutRetry, handle.timeouts); };
    const timedOut = () => { stats.aborted = true; return sent ? sent.onTimeout(stats, context, null) : hlsTimeout(); };
    const tick = function hlsFragmentProgress() {
      if (!live(stats)) return;
      const at = now() - asked;
      if (!stats.loading.first && at >= headersMs) {
        if (status !== null) return sent ? sent.onError({ code: status, text: '' }, context, null, stats) : hlsError();
        stats.loading.first = asked + headersMs;
        bodyFrom = stats.loading.first;
        stats.total = bytes;
      }
      if (!stats.loading.first && at >= rules.maxTimeToFirstByteMs) return timedOut();
      if (bodyFrom !== null) {
        const got = Math.min(bytes, Math.floor(((now() - bodyFrom) * kbps) / 8));
        stats.loaded = stallAt === null ? got : Math.min(got, stallAt);
        if (stats.loaded >= bytes) {
          stats.loading.end = now();
          stats.loaded = stats.total = bytes;
          handle.state = 'loaded';
          client.fire(t.Hls.Events.FRAG_LOADED, { frag });
          return;
        }
      }
      if (at >= rules.maxLoadTimeMs) return timedOut();
      // The next look: a tick, the headers, or a deadline, whichever comes first (each lands on its exact time).
      const first = stats.loading.first ? Infinity : Math.min(headersMs, rules.maxTimeToFirstByteMs) - at;
      schedule(tick, Math.max(1, Math.min(tickMs, first, rules.maxLoadTimeMs - at)));
    };
    const go = () => { asked = stats.loading.start = now(); schedule(tick, Math.max(0, Math.min(tickMs, headersMs))); };
    if (!loader) return go();
    // Day 23: as hls.js sends it, one loader per try; the try leaves when the player's loader passes it on to its base.
    assert.ok(client.config?.fLoader, 'fragment({ loader: true }): the player gave hls.js no fLoader');
    context = { url: `${String(client.source ?? '').replace(/[^/]*$/, '')}seg${String(sn).padStart(5, '0')}.m4s`, frag,
      harnessTry: (callbacks) => { if (live(stats)) { sent = callbacks; go(); } } };
    new client.config.fLoader(client.config).load(context, {}, { onSuccess() {}, onProgress() {}, onError: hlsError, onTimeout: hlsTimeout });
  };
  attempt();
  return handle;
}

// The real openPlayer with everything around it faked. Options:
//   info        playback-info fields over the default (a 1:34:17 remux with AAC 5.1, convertible, not downloading)
//   position    the saved point (seconds); `saved`: the whole /api/playback/1 answer instead
//   playlist    (url) => {ok, status, headers?}: answers every fetch (the playlist checks and /stats)
//   session     (request, index) => the session answer (default: s<index>, its playlist, start from the ask)
//   watchdog    run the stall watchdog's interval; `intervals: (fn, ms) => bool` to pick intervals yourself
//   choose      the chooser openPlayer gets (a damaged copy's card offers "Choose another version")
//   apple       Safari's own HLS player (no hls.js)
//   item        the media item opened (default { id: 1, title: 'Sandbox Broken Film', kind: 'video', mtime: 1 })
//   ignore      timer names never run (default IGNORED)
//   limit       the virtual clock's limit in seconds (tests/virtual_clock.js; 3600)
//   context     more names for the vm context (a fake of your own wins over the harness's)
//   mediaEvents day 13: play()/pause() fire play/playing|waiting and timeupdate/pause as a browser does (see
//               elementClass); off by default, as every older test fires them by hand
//   recordClasses day 17: classList works and records (t.classLog, t.classesOf(el); see recordedClasses), so a test
//               can assert is-paused/is-loading; off by default (classList records nothing, contains() is false)
//   nas         day 14: a fakeNas() answering the session asks and the page's fetch (t.nas, t.calls; see fakeNas)
function player(options = {}) {
  const {
    info: infoOverride = {}, position = 0, saved = null, playlist = () => ({ ok: true, status: 200 }), session = null,
    watchdog = false, intervals = null, choose = null, apple = false, ignore = IGNORED, limit = 3600, context = {},
    item = { id: 1, title: 'Sandbox Broken Film', kind: 'video', mtime: 1 }, console: pageConsole = null,
    mediaEvents = false, nas = null, recordClasses = false, imports = null,
  } = options;
  // Day 9: the page's console. A vm context has none, so a console.warn in app.js threw a ReferenceError that the
  // player's own catch swallowed. Kept in `t.logs` ({ level, args }), silent; `console: console` prints it instead.
  const logs = [];
  const quietConsole = Object.fromEntries(['log', 'info', 'warn', 'error', 'debug'].map((level) => [level, (...args) => { logs.push({ level, args }); }]));
  const requests = [], clients = [], timers = [], fetched = [];
  const START = 1_700_000_000_000;
  let clock = START, nextId = 1, firstDue = null;
  const later = clockLimit(limit);
  const { document, listeners: docListeners, Element, elements, $, h, classLog } = fakePage({ mediaEvents, recordClasses, now: () => clock - START });
  const Hls = hlsClass(clients);
  const window = { MediaMetadata: class {}, Hls, addEventListener() {}, removeEventListener() {} };
  const storage = new Map();
  const info = { mode: 'remux', duration: 5657.12, audio: [{ codec: 'aac', channels: 6 }], convertible: true, downloading: null, ...infoOverride };
  const hlsAsk = `/api/media/${item.id}/hls?`;
  const api = (url, opts = {}) => {
    // Day 27 review (M1): the player's ask carries `?play=1` (and `hevc=true` where it applies): its path decides.
    if (url.split('?')[0].endsWith('/playback-info')) return Promise.resolve(info);
    if (url === `/api/playback/${item.id}`) {
      return Promise.resolve(opts.method === 'PUT' ? null
        : saved ?? { position, duration: info.duration, updated_at: 0, server_time: clock / 1000 });
    }
    if (url.startsWith(hlsAsk)) {
      // Day 19 review fix (player): an abort of the ask's `signal` rejects it with an AbortError, as app.js's api() does,
      // and an answer after the abort is never handed over (api() throws AbortError for a body read after it too).
      const signal = opts.signal, aborted = () => Object.assign(new Error('The operation was aborted.'), { name: 'AbortError' });
      if (signal?.aborted) return Promise.reject(aborted());
      return new Promise((resolve, reject) => {
        signal?.addEventListener?.('abort', () => reject(aborted()), { once: true });
        requests.push({ path: url, resolve: (v) => (signal?.aborted ? reject(aborted()) : resolve(v)), reject });
      });
    }
    // Day 15: with `nas`, a session's DELETE (the player ends it) and POST …/park (the page left) reach the NAS.
    const own = nas && /^\/api\/media\/hls\/([^/?]+)(\/park)?$/.exec(url);
    if (own && ((opts.method === 'DELETE' && !own[2]) || (opts.method === 'POST' && own[2]))) nas.end(own[1], own[2] ? 'park' : 'delete');
    return Promise.resolve(null);
  };
  class FakeDate extends pinnedDate(Date) { // day 30: dates and clock times as CI formats them (fixed_locale.js)
    constructor(...args) { super(...(args.length ? args : [clock])); }
    static now() { return clock; }
  }
  const schedule = (fn, ms, every = 0) => { const id = nextId++; timers.push({ id, fn, due: clock + (ms ?? 0), every }); return id; };
  const cancel = (id) => { const at = timers.findIndex((x) => x.id === id); if (at >= 0) timers.splice(at, 1); };
  const keepInterval = intervals ?? ((fn) => watchdog && fn.toString().includes('stuckSince'));
  const ctx = vm.createContext({
    state: { player: null, username: 'viewer' }, $, api, document, window, Date: FakeDate, AbortController,
    localStorage: { getItem: (k) => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, v), removeItem: (k) => storage.delete(k) },
    h,
    navigator: apple ? { vendor: 'Apple Computer, Inc.', userAgent: 'iPhone Safari' } : { vendor: 'Google Inc.', userAgent: 'Chrome test' },
    Image: class { addEventListener() {} },
    Event: class { constructor(type) { this.type = type; } },
    icon: () => new Element('svg'), toast() {}, stopCardPreview() {}, presentPlayer: (dialog) => dialog.showModal(), autoPip: () => false, autoPipOffered: () => false, takeWarmStart: () => null,
    greedyWanted: () => false, greedyPref: (key, fallback) => storage.get(key) ?? fallback, greedyPrefSet: (key, value) => storage.set(key, value),
    greedyKeys: { worked: 'w', failures: 'f', failed: 'x', noAltSource: 'n' },
    ensureHls: () => Promise.resolve(Hls), greedyFeed: () => ({}), greedyName: () => 'n', greedyLoader: () => class {},
    handoffLoader: () => class {}, GREEDY_BUFFER: {}, GREEDY_DEEP_BUFFER: {}, greedyForget() {}, canSaveFiles: () => true,
    setInterval: (fn, ms) => (keepInterval(fn, ms) ? schedule(fn, ms, ms) : 0), clearInterval: cancel,
    setTimeout: (fn, ms) => (ignore.includes(fn.name) ? 0 : schedule(fn, ms)), clearTimeout: cancel,
    fetch: async (url) => { fetched.push(url); const r = playlist(url); return { ...r, headers: { get: (k) => r.headers?.[k.toLowerCase()] ?? null }, text: async () => '#EXTM3U\n' }; },
    // Day 8: the page's performance clock (hls.js's stats timebase), on the virtual clock; well past 0, which the
    // player reads as "not yet" (a context of your own wins, as d7_followup's does).
    performance: { now: () => PERF_ORIGIN + (clock - START) },
    console: pageConsole ?? quietConsole,
    ...context,
  });
  ctx.showOverlay ??= () => {};
  ctx.rightsRemembered ??= () => false; // day 29: a device that hasn't answered the rights question (autoplay's Get & play)
  // Day 32: `imports`, the lazy modules the player imports, by path (load's `__import`); an unknown path fails as a
  // module that didn't load does.
  if (imports) ctx.__import = (spec) => (imports[spec] ? Promise.resolve(imports[spec]) : Promise.reject(new Error(`no module ${spec}`)));
  load(ctx, 'fmtClock', 'languages', 'trickplay', 'openPlayer');
  const flush = async () => { for (let i = 0; i < 6; i++) await new Promise(setImmediate); };
  const alert = () => elements.find((e) => e.attrs?.role === 'alert');
  const video = () => elements.find((e) => e.tag === 'video' && e.attrs.preload === 'auto');
  const startOf = (r) => +/start=([\d.]+)/.exec(r.path)[1];
  // Day 14: with `nas` (fakeNas), the NAS answers the asks (a `session` of your own still wins).
  const answerOf = session ?? (nas ? (r, i) => nas.answer(r, i, t)
    : (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: startOf(r), timeline: 'event' }));
  // Run one due timer through the clock limit (a wait that never ends stops here, with virtual_clock.js's message).
  const fire = async (timer) => {
    firstDue ??= timer.due;
    later(timer.fn, clock);
    await flush();
  };
  const tripped = () => clock - (firstDue ?? clock) > limit * 1000;
  const CALM = /^(Slow connection — it’ll keep going in a moment\.|Lost the connection — it’ll pick up where you were\.|Your library is slow to answer — it’ll keep going\.|Your library isn’t answering right now — trying again\.|Taking a while — it’ll keep going in a moment\.|Still getting it ready…|You seem to be offline — it’ll start when you’re back\.) ?/;
  const noteParts = () => {
    const shown = $('#player-note').shown ?? [], cls = (k) => k?.attrs?.class ?? k?.className ?? '';
    const facts = shown.find((k) => cls(k) === 'player-facts'), note = $('#player-note');
    const quiet = String(note.attrs?.class ?? note.className ?? '').split(/\s+/).includes('is-quiet');
    return { sentence: shown.filter((k) => k !== facts).map(text).join(''), more: facts ? text(facts) : '', quiet, factsHidden: !facts || !!facts.hidden };
  };
  const t = {
    ctx, requests, clients, timers, alert, video, docListeners, fetched, flush, document, Element, Hls, mediaEvents,
    // Day 17, recordClasses: every class change in order ({ ms, el, op, name, on }), and an element's classes now.
    classLog, classesOf: (el) => String(el?.attrs?.class ?? '').split(/\s+/).filter(Boolean),
    resumed: () => elements.find((e) => /^Resumed at/.test(e.textContent ?? ''))?.textContent,
    dialog: () => $('#player-dialog'), $, elements, storage, info,
    elapsed: () => clock - START,
    now: () => clock,
    client: () => clients.at(-1),
    // Day 32: a note is a calm sentence with its facts in a hidden node (Playback stats' "Waiting"; docs/CALM.md); `note()` is what the
    // tests have always read: the facts
    // (the numbers, the cause), then whatever the visible line says beyond its calm sentence ("Building up…", "Pause to let it load
    // ahead."); `say()` the visible line, `all()` everything, `noteParts()` the pieces.
    note: () => { const { more, sentence } = noteParts(); return more ? [more, sentence.replace(CALM, '')].filter(Boolean).join(' ') : sentence; },
    all: () => { const { more, sentence } = noteParts(); return more ? `${sentence} ${more}` : sentence; },
    say: () => noteParts().sentence,
    // Calm status (docs/CALM.md): `quiet()` = the line is visually hidden (still announced); `word()` = the word under the spinner.
    quiet: () => noteParts().quiet,
    word: () => elements.find((e) => (e.attrs?.class ?? '') === 'player-word' && !e.removed)?.textContent ?? '',
    // `fn` runs at every write of the status line: a new set of nodes, or its sentence and facts moving under the same ones.
    watchNote: (fn) => { factsHooks.push(fn); const n = $('#player-note'), base = n.replaceChildren.bind(n); n.replaceChildren = (...k) => { base(...k); fn(); }; },
    noteParts,
    card: () => alert() && { title: text(alert().kids.find((k) => k.tag === 'h3')), text: text(alert().kids.find((k) => k.tag === 'p')),
      buttons: alert().kids.find((k) => k.attrs?.class === 'player-error-actions').kids.filter(Boolean).map(text) },
    text,
    start: startOf,
    pending: () => requests.filter((r) => !r.answered),
    open: async (opts = {}) => { ctx.openPlayer(item, null, null, { choose, ...opts }); await flush(); },
    // Answer every session asked for so far (hls.js is then made for it). Returns how many were answered.
    answer: async () => {
      let n = 0;
      for (const r of requests) {
        if (r.answered) continue;
        r.answered = true; n += 1;
        const i = requests.indexOf(r), got = answerOf(r, i);
        if (got instanceof Error) r.reject(got); else r.resolve(got);
      }
      await flush();
      return n;
    },
    // Keep answering, and running timers already due, until nothing is pending (a session answered can ask for the
    // next one at once). Returns how many sessions were answered in all.
    answerAll: async (rounds = 50) => {
      let total = 0;
      for (let i = 0; i < rounds; i++) {
        const answered = await t.answer();
        timers.sort((a, b) => a.due - b.due || a.id - b.id);
        const due = timers.filter((x) => x.due <= clock);
        for (const x of due) { cancel(x.id); if (x.every) timers.push({ ...x, due: clock + x.every }); await fire(x); }
        total += answered;
        if (!answered && !due.length) return total;
      }
      assert.fail(`answerAll: still asking after ${rounds} rounds (${requests.length} sessions): a loop that never settles`);
    },
    // Move the clock `ms` on, running every timer that falls due on the way, in order (sessions asked for meanwhile
    // are answered unless `answer` is false).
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
    // #352: the page slept `ms` (iOS stops a hidden page's JS): the clock jumps with nothing run on the way, then every
    // timer that fell due meanwhile runs once, late, in order (an interval once, then on its beat from the wake).
    sleep: async (ms) => {
      clock += ms;
      await t.advance(0, { answer: false });
    },
    // The day-2 step (d2_playweb, d3_playback): answer every session asked for, then run every timer now waiting at
    // once, moving the clock by the longest of their waits (at least a second: a playlist ask takes time too).
    // Returns how many timers ran.
    step: async () => {
      await t.answer();
      const now = timers.splice(0).filter((x) => !x.every);
      const longest = Math.max(1000, ...now.map((x) => x.due - clock));
      for (const x of now) await fire(x);
      clock += longest;
      await flush();
      return now.length;
    },
    // The picture plays (the element's `playing`), at `at` seconds of this load's timeline.
    plays: async (at = 0) => {
      const v = video();
      v.paused = false;
      v.currentTime = at;
      v.emit('playing');
      v.emit('timeupdate');
      await flush();
    },
    // Day-6 review: the element plays on from its buffer (HAVE_ENOUGH_DATA) and never stopped, so it fires no
    // `playing`: only time moves (`at`, this load's timeline). `paused`: it sits paused with the picture ready instead.
    keepsPlaying: async (at, { paused = false } = {}) => {
      const v = video();
      v.readyState = 4;
      v.paused = paused;
      if (at !== undefined) v.currentTime = at;
      if (!paused) v.emit('timeupdate');
      await flush();
    },
    // hls.js delivered a fragment of this load (FRAG_LOADED), from `start` for `duration` seconds of its timeline.
    fragLoaded: async (start = 0, duration = 6) => {
      t.client().fire(Hls.Events.FRAG_LOADED, { frag: { start, duration, stats: { loaded: 1000, loading: { start: 0, end: 100 } } } });
      await flush();
    },
    // Day 8: a fragment as hls.js loads it, on the virtual clock (docs/SANDBOX.md "Day 8: fragments as hls.js loads
    // them"). See `fragmentLoad` below for the options; returns its handle ({ frag, attempts, state, cancel() }).
    fragment: (opts = {}) => fragmentLoad(t, schedule, () => ctx.performance.now(), opts),
    // The decoder gives up on what it was given: MEDIA_ERR_DECODE, as Chrome reported for the damaged film.
    decodeError: async () => {
      const v = video();
      v.error = { code: 3, message: 'PIPELINE_ERROR_DECODE' };
      v.paused = true;
      v.emit('error');
      await flush();
    },
    // ----- Day 9 (docs/SANDBOX.md "Day 9: the harness")
    logs,
    // A control's label: its aria-label, else its text (a span's `textContent = …` included).
    labelOf: (node) => node?.getAttribute?.('aria-label') ?? text(node),
    // The player's buttons that are not hidden, by label (as play.py's `buttons` step reads the real page).
    buttons: () => elements.filter((e) => e.tag === 'button' && !e.hidden).map((e) => t.labelOf(e)),
    // A menu by its aria-label ('Quality', 'Audio track', 'Playback speed'): open or not, its items and which is
    // checked (aria-checked, as markChoice sets it), or null.
    menu: (name) => {
      const m = elements.find((e) => e.attrs?.role === 'menu' && e.attrs['aria-label'] === name);
      return m ? { open: !m.hidden, element: m,
        items: m.children.map((c) => ({ label: c.textContent, checked: c.getAttribute('aria-checked') === 'true' })) } : null;
    },
    // A viewer opens a menu with its button and clicks the item labelled `label`. Returns the menu afterwards.
    choose: async (name, label) => {
      const m = t.menu(name);
      assert.ok(m, `choose(): no "${name}" menu`);
      const btn = elements.find((e) => e.tag === 'button' && e.attrs?.['aria-haspopup'] === 'menu'
        && String(e.attrs['aria-label'] ?? '').startsWith(name));
      assert.ok(btn && !btn.hidden, `choose(): no "${name}" button shown (shown: ${t.buttons().join(' · ')})`);
      btn.emit('click', { detail: 1 });
      await flush();
      const item = m.element.children.find((c) => c.textContent === label);
      assert.ok(item, `choose(): "${name}" has no "${label}" (it has ${m.items.map((i) => i.label).join(', ')})`);
      item.emit('click', { detail: 1 });
      await flush();
      return t.menu(name);
    },
    // The picture waits at `at` (this load's timeline) with nothing buffered past it.
    waits: async (at) => {
      const v = video();
      v.currentTime = at;
      v.readyState = 2;
      v.buffered = { length: 1, start: () => 0, end: () => at };
      v.emit('timeupdate');
      v.emit('waiting');
      await flush();
    },
    // hls.js loads `duration`-second fragments from `from`, one after another while it isn't stopped (stopLoad, until
    // startLoad), for `seconds`, over a link of `kbps`; each one that lands extends the element's buffer. Returns where
    // the buffer reached (tests/d8_followup.cjs's `link`, on the client's own stopLoad/startLoad).
    loadAhead: async (from, seconds, { kbps = 400, duration = 2, bytes = 550_000, headersMs = 200 } = {}) => {
      const v = video(), end = clock + seconds * 1000;
      let to = from, current = null;
      const landed = () => { if (current?.state === 'loaded') { to += duration; v.buffered = { length: 1, start: () => 0, end: () => to }; current = null; } };
      while (clock < end) {
        landed();
        if (!t.client().loads.stopped && (!current || current.state !== 'loading')) {
          current = t.fragment({ start: to, duration, bytes, headersMs, kbps });
        }
        await t.advance(250);
      }
      landed();
      return to;
    },
    // Auto's step down on a slow link (docs/IOS-PLAYBACK.md "Day 8"): from `from`, hls.js fetches `duration`-second
    // fragments at `kbps` while the picture waits for each, and between them the picture plays what landed, until the
    // player asks the NAS for its lower quality (a session ask with quality=low) or `within` ms pass. That ask is left
    // unanswered for the test. Needs player({ watchdog: true }): Auto steps down from the stall watchdog.
    // Returns { request (or null), at (where the picture waits), seconds, fragments }.
    stepDown: async ({ kbps = 350, from = 0, duration = 2, bytes = 550_000, within = 300_000 } = {}) => {
      assert.ok(timers.some((x) => x.every), 'stepDown(): needs player({ watchdog: true }) (the stall watchdog steps down)');
      const asked = requests.length, began = clock;
      const lowAsk = () => requests.slice(asked).find((r) => /[?&]quality=low(&|$)/.test(r.path)) ?? null;
      const open = () => !lowAsk() && clock - began < within;
      let at = from, fragments = 0;
      while (open()) {
        const f = t.fragment({ start: at, duration, bytes, kbps, headersMs: 200 });
        fragments += 1;
        await t.waits(at);
        while (f.state === 'loading' && open()) await t.advance(1000, { answer: false });
        if (!open() || f.state !== 'loaded') break;
        const v = video();
        v.buffered = { length: 1, start: () => 0, end: () => at + duration };
        await t.plays(at + 0.1);
        for (let s = 1; s < duration && open(); s++) { v.currentTime = at + s; await t.advance(1000, { answer: false }); }
        at += duration;
      }
      return { request: lowAsk(), at, seconds: (clock - began) / 1000, fragments };
    },
    // Day 16, player 3: a link slower (or faster) than the film, as the sandbox shows it (tests/d16_player.cjs's
    // `streams`, shared). hls.js loads `duration`-second fragments back to back over `kbps` while it isn't stopped
    // (stopLoad) and less than `buffer` s is ahead; each one that lands extends the element's buffer (and fires
    // `canplay` on a paused element that had too little). The element plays what is buffered while it isn't paused, in
    // `step` ms ticks, and waits (`waiting`) when it runs out. A paused element stands still: the player's own waits
    // (the refill wait, the slow hold) pause it, and older models that played a paused element hid what those waits did.
    // `ahead`: s buffered at the start. `until(t)`: stop early. `dieAt`: the link stops at that second. `onTick(t)`.
    // Returns { stops, plays (s each: a stop is the picture not moving for any reason), notes (the status line as it
    // changed), labels (the play button's), played (s of film), seconds }.
    // `holeEvery`: every Nth fragment lands `hole` s after the one before (a hole the element can't play across, as
    // Chrome showed at 700 kbit/s in the day-16 sandbox); a jump the player makes (currentTime set) is taken, with
    // `seeking`/`seeked`. `stickEvery`: every Nth fragment that lands while the element waits, it stays frozen with the
    // data buffered until the player nudges it (Chrome in the same sandbox run, from 0.03 s past the buffer's end).
    slowLink: async ({ kbps, bytes, seconds, ahead = 0, duration = 2, buffer = 30, step = 250, until = () => false, dieAt = null, onTick = null,
      holeEvery = 0, hole = 0.04, stickEvery = 0 }) => {
      const v = video(), began = clock, end = began + seconds * 1000;
      const button = () => elements.find((e) => e.tag === 'button' && /player-touch-hide/.test(e.attrs.class ?? ''));
      let to = (v.currentTime || 0) + ahead, at = v.currentTime || 0, current = null, stopped = null, moving = clock, held = false, landed = 0, stuck = false, waits = 0;
      const from = at, stops = [], plays = [], notes = [], labels = new Set(), ranges = [[0, to]];
      const show = () => { v.buffered = { length: ranges.length, start: (i) => ranges[i][0], end: (i) => ranges[i][1] }; };
      const reach = () => ranges.find(([a, b]) => a <= at + 0.001 && at < b + 0.001)?.[1] ?? at;
      show();
      while (clock < end && !until(t)) {
        const dead = dieAt !== null && clock - began >= dieAt * 1000;
        const ask = (extra = {}) => t.fragment({ start: to, duration, bytes, kbps, headersMs: 200, ...(dead ? { stallAt: 0 } : {}), ...extra });
        if (Math.abs(v.currentTime - at) > 0.001) { at = v.currentTime; stuck = false; v.emit('seeking'); v.emit('seeked'); } // the player's jump
        if (current?.state === 'loaded') {
          landed += 1;
          if (holeEvery && landed % holeEvery === 0) ranges.push([to + hole, to + hole + duration]);
          else ranges.at(-1)[1] += duration;
          to = ranges.at(-1)[1]; show(); current = null;
          if (stopped !== null && !v.paused && stickEvery && ++waits % stickEvery === 0) stuck = true;
          if (v.paused && v.readyState < 4) { v.readyState = 4; v.emit('canplay'); }
        }
        if (!current && to - at < buffer && !t.client().loads.stopped) current = ask();
        if (dead && current?.state === 'loading' && !current.dead) { current.cancel(); current = ask({ stallAt: 0 }); current.dead = true; }
        if (!v.paused && !stuck && at + step / 1000 <= reach() + 1e-9) {
          if (stopped !== null) {
            stops.push((clock - stopped) / 1000);
            stopped = null;
            moving = clock;
            if (!held) { v.readyState = 4; v.emit('playing'); }
          }
          held = false;
          at += step / 1000; v.currentTime = at; v.emit('timeupdate');
        } else if (stopped === null) {
          plays.push((clock - moving) / 1000);
          stopped = clock;
          held = v.paused;
          if (!v.paused) { v.readyState = 2; v.emit('waiting'); }
        } else if (v.paused) held = true;
        await t.advance(step, { answer: false });
        onTick?.(t);
        labels.add(button()?.getAttribute('aria-label'));
        if (notes.at(-1)?.all !== t.all()) notes.push({ s: (clock - began) / 1000, note: t.note(), all: t.all() }); // `all`: the sentence too (day 32)
      }
      return { stops, plays, notes, labels, played: at - from - ahead, seconds: (clock - began) / 1000 };
    },
    // The film plays to its end: the element at `at` (this load's timeline; default the film's end, from where this
    // load started), then `ended` and `pause`, as browsers fire them.
    toEnd: async (at) => {
      const v = video();
      v.currentTime = at ?? Math.max(0, info.duration - (requests.length ? startOf(requests.at(-1)) : 0));
      v.paused = true;
      v.ended = true;
      v.emit('ended');
      v.emit('pause');
      await flush();
    },
    // Play pressed on a film that ended: the element goes back to its own 0:00 first (`reset: false`: it still reads
    // "ended", as Safari can), then `play` (tests/d8_review_web.cjs's `replay`).
    replay: async ({ reset = true } = {}) => {
      const v = video();
      if (reset) { v.ended = false; v.currentTime = 0; v.emit('seeking'); }
      v.paused = false;
      v.emit('play');
      await flush();
    },
    // Day 15 (the day-14 web review-fix team's wish: "the harness fetch answers instantly"): the page's fetch held
    // open. From now on every fetch whose URL matches `match` (a RegExp, or (url, opts) => bool; `once`: only the
    // next one) waits until the handle lets it go; the rest go to the fetch underneath (the NAS's, the default, or a
    // test's own set before this). `release(answer)` answers the held ones with `answer` ({ status, text, headers },
    // or a Response-like with headers.get), or, with none, as the fetch underneath answers them now; `fail(error)`
    // rejects them (a TypeError "Failed to fetch" by default, as a dropped connection); `stop()` holds no more. An
    // abort of a held fetch's signal rejects it with an AbortError at once, as a browser does. Returns
    // { held: [{ url, opts, aborted }], waiting: () => n, release, fail, stop }.
    holdFetch: (match, { once = false } = {}) => {
      const under = ctx.fetch, queue = [];
      const wanted = typeof match === 'function' ? match : (url) => match.test(String(url));
      const handle = { held: [], active: true };
      ctx.fetch = (url, opts = {}) => {
        if (!handle.active || !wanted(url, opts)) return under(url, opts);
        if (once) handle.active = false;
        return new Promise((resolve, reject) => {
          const seen = { url, opts, aborted: false }, entry = { seen, resolve, reject, done: false };
          handle.held.push(seen);
          const abort = () => {
            if (entry.done) return;
            entry.done = seen.aborted = true;
            reject(Object.assign(new Error('The operation was aborted.'), { name: 'AbortError' }));
          };
          if (opts.signal?.aborted) { abort(); return; }
          opts.signal?.addEventListener?.('abort', abort, { once: true });
          queue.push(entry);
        });
      };
      const settle = async (how) => {
        const now = queue.splice(0).filter((e) => !e.done);
        for (const e of now) {
          e.done = true;
          try { e.resolve(await how(e)); } catch (err) { e.reject(err); }
        }
        await flush();
        return now.length;
      };
      handle.waiting = () => queue.filter((e) => !e.done).length;
      handle.release = (answer) => settle(async (e) => (answer ? fetchAnswer(answer) : under(e.seen.url, e.seen.opts)));
      handle.fail = (error = new TypeError('Failed to fetch')) => settle(async () => { throw error; });
      handle.stop = () => { handle.active = false; };
      return handle;
    },
  };
  if (nas) {
    // Day 14: the NAS keeps the virtual clock (its start limit's window) and answers the page's fetch.
    nas.now = () => clock;
    t.nas = nas;
    t.calls = nas.route(t);
  }
  return t;
}

// ----- Day 13: a restart stopped at "session asked, not answered" (the day-12 review team's, tests/d12_review_web.cjs)
// A converted film playing at 10:10 (saved at 600 s, playing 10 s into its load) loses its session: a fragment's 404
// with /stats 404, so the player restarts. The helper stops when the restart has asked for its new session and that
// ask is not answered (`asking`): the moment a viewer can press Pause, lock the phone or leave. `answered()` then
// answers it and hands the element back as the new load leaves it (detached: readyState 4, at 0, nothing buffered).
//   paused       the viewer paused before the loss
//   session      a navigator.mediaSession fake for the lock screen / headset
//   mediaEvents  the element fires its own play/pause events (player()'s option); the load's own `pause` is then the
//                element's, else (as before) the helper fires it, as browsers do on a detach
//   ...options   anything else for player() (the defaults above win only where you give nothing)
// Returns { t, v, first (the lost hls.js client), answered }.
async function restarting({ paused = false, session = null, mediaEvents = false, ...options } = {}) {
  const t = player({ position: 600, info: { mode: 'transcode' },
    playlist: (url) => (/\/stats/.test(url) ? { ok: false, status: 404 } : { ok: true, status: 200 }),
    context: session ? { navigator: { vendor: 'Google Inc.', userAgent: 'Chrome test', mediaSession: session } } : {},
    mediaEvents, ...options });
  await t.open(); await t.answer(); await t.plays(10);
  const v = t.video();
  if (paused) { v.pause(); if (!mediaEvents) v.emit('pause'); await t.flush(); }
  const first = t.client();
  const fired = v.dispatched.length;
  first.raise({ type: 'networkError', details: 'fragLoadError', fatal: true, frag: { start: 30, duration: 2 }, response: { code: 404 } });
  await t.flush();
  for (let i = 0; i < 40 && t.requests.length < 2; i++) await t.advance(250, { answer: false });
  assert.equal(t.requests.length, 2, 'restarting(): the restart asked for its new session');
  assert.equal(t.pending().length, 1, 'restarting(): and it is not answered yet');
  // The load's own detach pauses the element; a browser fires `pause` for it. With mediaEvents the element did.
  if (!v.dispatched.slice(fired).includes('pause')) v.emit('pause');
  await t.flush();
  const answered = async () => {
    await t.answer();
    Object.assign(v, { readyState: 4, seeking: false, currentTime: 0, buffered: { length: 0 } });
    return v;
  };
  return { t, v, first, answered };
}
// The same restart once it is answered (the refill wait's start; d12_player3's `restarted`).
async function restarted(options) {
  const r = await restarting(options);
  await r.answered();
  return r;
}

// ----- Day 14: a fake NAS with the NAS's own account rules (docs/SANDBOX.md "Day 14"), from the day-13 review-fix
// team's (tests/d13_review_web.cjs, which now uses this one). The rules, as app/transcode.py and app/routers/media.py
// have them:
// - ACCOUNT_STREAMS (2: a phone and a TV) sessions per account. A start past it stops the starting screen's own oldest
//   session first (account_room's `own`), another screen's only when it has none. A session this screen's own start
//   stopped answers 404 with no X-Clearstream-Stopped; one another screen's start stopped: 404 with it (`account`).
// - The start limit (day 12 follow-up, day 13 PT-41): a screen (sign-in) starts at most `startLimit` (20) event
//   sessions per `window` (10 s), the account `accountFactor` (2) times that; past either the ask gets 429 with
//   Retry-After and the route's words. A refused ask isn't counted (RateLimiter.hit); a screen's own 429 comes first,
//   and an ask the account refuses stays in the screen's count, as in hls_session. Native VOD (`timeline: 'vod'`) and
//   an only_low refusal at the plan stage start no event session and aren't counted.
// - `lowRefused`: a lower quality refused at the last step (no GPU session free), after account_room ran. Nothing
//   started while this screen's own sessions all still run (only_low: `only_low and own <= _hls.keys()`); else the
//   copy (a fallback session), with the refusal's words, as an older client gets it.
// - VOD fragment probes (`Range: bytes=0-0`): `probe(url)`'s status (206 by default; 503 "not written yet" or 404),
//   or a Promise of it. A stopped session's probe is its 404.
// Day 15 (the day-14 tools team's list of gaps, docs/SANDBOX.md "Day 15"):
// - `lowRefused: 'plan'`: a low refused at the plan stage (low_refused knew before the start; `true` or 'last' is the
//   last step, as before), with `lowCode`/`lowWords` (busy by default). only_low is answered before the start limit:
//   nothing started, nothing stopped, not counted. Without only_low the copy starts with the refusal's words.
// - Reused copies (PT-39): the copy a refused low started is kept by (screen, audio, hevc); a repeat refused at the
//   plan stage gets it again (the same session and start, no `replaced`, not counted) while it runs and its playlist
//   reaches the ask's start (`reach` s listed, default 600, plus REUSE_AHEAD_SECONDS).
// - Parked sessions: the page's POST …/park parks a native-VOD session (no place held; an event one is left as it
//   is), and its next request revives it when the account has room without stopping anyone, else a plain 404. A
//   DELETE stops a session for good. player({ nas }) routes both from api(); `nas.end(id, 'park'|'delete')` by hand.
// Use: player({ nas: fakeNas({ ... }) }) wires the session asks and the page's fetch to it (t.nas, t.calls), or call
// nas.answer / nas.route yourself. Options: cap, others (other screens' sessions at the start), lowRefused, startLimit,
// accountFactor, window (s), screen (this player's, 'web'), timeline ('event'|'vod'), token (the playlist's query),
// text(id) (a running session's playlist; default 600 s of event fragments), probe(url), now() (ms; player() sets its
// virtual clock).
const ACCOUNT_STREAMS = 2;
const HLS_START_WINDOW = 10, HLS_STARTS_PER_WINDOW = 20, HLS_ACCOUNT_FACTOR = 2;
const NAS_WORDS = {
  busy: 'The NAS’s converters are all in use right now. This one keeps the original quality.',
  screen: (limit, retry) => `This screen started the film ${limit} times in a few seconds. Try again in ${retry} seconds.`,
  account: (limit, retry) => `This account's screens started films ${limit} times in a few seconds. Try again in ${retry} seconds.`,
};
// Playlists as the NAS writes them: an event session's `seconds` of 2 s fragments, and native VOD's whole film.
const playlists = {
  event: (seconds = 600) => ['#EXTM3U', '#EXT-X-VERSION:7', '#EXT-X-PLAYLIST-TYPE:EVENT', '#EXT-X-MAP:URI="init.mp4"',
    ...Array.from({ length: Math.floor(seconds / 2) }, (_, i) => `#EXTINF:2.000000,\nseg${String(i).padStart(5, '0')}.m4s`), ''].join('\n'),
  vod: (duration = 5657.12, token = '') => ['#EXTM3U', '#EXT-X-VERSION:7', '#EXT-X-PLAYLIST-TYPE:VOD', '#EXT-X-TARGETDURATION:6',
    ...Array.from({ length: Math.ceil(duration / 6) }, (_, i) => `#EXT-X-MAP:URI="init${String(i).padStart(5, '0')}.mp4${token}"\n#EXTINF:6.000000,\nseg${String(i).padStart(5, '0')}.m4s${token}`),
    '#EXT-X-ENDLIST', ''].join('\n'),
};
// A RateLimiter (app/ratelimit.py): hit(key, limit) -> [allowed, retryAfter s]; refused hits aren't recorded.
function rateLimiter(windowMs, now) {
  const hits = new Map();
  return {
    hits,
    hit(key, limit) {
      const t = now(), bucket = (hits.get(key) ?? []).filter((x) => x > t - windowMs);
      hits.set(key, bucket);
      if (bucket.length >= limit) return [false, Math.max(1, Math.floor((bucket[0] + windowMs - t) / 1000) + 1)];
      bucket.push(t);
      return [true, 0];
    },
  };
}
const tooMany = (detail, retryAfter) => Object.assign(new Error(detail), { status: 429, retryAfter, body: { detail } });
// Day 15: a fetch answer from { status, text, headers } (holdFetch's release); a Response-like (headers.get) as it is.
function fetchAnswer(answer) {
  if (typeof answer.headers?.get === 'function') return answer;
  const status = answer.status ?? 200;
  const headers = Object.fromEntries(Object.entries(answer.headers ?? {}).map(([k, v]) => [k.toLowerCase(), String(v)]));
  return { ok: status >= 200 && status < 300, status, headers: { get: (k) => headers[k.toLowerCase()] ?? null }, text: async () => answer.text ?? '' };
}
const REUSE_AHEAD_SECONDS = 30; // app/routers/media.py: a running copy this far past its edge is reused too

function fakeNas({ cap = ACCOUNT_STREAMS, others = ['tv'], lowRefused = false, startLimit = HLS_STARTS_PER_WINDOW,
  accountFactor = HLS_ACCOUNT_FACTOR, window = HLS_START_WINDOW, screen = 'web', timeline = 'event', token = '',
  text = null, probe = () => 206, now = () => Date.now(), lowCode = 'busy', lowWords = NAS_WORDS.busy, reach = 600 } = {}) {
  const sessions = new Map();
  let made = 0;
  others.forEach((other) => sessions.set(`other-${other}`, { screen: other, made: made++, stopped: null }));
  // Day 15: a parked session (native VOD, the page left) holds no place, as a stopped one; it can come back.
  const live = () => [...sessions.entries()].filter(([, s]) => !s.stopped && !s.parked);
  const atPlan = lowRefused === 'plan';
  const copies = new Map(); // day 15: (screen, audio, hevc) -> the copy a refused low started (media.py _refused_copies)
  const clock = () => nas.now();
  const perScreen = rateLimiter(window * 1000, clock), perAccount = rateLimiter(window * 1000, clock);
  const room = (who) => {
    const held = live();
    if (held.length < nas.cap) return;
    const own = held.filter(([, s]) => s.screen === who);
    const [id, victim] = (own.length ? own : held).sort((a, b) => a[1].made - b[1].made)[0];
    victim.stopped = victim.screen === who ? 'own' : 'account';
    nas.log.push(`stopped ${id} (${victim.stopped})`);
  };
  const nas = {
    sessions, log: [], limited: [], cap, now, copies,
    // A start from `who` for session `id`: its answer's extra fields ({} granted; a refusal's quality fields;
    // `nothing: true` when nothing started; `reused: ID, start` when a refused low gets its earlier copy again), or
    // `limited` (the 429's { status, retryAfter, detail }). `at`, `audio`, `hevc`: the ask's start and keys (day 15).
    start(who, id, { wantLow = false, onlyLow = false, vod = timeline === 'vod', at = 0, audio = 0, hevc = false } = {}) {
      if (sessions.has(id)) return sessions.get(id).answer;
      const refusal = { quality: 'auto', quality_reason: lowWords, quality_code: lowCode };
      // Day 15: a low refused at the plan stage (`lowRefused: 'plan'`: low_refused knew before the start), as
      // _hls_start has it: only_low is answered before the start limit (not counted, nothing started or stopped);
      // without only_low, a repeat from this screen with the same keys gets the copy its last refusal started while
      // that copy runs and reaches `at` (`reach` s listed, plus REUSE_AHEAD_SECONDS), also before the limit.
      if (wantLow && atPlan && onlyLow) { nas.log.push(`refused ${id} (plan: nothing started)`); return { ...refusal, nothing: true }; }
      const key = `${who}|${audio}|${hevc}`;
      if (wantLow && atPlan && !vod) {
        const again = copies.get(key), s = sessions.get(again);
        if (s && !s.stopped && !s.parked && at >= s.start && at < s.start + reach + REUSE_AHEAD_SECONDS) {
          nas.log.push(`reused ${again} for ${id}`);
          return { ...refusal, reused: again, start: s.start };
        }
      }
      if (!vod) {
        const [ok, retry] = perScreen.hit(who, startLimit);
        if (!ok) { const r = { status: 429, retryAfter: retry, detail: NAS_WORDS.screen(startLimit, retry) }; nas.limited.push({ id, who, ...r }); return { limited: r }; }
        const [okAccount, wait] = perAccount.hit('account', accountFactor * startLimit);
        if (!okAccount) { const r = { status: 429, retryAfter: wait, detail: NAS_WORDS.account(accountFactor * startLimit, wait) }; nas.limited.push({ id, who, ...r }); return { limited: r }; }
      }
      const ownBefore = live().filter(([, s]) => s.screen === who).map(([k]) => k);
      room(who);
      const record = (answer) => sessions.set(id, { screen: who, made: made++, stopped: null, parked: false, answer, vod, start: at });
      if (wantLow && lowRefused) {
        if (!atPlan && onlyLow && ownBefore.every((k) => !sessions.get(k).stopped)) return { ...refusal, nothing: true };
        record(refusal); // the copy, with the refusal's words
        if (!vod) copies.set(key, id); // day 15: kept for a repeat (_keep_refused_copy), as either refusal's copy is
        return refusal;
      }
      const answer = { quality: wantLow ? 'low' : 'auto' };
      record(answer);
      return answer;
    },
    // What a request for session `id` gets: 200, or 404 (with the stopped header for another screen's stop). Day 15:
    // a parked session's request revives it when the account has room without stopping anyone (vod.revive), else it
    // stays parked and the request gets the plain 404 of an ended session.
    status(id) {
      const s = sessions.get(id);
      if (s?.parked && !s.stopped) {
        if (live().length >= nas.cap) { nas.log.push(`not revived ${id} (no room)`); return { status: 404, headers: {} }; }
        s.parked = false;
        nas.log.push(`revived ${id}`);
      }
      if (!s || !s.stopped) return { status: s ? 200 : 404 };
      return { status: 404, headers: s.stopped === 'account' ? { 'x-clearstream-stopped': 'account' } : {} };
    },
    // Day 15: the player's DELETE of a session (`delete`: stopped for good, parked or not) and its POST …/park
    // (`park`: a native-VOD session leaves its place and can be revived; an event session is left as it is, as
    // hls_park does). player({ nas }) routes both here from the page's api().
    end(id, how) {
      const s = sessions.get(id);
      if (!s || s.stopped) return;
      if (how === 'delete') { s.stopped = 'deleted'; s.parked = false; nas.log.push(`deleted ${id}`); return; }
      if (!s.vod || s.parked) { nas.log.push(`park left ${id} as it was${s.vod ? ' (parked already)' : ' (event HLS)'}`); return; }
      s.parked = true;
      nas.log.push(`parked ${id}`);
    },
    parked: () => [...sessions.entries()].filter(([, s]) => s.parked && !s.stopped).map(([k]) => k),
    // The player's session ask `r` (the harness's request, index `i`) answered as the NAS would: the session, a
    // refusal's quality fields alone (nothing started), or the 429 (an Error, as app.js's api() throws it).
    answer(r, i, t) {
      const low = /[?&]quality=low(&|$)/.test(r.path);
      const q = (name) => new RegExp(`[?&]${name}=([^&]*)`).exec(r.path)?.[1];
      const extra = nas.start(screen, `s${i}`, { wantLow: low, onlyLow: /[?&]only_low=true(&|$)/.test(r.path),
        at: +(q('start') ?? 0), audio: +(q('audio') ?? 0), hevc: q('hevc') === 'true' });
      if (extra.limited) return tooMany(extra.limited.detail, extra.limited.retryAfter);
      if (extra.nothing) return { quality: extra.quality, quality_reason: extra.quality_reason, quality_code: extra.quality_code };
      if (extra.reused) { // day 15: the copy again (no `replaced`: that was said when it started)
        const { reused, start, ...words } = extra;
        return { session: reused, playlist: `/api/media/hls/${reused}/index.m3u8${token}`, start, timeline: 'event', ...words };
      }
      return { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8${token}`,
        start: timeline === 'vod' ? 0 : t.start(r), timeline, ...(timeline === 'vod' ? { duration: t.info.duration } : {}), ...extra };
    },
    // The page's fetch, routed through the NAS: a session's playlist, /stats and fragments answer as it says;
    // `text(id)` is a running session's playlist, `probe(url)` a fragment's one-byte answer. Returns the calls list
    // ({ url, range }).
    route(t, { text: playlist = text, probe: oneByte = probe } = {}) {
      const calls = [];
      const body = playlist ?? ((id) => (timeline === 'vod' ? playlists.vod(t.info.duration, token) : playlists.event(600)));
      t.ctx.fetch = async (url, opts = {}) => {
        calls.push({ url, range: opts.headers?.Range ?? null });
        const id = /\/hls\/(s\d+)\//.exec(url)?.[1];
        let r = id ? nas.status(id) : { status: 200 };
        if (r.status === 200 && id) {
          if (opts.headers?.Range) r = { status: await oneByte(url) };
          else if (/index\.m3u8/.test(url)) r = { status: 200, text: body(id) };
        }
        const status = r.status;
        return { ok: status >= 200 && status < 300, status, headers: { get: (k) => r.headers?.[k.toLowerCase()] ?? null }, text: async () => r.text ?? '' };
      };
      return calls;
    },
  };
  return nas;
}

// ----- Day 16 (docs/SANDBOX.md "Day 16: one fake page, one constants source"): the day-15 review-fix teams' wishes.
// Test files that draw part of a page (a title sheet, a rail, a Get button) built their own fake DOM, and
// `lastElementChild` was a getter over an array in one and missing in another; the switch timings were copied into
// tests as numbers. `fakePage()` is player()'s own page: fakeDocument() and elementClass(), so children and text are
// one thing and `firstElementChild`/`lastElementChild` read the same everywhere; `$` makes a node per selector and
// `h()` builds as app.js's does (null, undefined and false dropped).
function fakePage({ mediaEvents = false, recordClasses = false, now = Date.now } = {}) {
  const elements = [], nodes = new Map(), classLog = [];
  const { document, listeners } = fakeDocument();
  const Element = elementClass(document, elements, { mediaEvents, recordClasses, classLog, now });
  document.Element = Element;
  const $ = (selector) => {
    if (!nodes.has(selector)) nodes.set(selector, new Element('div'));
    return nodes.get(selector);
  };
  // Day 27 P0: as app.js's h(), the tag may be an element made already (Play's primed video, primeVideo).
  const made = (el, attrs = {}) => Object.assign(el, attrs, { attrs: { ...el.attrs, ...attrs } });
  const h = (tag, attrs, ...kids) => Object.assign(typeof tag === 'string' ? new Element(tag, attrs) : made(tag, attrs), { kids: kids.flat() });
  return { document, listeners, Element, elements, nodes, $, h, classLog };
}

// app.js's numeric constants by name, read from its source (`const A = 1, B = 2.5;`): each must be declared once with
// a plain number, or this fails naming it, so a renamed or computed constant breaks here, not in a test's arithmetic.
function constantsIn(text, names) {
  return Object.fromEntries(names.map((name) => {
    const found = [...text.matchAll(new RegExp(`\\b${name} = (-?[\\d_]*\\.?[\\d_]+)\\s*[,;\\n]`, 'g'))];
    assert.equal(found.length, 1, `app.js sets ${name} once, to a plain number (found ${found.length})`);
    return [name, Number(found[0][1].replaceAll('_', ''))];
  }));
}
const appConstants = (...names) => constantsIn(source(), names);

// The web player's switch timings: every WARM_* and GAPLESS_* number in app.js, the server's WARM_KEEP_SECONDS
// (app/transcode.py: how long the old session is kept after a warm switch), and the longest switch they add up to
// from the ask (the fill's WARM_MAX_MS, GAPLESS_BYTES_MS and a WARM_LOOK_MS look, GAPLESS_EDGE_MS and a 0.1 s look),
// the sum tests/test_d15_security.py holds WARM_KEEP_SECONDS to. Change them together.
const TRANSCODE_PY = path.join(__dirname, '..', 'app', 'transcode.py');
function switchTimings() {
  const names = [...new Set([...source().matchAll(/\b((?:WARM|GAPLESS)_[A-Z_]+) = -?[\d.]/g)].map((m) => m[1]))];
  const ms = appConstants(...names);
  const keep = /^WARM_KEEP_SECONDS = ([\d.]+)\s*$/m.exec(fs.readFileSync(TRANSCODE_PY, 'utf8'));
  assert.ok(keep, 'app/transcode.py sets WARM_KEEP_SECONDS to a plain number');
  const longestSwitchMs = ms.WARM_MAX_MS + ms.GAPLESS_BYTES_MS + ms.WARM_LOOK_MS + ms.GAPLESS_EDGE_MS + 100;
  return { ...ms, WARM_KEEP_SECONDS: Number(keep[1]), longestSwitchMs };
}

// Day 19 tools 2 (docs/SANDBOX.md "Day 19: tools 2", item 4): the iPhone app's greedy feed, once. tests/d17_player2.cjs
// wrote `iphoneApp` and `greedyLink`; d18_player2 and d19_player copied them (d19's with `holdFirst` and t.deletes).
// Additive: those files keep their own copies until their teams move to these.
//
// `greedyApp(opts)`: the iPhone app (WebKit, ManagedMediaSource) on its greedy path, hls.js on the whole-film timeline
// fed by a stand-in feed (`t.feed`: its options, the onBytes the player gave it, `askedAt`); t.saves (the watch point's
// PUTs) and t.deletes. `played`: playing at `position` when it returns. `before(t)` (#80): runs before the player opens,
// so a test can wrap t.ctx.api / t.ctx.fetch for what the open asks (the subtitle list, its .vtt). Returns { t, v }.
const GREEDY_NAVIGATOR = { vendor: 'Apple Computer, Inc.', userAgent: 'Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 clearstream-app' };
async function greedyApp({ position = 300, info = {}, played = true, intervals = undefined, watchdog = true, before = null, ignore = undefined } = {}) {
  const t = player({ watchdog, intervals, ignore, mediaEvents: true, recordClasses: true, position, limit: 7200,
    info: { mode: 'remux', convertible: true, duration: 600, ...info },
    nas: fakeNas({ others: [], timeline: 'vod' }),
    context: { navigator: GREEDY_NAVIGATOR, greedyWanted: () => true,
      greedyFeed: (options) => (t.feed = { name: 'n', stored: 0, options, position() {}, start() {}, destroy() {}, ranges: () => [],
        asking: () => (t.feed.askedAt ? t.now() - t.feed.askedAt : 0) }) } });
  t.ctx.window.ManagedMediaSource = class {};
  before?.(t);
  await t.open(); await t.answer();
  assert.ok(t.feed, 'the greedy path');
  const api = t.ctx.api;
  t.saves = [];
  t.deletes = [];
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && /^\/api\/playback\//.test(url)) t.saves.push({ at: t.now(), ...(opts.json ?? {}) });
    if (opts.method === 'DELETE') t.deletes.push(url);
    return api(url, opts);
  };
  const v = t.video();
  v.currentTime = position;
  if (played) { v.readyState = 4; v.paused = false; v.emit('play'); v.emit('playing'); await t.flush(); }
  return { t, v };
}

// `greedyLink(t, opts)`: the feed on a link of `kbps`. It downloads fragment after fragment (`duration` s of film,
// `bytes` each, `lowBytes` once the last session asked was quality=low; a 2 kB init section first), headers `headersMs`
// after each ask, and hands each to hls.js once it is in (FRAG_LOADING + FRAG_LOADED, no time on the wire), as the
// sandbox showed. The element plays what is buffered (a stop: `waiting`, readyState 2; its end: `playing`; a paused
// element stays paused). `ahead`: s buffered at the start; `dieAt`: s after which nothing more arrives; `onTick(t)`
// after each `step` ms. `kbps`/`bytes`/`lowBytes` may be functions of the part's index (#252). `holdFirst` N (d19_player, WebKit's first frame waits for the next part, "Day 18: player 2"):
// before the first frame the element plays only once N parts are in; 0 (the default) is d17_player2's link, which
// never holds. Returns { stops, plays, notes, labels (the Hide button's), played, seconds, framed }.
async function greedyLink(t, { kbps, bytes, duration = 6, seconds, ahead = 0, step = 250, headersMs = 100, until = () => false,
  dieAt = null, onTick = null, lowBytes = bytes, holdFirst = 0 }) {
  const v = t.video(), began = t.now(), end = began + seconds * 1000, perf = () => t.ctx.performance.now();
  let feedNow = t.feed, landed = 0, framed = holdFirst === 0 || (!!t.ctx.state.player && v.readyState >= 4 && !v.paused);
  const onBytes = (got) => (feedNow.options.onBytes ?? (() => {}))(got);
  let at = v.currentTime || 0, to = Math.floor(at / duration) * duration + ahead, current = null, stopped = null, moving = t.now(), held = false;
  if (ahead === 0) to = at;
  const from = at, stops = [], plays = [], notes = [], labels = new Set(), ranges = [[at, to]];
  const per = (x, i) => (typeof x === 'function' ? x(i) : x); // #252: a part's own size and link speed by its index
  const show = () => { v.buffered = { length: ranges.length, start: (i) => ranges[i][0], end: (i) => ranges[i][1] }; };
  const button = () => t.elements.find((e) => e.tag === 'button' && /player-touch-hide/.test(e.attrs.class ?? ''));
  const low = () => lowBytes !== bytes && /[?&]quality=low(&|$)/.test(t.requests.at(-1)?.path ?? '');
  const ask = (kind) => {
    const i = Math.round(to / duration), size = kind === 'init' ? 2000 : per(low() ? lowBytes : bytes, i);
    t.feed.askedAt = t.now();
    return { i, kind, size, asked: t.now(), first: 0, loaded: 0 };
  };
  show();
  while (t.now() < end && !until(t)) {
    const dead = dieAt !== null && t.now() - began >= dieAt * 1000;
    if (Math.abs(v.currentTime - at) > 0.001) { at = v.currentTime; v.emit('seeking'); v.emit('seeked'); } // the player's jump
    if (t.feed !== feedNow) { feedNow = t.feed; current = null; ranges.splice(0, ranges.length, [at, at]); to = at; show(); } // a new load
    if (!current) current = ask('init');
    if (!current.first && t.now() - current.asked >= headersMs && !dead) {
      current.first = perf();
      t.feed.askedAt = 0;
      onBytes({ i: current.i, kind: current.kind, first: current.first, loaded: 0, size: current.size, done: 0, duration: current.kind === 'media' ? duration : 0 });
    } else if (current.first && !dead) {
      current.loaded = Math.min(current.size, current.loaded + Math.floor((per(kbps, current.i) * step) / 8));
      const done = current.loaded >= current.size ? perf() : 0;
      onBytes({ i: current.i, kind: current.kind, first: current.first, loaded: current.loaded, size: current.size, done, duration: current.kind === 'media' ? duration : 0 });
      if (done && current.kind === 'init') current = ask('media');
      else if (done) {
        const frag = { start: to, duration, sn: current.i, type: 'main', stats: { loaded: current.size, total: current.size, loading: { start: perf(), first: perf(), end: perf() } } };
        t.client().fire(t.Hls.Events.FRAG_LOADING, { frag });
        t.client().fire(t.Hls.Events.FRAG_LOADED, { frag });
        ranges.at(-1)[1] = to += duration; show(); current = null; landed++;
        if (v.paused && v.readyState < 4 && (framed || landed >= holdFirst)) { v.readyState = 4; v.emit('canplay'); }
      }
    }
    const reach = ranges.find(([a, b]) => a <= at + 0.001 && at < b + 0.001)?.[1] ?? at;
    if (!v.paused && (framed || landed >= holdFirst) && at + step / 1000 <= reach + 1e-9) {
      if (stopped !== null) {
        stops.push((t.now() - stopped) / 1000);
        stopped = null;
        moving = t.now();
        if (!held) { v.readyState = 4; v.emit('playing'); }
      } else if (!framed) { v.readyState = 4; v.emit('playing'); }
      framed = true;
      held = false;
      at += step / 1000; v.currentTime = at; v.emit('timeupdate');
    } else if (stopped === null) {
      plays.push((t.now() - moving) / 1000);
      stopped = t.now();
      held = v.paused;
      if (!v.paused && framed) { v.readyState = 2; v.emit('waiting'); }
    } else if (v.paused) held = true;
    await t.advance(step, { answer: true });
    onTick?.(t);
    labels.add(button()?.getAttribute('aria-label'));
    if (notes.at(-1)?.note !== t.note()) notes.push({ s: (t.now() - began) / 1000, note: t.note() }); // (the same as d17/d19's own copies: test_sandbox_d19b)
  }
  return { stops, plays, notes, labels, played: at - from, seconds: (t.now() - began) / 1000, framed };
}
// The share of a greedyLink run spent stopped.
const greedyStoppedShare = (run) => run.stops.reduce((n, s) => n + s, 0) / run.seconds;

module.exports = { player, fakePage, appConstants, constantsIn, switchTimings, slice, load, between, IGNORED, SLICES, text, elementClass, hlsClass, fakeDocument,
  timerSorter, timerKind, UNUSED_TIMERS, fragmentLoad, HLS_FRAG_POLICY, PERF_ORIGIN, restarting, restarted,
  fakeNas, playlists, NAS_WORDS, ACCOUNT_STREAMS, HLS_STARTS_PER_WINDOW, HLS_START_WINDOW, HLS_ACCOUNT_FACTOR,
  REUSE_AHEAD_SECONDS, fetchAnswer, greedyApp, greedyLink, greedyStoppedShare, GREEDY_NAVIGATOR };
