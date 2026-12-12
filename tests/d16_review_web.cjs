'use strict';
// Day 16 review fixes, web and Android team (docs/IOS-PLAYBACK.md "Day 16 review fixes").
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d16_review_web.cjs
// L  the Library grid waited for /api/playback and /api/playback/next-up before drawing anything; the server's next-
//    episode look-up can take NEXT_WAIT_SECONDS (2.5 s). Now the grid waits at most LIBRARY_NEXTS_MS (300 ms) past its
//    own answer, and late next episodes join the drawn Continue watching shelf.
// T  a finger tap on a search suggestion chooses on touchend and cancels the click; an engine that still sends that
//    click chose twice (two openSearchHit). A click right after a tap's choice is now that tap's. The owner's
//    favourite path starts here: one tap opens the title once.
// H  Library health's Check again kept its 1 s and 5 s intervals after Settings was left, and Settings opened again
//    meanwhile offered Check again for the same file. The intervals stop when the panel is left; the reopened panel
//    draws the row busy, follows the same check and says its outcome.
// L runs the real loadLibrary and continueCards in a vm; T the real attachTypeahead; H loadSystem's real Library
// health code, drawn twice on one `state` (Settings left and opened again).
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

// D16R_APP: another app.js to run these against (the code before this change, to see them fail there).
const SOURCE = fs.readFileSync(process.env.D16R_APP || 'app/static/app.js', 'utf8');
const between = (from, to) => {
  const at = SOURCE.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  const end = SOURCE.indexOf(to, at);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return SOURCE.slice(at, end);
};
// Day 37 lean: Settings' page (Library health's panel) is system.js's.
const SYSTEM = fs.readFileSync(process.env.D16R_SYSTEM || 'app/static/system.js', 'utf8');
const sysBetween = (from, to) => SYSTEM.slice(SYSTEM.indexOf(from), SYSTEM.indexOf(to, SYSTEM.indexOf(from)));
const flush = async () => { for (let i = 0; i < 10; i++) await new Promise(setImmediate); };

// ---------- a small DOM (tests/d16_web2.cjs's, with replaceWith and prepend)

