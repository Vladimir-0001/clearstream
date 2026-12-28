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
// 4b (docs/STREAMING.md "4b: the Library's Continue watching"), the evening walk on a real iPhone:
//    A  the Library tapped 2.8 s after the player's close drew the shelf from before the close (another show first,
//       tonight's episode missing) until its own reads answered. The close now asks them; until they are in, the
//       shelf is placeholders (at most LIBRARY_CLOSE_WAIT_MS, 1.5 s, then the last shelf drawn), never the old order.
//    B  the shelf took its resume points from the 24 titles of the loaded page, in the library's sort: a film off the
//       page was missing while Home offered it. It is now Home's: "Pick up where you left off" (continueLead) then
//       Home's row (continueCards), from /api/playback and next-up, however big the library is.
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
    { kind: 'movie', name: 'Paper club', title: { id: 'tt8100003' } },
    { kind: 'series', name: 'Larkspur', title: { id: 'tt8100002' } },
  ],
};
// Mr Halfway's next episode after S1 E3 watched to its end (the server's /api/playback/next-up).
const NEXT_UP = [{ title: { id: 'tt8100001' }, after_media_id: 501, show: 'Mr Halfway · S1 E4', played_at: 5 }];
// 4b: what /api/playback says is being watched (Home's source, and now the Library's shelf's).
const PLAYING = [{ media: { id: 78636, title: 'Paper club' }, position: 600, duration: 8000, played_at: 9 }];

function libraryPage({ library = LIBRARY, known = [PLAYING, []] } = {}) {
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
    // 4b: `known`, the last answers a Continue watching was drawn from (Home's, here: the Library is reached from Home).
    state: { library: { seq: 0, page: 1, controller: null }, ...(known ? { continueShelf: { who: undefined, answer: known } } : {}) },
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
    skeletonCard: () => h('article', { class: 'card is-skeleton' }), sessionStorage: { getItem: () => null },
  });
  // LIBRARY_NEXTS_MS is new with this change: the code before it has none (and no wait).
  vm.runInContext(`${SOURCE.includes('const LIBRARY_NEXTS_MS') ? between(SOURCE.includes('const LIBRARY_CLOSE_WAIT_MS') ? 'const LIBRARY_CLOSE_WAIT_MS' : 'const LIBRARY_NEXTS_MS', 'async function loadLibrary(') : ''}
    ${between('async function loadLibrary(', 'async function openCompletionPlan(')}
    ${between('function continueCards(', 'async function loadContinue(')}
    this.loadLibrary = loadLibrary;`, ctx);
  const grid = ids['#library-grid'];
  return {
    c, ctx, grid, asked, playback, nextUp, ids,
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
  p.playback.resolve(PLAYING);
  p.nextUp.resolve(NEXT_UP);
  await flush();
  assert.deepEqual(p.shown(), ['continue: Paper club, Mr Halfway · S1 E4', 'section: Larkspur', 'section: Paper club']);
  assert.equal(p.grid.querySelectorAll('.library-continue').length, 1, 'one shelf, replaced in place');
});

test('L. quick next episodes (cached for a minute after Home) still come in the grid\'s one swap, with no wait', async () => {
  const p = libraryPage({ known: null });
  p.playback.resolve(PLAYING);
  p.nextUp.resolve(NEXT_UP);
  await p.load();
  assert.deepEqual(p.shown(), ['continue: Paper club, Mr Halfway · S1 E4', 'section: Larkspur', 'section: Paper club']);
  assert.equal(p.c.now() - 1_700_000_000_000, 0, 'no virtual time passed');
});

test('L. late next episodes: a shelf comes in above the sections when there was none; nothing after a newer load', async () => {
  const none = libraryPage({ library: { ...LIBRARY, items: [LIBRARY.items[1]] }, known: null }); // nothing known yet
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
  old.playback.resolve(PLAYING);
  await flush();
  assert.deepEqual(old.shown(), ['continue: Paper club', 'section: Larkspur', 'section: Paper club']);
  // Nothing to add (no next episodes, or the reads failed): the drawn shelf stays as it is (its scroll too).
  const same = libraryPage();
  const third = same.load();
  await same.c.advance(300);
  await third;
  const shelf = same.grid.querySelector('.library-continue');
  same.playback.resolve(PLAYING);
  same.nextUp.resolve([]);
  await flush();
  assert.equal(same.grid.querySelector('.library-continue'), shelf, 'the same shelf element');
});

