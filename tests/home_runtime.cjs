// Load time and runtime fixes from the 2026-11-17 live audit: resized artwork, a deep link that doesn't load Home
// underneath, shelf arrows without per-scroll layout, My List order and keyed cards, Undo toasts, aborted lookups,
// and compositor-friendly CSS. Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const css = fs.readFileSync('app/static/styles.css', 'utf8');
const base = fs.readFileSync('app/static/base.css', 'utf8');
const slice = (from, to) => source.slice(source.indexOf(from), source.indexOf(to));

test('catalog backdrops go through the artwork cache with a srcset; local images pass through', () => {
  const ctx = vm.createContext({ URL, URLSearchParams });
  vm.runInContext(slice('const ART_WIDTHS', 'const WIDE_CARD_SIZES'), ctx);
  const backdrop = 'https://images.metahub.space/background/medium/tt1375666/img';
  const art = ctx.artAttrs(backdrop, '100vw');
  const at = (w, u = backdrop) => `/api/entertainment/art?u=${encodeURIComponent(u)}&w=${w}`;
  assert.equal(art.src, at(1280));
  assert.equal(art.srcset, [480, 828, 1280, 1920].map((w) => `${at(w)} ${w}w`).join(','));
  assert.equal(art.sizes, '100vw');
  for (const url of ['/api/media/4/thumbnail?v=1', null]) {
    assert.deepEqual({ ...ctx.artAttrs(url, '100vw') }, { src: url }, String(url));
  }
  // Day 29 (docs/ARTWORK.md "Day 29: our origin only"): any other site's picture goes to the NAS too, whose
  // allowlist (app/entertainment.py ART_HOSTS) answers 400 for one it doesn't fetch.
  for (const url of ['https://evil.example/a.jpg', 'http://images.metahub.space/x', 'https://images.metahub.space:8443/x']) {
    assert.equal(ctx.artAttrs(url, '100vw').src, at(1280, url), url);
  }
});

test('the web app proxies every outside picture; the server holds the one allowlist', () => {
  // Day 29: the page kept its own copy of the hosts and loaded any other site's picture directly; now it has none.
  const python = fs.readFileSync('app/entertainment.py', 'utf8');
  const block = python.slice(python.indexOf('ART_HOSTS = {'), python.indexOf('}', python.indexOf('ART_HOSTS = {')));
  const server = [...block.matchAll(/"([^"]+)"/g)].map((m) => m[1]);
  const ctx = vm.createContext({ URL, URLSearchParams });
  vm.runInContext(slice('const ART_WIDTHS', 'const WIDE_CARD_SIZES'), ctx);
  for (const host of server) assert.match(ctx.artAttrs(`https://${host}/x.jpg`).src, /^\/api\/entertainment\/art\?/, host);
  assert.ok(!/const ART_HOSTS/.test(source));
});

test('a shared title link loads Home only once nothing covers it', () => {
  const dialogs = { '#title-dialog': { open: true }, '#player-dialog': { open: false } };
  let loads = 0;
  const ctx = vm.createContext({ state: { view: 'home', homeDeferred: true }, $: (s) => dialogs[s], loadHome: () => loads++, newEnter: false });
  vm.runInContext(slice('function showDeferredHome(', '// The page\'s filters'), ctx);
  ctx.showDeferredHome();
  assert.equal(loads, 0, 'the sheet is open: Home stays unloaded');
  dialogs['#title-dialog'].open = false;
  dialogs['#player-dialog'].open = true;
  ctx.showDeferredHome();
  assert.equal(loads, 0, 'the player is open');
  dialogs['#player-dialog'].open = false;
  ctx.showDeferredHome();
  ctx.showDeferredHome();
  assert.equal(loads, 1, 'loads once, when the last overlay closes');
  assert.match(slice('function route()', 'window.addEventListener("hashchange"'),
    /state\.homeDeferred = view === "home" && changed && \(params\.has\("title"\) \|\| params\.has\("watch"\)\);\n\s+if \(view === "home" && !state\.homeDeferred\) \{ newEnter = changed; loadHome\(\); \}/);
});