function dom() {
  const document = { activeElement: null, body: null, createElement: () => ({ canPlayType: () => '' }) };
  const parse = (sel) => {
    const tag = /^[a-z]+/.exec(sel)?.[0] ?? null;
    const classes = [...sel.matchAll(/\.([\w-]+)/g)].map((m) => m[1]);
    const attrs = [...sel.matchAll(/\[([\w-]+)(?:="([^"]*)"|=([^\]]*))?\]/g)].map((m) => [m[1], m[2] ?? m[3]]);
    return (n) => (!tag || n.tag === tag) && classes.every((c) => n.classes().includes(c))
      && attrs.every(([k, v]) => (v === undefined ? k in n.attrs : String(n.attrs[k]) === v));
  };
  const kebab = (k) => k.replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`);
  class El {
    constructor(tag, attrs = {}, kids = []) {
      this.tag = tag; this.attrs = {}; this.listeners = {}; this.parent = null; this.kids = []; this.style = {};
      this.classList = { add() {}, remove() {}, toggle() {}, contains: () => false };
      for (const [k, v] of Object.entries(attrs ?? {})) {
        if (v === null || v === undefined || v === false) continue;
        if (k === 'dataset') Object.assign(this.dataset, v);
        else if (k.startsWith('on')) this.addEventListener(k.slice(2), v);
        else this.attrs[k] = v === true ? '' : String(v);
      }
      this.append(...kids);
    }
    classes() { return String(this.attrs.class ?? '').split(/\s+/).filter(Boolean); }
    get hidden() { return 'hidden' in this.attrs; }
    set hidden(v) { if (v) this.attrs.hidden = ''; else delete this.attrs.hidden; }
    get disabled() { return 'disabled' in this.attrs; }
    set disabled(v) { if (v) this.attrs.disabled = ''; else delete this.attrs.disabled; }
    get dataset() {
      const el = this;
      return new Proxy({}, {
        get: (_, k) => el.attrs[`data-${kebab(String(k))}`],
        set: (_, k, v) => { el.attrs[`data-${kebab(String(k))}`] = String(v); return true; },
      });
    }
    get value() { return this.attrs.value ?? ''; }
    set value(v) { this.attrs.value = String(v); }
    get children() { return this.kids.filter((k) => k instanceof El); }
    get textContent() { return this.kids.map((k) => (k instanceof El ? k.textContent : String(k))).join(''); }
    set textContent(v) { this.replaceChildren(...(v === '' || v == null ? [] : [String(v)])); }
    get isConnected() { return this.root || !!this.parent?.isConnected; }
    adopt(k) {
      if (k instanceof El) { k.parent?.kids.splice(k.parent.kids.indexOf(k), 1); k.parent = this; return k; }
      return String(k);
    }
    append(...kids) {
      for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) this.kids.push(this.adopt(k));
    }
    prepend(...kids) { this.kids.unshift(...kids.flat().filter((k) => k != null && k !== false).map((k) => this.adopt(k))); }
    replaceWith(...kids) {
      const p = this.parent, at = p.kids.indexOf(this);
      p.kids.splice(at, 1); this.parent = null;
      p.kids.splice(at, 0, ...kids.map((k) => p.adopt(k)));
    }
    replaceChildren(...kids) { for (const k of this.kids) if (k instanceof El) k.parent = null; this.kids = []; this.append(...kids); }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return this.attrs[k] ?? null; }
    removeAttribute(k) { delete this.attrs[k]; }
    addEventListener(name, fn) { (this.listeners[name] ??= []).push(fn); }
    click() { for (const fn of this.listeners.click ?? []) fn({ target: this, preventDefault() {} }); }
    all(sel, test = parse(sel), out = []) { for (const k of this.children) { if (test(k)) out.push(k); k.all(sel, test, out); } return out; }
    querySelector(sel) { return this.all(sel)[0] ?? null; }
    querySelectorAll(sel) { return this.all(sel); }
    closest(sel) { const test = parse(sel); let n = this; while (n && !test(n)) n = n.parent; return n ?? null; }
    contains(n) { while (n) { if (n === this) return true; n = n.parent; } return false; }
    focus() { document.activeElement = this; }
    scrollIntoView() {}
  }
  const h = (tag, attrs, ...kids) => new El(tag, attrs, kids);
  return { document, El, h };
}

// A virtual clock: Date.now, setTimeout and setInterval, moved on by `advance`.
function clock(start = 1_700_000_000_000) {
  let now = start, nextId = 1;
  const timers = [];
  const add = (fn, ms, every) => { const id = nextId++; timers.push({ id, fn, ms, every, due: now + ms }); return id; };
  const remove = (id) => { const at = timers.findIndex((t) => t.id === id); if (at >= 0) timers.splice(at, 1); };
  return {
    timers, now: () => now,
    Date: class extends Date { constructor(...a) { super(...(a.length ? a : [now])); } static now() { return now; } },
    setTimeout: (fn, ms = 0) => add(fn, ms, false), clearTimeout: remove,
    setInterval: (fn, ms) => add(fn, ms, true), clearInterval: remove,
    advance: async (ms) => {
      const end = now + ms;
      await flush(); // timers the code sets once its awaited answers are in
      for (;;) {
        timers.sort((a, b) => a.due - b.due || a.id - b.id);
        const t = timers[0];
        if (!t || t.due > end) break;
        now = t.due;
        if (t.every) t.due += t.ms; else timers.shift();
        t.fn(); await flush();
      }
      now = end;
      await flush();
    },
  };
}

const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; };

// ---------- L: the Library grid and Continue watching's next episodes

const LIBRARY = {
  total: 2, errors: [], downloads_available: true, stats: { contributors: [], files: 2 },
  items: [
    { kind: 'movie', name: 'Paper club', title: { id: 'tt8100003' }, resume: { media: { id: 78636 }, season: null, episodes: [] } },
    { kind: 'series', name: 'Larkspur', title: { id: 'tt8100002' } },
  ],
};
// Mr Halfway's next episode after S1 E3 watched to its end (the server's /api/playback/next-up).
const NEXT_UP = [{ title: { id: 'tt8100001' }, after_media_id: 501, show: 'Mr Halfway · S1 E4', played_at: 5 }];

function libraryPage({ library = LIBRARY } = {}) {
  const { document, h } = dom();
  const c = clock();
  const ids = {};
  for (const id of ['library-grid', 'library-overview', 'library-status', 'library-notice', 'library-owner', 'library-owner-wrap',
    'library-pager', 'library-page-label', 'library-q', 'library-sort', 'library-completion', 'library-kind',
    'library-form']) ids[`#${id}`] = h('div', { id }); // day 21: loadLibrary marks the form `is-known` (U21-8, no layout shift)
  ids['#library-pager'].append(h('button', { 'data-page': 'prev' }), h('button', { 'data-page': 'next' }));
  ids['#library-grid'].root = true;
  const playback = deferred(), nextUp = deferred();
  const asked = [];
  const ctx = vm.createContext({
    document, h, Promise, Map, Set, URLSearchParams, AbortController, AbortSignal,
    Date: c.Date, setTimeout: c.setTimeout, clearTimeout: c.clearTimeout,
    $: (sel, root) => (root ? root.querySelector(sel) : ids[sel]),
    state: { library: { seq: 0, page: 1, controller: null } },
    syncPageUrl() {}, libraryOverview: () => [], skeletons() {}, syncLibraryFilterButton() {},
    routeSignal: () => new AbortController().signal, HOME_TTL: 60000,
    api: (url) => { asked.push(url); return Promise.resolve(JSON.parse(JSON.stringify(library))); },
    cachedApi: (url) => { asked.push(url); return url === '/api/playback' ? playback.promise : nextUp.promise; },
    continueCard: (media, p) => h('article', { class: 'cw-card' }, media.title ?? p.media?.title ?? ''),
    shelf: (label, cards) => h('section', { class: 'shelf', 'aria-label': label }, ...cards),
    epShort: (s, e) => `S${s} E${e}`,
    collectionShow: (g) => h('article', { class: 'show' }, g.name), collectionMovie: (g) => h('article', { class: 'film' }, g.name),
    libraryFiltersActive: () => false, emptyState: (el, o) => el.replaceChildren(h('div', { class: 'empty' }, o.title)),
    clearLibraryFilters() {}, isAbort: (ex) => ex?.name === 'AbortError', report() {},
  });
  // LIBRARY_NEXTS_MS is new with this change: the code before it has none (and no wait).
  vm.runInContext(`${SOURCE.includes('const LIBRARY_NEXTS_MS') ? between('const LIBRARY_NEXTS_MS', 'async function loadLibrary(') : ''}
    ${between('async function loadLibrary(', 'async function openCompletionPlan(')}
    ${between('function continueCards(', 'async function loadContinue(')}
    this.loadLibrary = loadLibrary;`, ctx);
  const grid = ids['#library-grid'];
  return {
    c, ctx, grid, asked, playback, nextUp,
    load: () => ctx.loadLibrary(),
    // What the grid shows, top to bottom: the shelf's cards, then each section's titles.
    shown: () => grid.children.map((n) => (n.classes().includes('library-continue')
      ? `continue: ${n.querySelectorAll('.cw-card').map((a) => a.textContent).join(', ')}`
      : n.classes().includes('collection-section') ? `section: ${n.querySelectorAll('article').map((a) => a.textContent).join(', ')}` : n.textContent)),
    busy: () => grid.getAttribute('aria-busy'),
  };
}

test('L. a slow next-episode look-up no longer holds the Library grid: drawn 300 ms after its answer, the shelf fills in', async () => {
  const p = libraryPage();
  const loading = p.load();
  await flush();
  assert.deepEqual(p.shown(), [], 'nothing yet: the grid waits a moment for the next episodes');
  await p.c.advance(299);
  assert.deepEqual(p.shown(), []);
  await p.c.advance(1);
  // Before: the grid waited for both reads (up to NEXT_WAIT_SECONDS, 2.5 s, on a slow catalog), the page blank.
  assert.equal(p.busy(), 'false', 'drawn at 300 ms, not at the next-episode look-up\'s 2.5 s');
  assert.deepEqual(p.shown(), ['continue: Paper club', 'section: Larkspur', 'section: Paper club']);
  await loading;
  // 2.2 s later the server answers: Mr Halfway's next episode joins the shelf, in place, above the same sections.
  await p.c.advance(2200);
  p.playback.resolve([]);
  p.nextUp.resolve(NEXT_UP);
  await flush();
  assert.deepEqual(p.shown(), ['continue: Paper club, Mr Halfway · S1 E4', 'section: Larkspur', 'section: Paper club']);
  assert.equal(p.grid.querySelectorAll('.library-continue').length, 1, 'one shelf, replaced in place');
});

test('L. quick next episodes (cached for a minute after Home) still come in the grid\'s one swap, with no wait', async () => {
  const p = libraryPage();
  p.playback.resolve([]);
  p.nextUp.resolve(NEXT_UP);
  await p.load();
  assert.deepEqual(p.shown(), ['continue: Paper club, Mr Halfway · S1 E4', 'section: Larkspur', 'section: Paper club']);
  assert.equal(p.c.now() - 1_700_000_000_000, 0, 'no virtual time passed');
});

test('L. late next episodes: a shelf comes in above the sections when there was none; nothing after a newer load', async () => {
  const none = libraryPage({ library: { ...LIBRARY, items: [LIBRARY.items[1]] } }); // no resume point here
  const loading = none.load();
  await none.c.advance(300);
  await loading;
  assert.deepEqual(none.shown(), ['section: Larkspur'], 'no empty shelf meanwhile');
  none.playback.resolve([]);
  none.nextUp.resolve(NEXT_UP);
  await flush();
  assert.deepEqual(none.shown(), ['continue: Mr Halfway · S1 E4', 'section: Larkspur']);
  // A filter or page changed meanwhile (seq): the old answer adds nothing to the new grid.
  const old = libraryPage();
  const first = old.load();
  await old.c.advance(300);
  await first;
  old.ctx.state.library.seq++;
  old.nextUp.resolve(NEXT_UP);
  old.playback.resolve([]);
  await flush();
  assert.deepEqual(old.shown(), ['continue: Paper club', 'section: Larkspur', 'section: Paper club']);
  // Nothing to add (no next episodes, or the reads failed): the drawn shelf stays as it is (its scroll too).
  const same = libraryPage();
  const third = same.load();
  await same.c.advance(300);
  await third;
  const shelf = same.grid.querySelector('.library-continue');
  same.playback.resolve([]);
  same.nextUp.resolve([]);
  await flush();
  assert.equal(same.grid.querySelector('.library-continue'), shelf, 'the same shelf element');
});

// ---------- T: a tap on a search suggestion chooses once (the owner's favourite path's first step)

function typeahead() {
  const { document, El, h } = dom();
  const c = clock();
  const opened = [], searched = [];
  const pending = [];
  const ctx = vm.createContext({
    document, h, icon: () => h('svg'), Promise, Map, Set, URLSearchParams, AbortController, Date: c.Date,
    setTimeout: (fn) => { pending.push(fn); return pending.length; }, clearTimeout() {},
    warmReleases: async () => {}, // day 23: a pause warms the top suggestion
    localSuggest: () => new Promise(() => {}), // day 24's local index never answers here (tests/d24_suggest.cjs)
    searchGroup: async (key) => ({ items: key === 'movie' ? [{ title: 'The Matrix', year: '1999', id: 'tt0133093', kind: 'movie', match: 'exact' },
      { title: 'The Matrix Reloaded', year: '2003', id: 'tt0234215', kind: 'movie', match: 'prefix' }] : [], corrected: '' }),
    openSearchHit: (key, item) => opened.push(`${key}:${item.title}`), submitSearch: (q) => searched.push(q), clearSearch() {},
    state: { view: 'home' }, sessionGeneration: 0,
  });
  vm.runInContext(`const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
    ${between('const SEARCH_GROUPS = [', '// Cards a results group shows.')}
    ${between('function librarySplit(', '// The groups\' order')}
    ${between('const SEARCH_MATCH_RANK = ', 'const search = ')}
    const search = { seq: 0, suggestSeq: 0, timer: null };
    ${between('// Typeahead suggestions, for the app bar box', 'function submitSearch(')}
    this.attachTypeahead = attachTypeahead;`, ctx);
  const form = new El('form'), input = new El('input'), list = new El('div', { id: 'search-suggest', role: 'listbox', hidden: true });
  form.append(input, list);
  input.focus = () => { document.activeElement = input; };
  ctx.attachTypeahead(form, input, list);
  const send = (node, name, event = {}) => {
    let prevented = false;
    const e = { target: node, touches: [], changedTouches: [], preventDefault() { prevented = true; }, ...event };
    for (let n = node; n; n = n.parent) for (const fn of n.listeners[name] ?? []) fn(e);
    return prevented;
  };
  const at = (x, y) => [{ clientX: x, clientY: y }];
  return {
    c, opened, searched, list, input,
    type: async (q) => {
      input.focus(); input.value = q; send(input, 'input');
      while (pending.length) pending.shift()();
      await flush();
    },
    options: () => list.querySelectorAll('[role=option]'),
    // An engine that sends the click even after a cancelled touchend, on what was under the finger.
    tapAndClick: (option, clickAfter = 0) => {
      send(option, 'pointerdown');
      send(option, 'touchstart', { touches: at(100, 100) });
      send(option, 'pointerup');
      const cancelled = send(option, 'touchend', { changedTouches: at(100, 100) });
      return { cancelled, click: async () => { await c.advance(clickAfter); send(option, 'click'); } };
    },
    mouse: (option) => { send(option, 'pointerdown'); send(option, 'mousedown'); send(option, 'click'); },
    key: (key) => send(input, 'keydown', { key, stopPropagation() {} }),
  };
}

test('T. favourite path: a tap whose engine still sends the click opens the title once, not twice', async () => {
  const p = typeahead();
  await p.type('the matrix');
  const tap = p.tapAndClick(p.options()[0]);
  assert.equal(tap.cancelled, true, 'the tap chose on touchend');
  assert.deepEqual(p.opened, ['movie:The Matrix']);
  await tap.click();
  // Before: the click's own choose ran too (items still held the pick): two openSearchHit for one tap.
  assert.deepEqual(p.opened, ['movie:The Matrix'], 'one tap, one title opened');
  // "See all results" by a tap: one search.
  const all = typeahead();
  await all.type('the matrix');
  await all.tapAndClick(all.options().at(-1), 300).click();
  assert.deepEqual(all.searched, ['the matrix']);
});

test('T. the mouse and the keyboard choose as before, also after a tap', async () => {
  const m = typeahead();
  await m.type('the matrix');
  m.mouse(m.options()[1]);
  assert.deepEqual(m.opened, ['movie:The Matrix Reloaded'], 'a click with no tap before it chooses');
  const k = typeahead();
  await k.type('the matrix');
  k.key('ArrowDown'); k.key('Enter');
  assert.deepEqual(k.opened, ['movie:The Matrix']);
  // A tap, then the list up again (typed on) and a mouse click a second later: that click is the viewer's own.
  const t = typeahead();
  await t.type('the matrix');
  t.tapAndClick(t.options()[0]);
  await t.c.advance(1000);
  await t.type('the matrix r');
  // Day 24 (U23-8): Reloaded, shown at once from the earlier answer, keeps the top row; the fake's Matrix goes below.
  assert.equal(t.options().length, 3);
  t.mouse(t.options()[0]);
  assert.deepEqual(t.opened, ['movie:The Matrix', 'movie:The Matrix Reloaded']);
});

// ---------- H: Library health's Check again, Settings left and opened again

const KINFALL = { id: 34004, title: 'Kinfall', subtitle: '', status: 'bad', size: 1, checked_at: 1,
  issues: [{ code: 'truncated', severity: 'bad', message: 'The file stops at 12:04 of 2:07:40; the rest is missing' }],
  replace: { kind: 'movie', title_id: 'tt8100020' }, played: [] };
const VESPER = { ...KINFALL, id: 501, title: 'Vesper', status: 'warning',
  issues: [{ code: 'audio_ends', severity: 'warning', message: 'Audio stops at 1:58:01 of 2:00:12, near the end' }] };

// The real Library health code on one `state` (the page's), drawn into a fake #view-system that can be hidden; each
// `open()` is loadSystem's panel again (Settings opened).
function settings() {
  const { document, h } = dom();
  const c = clock();
  const answer = { counts: { ok: 70, bad: 1, warning: 1 }, total: 72, checked: 72, checking: null, items: [KINFALL, VESPER] };
  const asked = [], checks = [];
  const ctx = vm.createContext({
    document, h, icon: () => h('svg'), state: { admin: true }, Date: c.Date,
    setInterval: c.setInterval, clearInterval: c.clearInterval, setTimeout: c.setTimeout, clearTimeout: c.clearTimeout,
    api: (url, opts = {}) => {
      asked.push(`${opts.method ?? 'GET'} ${url}`);
      if (url === '/api/health') return Promise.resolve(JSON.parse(JSON.stringify(answer)));
      if (url.endsWith('/health/check')) return new Promise((resolve, reject) => checks.push({ url, resolve, reject }));
      return Promise.resolve(null);
    },
    libraryHealth: (fresh) => { asked.push(`libraryHealth${fresh ? ' fresh' : ''}`); return Promise.resolve(JSON.parse(JSON.stringify(answer))); },
    toast() {}, openTitle() {}, timeEl: () => h('time'), playerReportsList: () => [],
  });
  vm.runInContext(`const HEALTH_URL = "/api/health";
    ${between('const healthWords = ', 'const warmedPlayback')}
    ${between('function fmtClock(', 'function sheetFor(')}
    function panel() {
      ${sysBetween('  const healthBox = h("div", { class: "health-list" }', '  if (state.admin) showHealth();')}
      return { healthBox, showHealth };
    }
    this.panel = panel;`, ctx);
  const view = h('section', { id: 'view-system' }), cards = h('div', { id: 'system-cards' });
  view.append(cards);
  view.root = true;
  const page = (box) => {
    const row = (id) => box.querySelector(`.health-row[data-id="${id}"]`);
    return {
      box, row,
      again: (id) => row(id)?.querySelector('.health-actions')?.children.at(-1),
      progress: (id) => {
        const p = row(id)?.querySelector('.health-progress');
        return p && { hidden: p.hidden, words: p.querySelector('.health-progress-words').textContent, time: p.querySelector('.health-progress-time').textContent };
      },
      done: () => { const d = box.querySelector('.health-done'); return d && !d.hidden ? d.textContent : null; },
    };
  };
  return {
    c, answer, asked, checks, view, document,
    open: async () => {
      view.hidden = false;
      const { healthBox, showHealth } = ctx.panel();
      cards.replaceChildren(healthBox); // loadSystem draws its groups afresh
      await showHealth();
      await flush();
      return page(healthBox);
    },
    leave: () => { view.hidden = true; }, // another page: route() hides the Settings view
    polls: () => asked.filter((a) => a === 'GET /api/health').length,
  };
}

test('H. leaving Settings stops the ticking and asking; Settings opened again shows the same check busy, not Check again', async () => {
  const s = settings();
  const first = await s.open();
  first.again(34004).click();
  await flush();
  s.answer.checking = 34004;
  await s.c.advance(12000);
  assert.equal(s.c.timers.length, 2, 'ticking and asking while Settings shows');
  assert.match(first.progress(34004).words, /^Checking now/);
  s.leave();
  const polls = s.polls();
  await s.c.advance(30000);
  // Before: both intervals ran on (the 5 s ask kept asking while the view was only hidden) until the POST answered.
  assert.equal(s.c.timers.length, 0, 'no ticking or asking once Settings is left');
  assert.equal(s.polls(), polls, 'no /api/health asks while away');
  // Settings opened again 42 s in, the check still running on the server.
  const again = await s.open();
  const btn = again.again(34004);
  // Before: a new panel knew nothing of it, and offered Check again for the same file.
  assert.equal(btn.disabled, true, 'the reopened panel draws the row busy');
  assert.equal(btn.textContent, 'Checking…');
  assert.ok(btn.querySelector('.btn-spinner'));
  assert.equal(again.progress(34004).hidden, false);
  assert.match(again.progress(34004).words, /^Checking now/, 'the last true words');
  assert.equal(again.progress(34004).time, ' · 0:42 so far', 'the time since it was asked, not since Settings opened');
  btn.click();
  assert.equal(s.checks.length, 1, 'no second check of the same file');
  // The reopened panel follows it: time and words go on, and it says the outcome.
  await s.c.advance(5000);
  assert.equal(again.progress(34004).time, ' · 0:47 so far');
  assert.ok(s.polls() > polls, 'it asks the checker again');
  s.answer.items = [VESPER];
  s.checks[0].resolve({ status: 'ok', issues: [] });
  await flush();
  assert.equal(again.done(), '“Kinfall” checked in 0:47: no problems found now (was damaged).');
  assert.equal(first.done(), null, 'the old panel says nothing');
  assert.equal(again.row(34004), null, 'the file left the list');
  assert.equal(s.c.timers.length, 0, 'nothing left behind');
});

test('H. a check that finishes while Settings is away: the next panel draws from a fresh answer, Check again is back', async () => {
  const s = settings();
  const first = await s.open();
  first.again(34004).click();
  await s.c.advance(3000);
  s.leave();
  await s.c.advance(2000);
  assert.equal(s.c.timers.length, 0);
  s.checks[0].resolve({ status: 'bad', issues: KINFALL.issues });
  await flush();
  assert.ok(s.asked.includes('libraryHealth fresh'), 'the cached answer is refreshed for the next panel');
  const again = await s.open();
  assert.equal(again.again(34004).disabled, false);
  assert.equal(again.again(34004).textContent, 'Check again');
  assert.equal(again.progress(34004).hidden, true, 'no busy words for a check that has finished');
  // Staying on Settings is as before: one panel ticks, asks and says the outcome.
  again.again(501).click();
  await s.c.advance(4000);
  assert.equal(s.c.timers.length, 2);
  s.checks[1].resolve({ status: 'bad', issues: [{ severity: 'bad', message: 'Audio stops at 8:13 of 2:00:12' }] });
  await flush();
  assert.equal(again.done(), '“Vesper” checked in 0:04: now damaged (was a possible problem). Audio stops at 8:13 of 2:00:12.');
  assert.equal(s.c.timers.length, 0);
});