// ---------- 4b: the Library's Continue watching after a close, and off the loaded page

// The evening walk's Home before the close: another show first; tonight's episode (S1 E5 of the show just watched)
// is missing. After the close's PUT, /api/playback leads with it.
const BEFORE = [[{ media: { id: 301, title: 'Other show S2 E1' }, position: 900, duration: 2700, played_at: 8, display: { kind: 'series', title_id: 'tt0000301' } },
  { media: { id: 402, title: 'Tonight show S1 E4' }, position: 2000, duration: 2700, played_at: 7, display: { kind: 'series', title_id: 'tt0000402' } }], []];
const AFTER = [[{ media: { id: 403, title: 'Tonight show S1 E5' }, position: 120, duration: 2700, played_at: 20, display: { kind: 'series', title_id: 'tt0000402' } },
  BEFORE[0][0]], []];
const cards = (p) => p.grid.querySelectorAll('.library-continue').map((n) => n.querySelectorAll('.cw-card').map((a) => a.textContent).join(', '));
const SECTIONS = ['section: Other show, Tonight show'];
const placeholders = (p) => p.grid.querySelectorAll('.library-continue').filter((n) => n.classes().includes('is-loading')).length;

// The Library drawn once (from Home's answers), then the player closed: its PUT `put`, then Home's reads asked again
// answer through `fresh` (a deferred per read); `p.load()` is the Library's tap.
// The library page says the same of its titles (what the code before 4b drew its shelf from).
const BEFORE_LIBRARY = { ...LIBRARY, items: [
  { kind: 'series', name: 'Other show', title: { id: 'tt0000301' }, resume: { media: { id: 301, title: 'Other show S2 E1' }, season: 2, episodes: [1] } },
  { kind: 'series', name: 'Tonight show', title: { id: 'tt0000402' }, resume: { media: { id: 402, title: 'Tonight show S1 E4' }, season: 1, episodes: [4] } }] };
async function closedAfterLibrary() {
  const p = libraryPage({ library: BEFORE_LIBRARY, known: BEFORE });
  p.playback.resolve(BEFORE[0]);
  p.nextUp.resolve([]);
  await p.load();
  assert.equal(cards(p).length, 1, 'the Library as it was before the close: a shelf');
  assert.notEqual(cards(p)[0], '', '... from before the close (another show first)');
  const fresh = { playback: deferred(), nextUp: deferred() };
  p.ctx.cachedApi = (url) => (url === '/api/playback' ? fresh.playback.promise : fresh.nextUp.promise);
  const put = deferred();
  p.ctx.rereadAfterClose?.(put.promise); // the player dialog's close (the code before 4b asks nothing at the close)
  put.resolve(true);
  await flush();
  return { p, fresh };
}

test('4b A. after a close the Library never shows the shelf from before it: placeholders, then the fresh shelf in place', async () => {
  const { p, fresh } = await closedAfterLibrary();
  const loading = p.load(); // the Library's tap, 2.8 s after the close; the reads asked at the close are still out
  await flush();
  // Before 4b: the old grid stayed until /api/library answered, its shelf the one from before the close.
  assert.deepEqual(cards(p), [''], 'the old shelf is gone at once (the iPhone showed it until the answers came)');
  assert.equal(placeholders(p), 1, 'placeholders where the shelf is, for the shelf only');
  // Drawn at 300 ms (or, with bugfinder #262's refresh, the list kept on screen until the shelf's answer): the shows
  // are there and the shelf is still placeholders, not the old order.
  await p.c.advance(343);
  assert.deepEqual(cards(p), [''], 'at 343 ms: the shelf still placeholders, not the old order');
  assert.deepEqual(p.shown().slice(1), SECTIONS, 'the shows are shown meanwhile');
  assert.doesNotMatch(p.ids['#library-status'].textContent, /\b0 titles?\b/, 'no "0 titles"');
  // The answer (200 in 343 ms on the iPhone): the fresh shelf replaces the placeholders in place.
  fresh.playback.resolve(AFTER[0]);
  fresh.nextUp.resolve([]);
  await flush();
  await loading;
  assert.deepEqual(cards(p), ['Tonight show S1 E5, Other show S2 E1'], "tonight's episode first, as on Home");
  assert.equal(p.grid.querySelectorAll('.library-continue').length, 1, 'one shelf, replaced in place (no jump)');
  assert.deepEqual(p.shown().slice(1), SECTIONS, 'the sections stay where they were');
  // Opened again: the fresh shelf at once, no placeholders (this close's answer is drawn).
  await p.load();
  assert.equal(placeholders(p), 0);
  assert.deepEqual(cards(p), ['Tonight show S1 E5, Other show S2 E1']);
});

