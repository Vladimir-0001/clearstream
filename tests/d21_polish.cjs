'use strict';
// Day 21, feels bought, round 2 (docs/BRAND.md "Day 21: feels bought, round 2"; user team U21-4, U21-5, U21-8, and
// the server team's PT-71 `removed` list). Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d21_polish.cjs
// T  The title page of a download that already plays: true words under Play, where a phone reads them ("Downloading:
//    30% so far. You can watch up to 3:35."), and "Downloading to your library · 30%", not "Not in your library yet."
//    The favourite path holds: a film not on the NAS is still Get & play with its wait.
// P  Pick up here's late arrival: never swapped in under the pointer or the keyboard; it fades in once they have left,
//    and its buttons take no press while it settles. Home's first answer still draws it at once.
// L  The Library: "Sandbox Show" above "Next: S2 E4" (not "· S2 E4" twice); no "23 missing" tag beside "23 missing".
// S  Settings → Devices: one row per browser with how many sign-ins (a TV is always its own row, review fix 2); a
//    group's main action signs out its older sign-ins, and all of them only after a confirmation naming the count.
// D  Downloads: PT-71's removed magnets, one quiet line each (dismissible, no hash), and the activity log's phrase.
// All run app.js's real functions in a vm (T with tests/d17_web.cjs's title-sheet page, P with d20_pickup's).
// D21P_APP: another app.js to run these against (the code before this change, to see them fail there).
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { clockLimit } = require('./virtual_clock.js');

const SOURCE = fs.readFileSync(process.env.D21P_APP || 'app/static/app.js', 'utf8');
// Day 47 (docs/FRONTEND-PERFORMANCE.md "Day 47: lazy Downloads"): Downloads' rows, removal notes and magnet form are
// downloads.js's (beside the app.js it is given; the code before that change has them in app.js itself).
const DL_PATH = (process.env.D21P_APP || 'app/static/app.js').replace(/app\.js$/, 'downloads.js');
const DL = fs.existsSync(DL_PATH) ? fs.readFileSync(DL_PATH, 'utf8') : fs.readFileSync((process.env.D21P_APP || 'app/static/app.js'), 'utf8');
const dlBetween = (from, to) => {
  const at = DL.indexOf(from), end = DL.indexOf(to, at);
  if (at < 0 || end <= at) throw new Error(`downloads.js has ${from} … ${to}`);
  return DL.slice(at, end);
};
// updateDownloads asks downloads.js beside the list (downloadsView): here, the functions already run in the context.
const DL_VIEW = 'var downloadsJs = null; var downloadsView = async () => ({ showRemoved: (l, r) => showRemoved(l, r), '
  + 'renderTorrents: (l, t) => renderTorrents(l, t) });';
const between = (from, to) => {
  const at = SOURCE.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  const end = SOURCE.indexOf(to, at);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return SOURCE.slice(at, end);
};
// Round 11: Settings' Devices card lives in settings.js (moved there as it was), run here the same way.
const SETTINGS = fs.readFileSync('app/static/settings.js', 'utf8');
const devicesCode = () => SETTINGS.slice(SETTINGS.indexOf('function deviceGroups('), SETTINGS.indexOf('// Round 11 (areas 11-14'));
const flush = async () => { for (let i = 0; i < 10; i++) await new Promise(setImmediate); };

// ---------- a small DOM (tests/d20_polish.cjs's): compound selectors, parents, isConnected, focus, listeners

