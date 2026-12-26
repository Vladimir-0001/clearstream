'use strict';
// Day 30, UI round 10 areas 3 and 6 (docs/PLAY-NOW.md "Day 30: clean suggestions"; hands-on audit 2026-12-03,
// ~/.local/state/clearstream/ux-audit/20261203/notes.md "SEARCH", "PHONE search", "Search results page", "PHONE 390"). Run:
//   LANG=en_US.UTF-8 TZ=UTC node --test tests/d30_search_clarity.cjs
// H  One head per group (was TV Shows → In your library → Movies → TV Shows again). U23-8 holds: an answer never moves
//    or removes a row on screen; a late row for a group above the last waits for the next key, which lays the rows out
//    again by group (review of #355, blocker 2a). A name exactly as typed goes last, under its group's head again.
// O  A library title and its catalog entry are one row (a phone listed one show twice, "· TV show · 2022" and "· 2022").
// S  At most 6 rows, 3 a group; names exactly as typed pass both, up to 8 (review of #355, should-fix 4). A row whose
//    poster fails keeps its place and its placeholder (blocker 2b); the next key takes it out (See all's page keeps
//    it), and a new search or a close forgets that (should-fix 5).
// N  No results: "Try the title, an actor or a year"; a name close to one the NAS knows is searched instead (server),
//    and says so ("Showing results for …"); none is made up.
// E  The results page hides a group with nothing (was "In your library: No titles in your library match …").
// T  Phone Home: no place has two doors (the chips repeated the tab bar's TV Shows / Movies / My List).
// D30_APP: another app.js to run these against (the code before this change, to see them fail there).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { makeDocument } = require('./downloads_dom.js');

const source = fs.readFileSync(process.env.D30_APP || 'app/static/app.js', 'utf8');
const html = fs.readFileSync(process.env.D30_HTML || 'app/static/index.html', 'utf8');
const between = (from, to) => {
  const at = source.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  const end = source.indexOf(to, at);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return source.slice(at, end);
};
const settle = async () => { for (let i = 0; i < 6; i++) await new Promise(setImmediate); };

// The real typeahead and its groups; each request (local index, catalog, library) waits for the test to answer it.
function typeahead() {
  const dom = makeDocument();
  dom.El.prototype.removeAttribute = function (k) { delete this.attrs[k]; };
  dom.El.prototype.scrollIntoView = () => {};
  dom.El.prototype.replaceWith = function (n) { this.parent.insertBefore(n, this); this.remove(); };
  // Round 3 (the desk's re-check): `.id` as the browser has it, so aria-activedescendant names a real option.
  Object.defineProperty(dom.El.prototype, 'id', { get() { return this.attrs.id; }, set(v) { this.attrs.id = v; }, configurable: true });
  const pending = [];
  // Round 12: a catalog row waits for its poster (`artReady`'s probe): it loads on the next turn, unless its URL is in
  // `failing`. The probe's 0.8 s fallback timer is left out (this harness runs timers at once).
  const failing = new Set();
  class Image { set src(v) { setImmediate(() => (failing.has(v) ? this.onerror() : this.onload())); } }
  const ctx = vm.createContext({
    URLSearchParams, encodeURIComponent, artSrc: (u) => u, AbortController, AbortSignal, h: dom.h, document: dom.doc, globalThis: {}, Image,
    $$: (sel, root) => { const out = []; const walk = (e) => e.children.forEach((k) => { if (k.attrs.role === 'option') out.push(k); walk(k); }); walk(root); return out; },
    sessionGeneration: 0, typeaheadForget: new Set(), setTimeout: (fn, ms) => { if (ms !== 800) fn(); return 0; }, clearTimeout() {},
    icon: () => dom.h('svg', {}), state: { view: 'home' }, warmReleases: async () => {},
    openSearchHit() {}, submitSearch() {}, clearSearch() {},
    cachedApi: (path) => new Promise((resolve) => pending.push({ path, resolve })),
  });
  vm.runInContext(`${between('const SEARCH_GROUPS =', 'function openSearchHit(')}
    ${between('function attachTypeahead(', 'function submitSearch(')}`, ctx);
  const form = dom.h('form', {}), input = dom.h('input', {}), list = dom.h('div', { hidden: true });
  list.id = 'suggest';
  dom.doc.body.append(form);
  form.append(input, list);
  ctx.attachTypeahead(form, input, list);
  const answer = async (part, body) => {
    const found = pending.filter((p) => p.path.includes(part));
    assert.ok(found.length, `asked ${part} (${pending.map((p) => p.path).join(' | ')})`);
    found.forEach((p) => p.resolve(body));
    await settle();
  };
  return {
    list, failing,
    type: async (q) => { input.focus(); input.value = q; input.dispatch('input'); await settle(); },
    local: (groups) => answer('/suggest?', { movie: [], series: [], library: [], ...groups }),
    catalog: (kind, items) => answer(`kind=${kind}&`, { items, corrected: '' }),
    library: (items) => answer('/api/library?', { items }),
    input,
    key: (name) => input.dispatch('keydown', { key: name, preventDefault() {} }),
    chosen: () => list.children.filter((r) => r.attrs.role === 'option').findIndex((r) => r.attrs['aria-selected'] === 'true'),
    // The groups' heads (a group still asking says "· Searching…" below the rows: not a group shown).
    heads: () => list.children.filter((r) => r.matches('.suggest-head')).map((r) => r.textContent).filter((t) => !t.endsWith('Searching…')),
    names: () => list.children.filter((r) => r.attrs.role === 'option').map((r) => r.textContent),
  };
}
const art = (id) => `https://images.metahub.space/poster/small/${id}/img`;
const film = (title, year, id, match = 'prefix') => ({ title, year, id, kind: 'movie', match, poster: art(id) });
const show = (title, year, id, match = 'prefix') => ({ title, year, id, kind: 'series', match, poster: art(id) });
const HL = show('Harbor Lights', '2008', 'tt0900001', 'exact');
const MINI = show('Harbor Lights: The Shorts', '2009', 'tt0900002');
const FAN = film('Harbor Lights Fan Cut', '2015', 'tt5000001');
const FAN2 = film('Harbor Lights Wolf', '2018', 'tt5000002');
const QF = show('Quiet Floor', '2022', 'tt0900003', 'exact');
const OWNED_QF = { key: 'series:tt0900003', kind: 'series', name: 'Quiet Floor', year: '2022', title: QF, ready: true };