test('4b A. answers already in at the tap: the fresh shelf comes in the grid\'s one swap, no placeholders', async () => {
  const { p, fresh } = await closedAfterLibrary();
  fresh.playback.resolve(AFTER[0]);
  fresh.nextUp.resolve([]);
  await flush(); // the 2.8 s between the close and the tap: the reads asked at the close are in
  const loading = p.load();
  await flush();
  await loading;
  assert.equal(p.c.now() - 1_700_000_000_000, 0, 'no wait');
  assert.equal(placeholders(p), 0);
  assert.deepEqual(cards(p), ['Tonight show S1 E5, Other show S2 E1']);
});

test('4b A. reads still out after 1.5 s: the last shelf comes back, and the fresh one replaces it when it lands', async () => {
  const { p, fresh } = await closedAfterLibrary();
  const loading = p.load();
  await p.c.advance(300);
  assert.equal(placeholders(p), 1, 'placeholders, not the old order, while the reads asked at the close are out');
  await p.c.advance(1199);
  assert.equal(placeholders(p), 1, 'placeholders up to LIBRARY_CLOSE_WAIT_MS from the tap');
  await p.c.advance(1);
  assert.equal(placeholders(p), 0, 'not a moment past LIBRARY_CLOSE_WAIT_MS, even while the grid still waits (#262)');
  assert.deepEqual(cards(p), ['Other show S2 E1, Tonight show S1 E4'], 'then the last shelf drawn, not an empty space');
  await p.c.advance(1500); // past any wait the grid has for the shelf's reads (#262's refresh: 3 s)
  await loading;
  assert.equal(placeholders(p), 0);
  assert.deepEqual(cards(p), ['Other show S2 E1, Tonight show S1 E4'], 'the grid drawn: still the last shelf');
  fresh.playback.resolve(AFTER[0]);
  fresh.nextUp.resolve([]);
  await flush();
  assert.deepEqual(cards(p), ['Tonight show S1 E5, Other show S2 E1']);
  assert.equal(p.grid.querySelectorAll('.library-continue').length, 1);
});

test('#1125 r1. a cold open with next-up late: the shelf comes from what is playing in the grid\'s one swap, never inserted above it', async () => {
  const p = libraryPage({ known: null }); // #/library opened directly: nothing drawn yet this sign-in
  p.playback.resolve(PLAYING); // quick; the server's next-episode look-up takes up to 2.5 s on a slow catalog
  const loading = p.load();
  await p.c.advance(300);
  await loading;
  // Before: no shelf at 300 ms, then one inserted above the sections when next-up answered (the Day 16/21 layout shift).
  assert.deepEqual(p.shown(), ['continue: Paper club', 'section: Larkspur', 'section: Paper club'], 'the shelf is drawn with the sections');
  const first = p.grid.children[0];
  p.nextUp.resolve(NEXT_UP);
  await flush();
  assert.deepEqual(p.shown(), ['continue: Paper club, Mr Halfway · S1 E4', 'section: Larkspur', 'section: Paper club']);
  assert.equal(p.grid.children.length, 3, 'replaced in place, nothing inserted');
  assert.notEqual(p.grid.children[0], first);
});