function dom() {
  const document = { activeElement: null, body: null, createElement: () => ({ canPlayType: () => '' }) };
  const parse = (sel) => {
    const tag = /^[a-z]+/.exec(sel)?.[0] ?? null;
    const classes = [...sel.matchAll(/\.([\w-]+)/g)].map((m) => m[1]);
    const attrs = [...sel.matchAll(/\[([\w-]+)(?:="([^"]*)"|=([^\]]*))?\]/g)].map((m) => [m[1], m[2] ?? m[3]]);
    return (n) => (!tag || n.tag === tag) && classes.every((c) => n.classes().includes(c))
      && attrs.every(([k, v]) => (v === undefined ? k in n.attrs : String(n.attrs[k]) === v));
  };
  class El {
    constructor(tag, attrs = {}, kids = []) {
      this.tag = tag; this.attrs = {}; this.listeners = {}; this.parent = null; this.kids = []; this.style = {};
      const el = this;
      this.classList = {
        add: (...c) => { el.attrs.class = [...new Set([...el.classes(), ...c])].join(' '); },
        remove: (...c) => { el.attrs.class = el.classes().filter((x) => !c.includes(x)).join(' '); },
        contains: (c) => el.classes().includes(c),
        toggle: (c, on) => ((on ?? !el.classes().includes(c)) ? el.classList.add(c) : el.classList.remove(c)),
      };
      for (const [k, v] of Object.entries(attrs ?? {})) {
        if (v === null || v === undefined || v === false) continue;
        if (k.startsWith('on')) this.addEventListener(k.slice(2), v);
        else this.attrs[k] = v === true ? '' : String(v);
      }
      this.append(...kids);
    }
    classes() { return String(this.attrs.class ?? '').split(/\s+/).filter(Boolean); }
    get className() { return this.attrs.class ?? ''; }
    set className(v) { this.attrs.class = String(v); }
    get hidden() { return 'hidden' in this.attrs; }
    set hidden(v) { if (v) this.attrs.hidden = ''; else delete this.attrs.hidden; }
    get disabled() { return 'disabled' in this.attrs; }
    set disabled(v) { if (v) this.attrs.disabled = ''; else delete this.attrs.disabled; }
    get dataset() { return Object.fromEntries(Object.entries(this.attrs).filter(([k]) => k.startsWith('data-')).map(([k, v]) => [k.slice(5), v])); }
    get children() { return this.kids.filter((k) => k instanceof El); }
    get childNodes() { return [...this.kids]; } // round 11: the sheet's one main button takes a redraw's words from them
    get textContent() { return this.kids.map((k) => (k instanceof El ? k.textContent : String(k))).join(''); }
    set textContent(v) { this.replaceChildren(...(v === '' || v == null ? [] : [String(v)])); }
    get isConnected() { return this.root || !!this.parent?.isConnected; }
    append(...kids) {
      for (const k of kids.flat()) {
        if (k === null || k === undefined || k === false) continue;
        if (k instanceof El) { k.parent?.kids.splice(k.parent.kids.indexOf(k), 1); k.parent = this; }
        this.kids.push(k instanceof El ? k : String(k));
      }
    }
    prepend(...kids) { const was = this.kids; this.kids = []; this.append(...kids); this.kids.push(...was); }
    replaceChildren(...kids) { for (const k of this.kids) if (k instanceof El) k.parent = null; this.kids = []; this.append(...kids); this.writes = (this.writes ?? 0) + 1; }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return this.attrs[k] ?? null; }
    removeAttribute(k) { delete this.attrs[k]; }
    addEventListener(name, fn) { (this.listeners[name] ??= []).push(fn); }
    removeEventListener(name, fn) { this.listeners[name] = (this.listeners[name] ?? []).filter((f) => f !== fn); }
    emit(name) { for (const fn of [...(this.listeners[name] ?? [])]) fn({ target: this, currentTarget: this, preventDefault() {} }); }
    click() { this.emit('click'); }
    all(sel, test = parse(sel), out = []) { for (const k of this.children) { if (test(k)) out.push(k); k.all(sel, test, out); } return out; }
    querySelector(sel) { return this.all(sel)[0] ?? null; }
    querySelectorAll(sel) { return this.all(sel); }
    closest(sel) { const test = parse(sel); let n = this; while (n && !test(n)) n = n.parent; return n ?? null; }
    contains(n) { while (n) { if (n === this) return true; n = n.parent; } return false; }
    matches(sel) { return sel === ':hover' ? !!this.hovered : parse(sel)(this); }
    focus() { document.activeElement = this; }
    scrollIntoView() {}
  }
  const h = (tag, attrs, ...kids) => new El(tag, attrs, kids);
  return { document, El, h };
}
const words = (n) => (n == null ? '' : typeof n === 'string' ? n : n.hidden ? '' : (n.kids ?? []).map(words).join(' ')).replace(/\s+/g, ' ').trim();

// ---------- T: the title page (tests/d20_polish.cjs's title sheet: the real renderPrimary and renderLocal)

function sheetPage({ title, copies = [], downloads = [], releases = () => null }) {
  const { document, El, h } = dom();
  const stored = { 'clearstream.rights.ana': '1' };
  let clock = 1_700_000_000_000;
  const later = clockLimit();
  const nodes = {};
  for (const id of ['#player-dialog', '#title-dialog']) {
    nodes[id] = new El('dialog');
    Object.assign(nodes[id], { open: false, showModal() { this.open = true; }, close() { this.open = false; } });
  }
  for (const id of ['#player-title', '#player-sub', '#player-slot', '#player-note', '#title-content']) nodes[id] = new El('div');
  nodes['#title-content'].root = true;
  const ctx = vm.createContext({
    URLSearchParams, Promise, Map, Set, console: { warn() {}, log() {} }, Intl,
    Date: class extends Date { constructor(...a) { super(...(a.length ? a : [clock])); } static now() { return clock; } },
    setTimeout: (fn, ms) => { clock += ms ?? 0; later(fn, clock); return 0; }, clearTimeout() {},
    localStorage: { getItem: (k) => stored[k] ?? null, setItem: (k, v) => { stored[k] = v; }, removeItem: (k) => { delete stored[k]; } },
    api: async (url) => (url.includes('/releases/') ? releases(url) : {}),
    cachedApi: () => Promise.resolve(title),
    h, icon: () => h('svg'), document, $: (sel) => nodes[sel] ?? new El('div'),
    navigator: { vendor: 'Google Inc.', userAgent: 'Chrome test' }, greedyWanted: () => false, ensureHls: () => Promise.resolve(), hevcParam: () => '',
    openChooser() {}, renderEpisodes() {}, warmReleases() {}, openPlayer() {}, showOverlay() {}, toast() {}, requestAnimationFrame() {},
    stopCardPreview() {}, presentPlayer: (d) => d.showModal(), fmtSpeed: (n) => `${n} B/s`, preloadPlayerEngine() {}, healthProblem: () => null,
    copyAgainControl: () => null, refreshAvailability: async () => {},
  });
  vm.runInContext(`const responses = new Map(); let sessionGeneration = 0; const warmed = new Map(); const warmedPlayback = new Map();
    const state = { admin: false, titleSeq: 0, username: 'ana', tracked: new Map() };
    ${between('const savedKey = ', '// Public release searches are expensive')}
    ${between('const epShort = ', '\n')}
    ${between('function fmtClock(', 'function sheetFor(')}
    ${between('const DAY_FORMAT = ', '\n}\n')}\n}
    ${between('function localFor(', '\nfunction renderTitle(')}
    ${between('const RESUME_FROM = ', '\n')} // #309: isResumable counts from the player's own RESUME_FROM
    ${between('const GET_WAIT = ', '// An episode row\'s offer')}
    ${between('function fileQuality(', 'function releaseMeta(')}
    ${between('const warmStarts = new Map();', '// Day 6 (docs/IOS-PLAYBACK.md "Day 6: Copy again for Apple")')}
    ${between('async function openTitle(', '// The sheet\'s close button sits')}
    function page(title, sheet, isSeries, detailsPending, primarySlot, playHint, content, main, section) {
      ${between('\n  main.append(section);\n', '  // A damaged copy says so where it is offered')}
      return renderPrimary;
    }
    function availability(title, sheet, isSeries, content, local, section) {
      ${between('  const renderLocal = () => {', '  const update = () => {')}
      return renderLocal;
    }
    this.page = page; this.availability = availability; this.state = state;`, ctx);
  ctx.renderTitle = () => {};
  const content = nodes['#title-content'];
  const slot = h('span', { class: 'primary-slot' });
  const hint = h('p', { class: 'play-hint', role: 'status', hidden: true });
  const local = h('div', { class: 'aside-block' });
  content.append(slot, hint, local);
  const sheet = { key: `${title.kind}/${title.id}`, title, avail: { local: copies, downloads, partial: false }, failed: false, listeners: new Set(), tracked: new Set() };
  ctx.state.sheet = sheet;
  return { ctx, sheet, slot, hint, local, content, title };
}
function primary({ title, local = [], downloads = [], releases }) {
  const p = sheetPage({ title, copies: local, downloads, releases });
  const renderPrimary = p.ctx.page(title, p.sheet, false, false, p.slot, p.hint, p.content, { append() {} }, null);
  return {
    render: async () => { renderPrimary(); await flush(); },
    button: () => words(p.slot.children[0]),
    hint: () => (p.hint.hidden ? '' : p.hint.textContent),
  };
}
const GODFATHER = { kind: 'movie', id: 'tt0068646', title: 'The Godfather', episodes: [] };
// The user team's seed: 30% in, held at 0 B/s, its opening here; this account's point knows the length (250 s here),
// and 86% of the file's start is contiguous, so the player's limit is 215 s, 3:35.
const stream = (extra) => ({ ready: true, media: { id: 78635, title: 'The.Godfather.1972.1080p.mkv', kind: 'video' }, position: 111, duration: 250,
  fraction: 0.86, need_bytes: 1, smooth: false, ...extra });
const downloading = (extra) => ({ hash: 'b'.repeat(40), phase: 'downloading', label: 'Downloading', progress: 0.3, dlspeed: 0, size: 7e7,
  season: null, seasons: [], episodes: [], media_ids: [78635], stream: stream(), added_by: 'you', wait: { stage: 'downloading', connected: true, age: 60 }, ...extra });

test('T. U21-4: a download that already plays says how far, under Play, where a phone reads it', async () => {
  const p = primary({ title: GODFATHER, downloads: [downloading()] });
  await p.render();
  assert.equal(p.button(), 'Resume', 'this account stopped at 1:51 (its point is what knows the length)');
  // Day 23 (U23-7): its Downloads row's one state, not "Downloading: … Nothing is arriving right now." (d23_web_truth W)
  assert.equal(p.hint(), 'Waiting for sources · 30%. You can watch up to 3:35.',
    'before: no visible words, only the button\'s tooltip');
});

test('T. U21-4: the words stay true: no length known, moving slower than the film, paused', async () => {
  const ctx = vm.createContext({});
  vm.runInContext(`${between('function fmtClock(', 'function sheetFor(')}
    ${between('function watchableWords(', '// Get & play can\'t start anything')}; this.watchableWords = watchableWords;`, ctx);
  const say = (extra, s) => ctx.watchableWords(downloading({ ...extra, stream: stream(s) }));
  assert.equal(say({}, { duration: 0 }), 'Waiting for sources · 30%. You can start watching now.', 'never a guessed length');
  assert.equal(say({ dlspeed: 9e5 }, {}), 'Downloading · 30%. You can watch up to 3:35. It arrives slower than the film plays, so it may pause to buffer.');
  assert.equal(say({ dlspeed: 9e6 }, { smooth: true }), 'Downloading · 30%. You can watch up to 3:35.');
  assert.equal(say({ phase: 'paused' }, {}), 'Its download is paused at 30%. You can watch up to 3:35.');
  assert.equal(say({}, { fraction: 1 }), 'Waiting for sources · 30%. You can start watching now.',
    'the whole start contiguous: no limit to name');
});

test('T. U21-4: Availability says it is on its way, not "Not in your library yet", and counts it once', () => {
  const p = sheetPage({ title: GODFATHER, downloads: [downloading()] });
  p.ctx.availability(p.title, p.sheet, false, p.content, p.local, { hidden: true })();
  const said = words(p.local);
  assert.equal(said, 'Availability On its way to your library · Waiting for sources · 30%'); // day 23 (U23-7): 0 B/s
  assert.doesNotMatch(said, /Not in your library yet|download in progress|Choose a version/);
});

// Day 28 (docs/UI.md): "Not in your library yet." went; Get & play above says the same. Choose a version stays.
test('T. a download Play gave up on, or none, still offers Choose a version (and no "on its way")', () => {
  const dead = downloading({ phase: 'stalled', progress: 0, stream: null, wait: { stage: 'metadata', connected: false, age: 3600 } });
  for (const downloads of [[dead], []]) {
    const p = sheetPage({ title: GODFATHER, downloads });
    p.ctx.availability(p.title, p.sheet, false, p.content, p.local, { hidden: true })();
    assert.equal(words(p.local), 'Availability Choose a version');
  }
});

test('T. day 26: a part-downloaded copy nobody shares is not "on its way": Play says so, Availability offers Choose a version', async () => {
  // The server's wait facts (torrents.py is_stuck): stalled, nobody connected for NO_SOURCE_AFTER, 30% here.
  const stuck = downloading({ phase: 'stalled', label: 'Waiting for sources', wait: { stage: 'stalled', connected: false, age: 7200, stuck: true } });
  const p = sheetPage({ title: GODFATHER, downloads: [stuck] });
  p.ctx.availability(p.title, p.sheet, false, p.content, p.local, { hidden: true })();
  assert.equal(words(p.local), 'Availability Choose a version',
    'before: "On its way to your library · Waiting for sources · 30%"');
  const play = primary({ title: GODFATHER, downloads: [stuck] });
  await play.render();
  assert.equal(play.hint(), 'No one is sharing this copy right now · 30%. You can watch up to 3:35.', 'what is here still plays');
});

test('T. favourite path: a film not on the NAS is still Get & play; #309: its usual wait is no line under it', async () => {
  const p = primary({ title: GODFATHER });
  await p.render();
  assert.equal(p.button(), 'Get & play');
  assert.equal(p.hint(), '', '#309 (fewer words): "Plays while it downloads." is the tooltip only');
});

// ---------- P: Pick up here's late arrival (tests/d20_pickup.cjs's harness: the real pickUp and renderPickup)

const NOW = Date.parse('2026-11-25T21:30:00Z');
const dune = (over = {}) => ({ media: { id: 7, title: 'Dune.Part.Two.2024.mkv', kind: 'video', mime: 'video/x-matroska', size: 1, mtime: 1 },
  position: 4324, duration: 9960, played_at: NOW / 1000 - 31,
  display: { title: 'Dune: Part Two', subtitle: '2024', kind: 'movie', title_id: 'tt15239678', backdrop: 'https://image.tmdb.org/dune2.jpg' },
  saved_from: { screen: 'iPhone', here: false, ago: 31 }, ...over });

function home() {
  const { document, h } = dom();
  const hero = h('section', { class: 'hero is-loading' });
  hero.root = true;
  const timers = [];
  let timerIds = 0;
  const ctx = vm.createContext({
    document, state: { username: 'owner', view: 'home', homeShown: undefined },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} }, Date: { now: () => NOW }, JSON, Math, Number, String, Array, Promise,
    matchMedia: (q) => ({ matches: q === '(min-width: 768px) and (hover: hover)' }),
    $: (sel, root) => (root ? root.querySelector(sel) : sel === '#home-hero' ? hero : null),
    h, icon: () => h('svg'), artAttrs: (url) => ({ src: url }), openPlayer() {},
    renderFeature: () => { hero.className = 'hero'; hero.replaceChildren(h('div', { class: 'hero-content' }, h('button', { class: 'hero-dismiss' }, 'Not interested'))); },
    heroLoading() {}, featureFromLibrary() {},
    setInterval: () => 0, clearInterval() {},
    // Review fix 6: a cleared timer is gone (the pointer's rest timer starts again at each move).
    setTimeout: (fn, ms) => { timers.push({ fn, ms, id: ++timerIds }); return timerIds; },
    clearTimeout: (id) => { const i = timers.findIndex((t) => t.id === id); if (i >= 0) timers.splice(i, 1); },
    HOME_TTL: 60000, routeSignal: () => undefined, responses: new Map(),
    cachedApi: async () => [dune()],
  });
  vm.runInContext('function readStored() { return null; }', ctx);
  vm.runInContext(between('function fmtClock(', 'function sheetFor('), ctx);
  vm.runInContext(between('// ---------- Day 20: Pick up here', '// ---------- browse ----------'), ctx);
  const run = async (ms) => { for (const t of timers.splice(0)) if (ms === undefined || t.ms <= ms) t.fn(); else timers.push(t); await flush(); };
  return { ctx, hero, timers, run, document, current: () => true };
}
const actions = (hero) => hero.querySelector('.hero-actions');