test('H. a late row waits for the next key, which puts it in its group: one "TV Shows" head', async () => {
  const p = typeahead();
  await p.type('harbor');
  await p.local({ series: [HL] });
  await p.catalog('movie', [FAN]); // the films answer first
  const fan = p.list.children.find((r) => r.textContent.startsWith('Harbor Lights Fan'));
  await p.catalog('series', [HL, MINI]); // then the shows: the shorts are a TV show too
  await p.library([]);
  assert.deepEqual(p.heads(), ['TV Shows', 'Movies'], `before: TV Shows, Movies, TV Shows (${p.names().join(' | ')})`);
  assert.deepEqual(p.names(), ['Harbor Lights2008', 'Harbor Lights Fan Cut2015', 'See all results for “harbor”'],
    'the shorts wait: between the two rows they would move the film a finger is reaching for');
  assert.equal(p.list.children.find((r) => r.textContent.startsWith('Harbor Lights Fan')).attrs.id, fan.attrs.id);
  await p.type('harbor l'); // the next key lays the rows out again by group
  assert.deepEqual(p.heads(), ['TV Shows', 'Movies']);
  assert.deepEqual(p.names().slice(0, 3), ['Harbor Lights2008', 'Harbor Lights: The Shorts2009', 'Harbor Lights Fan Cut2015']);
});

test('O. a library title and its catalog entry are one row, the library\'s, whichever came first', async () => {
  const p = typeahead();
  await p.type('quiet floor');
  await p.local({ series: [QF], library: [OWNED_QF] }); // the index lists a library title in both (its kind's too)
  assert.deepEqual(p.names(), ['Quiet FloorTV show · 2022', 'See all results for “quiet floor”'], 'before: Quiet Floor twice');
  await p.catalog('series', [QF]);
  await p.catalog('movie', []);
  await p.library([{ ...OWNED_QF, ready: undefined, files: [{ media: { id: 7 } }] }]);
  assert.deepEqual(p.names(), ['Quiet FloorTV show · 2022', 'See all results for “quiet floor”']);
  assert.deepEqual(p.heads(), ['In your library']);
  // The catalog row first, the library's answer later: still one row, which becomes the library's at the next key
  // (an "In your library" head above it now would move it). Round 13: meanwhile it says it is yours, where it stands.
  const q = typeahead();
  await q.type('quiet floor');
  await q.local({ series: [QF] });
  await q.catalog('series', [QF]);
  await q.catalog('movie', []);
  await q.library([{ ...OWNED_QF, ready: undefined, files: [{ media: { id: 7 } }] }]);
  assert.deepEqual(q.names(), ['Quiet Floor2022 · In your library', 'See all results for “quiet floor”'], 'before: nothing said it was yours');
  await q.type('quiet flo');
  assert.deepEqual(q.names(), ['Quiet FloorTV show · 2022', 'See all results for “quiet flo”']);
});