test('shelf arrows follow an IntersectionObserver on the end cards, not scroll reads', () => {
  const observers = [];
  class IO {
    constructor(cb, opts) { this.cb = cb; this.opts = opts; this.targets = new Set(); observers.push(this); }
    observe(el) { this.targets.add(el); }
    disconnect() { this.targets.clear(); }
    fire(el, ratio) { this.cb([{ target: el, intersectionRatio: ratio }]); }
  }
  let mutate;
  class MO { constructor(cb) { mutate = cb; } observe() {} }
  const ctx = vm.createContext({ IntersectionObserver: IO, MutationObserver: MO });
  vm.runInContext(slice('function watchRailEnds(', '// Horizontal rail with scroll-snap'), ctx);
  const cards = [{ n: 1 }, { n: 2 }, { n: 3 }];
  const rail = { get firstElementChild() { return cards[0]; }, get lastElementChild() { return cards.at(-1); } };
  const prev = { hidden: false }, next = { hidden: false };
  ctx.watchRailEnds(rail, prev, next);
  const io = observers[0];
  assert.equal(io.opts.root, rail);
  assert.deepEqual([...io.targets], [cards[0], cards[2]]);
  io.fire(cards[0], 1); io.fire(cards[2], 0.3);
  assert.deepEqual([prev.hidden, next.hidden], [true, false], 'at the start: only "forward"');
  io.fire(cards[0], 0.2); io.fire(cards[2], 1);
  assert.deepEqual([prev.hidden, next.hidden], [false, true], 'at the end: only "back"');
  cards.push({ n: 4 });
  mutate();
  assert.deepEqual([...io.targets], [cards[0], cards[3]], 'new cards are tracked');
  assert.ok(!/scrollWidth|scrollLeft \+/.test(slice('function shelf(', '// Audio track as a person')));
});

function myList(saved = []) {
  const toasts = [], requests = [];
  const ctx = vm.createContext({
    state: { saved: new Map(saved.map((t) => [`${t.kind}/${t.id}`, t])), view: 'home' },
    responses: new Map(),
    savedKey: (t) => `${t.kind}/${t.id}`, sessionGeneration: 0, // day 32 r3: an edit belongs to its account
    asAccount: () => () => true, // day 32 r4: still this account's (d32_remembered_accounts.cjs tests the switch)
    $$: () => [],
    setWatchState() {},
    renderWatchlist() {},
    toast: (message, kind = 'info', action = null) => toasts.push({ message, action }),
    api: async (path, { method }) => { requests.push([method, path]); return null; },
    Date: { now: () => 5000 * 1000 },
  });
  vm.runInContext(slice('const savingTitles =', '// ---------- following shows'), ctx);
  return { ctx, toasts, requests, order: () => [...ctx.state.saved.keys()] };
}

test('My List: a new title goes first, and Undo puts a removed one back in its place', async () => {
  const t = (id, at) => ({ kind: 'movie', id, title: id, added_at: at });
  const { ctx, toasts, requests, order } = myList([t('c', 300), t('b', 200), t('a', 100)]);
  await ctx.toggleSaved({ kind: 'movie', id: 'new', title: 'New' });
  assert.deepEqual(order(), ['movie/new', 'movie/c', 'movie/b', 'movie/a'], 'newest first, as the server lists it');
  await ctx.toggleSaved(t('b', 200));
  assert.deepEqual(order(), ['movie/new', 'movie/c', 'movie/a']);
  assert.equal(toasts.at(-1).action.label, 'Undo');
  await toasts.at(-1).action.run();
  assert.deepEqual(order(), ['movie/new', 'movie/c', 'movie/b', 'movie/a'], 'back between c and a, not at the end');
  assert.deepEqual(requests.at(-1), ['PUT', '/api/entertainment/watchlist/movie/b?added_at=200']);
  assert.equal(requests[0][1], '/api/entertainment/watchlist/movie/new', 'a plain add sends no date');
});

test('My List keeps one card per title: filtering and Edit reuse the cards instead of rebuilding them', () => {
  const titles = ['Arrival', 'Alien', 'Kilnfire'].map((title, i) => ({ kind: 'movie', id: `tt${i}`, title, year: '', added_at: 3 - i }));
  const fields = { '#watchlist-q': { value: '' }, '#watchlist-kind': { value: '' }, '#watchlist-sort': { value: 'added' } };
  let replaced = 0;
  const grid = {
    children: [], classList: { toggle() {} }, setAttribute() {},
    replaceChildren(...nodes) { replaced++; this.children = nodes; },
  };
  let built = 0;
  const ctx = vm.createContext({
    state: { saved: new Map(titles.map((t) => [`movie/${t.id}`, t])), username: 'admin', watchlistEdit: false },
    $: (s) => (s === '#watchlist-grid' ? grid : fields[s] ?? { hidden: false, textContent: '' }),
    syncPageUrl() {}, savedKey: (t) => `${t.kind}/${t.id}`,
    titleCard: (t) => ({ title: t.title }),
    removable: (card) => { built++; return { card }; },
    toggleSaved() {}, emptyState() {}, h() {},
  });
  vm.runInContext(slice('const WATCHLIST_SORT', '$("#watchlist-form").addEventListener'), ctx);
  ctx.renderWatchlist();
  const first = [...grid.children];
  assert.equal(built, 3);
  fields['#watchlist-q'].value = 'al';
  ctx.renderWatchlist();
  assert.deepEqual(grid.children.map((w) => w.card.title), ['Arrival', 'Alien']);
  assert.equal(grid.children[0], first[0], 'the same node, not a rebuilt one');
  fields['#watchlist-q'].value = '';
  ctx.renderWatchlist();
  const before = replaced;
  ctx.state.watchlistEdit = true;
  ctx.renderWatchlist();
  assert.equal(replaced, before, 'Edit only toggles a class: the grid under the pointer stays put');
  assert.equal(built, 3, 'no card was ever built twice');
  assert.match(source, /watchlistDebounce = setTimeout\(renderWatchlist, 150\)/, 'typing is debounced');
});