test('P. U21-5: a pick-up that comes while the pointer is on the normal hero waits until it leaves, then fades in', async () => {
  const a = home();
  a.ctx.renderFeature();
  a.hero.hovered = true; // the pointer on "Not interested", where "Continue here" would land
  assert.equal(await a.ctx.pickUp(a.current), true);
  assert.ok(!a.hero.classList.contains('is-pickup'), 'before: the whole hero swapped under the pointer');
  assert.equal(words(a.hero), 'Not interested', 'the normal hero stays while the pointer is on it');
  a.hero.hovered = false;
  a.hero.emit('pointerleave');
  await a.run(0);
  assert.ok(a.hero.classList.contains('is-pickup'), 'gone from the hero: the pick-up comes');
  assert.ok(a.hero.classList.contains('is-arriving'), 'gently (styles.css pickup-arrive)');
  assert.equal(actions(a.hero).inert, true, 'a click already on its way presses nothing');
  const settle = a.timers.find((t) => t.ms === 600);
  assert.ok(settle, 'PICKUP_SETTLE_MS');
  settle.fn();
  assert.equal(actions(a.hero).inert, false);
  assert.ok(!a.hero.classList.contains('is-arriving'));
  assert.equal(a.hero.listeners.pointerleave.length, 0, 'the wait is let go');
});