test('O. a library row the library\'s answer leaves out goes; its TV twin comes as a new row, below (round 3)', async () => {
  const p = typeahead();
  await p.type('quiet floor');
  const film_ = film('Quiet Floor: The Film', '2024', 'tt0900006');
  await p.local({ series: [QF], library: [OWNED_QF], movie: [film_] });
  assert.deepEqual(p.names(), ['Quiet FloorTV show · 2022', 'Quiet Floor: The Film2024', 'See all results for “quiet floor”']);
  await p.library([]); // not in the library after all
  assert.deepEqual(p.names(), ['Quiet Floor: The Film2024', 'Quiet Floor2022', 'See all results for “quiet floor”'],
    `before: it became the TV row in place, above the film, under a new head (${p.names().join(' | ')})`);
  assert.deepEqual(p.heads(), ['Movies', 'TV Shows']);
});

test('S. at most 6 rows, 3 a group; a name exactly as typed passes both (review of #355: Cinemeta\'s "Up")', async () => {
  const p = typeahead();
  await p.type('star');
  const films = [1, 2, 3].map((i) => film(`Star ${i}`, '2001', `tt700000${i}`));
  const shows = [1, 2, 3].map((i) => show(`Star Show ${i}`, '2002', `tt710000${i}`));
  const owned = [1, 2, 3].map((i) => ({ key: `movie:tt72000${i}0`, kind: 'movie', name: `Star Owned ${i}`, year: '2003', ready: true, title: film(`Star Owned ${i}`, '2003', `tt72000${i}0`) }));
  await p.local({ movie: films, series: shows, library: owned });
  assert.equal(p.names().length, 7, `before: 9 rows and See all (${p.names().join(' | ')})`);
  const up = typeahead();
  await up.type('up');
  await up.local({ movie: [1, 2, 3].map((i) => film(`Up ${i}`, '2001', `tt730000${i}`)), series: [1, 2, 3].map((i) => show(`Up Show ${i}`, '2002', `tt740000${i}`)) });
  const before = up.names().slice(0, 6);
  await up.catalog('movie', [film('Up', '2009', 'tt1049413', 'exact')]);
  assert.deepEqual(up.names().slice(0, 7), [...before, 'Up2009'], 'last, under More matches; nothing moved');
  assert.deepEqual(up.heads(), ['Movies', 'TV Shows', 'More matches']);
  // Same-named films all exact (hands-on): up to 8 rows, not every one.
  const q = typeahead();
  await q.type('quiet floor');
  await q.local({ series: [QF] });
  await q.catalog('movie', [2006, 2010, 2005, 1988, 2001, 2012, 2015, 2018, 2020].map((y, i) => film('Quiet Floor', String(y), `tt800000${i}`, 'exact')));
  assert.equal(q.names().length, 9, `8 rows and See all (${q.names().join(' | ')})`);
});