test('#1125 r1. a close whose PUT never answers holds no shelf: asked anew after 1.5 s, and the record goes', async () => {
  const p = libraryPage({ library: BEFORE_LIBRARY, known: BEFORE });
  p.playback.resolve(BEFORE[0]);
  p.nextUp.resolve([]);
  await p.load();
  const fresh = { playback: deferred(), nextUp: deferred() };
  p.ctx.cachedApi = (url) => (url === '/api/playback' ? fresh.playback.promise : fresh.nextUp.promise);
  p.ctx.rereadAfterClose(new Promise(() => {})); // api() has no timeout: this PUT hangs for good
  const loading = p.load();
  await flush();
  assert.equal(placeholders(p), 1);
  await p.c.advance(1500);
  assert.equal(placeholders(p), 0, 'not stuck on placeholders');
  fresh.playback.resolve(AFTER[0]);
  fresh.nextUp.resolve([]);
  await p.c.advance(3000);
  await loading;
  assert.deepEqual(cards(p), ['Tonight show S1 E5, Other show S2 E1'], 'the reads asked anew after the cap, not after the PUT');
  await p.c.advance(10000);
  assert.equal(p.ctx.state.continueAfterClose, null, 'the hung close\'s record is dropped');
  await p.load();
  assert.equal(placeholders(p), 0, 'later opens draw at once');
});

test('#1125 r1. after a sign-out and sign-in a close\'s record is ignored; an answer in before the tap shows at once', async () => {
  const { p, fresh } = await closedAfterLibrary();
  p.ctx.state.csrf = 'another sign-in';
  p.ctx.state.continueShelf = null;
  const loading = p.load();
  await flush();
  assert.equal(placeholders(p), 0, 'another sign-in waits on nothing of the last one');
  fresh.playback.resolve(AFTER[0]);
  fresh.nextUp.resolve([]);
  await p.c.advance(300);
  await loading;
  assert.equal(placeholders(p), 0);
  // Done before the tap, the shelf already drawn: no placeholder flash, the fresh shelf at once.
  const again = await closedAfterLibrary();
  again.fresh.playback.resolve(AFTER[0]);
  again.fresh.nextUp.resolve([]);
  await flush();
  const before = again.p.grid.querySelector('.library-continue');
  again.p.ctx.loadLibrary();
  assert.equal(placeholders(again.p), 0, 'no placeholders, synchronously at the tap');
  assert.notEqual(again.p.grid.querySelector('.library-continue'), before);
  assert.deepEqual(cards(again.p), ['Tonight show S1 E5, Other show S2 E1']);
});

test('4b B. a film off the loaded page (a library of 30, 24 a page) is in the Library\'s shelf, in Home\'s order', async () => {
  // Page 1 of 30 titles: 24 shows, none of them the film resumed at 23:04 (title 27, on page 2).
  const items = Array.from({ length: 24 }, (_, i) => ({ kind: 'series', name: `Show ${String(i + 1).padStart(2, '0')}`, title: { id: `tt10000${i + 10}` },
    // what /api/library says of a title on this page being watched (the code before 4b drew its shelf from these)
    ...(i === 3 ? { resume: { media: { id: 604, title: 'Show 04 S1 E2' }, season: 1, episodes: [2] } } : {}) }));
  const library = { ...LIBRARY, total: 30, items, stats: { contributors: [], files: 30 } };
  const playing = [{ media: { id: 27101, title: 'Film 27' }, position: 1384, duration: 6600, played_at: 30 },
    { media: { id: 604, title: 'Show 04 S1 E2' }, position: 500, duration: 1500, played_at: 20, display: { kind: 'series', title_id: 'tt1000013' } }];
  const ups = [{ title: { id: 'tt1000019' }, after_media_id: 909, show: 'Show 10 · S3 E1', played_at: 25 }];
  const p = libraryPage({ library, known: null });
  p.playback.resolve(playing);
  p.nextUp.resolve(ups);
  await p.load();
  assert.equal(p.shown().filter((l) => l.startsWith('section: ')).join(', ').split(', ').length, 24, 'the page holds 24 titles');
  // Home: "Pick up where you left off" Film 27, then its row (newest first): Show 10's next episode, Show 04.
  assert.deepEqual(cards(p), ['Film 27, Show 10 · S3 E1, Show 04 S1 E2'], "Home's titles in Home's order, not only the page's");
  // The same titles on page 2 (Film 27 is listed there): the shelf is the whole household's, not the page's.
  p.ctx.state.library.page = 2;
  p.ctx.api = () => Promise.resolve({ ...library, items: [{ kind: 'movie', name: 'Film 27', title: { id: 'tt0027101' } }] });
  await p.load();
  assert.deepEqual(cards(p), ['Film 27, Show 10 · S3 E1, Show 04 S1 E2']);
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
      ${sysBetween('  const healthBox = h("div", { class: "health-list" }', '  if (state.admin && !state.playerOnly) showHealth();')}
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