test('P. U21-5: the keyboard on the hero holds it too, until the focus leaves', async () => {
  const a = home();
  a.ctx.renderFeature();
  a.hero.querySelector('.hero-dismiss').focus();
  await a.ctx.pickUp(a.current);
  assert.ok(!a.hero.classList.contains('is-pickup'));
  a.document.activeElement = null;
  a.hero.emit('focusout');
  await a.run(0);
  assert.ok(a.hero.classList.contains('is-pickup'));
});

test('P. review fix 6: a pointer resting on the hero holds the pick-up only PICKUP_REST_MS (4 s); each move starts that again; then the fade and the press guard', async () => {
  const a = home();
  a.ctx.renderFeature();
  a.hero.hovered = true; // a laptop's mouse left on the hero
  await a.ctx.pickUp(a.current);
  assert.ok(!a.hero.classList.contains('is-pickup'));
  const rest = () => a.timers.filter((t) => t.ms === 4000);
  assert.equal(rest().length, 1, 'PICKUP_REST_MS (before: no timer; it waited for good)');
  a.hero.emit('pointermove'); // it moves: the 4 s start again
  assert.equal(rest().length, 1, 'one rest timer, started again');
  await a.run(3999);
  assert.ok(!a.hero.classList.contains('is-pickup'), 'not before the rest');
  await a.run(4000);
  await a.run(0);
  assert.ok(a.hero.classList.contains('is-pickup'), 'at rest 4 s: the pick-up comes, the pointer still on the hero');
  assert.ok(a.hero.classList.contains('is-arriving'), 'with the fade');
  assert.equal(actions(a.hero).inert, true, 'and the press guard');
  assert.ok(a.timers.some((t) => t.ms === 600), 'PICKUP_SETTLE_MS');
  assert.equal((a.hero.listeners.pointermove ?? []).length, 0, 'the wait is let go');
});