test('a toast with Undo stays 8 seconds; a plain one 4', () => {
  const timers = [];
  const el = () => ({ classList: { contains: () => false, add() {} }, addEventListener() {}, remove() {}, append() {} });
  const ctx = vm.createContext({
    h: el, icon: () => ({}), $: () => ({ append() {} }), placeToasts() {}, Date,
    setTimeout: (fn, ms) => { timers.push(ms); return timers.length; }, clearTimeout() {},
  });
  vm.runInContext(slice('const TOAST_MS', '// The toast host is a manual popover'), ctx);
  ctx.toast('Saved');
  ctx.toast('Removed', 'info', { label: 'Undo', run() {} });
  ctx.toast('Broken', 'error');
  assert.deepEqual(timers, [4000, 8000, 7000]);
});

test('a request joined by a second caller survives the first caller aborting', async () => {
  let calls = 0;
  const ctx = vm.createContext({
    Date, state: {},
    api: (path, { signal } = {}) => new Promise((resolve, reject) => {
      calls++;
      if (signal) signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })));
      setTimeout(() => resolve({ path, n: calls }), 5);
    }),
  });
  vm.runInContext(slice('const responses =', '\nasync function api('), ctx);
  const superseded = new AbortController();
  const typeahead = ctx.cachedApi('/q', 1000, { signal: superseded.signal });
  const page = ctx.cachedApi('/q', 1000);
  superseded.abort();
  await assert.rejects(typeahead, { name: 'AbortError' });
  assert.deepEqual(await page, { path: '/q', n: 2 }, 'the joined caller started its own request');
});

test('library and typeahead lookups abort the requests they supersede', () => {
  const library = slice('async function loadLibrary(', 'async function openCompletionPlan(');
  assert.match(library, /state\.library\.controller\?\.abort\(\);/);
  assert.match(library, /api\(`\/api\/library\?\$\{params\}`, \{ signal \}\)/);
  const typeahead = slice('function attachTypeahead(', 'function submitSearch(');
  // Day 23 (U23-2): all but the newest and the oldest one the box extends (tests/d23_web_truth.cjs T).
  assert.match(typeahead, /if \(l !== same && l !== older\) l\.controller\.abort\(\);/);
  assert.match(typeahead, /searchGroup\(key, q, mine\.controller\.signal, true\)/); // suggest: never respelled (day-1 review)
});

test('Continue watching arrives in the same swap as the library grid, not above the toolbar later', () => {
  const html = fs.readFileSync('app/static/index.html', 'utf8');
  assert.ok(!html.includes('id="library-continue"'));
  assert.match(slice('async function loadLibrary(', 'async function openCompletionPlan('), /grid\.replaceChildren\(\.\.\.resuming, \.\.\.sections\)/);
  // Day 38 (docs/ARTWORK.md): no third-party image host; every catalog picture comes through the NAS.
  assert.ok(!/preconnect" href="https:/.test(html));
});

test('scrolling stays on the compositor: no blur under badges or dialogs, a transform shimmer', () => {
  const rule = (sheet, selector) => sheet.match(new RegExp(`(^|\\n)${selector.replace(/[.:()[\]]/g, '\\$&')}\\s*\\{([^}]*)\\}`))?.[2] ?? '';
  assert.ok(rule(css, '.poster-badge').includes('background'));
  assert.ok(!/backdrop-filter/.test(rule(css, '.poster-badge')));
  assert.ok(!/backdrop-filter/.test(rule(css, 'dialog::backdrop')));
  assert.ok(!/background-position/.test(base.slice(base.indexOf('@keyframes shimmer'), base.indexOf('@media (prefers-reduced-motion'))));
  assert.match(base, /@keyframes shimmer \{\s*to \{\s*transform: translateX\(100%\);/);
});

test('touch: recommendation posters hide their × behind the ⋯ menu; the mouse keeps the ×', () => {
  assert.match(source, /removable\(titleCard\(title\), `Not interested in \$\{title\.title\}`, async \(\) => dismissPick\(title\),\s*\{ menu: "Not interested", name: title\.title \}\)/);
  const touch = css.slice(css.indexOf('@media (hover: none) {', css.indexOf('.card-more { display: none; }')));
  assert.match(touch, /\.has-menu \.card-remove \{ display: none; \}/);
  assert.match(touch, /\.has-menu \.card-more \{/);
});