test('S. a failed poster keeps its row and the highlight; the next key takes it out; a close forgets it', async () => {
  const p = typeahead();
  await p.type('harbor lights');
  await p.local({ movie: [FAN, FAN2], series: [HL] });
  const img = (name) => p.list.children.find((r) => r.textContent.startsWith(name)).children[0];
  p.key('ArrowDown'); p.key('ArrowDown'); // the fan film (TV Shows' Harbor Lights is first)
  assert.equal(p.chosen(), 1);
  const id = p.input.attrs['aria-activedescendant'];
  assert.ok(id && p.list.children.some((r) => r.attrs.id === id && r.textContent.startsWith('Harbor Lights Fan')), id);
  img('Harbor Lights Fan').dispatch('error'); // metahub has no poster for it, as it scrolls in
  img('Harbor Lights2008').dispatch('error'); // nor, this once, for the exact name
  await p.catalog('movie', [FAN, FAN2]); // an answer: still nothing moves or goes
  assert.deepEqual(p.names().map((n) => n.replace(/\d{4}$/, '')), ['Harbor Lights', 'Harbor Lights Fan Cut', 'Harbor Lights Wolf', 'See all results for “harbor lights”'],
    'review of #355: the row under the highlight was deleted and the next took its place');
  assert.equal(p.chosen(), 1);
  assert.equal(p.input.attrs['aria-activedescendant'], id);
  await p.type('harbor lights '); // the same words: no new query, nothing laid out again
  assert.equal(p.names().length, 4);
  const fan = p.list.children.find((r) => r.textContent.startsWith('Harbor Lights Fan'));
  assert.equal(fan.children[0].tag, 'span', 'round 3: the failed poster is the placeholder, not asked again');
  await p.type('harbor lights f'); // the next key: the art-less film goes, though it still matches
  assert.ok(!p.names().some((n) => n.startsWith('Harbor Lights Fan')), `before: the art-less fan film stayed (${p.names().join(' | ')})`);
  await p.type('harbor lights'); // back: other words, so the failure is forgotten (one failure never hides a title for good)
  assert.ok(p.names().some((n) => n.startsWith('Harbor Lights Fan')), p.names().join(' | '));
  img('Harbor Lights Fan').dispatch('error');
  p.key('Escape'); // a close forgets it too
  await p.type('harbor lights');
  await p.local({ movie: [FAN, FAN2], series: [HL] });
  assert.ok(p.names().some((n) => n.startsWith('Harbor Lights Fan')), p.names().join(' | '));
});

test('Round 12 (UX pass 2 area 16): a catalog row whose poster fails before it shows never sits above See all', async () => {
  const p = typeahead();
  p.failing.add(FAN.poster); // metahub has no poster for the fan film
  p.failing.add(HL.poster); // nor, this once, for the exact name
  await p.type('harbor lights');
  await p.local({ movie: [FAN, FAN2], series: [HL] });
  await p.catalog('movie', [FAN, FAN2]);
  assert.deepEqual(p.names().map((n) => n.replace(/\d{4}$/, '')), ['Harbor Lights', 'Harbor Lights Wolf', 'See all results for “harbor lights”'],
    'before: the art-less fan film sat above See all until the next key (pass 2: "Task 2")');
  // Guard: the name exactly as typed is never held back for its poster; the next key doesn't bring the fan film back.
  await p.type('harbor lights ');
  assert.ok(!p.names().some((n) => n.startsWith('Harbor Lights Fan')), p.names().join(' | '));
});

// The real results page, with its own empty state; TV Shows answers `items` (respelled as `corrected`), Movies none.
async function results(q, { items = [], corrected = '', library = [], movie = { items: [], corrected: '' } } = {}) {
  const dom = makeDocument();
  const ids = {};
  for (const id of ['search-results', 'global-q', 'search-page-q', 'search-heading']) ids[`#${id}`] = dom.h('div', {});
  const ctx = vm.createContext({
    URLSearchParams, encodeURIComponent, artSrc: (u) => u, AbortController, AbortSignal, h: dom.h, document: dom.doc, globalThis: {},
    setTimeout: (fn) => { fn(); return 0; }, clearTimeout() {}, icon: () => dom.h('svg', {}), skeletons() {},
    routeSignal: () => new AbortController().signal, isAbort: () => false, report() {}, warmReleases: async () => {},
    titleCard: (t) => dom.h('div', { class: 'card' }, t.title), librarySearchCard: (g) => dom.h('div', { class: 'card' }, g.name),
    $: (sel, root) => (root ? root.querySelector(sel) : ids[sel]),
    // Cold search's Episodes (docs/COLD-SEARCH.md) finds none of these.
    cachedApi: (path) => Promise.resolve(path.startsWith('/api/library') ? { items: library } : path.startsWith('/api/entertainment/episodes') ? { items: [] }
      : path.includes('kind=series') ? { items, corrected } : movie),
  });
  vm.runInContext(`${between('function emptyState(', 'function report(')}
    ${between('const SEARCH_GROUPS =', 'function openSearchHit(')}
    ${between('function loadSearch(', '// Day 22 (docs/PLAY-NOW.md "Day 22: Get & play, measured")')}`, ctx);
  ctx.loadSearch(q);
  await settle();
  return Object.assign(ids['#search-results'], { heading: ids['#search-heading'] });
}