test('P. review fix 6: keyboard focus inside still waits past the rest, until it leaves', async () => {
  const a = home();
  a.ctx.renderFeature();
  a.hero.hovered = true;
  a.hero.querySelector('.hero-dismiss').focus();
  await a.ctx.pickUp(a.current);
  await a.run(4000);
  await a.run(0);
  assert.ok(!a.hero.classList.contains('is-pickup'), 'the keyboard is on "Not interested": no swap under it');
  a.document.activeElement = null;
  a.hero.emit('focusout');
  await a.run(0);
  assert.ok(a.hero.classList.contains('is-pickup'), 'the focus left; the resting pointer holds nothing');
});

test('P. the usual order (Home opens with the pick-up) still draws it at once, without the entrance', async () => {
  const a = home();
  a.hero.hovered = true; // the placeholder under the pointer: nothing to mis-press yet
  await a.ctx.pickUp(a.current);
  assert.ok(a.hero.classList.contains('is-pickup'));
  assert.ok(!a.hero.classList.contains('is-arriving'));
  assert.equal(actions(a.hero).inert, undefined);
});

test('P. the entrance is drawn in CSS, and still for reduced motion', () => {
  const css = fs.readFileSync('app/static/styles.css', 'utf8');
  assert.match(css, /\.hero\.is-pickup\.is-arriving \.hero-content \{\s*animation:\s*pickup-arrive /);
  assert.match(css, /prefers-reduced-motion: reduce\) \{\s*\.hero\.is-pickup\.is-arriving \.hero-content \{ animation-name:\s*pickup-arrive-still; \}/);
});

// ---------- L: the Library (tests/d20_polish.cjs's page: the real loadLibrary and collectionShow)

const SHOW = {
  kind: 'series', name: 'Sandbox Show', title: null, metadata_available: false, year: null, file_count: 3, size: 6.3e7,
  summary: { seasons: 0 }, added_by: [], seasons: [],
  files: [{ media: { id: 7 }, season: 2, episodes: [3] }, { media: { id: 8 }, season: 2, episodes: [4] }],
  resume: { media: { id: 8, title: 'Sandbox Show S02E04' }, season: 2, episodes: [4], up_next: { words: 'Next: S2 E4' } },
};
const LARKSPUR = { ...SHOW, name: 'Larkspur', files: [{ media: { id: 20 }, season: 1, episodes: [2] }],
  resume: { media: { id: 20, title: 'Larkspur S01E02' }, season: 1, episodes: [2], position: 300, duration: 1800 } };

function libraryPage(items) {
  const { document, h } = dom();
  const ids = {};
  for (const id of ['library-grid', 'library-overview', 'library-status', 'library-notice', 'library-owner', 'library-owner-wrap',
    'library-pager', 'library-page-label', 'library-q', 'library-sort', 'library-completion', 'library-kind', 'library-form']) ids[`#${id}`] = h('div', { id });
  for (const id of ['#library-q', '#library-sort', '#library-completion', '#library-kind', '#library-owner']) ids[id].value = '';
  ids['#library-completion'].value = 'all';
  ids['#library-pager'].append(h('button', { 'data-page': 'prev' }), h('button', { 'data-page': 'next' }));
  ids['#library-grid'].root = true;
  const data = { total: items.length, errors: [], downloads_available: true, items, stats: { series: items.length, movies: 0, contributors: [] } };
  const ctx = vm.createContext({
    document, h, Promise, Map, Set, URLSearchParams, AbortController, AbortSignal, setTimeout, clearTimeout,
    $: (sel, root) => (root ? root.querySelector(sel) : ids[sel]),
    state: { library: { seq: 0, page: 1, controller: null } },
    syncPageUrl() {}, skeletons() {}, syncLibraryFilterButton() {},
    routeSignal: () => new AbortController().signal, HOME_TTL: 60000,
    api: () => Promise.resolve(JSON.parse(JSON.stringify(data))), cachedApi: () => Promise.resolve([]),
    continueCard: (media, resume) => h('article', { class: 'cw-card' }, media.title ?? '', resume?.up_next ? ` / ${resume.up_next.words}` : ''),
    shelf: (label, cards) => h('section', { class: 'shelf' }, ...cards),
    epShort: (s, e) => `S${s} E${e}`,
    collectionShow: (g) => h('article', { class: 'show' }, g.name), collectionMovie: (g) => h('article', { class: 'film' }, g.name),
    emptyState() {}, clearLibraryFilters() {}, isAbort: () => false, report() {}, icon: () => h('svg'), fmtBytes: (n) => `${n} B`,
  });
  vm.runInContext(`${between('function plural(', '// A season pack')}
    ${between('function libraryFiltersActive(', 'function clearLibraryFilters(')}
    ${between('function librarySummary(', 'function libraryFiltersActive(')}
    ${between(SOURCE.includes('const LIBRARY_CLOSE_WAIT_MS') ? 'const LIBRARY_CLOSE_WAIT_MS' : 'const LIBRARY_NEXTS_MS', 'async function openCompletionPlan(')} // 4b: its helpers sit above
    ${between('function continueCards(', 'async function loadContinue(')}
    this.loadLibrary = loadLibrary;`, ctx);
  return { ids, ctx, load: async () => { await ctx.loadLibrary(); await flush(); } };
}

test('L. U21-8: no layout shift on a cold Library or Settings (Chrome measured 0.091 and 0.052; now 0.0001 and 0.0016)', async () => {
  const p = libraryPage([SHOW]);
  const status = p.ids['#library-status'], form = p.ids['#library-form'];
  const loading = p.ctx.loadLibrary();
  assert.equal(status.textContent, 'Loading your library…', 'still said, for screen readers');
  assert.ok(status.classList.contains('visually-hidden'), 'before: on the line, pushing the grid down until the answer');
  assert.ok(!form.classList.contains('is-known'), '"Added by" keeps its place meanwhile');
  await loading;
  await flush();
  assert.ok(!status.classList.contains('visually-hidden'));
  assert.ok(form.classList.contains('is-known'), 'the answer decides whether "Added by" shows');
  const css = fs.readFileSync('app/static/styles.css', 'utf8');
  assert.match(css, /#library-form:not\(\.is-known\) #library-owner-wrap\[hidden\] \{ display:block !important; visibility:hidden; \}/);
  assert.match(css, /#system-cards\[aria-busy="true"\] \+ \.system-foot \{\s*visibility:\s*hidden;/);
  const system = between('async function loadSystem(', '// ---------- link a TV');
  assert.match(system, /root\.setAttribute\("aria-busy", "true"\)/);
  assert.match(system, /finally \{\s*root\.setAttribute\("aria-busy", "false"\);/);
});

// 4b (docs/STREAMING.md "4b: the Library's Continue watching"): the Library no longer names resume cards from its page's
// groups (U21-8's "Sandbox Show / Next: S2 E4"); its shelf is Home's, drawn by Home's continueCard from /api/playback.
test('L. U21-8 / 4b: the page\'s resume points draw no cards of their own; the shelf is Home\'s (nothing watched here)', async () => {
  const p = libraryPage([SHOW, LARKSPUR]);
  await p.load();
  const cards = () => p.ids['#library-grid'].querySelectorAll('.cw-card').map((c) => c.textContent);
  assert.deepEqual(cards(), [], 'before 4b: "Sandbox Show / Next: S2 E4", "Larkspur · S1 E2" from the page alone');
  // #1125 r1 (the desk's nit 6): what Home's answers say is drawn, each show once, named by Home's card: Larkspur's
  // resume point from /api/playback, Sandbox Show's next episode from next-up (its words, not the page's).
  p.ctx.cachedApi = (url) => Promise.resolve(url === '/api/playback'
    ? [{ media: { id: 20, title: 'Larkspur S01E02' }, position: 300, duration: 1800, played_at: 5, display: { kind: 'series', title_id: 'tt-larkspur' } }]
    : [{ title: { id: 'tt-sandbox' }, after_media_id: 7, show: 'Sandbox Show · S2 E4', played_at: 9, up_next: { words: 'Next: S2 E4' } },
      { title: { id: 'tt-larkspur' }, after_media_id: 19, show: 'Larkspur · S1 E2', played_at: 4 }]);
  await p.load();
  assert.deepEqual(cards(), ['Larkspur S01E02', 'Sandbox Show · S2 E4 / Next: S2 E4'], 'Larkspur once (its resume point leads), Sandbox Show\'s next episode');
});

function showCard(group) {
  const { h } = dom();
  const ctx = vm.createContext({
    h, state: { admin: false, library: { downloadsAvailable: true } }, icon: () => h('svg'),
    posterEl: (name) => h('span', { class: 'poster' }, name), collectionOpen() {}, openCompletionPlan() {}, warmCompletion() {}, openTitle() {},
    playButton: (m, { label }) => h('button', { class: 'btn' }, `Play ${label}`), primaryTarget: () => null,
    epShort: (s, e) => `S${s} E${e}`, $: () => null,
  });
  vm.runInContext(`${between('function fmtBytes(', 'function hueFor(')}
    ${between('function episodeCount(', 'function tag(')}
    ${between('function plural(', '// A season pack')}
    ${between('function tag(', '\n}\n')}\n}
    ${between('function libraryPlayFile(', 'function collectionMovie(')}
    this.collectionShow = collectionShow;`, ctx);
  return ctx.collectionShow(group);
}

test('L. U21-8: "23 missing" is said once, beside the meter; a show up to date keeps its tag', () => {
  const known = { ...SHOW, name: 'Mr Halfway', title: { id: 'tt8100001' }, metadata_available: true, year: '2018–2021',
    summary: { seasons: 3, ready: 3, specials_ready: 0, missing: 23, downloading: 0, upcoming: 0, unknown: 0, complete: false },
    seasons: [{ season: 1, ready: 3, missing: 3, downloading: 0, unknown: 0 }] };
  const card = showCard(known);
  assert.equal((words(card).match(/23 missing/gi) ?? []).length, 1, 'before: a "23 MISSING" tag and "23 missing" text');
  assert.equal(card.querySelector('.tag'), null);
  const done = showCard({ ...known, summary: { ...known.summary, missing: 0, complete: true } });
  assert.equal(done.querySelector('.tag').textContent, 'Up to date');
});

// ---------- S: Settings → Devices (the real devicesPanel)

function devices(rows, page = []) {
  const { document, h } = dom();
  const asked = [], toasts = [];
  const ctx = vm.createContext({
    h, document, Promise, Map, Set, Intl, Date, icon: () => h('svg'),
    api: async (url, opts) => { asked.push([opts?.method ?? 'GET', url]); return url === '/api/auth/devices' && !opts ? JSON.parse(JSON.stringify(rows)) : null; },
    panel: (_icon, title, ...kids) => h('section', { class: 'panel' }, h('h2', {}, title), ...kids),
    toast: (m) => toasts.push(m), formDialog: (o) => { dialogs.push(o); }, signOut() {},
    state: { generation: 0, username: 'sbx' }, ours: () => () => true, // day 32 r5: settings.js's account guard
    pageHas: (name) => page.includes(name),
  });
  const dialogs = [];
  vm.runInContext(`${between('const DATE_FORMAT = ', '// A small modal form')}
    ${SOURCE.includes('function deviceGroups(') ? between('function deviceGroups(', '// ---------- accounts') : SOURCE.includes('function devicesPanel(') ? between('function devicesPanel(', '// ---------- accounts') : devicesCode()}
    this.devicesPanel = devicesPanel;`, ctx);
  return { panel: ctx.devicesPanel(), asked, toasts, dialogs };
}
const T0 = Date.now() / 1000;
const signIn = (id, client, kind, ago, current = false) => ({ id, kind, client, created_at: T0 - ago - 3600, last_seen_at: T0 - ago, expires_at: T0 + 9e6, current });

test('S. the public demo: Connect your phone only, and the list its accounts may not read is never asked for', () => {
  const { panel, asked } = devices([], ['demo']);
  assert.match(words(panel), /Connect your phone/);
  assert.doesNotMatch(words(panel), /Link a TV|Sign out|unavailable/);
  assert.deepEqual(asked, []);
});

test('S. U21-8: one row per browser, with how many sign-ins; a group signs out its older sign-ins, or all of them after a confirmation', async () => {
  const rows = [signIn(1, 'Chrome on Windows', 'web', 10, true)];
  for (let i = 0; i < 8; i++) rows.push(signIn(10 + i, 'Static app on iPhone', 'web', 60 * (i + 1)));
  for (let i = 0; i < 5; i++) rows.push(signIn(30 + i, 'Chrome on Windows', 'web', 120 * (i + 1)));
  const d = devices(rows);
  await flush();
  const list = d.panel.querySelectorAll('.device-row');
  assert.equal(list.length, 3, 'before: 14 rows');
  assert.deepEqual(list.map((r) => words(r.querySelector('strong'))), ['Chrome on Windows This device', 'Static app on iPhone', 'Chrome on Windows']);
  assert.match(words(list[1]), /Last used 1 min ago · 8 sign-ins/);
  assert.match(words(list[2]), /· 5 sign-ins/);
  // Day 21 review fix 2: the group's main action ends its older sign-ins and keeps the newest (two "Chrome on Windows"
  // laptops are one row: before, one Sign out signed both out with no question).
  const [out, all] = list[1].querySelectorAll('button');
  assert.equal(words(out), 'Sign out 7 older sign-ins');
  assert.equal(out.getAttribute('aria-label'), 'Sign out 7 older sign-ins of Static app on iPhone, keeping the newest');
  out.click();
  await flush();
  const deletes = () => d.asked.filter(([m]) => m === 'DELETE').map(([, u]) => u);
  assert.deepEqual(deletes(), rows.slice(2, 9).map((r) => `/api/auth/devices/${r.id}`), 'the older ones, never the newest or this device');
  assert.equal(d.toasts[0], 'Signed out 7 older sign-ins of Static app on iPhone. The newest stays signed in.');
  // All of them: only after a confirmation that names the count.
  assert.equal(words(all), 'Sign out all');
  all.click();
  await flush();
  assert.equal(deletes().length, 7, 'nothing more before the confirmation');
  assert.equal(d.dialogs[0].title, 'Sign out all 8 sign-ins of Static app on iPhone?');
  assert.equal(d.dialogs[0].text, 'Each will need to sign in again, including the one used most recently.'); // day 22: the title has the count; no "Every browser"
  await d.dialogs[0].submit();
  assert.deepEqual(deletes().slice(7), rows.slice(1, 9).map((r) => `/api/auth/devices/${r.id}`), 'every sign-in it counted, never this device');
  assert.equal(d.toasts[1], 'Static app on iPhone signed out (8 sign-ins).');
  assert.match(devicesCode(), /\(\$\{count\} \$\{count === 1 \? "sign-in" : "sign-ins"\}\)/,
    '"Sign out everywhere else" counts sign-ins, which is what the server signs out');
});

test('S. review fix 2: two TVs with the same name are a row each, and Sign out signs out only that one; a single browser keeps its plain Sign out', async () => {
  const rows = [signIn(1, 'Chrome on Windows', 'web', 10, true), signIn(40, 'Samsung TV', 'device', 30),
    signIn(41, 'Samsung TV', 'device', 90), signIn(50, 'Safari on Mac', 'web', 200)];
  const d = devices(rows);
  await flush();
  const list = d.panel.querySelectorAll('.device-row');
  assert.deepEqual(list.map((r) => words(r.querySelector('strong'))), ['Chrome on Windows This device', 'Samsung TV', 'Samsung TV', 'Safari on Mac'],
    'before: the two TVs were one row of "2 sign-ins"');
  assert.ok(!list.some((r) => /sign-ins/.test(words(r))), 'no counts');
  assert.deepEqual(list.slice(1).map((r) => r.querySelectorAll('button').map(words)), [['Sign out'], ['Sign out'], ['Sign out']]);
  list[2].querySelector('button').click();
  await flush();
  assert.deepEqual(d.asked.filter(([m]) => m === 'DELETE'), [['DELETE', '/api/auth/devices/41']], 'only the TV pressed');
  assert.equal(d.toasts[0], 'Samsung TV signed out.');
  assert.equal(d.dialogs.length, 0);
});

// ---------- D: Downloads (PT-71's `removed`), and the activity log

function downloadsPage(answers) {
  const { document, h } = dom();
  const el = {};
  for (const sel of ['#torrent-list', '#downloads-status', '#speed-down', '#speed-up', '#active-count', '#view-downloads .stats', '#add-panel']) el[sel] = h('div', {});
  const page = h('section', {}, el['#torrent-list']);
  page.root = true;
  // The list's parent as a browser has it: insertBefore after the list.
  page.insertBefore = (n, ref) => { page.append(n); return n; };
  el['#torrent-list'].parentElement = page;
  let i = 0;
  const ctx = vm.createContext({
    state: { admin: false }, h, document, icon: () => h('svg'), $: (sel) => el[sel], emptyState() {}, renderTorrents() {},
    fmtSpeed: (n) => `${n} B/s`, downloadsActive: true, DOWNLOADS_BUSY_MS: 3000, DOWNLOADS_IDLE_MS: 15000,
    api: () => Promise.resolve(JSON.parse(JSON.stringify(answers[Math.min(i++, answers.length - 1)]))),
  });
  vm.runInContext(`let downloadsRequest = null, downloadsDelay = 0;\n${between('async function updateDownloads(', '\nfunction ')}
    ${dlBetween('// Day 21 (PT-71', '// Rows are keyed by hash')}
    ${DL_VIEW}
    globalThis.run = (request) => { downloadsRequest = request; return updateDownloads(false, request); };`, ctx);
  return { run: () => ctx.run({ controller: new AbortController() }), page, box: () => page.querySelector('.downloads-removed') };
}
const NEVER = 'This download never found its details and was removed.';
const answer = (removed) => ({ torrents: [], transfer: { dl_info_speed: 0, up_info_speed: 0 }, removed });

test('D. PT-71: a magnet the NAS removed is one quiet line, with Find another copy; never a hash', async () => {
  const removed = [{ title: 'Nosferatu (1922)', removed_at: T0 - 600, message: NEVER }, { title: 'A download', removed_at: T0 - 900, message: NEVER }];
  const p = downloadsPage([answer(removed)]);
  await p.run();
  const box = p.box();
  assert.ok(box && !box.hidden, 'before: not shown at all');
  const lines = box.querySelectorAll('li.removed-row');
  assert.deepEqual(lines.map((l) => words(l.querySelector('p'))), [`Nosferatu (1922) : ${NEVER}`, `A download : ${NEVER}`]);
  assert.equal(lines[0].querySelector('a').getAttribute('href'), '#/search?q=Nosferatu', 'the search Downloads\' own rows offer');
  assert.doesNotMatch(words(box), /[0-9a-f]{40}/i);
  // Review fix 5: a nameless magnet (the server's placeholder "A download") offers no search (before: q=A%20download).
  assert.equal(lines[1].querySelector('a'), null, 'no Find another copy for the placeholder');
  assert.ok(lines[1].querySelector('button'), 'its dismiss stays');
});

test('D. review fix 5: a removed line with no title at all (null) says "A download", offers no search, and names it in its dismiss', async () => {
  const p = downloadsPage([answer([{ title: null, removed_at: T0 - 600, message: NEVER }])]);
  await p.run();
  const line = p.box().querySelector('li.removed-row');
  assert.equal(words(line.querySelector('p')), `A download : ${NEVER}`);
  assert.equal(line.querySelector('a'), null);
  assert.equal(line.querySelector('button').getAttribute('aria-label'), 'Dismiss the note about a download');
});

test('D. PT-71: dismissed for this visit; a poll that says the same writes nothing; none, nothing shown', async () => {
  const removed = [{ title: 'Nosferatu (1922)', removed_at: T0 - 600, message: NEVER }];
  const p = downloadsPage([answer(removed), answer(removed), answer(removed), answer([])]);
  await p.run();
  const box = p.box(), writes = box.writes;
  await p.run();
  assert.equal(box.writes, writes, 'the 3 s poll touches nothing a screen reader reads');
  box.querySelector('button').click();
  assert.equal(box.hidden, true, 'dismissed');
  await p.run();
  assert.equal(box.hidden, true, 'and stays so while the server still lists it');
  const q = downloadsPage([answer([])]);
  await q.run();
  assert.ok(!q.box() || q.box().hidden, 'nothing removed: nothing shown');
});

test('D. PT-71: the activity log says it in words, not "expire magnet"', () => {
  // The activity log is the administrator's own file since the lean pass (day 31).
  const accounts = fs.readFileSync('app/static/accounts.js', 'utf8');
  const ACTIVITY = vm.runInContext(`${accounts.slice(accounts.indexOf('const ACTIVITY = {'), accounts.indexOf('const ACTIVITY_PAGE'))}; ACTIVITY`, vm.createContext({}));
  assert.equal(ACTIVITY['expire-magnet']?.('Nosferatu (1922)'), 'added Nosferatu (1922), which never found its details in 30 min; it was removed');
  assert.equal(ACTIVITY['expire-magnet']?.(''), 'added a download, which never found its details in 30 min; it was removed');
});