test('N. no results: one line to try, and nothing made up', async () => {
  const root = await results('zqxjvwpk');
  // Round 12 + Day 35 Batch B5: one plain line plus Clear search action (nothing made up).
  assert.match(root.textContent, /^Try the title, an actor or a year\.(?:Clear search)?$/, `before: only "No results for …" (${root.textContent})`);
  assert.equal(root.heading.textContent, 'No results for “zqxjvwpk”', 'before: "Results for “zqxjvwpk”"');
  assert.equal(root.querySelectorAll('a.chip').length, 0);
});

test('N. guard: a name the NAS knows that is close to the typed one is answered as a respelled search', async () => {
  // The server answers "harbr lights" for the title index's nearest name (app/routers/entertainment.py catalog):
  // `corrected`, which the page already says above the groups.
  const root = await results('harbr lights', { items: [HL], corrected: 'Harbor Lights' });
  assert.match(root.textContent, /^Showing results for “Harbor Lights”/);
  assert.doesNotMatch(root.textContent, /No results/);
});

test('N. "Showing results for" only while no group has results for what was typed (round 3)', async () => {
  const pond = film('Pond', '2001', 'tt0910002', 'exact');
  // A respelled Movies beside a TV Shows that found the typed name; then a respelled TV Shows beside the library.
  let root = await results('pondly', { items: [show('Pondly', '2018', 'tt0910001', 'exact')], movie: { items: [pond], corrected: 'Pond' } });
  assert.equal(root.querySelector('p.search-respelled').hidden, true, `before: "Showing results for “Pond”" above TV Shows' Pondly (${root.textContent})`);
  root = await results('pondly', { items: [pond], corrected: 'Pond', library: [{ key: 'series:tt0910001', kind: 'series', name: 'Pondly', year: '2018', files: [{ media: { id: 1 } }], summary: {} }] });
  assert.equal(root.querySelector('p.search-respelled').hidden, true, 'the library has it');
  // Guard: a respelled group alone still says so.
  root = await results('pnod', { movie: { items: [pond], corrected: 'Pond' } });
  assert.equal(root.querySelector('p.search-respelled').hidden, false);
  // The desk's re-check: TV Shows respelled to "The Office" beside Movies' unrelated titles (match null) still says so.
  root = await results('the ofice', { items: [show('The Office', '2005', 'tt0386676', 'exact')], corrected: 'the office', movie: { items: [film('Ice Age', '2002', 'tt0268380', null)] } });
  assert.equal(root.querySelector('p.search-respelled').hidden, false, `before: hidden by Movies' Ice Age (${root.textContent})`);
});

test('E. the results page hides a group with nothing instead of "No … match"', async () => {
  const heat = { key: 'movie:tt8100015', kind: 'movie', name: 'Kilnfire', year: '1995', files: [{ media: { id: 1 } }], summary: {} };
  const root = await results('heat', { library: [heat] });
  const groups = root.querySelectorAll('section.search-group');
  assert.deepEqual(groups.map((s) => [s.attrs['aria-label'], s.hidden]),
    // Day 34 (docs/PLAY-NOW.md "Day 34: find what you own"): your library, holding a title, goes first.
    [['In your library', false], ['Movies', true], ['TV Shows', true]], `before: each shown (${root.textContent})`);
  assert.doesNotMatch(root.textContent, /match “heat”/);
});

test('T. phone Home: the chips are genres only, so no place has a chip and a tab', () => {
  const tabs = [...html.slice(html.indexOf('<nav class="tabbar"')).matchAll(/<a href="(#\/\w+)"/g)].map((m) => m[1]);
  assert.deepEqual(tabs, ['#/home', '#/movies', '#/series', '#/watchlist', '#/library']);
  const nav = /<nav class="chips home-chips"[^>]*>([\s\S]*?)<\/nav>/.exec(html)[1];
  const chips = [...nav.matchAll(/href="([^"]+)"/g)].map((m) => m[1]);
  assert.deepEqual(chips.filter((href) => tabs.includes(href)), [], 'before: TV Shows, Movies and My List twice');
  assert.ok(chips.length >= 4 && chips.every((href) => href.startsWith('#/movies?genre=')), chips.join(' '));
});
