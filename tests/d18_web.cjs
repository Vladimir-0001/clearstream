// Day 18, web team (docs/FRONTEND-PERFORMANCE.md "Day 18: web", docs/IOS-PLAYBACK.md "Day 18: web"): the user team's
// U18-1 (a Browse return jumped 8 s in), U18-7 (the remembered Continue row was tappable before the server's row
// swapped it), U18-9 (the "Can't reach your NAS" note's button changed width, and recovery waited for the next retry
// step) and U18-8 (Get & play's "a few minutes" over presses that played in 4 s). The real app.js functions
// (restoreScroll, keepLastScreen, restoreLastScreen, savedBrowseShown, paintSnapshot, settleSnapshot, loadContinue,
// the session check's cantReach/reached/startApp, getWait) run in a vm on small fakes.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d18_web.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const css = fs.readFileSync('app/static/styles.css', 'utf8');
const slice = (from, to) => {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start, `${from} … ${to}`);
  return source.slice(start, end);
};
const flush = () => new Promise((resolve) => setImmediate(resolve));

class El {
  constructor(id = '', cls = '') {
    this.id = id; this.children = []; this.hidden = false; this.inert = false; this.dataset = {}; this.attrs = {};
    this.listeners = {}; this.parent = null; this.box = { top: 0, bottom: 0 };
    const set = new Set(cls.split(' ').filter(Boolean));
    this.classList = { add: (...c) => c.forEach((x) => set.add(x)), remove: (...c) => c.forEach((x) => set.delete(x)), contains: (c) => set.has(c), set };
  }
  get textContent() { return this.children.map((c) => (typeof c === 'string' ? c : c.textContent)).join(''); }
  set textContent(v) { this.children = [String(v)]; }
  append(...kids) { kids.flat().filter((k) => k != null && k !== false).forEach((k) => { if (k instanceof El) k.parent = this; this.children.push(k); }); }
  replaceChildren(...kids) { this.children = []; this.append(...kids); this.replaced = (this.replaced || 0) + 1; }
  after(el) { const list = this.parent.children; list.splice(list.indexOf(this) + 1, 0, el); el.parent = this.parent; }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter((c) => c !== this); this.removed = true; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k]; }
  removeAttribute(k) { delete this.attrs[k]; }
  getBoundingClientRect() { return this.box; }
  all(cls) {
    const found = [];
    for (const c of this.children) if (c instanceof El) {
      if (c.classList.contains(cls)) found.push(c);
      found.push(...c.all(cls));
    }
    return found;
  }
  querySelector(sel) { return this.all(sel.replace(/^\./, ''))[0] || null; }
}
class Store {
  constructor() { this.map = new Map(); }
  getItem(k) { return this.map.has(k) ? this.map.get(k) : null; }
  setItem(k, v) { this.map.set(k, String(v)); }
  removeItem(k) { this.map.delete(k); }
}
// document/window listeners by type, with capture ones first (as a real dispatch from the document runs them).
function events() {
  const list = [];
  // Day 47 (docs/HOME-PRESS.md): a listener added with a `signal` goes when it aborts, as a browser's does.
  const add = (type, fn, opts) => {
    if (opts?.signal?.aborted) return;
    list.push({ type, fn, capture: opts === true || !!opts?.capture });
    opts?.signal?.addEventListener('abort', () => remove(type, fn, opts), { once: true });
  };
  const remove = (type, fn, opts) => {
    const capture = opts === true || !!opts?.capture;
    const i = list.findIndex((l) => l.type === type && l.fn === fn && l.capture === capture);
    if (i >= 0) list.splice(i, 1);
  };
  const fire = (type, e = {}) => [...list.filter((l) => l.type === type && l.capture), ...list.filter((l) => l.type === type && !l.capture)]
    .forEach((l) => l.fn({ type, ...e }));
  return { list, add, remove, fire, count: (type) => list.filter((l) => l.type === type).length };
}

// ---------- U18-1: a Browse return lands where it was left, at once, or stays put ----------
function scrollCtx() {
  const ev = events();
  const ctx = vm.createContext({ addEventListener: ev.add, removeEventListener: ev.remove, pending: new Map(), Math, Promise });
  vm.runInContext(slice('function restoreScroll(', 'const ADMIN_ROUTES'), ctx);
  return { ctx, ev };
}
// A fake clock: each wait(100) moves it on and lets `at(ms)` change the page.
function page({ height, busyUntil = 0, grows = [] }) {
  const p = { now: 0, height, scrolled: null, y: 0 };
  p.opts = {
    pageHeight: () => p.height,
    scrollTo: (y) => { p.scrolled = { y, ms: p.now }; },
    busy: () => p.now < busyUntil,
    at: () => p.y,
    wait: async (ms) => {
      p.now += ms;
      for (const g of grows) if (g.ms <= p.now && !g.done) { g.done = true; p.height = g.height; }
    },
  };
  return p;
}

test('U18-1 replay: Browse left at y=2063 (72 cards) reopens there at once, never at the top with a jump 8 s later', async () => {
  // What the return keeps and restores (real keepLastScreen, restoreLastScreen, savedBrowseShown, parseHash/hashFor).
  const local = new Store(), session = new Store();
  const NOW = Date.parse('2026-11-24T10:39:00Z');
  const ctx = vm.createContext({
    state: { csrf: 't', username: 'owner', view: 'movies', browse: { items: Array.from({ length: 72 }, (_, i) => ({ id: i })) } },
    location: { hash: '#/movies' }, localStorage: local, sessionStorage: session, Date: { now: () => NOW },
    history: { state: null, replaceState(state, _t, url) { this.state = state; ctx.location.hash = url; } },
    window: { scrollY: 2063, addEventListener() {} }, document: { hidden: true, addEventListener() {} },
    inAppShell: () => true, URLSearchParams, Math, JSON, String, Number,
    SCROLL_PREFIX: 'clearstream.scroll.',
  });
  vm.runInContext(slice('const ROUTES = {', '// Opening the sheet or player pushes'), ctx);
  vm.runInContext(slice('const BROWSE_PAGE = ', 'let browseNearEnd'), ctx);
  vm.runInContext(slice('const BROWSE_SHOWN_PREFIX', '// `restore`: the number of cards'), ctx);
  vm.runInContext(slice('const SNAPSHOT_KEY', '// Before the session check: the remembered Home'), ctx);
  ctx.keepLastScreen(); // the app leaves the screen (visibilitychange hidden, pagehide)
  const last = JSON.parse(local.getItem('clearstream.last-screen'));
  assert.deepEqual([last.hash, last.y, last.shown], ['#/movies', 2063, 72], 'the cards shown are kept with the place');
  // iOS ended the app: a new page, with a new session storage. The return seeds both for route().
  ctx.location.hash = '';
  assert.equal(ctx.restoreLastScreen('owner', NOW + 60000), true);
  const entry = ctx.history.state.entry;
  assert.equal(ctx.savedBrowseShown(entry), 72, 'route() asks loadBrowse for the 3 pages at once (restore: 72)');
  assert.equal(session.getItem(`clearstream.scroll.${entry}`), '2063');
  // Then the page itself, on the run's numbers: 24 cards reach y=1663; each page's answer comes at 300 ms.
  const perPage = 1663, pagesFor = (shown) => Math.max(1, Math.ceil(shown / 24));
  const run = async (shown) => {
    const { ctx: s } = scrollCtx();
    const p = page({ height: 0, busyUntil: 300, grows: [{ ms: 300, height: pagesFor(shown) * perPage }] });
    await s.restoreScroll(2063, p.opts);
    return { scrolled: p.scrolled, gaveUpAt: p.now };
  };
  const after = await run(ctx.savedBrowseShown(entry));
  assert.deepEqual(after.scrolled, { y: 2063, ms: 300 }, 'where it was left, as the cards are drawn');
  // Day 17's return kept no count: page 0 only. It used to land at 1663 at 8 s (the user team's 8.1 s); now it stays.
  const before = await run(0);
  assert.equal(before.scrolled, null, 'no late jump to the end of the first page');
  assert.ok(before.gaveUpAt <= 1000, `stops looking once the drawn page stood still (${before.gaveUpAt} ms)`);
  // An older last-screen without `shown`, and a non-Browse page, seed no count.
  local.setItem('clearstream.last-screen', JSON.stringify({ ...last, shown: undefined }));
  ctx.location.hash = '';
  assert.equal(ctx.restoreLastScreen('owner', NOW + 60000), true);
  assert.equal(ctx.savedBrowseShown(ctx.history.state.entry), 0);
  Object.assign(ctx.state, { view: 'library' });
  ctx.location.hash = '#/library';
  ctx.keepLastScreen();
  assert.equal(JSON.parse(local.getItem('clearstream.last-screen')).shown, undefined);
});

test('U18-1: restoreScroll waits while the page loads, and never jumps once the drawn page has stood still', async () => {
  const { ctx } = scrollCtx();
  // Skeletons for 2 s on a loaded host (busy), then the cards: the jump comes with them.
  let p = page({ height: 400, busyUntil: 2000, grows: [{ ms: 2000, height: 5000 }] });
  await ctx.restoreScroll(2063, p.opts);
  assert.deepEqual(p.scrolled, { y: 2063, ms: 2000 });
  // Drawn short at once, then a later page grows it (a background refresh 3 s on): the person is reading the top.
  p = page({ height: 1663, grows: [{ ms: 3000, height: 5000 }] });
  await ctx.restoreScroll(2063, p.opts);
  assert.equal(p.scrolled, null);
  assert.ok(p.now <= 600, `gave up within 600 ms of a still, idle page (${p.now} ms)`);
  // Still loading at the budget's end: no jump either.
  p = page({ height: 100, busyUntil: Infinity });
  await ctx.restoreScroll(2063, p.opts);
  assert.deepEqual([p.scrolled, p.now], [null, 8000]);
  // Growing in steps, not busy: each growth restarts the wait; tall enough, it lands.
  p = page({ height: 0, grows: [{ ms: 400, height: 900 }, { ms: 900, height: 1800 }, { ms: 1400, height: 2400 }] });
  await ctx.restoreScroll(2063, p.opts);
  assert.deepEqual(p.scrolled, { y: 2063, ms: 1400 });
});

test('U18-1: a scroll, a tap or a key from the person stops the restore (a scrollbar drag too)', async () => {
  for (const type of ['pointerdown', 'touchstart', 'wheel', 'keydown']) {
    const { ctx, ev } = scrollCtx();
    const p = page({ height: 0, busyUntil: 1000, grows: [{ ms: 1000, height: 5000 }] });
    const wait = p.opts.wait;
    p.opts.wait = async (ms) => { await wait(ms); if (p.now === 300) ev.fire(type); };
    await ctx.restoreScroll(2063, p.opts);
    assert.equal(p.scrolled, null, type);
    assert.equal(ev.list.length, 0, `${type}: its listeners go`);
  }
  const { ctx } = scrollCtx();
  const p = page({ height: 0, busyUntil: 1000, grows: [{ ms: 1000, height: 5000 }] });
  const wait = p.opts.wait;
  p.opts.wait = async (ms) => { await wait(ms); if (p.now === 500) p.y = 340; }; // dragged the scrollbar: no event above
  await ctx.restoreScroll(2063, p.opts);
  assert.equal(p.scrolled, null);
  // The default `busy` reads the page's own requests in flight and its skeletons (aria-busy).
  assert.match(slice('function restoreScroll(', 'const ADMIN_ROUTES'), /busy = \(\) => pending\.size > 0 \|\| !!globalThis\.document\?\.querySelector\?\.\('\.view:not\(\[hidden\]\) \[aria-busy="true"\]'\)/);
});

// ---------- U18-7: the remembered Continue row takes no tap until the server's row replaces it ----------
const NOW = Date.parse('2026-11-24T10:39:00Z');
const card = (p) => Object.assign(new El('', 'card'), { item: p, label: p.name });
function home({ snap }) {
  const ev = events();
  const ids = ['boot', 'appbar', 'tabbar', 'main', 'view-home', 'continue-shelf', 'home-shelves'];
  const els = Object.fromEntries(ids.map((id) => [`#${id}`, new El(id, id === 'view-home' ? 'view' : '')]));
  els['#continue-shelf'].box = { top: 400, bottom: 640 };
  const local = new Store();
  local.setItem('clearstream.home-snapshot', JSON.stringify(snap));
  const calls = { opened: [], heroLoading: 0 };
  const ctx = vm.createContext({
    state: { csrf: null, username: 'owner' }, location: { hash: '' }, localStorage: local, sessionStorage: new Store(),
    Date: { now: () => NOW }, JSON, Math, Array, Number, String, Promise,
    history: { state: null, replaceState() {} },
    window: { scrollY: 0, addEventListener() {} },
    document: { hidden: false, body: Object.assign(new El('body'), { dataset: {} }), addEventListener: ev.add, removeEventListener: ev.remove,
      documentElement: { classList: { contains: (c) => c === 'warm' } } }, // a warm start (day 29 round 9), as before
    inAppShell: () => true, URLSearchParams,
    $: (sel, root) => (root ? root.querySelector(sel) : els[sel] ?? null),
    $$: (sel) => (sel === '.view' ? [els['#view-home']] : []),
    h: (_tag, attrs, ...kids) => { const el = new El('', attrs?.class || ''); el.attrs = { ...(attrs || {}) }; el.append(...kids); return el; },
    renderFeature() {}, picksShelf: () => new El('', 'shelf'), heroLoading: () => { calls.heroLoading++; },
    // One card per entry, in the order given (the real continueCards is run by tests/d17_relaunch.cjs).
    continueCards: (data) => data.map(card),
    continueLead: () => null, rememberShelf() {}, // 4b: no point with a position here (docs/STREAMING.md)
    shelf: (label, cards) => {
      const section = new El('', 'shelf'), head = new El('', 'shelf-head'), h2 = new El('', 'h2');
      h2.append(label); head.append(h2); section.append(head, ...cards);
      return section;
    },
    cachedApi: async (path) => ctx.answers[path], routeSignal: () => undefined, isAbort: (ex) => ex?.name === 'AbortError',
    HOME_TTL: 60000, answers: {}, hintContinue: () => {}, forgetNewEpisodes: () => {}, // day 32 (tests/d32_new_episodes_browser.cjs)
    // Day 18 review: the finger wait's cap (FINGER_WAIT_MS); `run(ms)` fires the timers due within ms.
    timers: [], setTimeout: (fn, ms) => ctx.timers.push({ fn, ms }), clearTimeout: (i) => { if (ctx.timers[i - 1]) ctx.timers[i - 1].fn = null; },
    AbortController, // day 47: the touch watch's listeners last one AbortController's lifetime
  });
  vm.runInContext(slice('const ROUTES = {', '// Opening the sheet or player pushes'), ctx);
  vm.runInContext(slice('const SNAPSHOT_KEY', '// The app-shell service worker, in the app only'), ctx);
  vm.runInContext(slice('async function loadContinue(', '// The player streams'), ctx);
  // keepLastScreen's visibilitychange stays; the touch watch is the pointer listeners.
  ev.watching = () => ev.list.filter((l) => l.type.startsWith('pointer')).length;
  return { ctx, els, ev, calls, row: () => els['#continue-shelf'], names: () => els['#continue-shelf'].all('card').map((c) => c.label) };
}
const remembered = { v: 1, user: 'owner', at: NOW - 60000, continue: [{ name: 'Test Film', left: '7 min left' }, { name: 'One-Piece' }], ups: [] };
const servers = [{ name: 'One-Piece', left: '3 min left' }, { name: 'Test Film' }]; // the laptop played One-Piece meanwhile

test('U18-7: the remembered row stays inert after the session answers, until the server\'s row replaces it', async () => {
  const a = home({ snap: remembered });
  assert.equal(a.ctx.paintSnapshot(NOW), 'owner');
  assert.deepEqual(a.names(), ['Test Film', 'One-Piece']);
  assert.equal(a.row().inert, true);
  // The session check answers (WebKit at 1 Mbit/s: 291 ms). The page is usable; the remembered cards still aren't.
  a.ctx.state.csrf = 't';
  a.ctx.settleSnapshot('owner', 'owner');
  assert.deepEqual([a.els['#main'].inert, a.els['#appbar'].inert, a.els['#tabbar'].inert], [false, false, false]);
  assert.equal(a.row().inert, true, 'a tap here could open the card about to move (U18-7: tappable from 291 ms)');
  assert.ok(a.row().classList.contains('is-stale'));
  // The server's row (1458 ms): another order. It replaces the row, and its cards take taps.
  a.ctx.answers = { '/api/playback': servers, '/api/playback/next-up': [] };
  await a.ctx.loadContinue();
  assert.deepEqual(a.names(), ['One-Piece', 'Test Film']);
  assert.deepEqual([a.row().inert, a.row().classList.contains('is-stale')], [false, false]);
  assert.equal(a.ev.watching(), 0, 'the touch watch is gone with the remembered row');
  // Hand-off: the card now carries the server's point (the laptop's "3 min left"), never the remembered one.
  assert.equal(a.row().all('card')[0].item.left, '3 min left');
  assert.deepEqual(JSON.parse(a.ctx.localStorage.getItem('clearstream.home-snapshot')).continue, servers, 'and is remembered in turn');
});

test('U18-7: a finger on the row when the server\'s row comes keeps it still until the finger lifts', async () => {
  const a = home({ snap: remembered });
  a.ctx.paintSnapshot(NOW);
  a.ctx.state.csrf = 't';
  a.ctx.settleSnapshot('owner', 'owner');
  const drawnAt = a.row().replaced;
  a.ev.fire('pointerdown', { pointerId: 1, clientY: 500 }); // on the row (400–640)
  a.ctx.answers = { '/api/playback': servers, '/api/playback/next-up': [] };
  await a.ctx.loadContinue();
  assert.deepEqual(a.names(), ['Test Film', 'One-Piece'], 'nothing moves under the finger');
  assert.equal(a.row().replaced, drawnAt);
  assert.equal(a.row().inert, true, 'and nothing under it can be opened');
  a.ev.fire('pointerup', { pointerId: 1 });
  assert.deepEqual(a.names(), ['One-Piece', 'Test Film'], 'swapped as it lifts');
  assert.deepEqual([a.row().inert, a.ev.watching()], [false, 0]);
  // A finger elsewhere (the hero, above the row) doesn't hold the swap.
  const b = home({ snap: remembered });
  b.ctx.paintSnapshot(NOW);
  b.ctx.state.csrf = 't';
  b.ev.fire('pointerdown', { pointerId: 2, clientY: 120 });
  b.ctx.answers = { '/api/playback': servers, '/api/playback/next-up': [] };
  await b.ctx.loadContinue();
  assert.deepEqual(b.names(), ['One-Piece', 'Test Film']);
  // Signed out while the finger waited: nothing is drawn for the signed-out account (PT-59's rule).
  const c = home({ snap: remembered });
  c.ctx.paintSnapshot(NOW);
  c.ctx.state.csrf = 't';
  c.ev.fire('pointerdown', { pointerId: 3, clientY: 450 });
  c.ctx.answers = { '/api/playback': servers, '/api/playback/next-up': [] };
  await c.ctx.loadContinue();
  c.ctx.state.csrf = null;
  c.ev.fire('pointercancel', { pointerId: 3 });
  assert.deepEqual(c.names(), ['Test Film', 'One-Piece']);
  assert.equal(c.ev.watching(), 0);
});

// Day 18 review fixes (docs/PLAY-NOW.md "Day 18 review fixes: apps", item 4): a finger whose lift never
// comes no longer leaves the remembered row inert until the next Home visit.
const run = (a, ms) => a.ctx.timers.forEach((t) => { if (t.fn && t.ms <= ms) { const fn = t.fn; t.fn = null; fn(); } });
test('U18-7 review: a lost lift lets the server\'s row in after FINGER_WAIT_MS, or at once when the app goes to the background', async () => {
  const a = home({ snap: remembered });
  a.ctx.paintSnapshot(NOW);
  a.ctx.state.csrf = 't';
  a.ctx.settleSnapshot('owner', 'owner');
  const others = a.ev.count('visibilitychange'); // keepLastScreen's
  a.ev.fire('pointerdown', { pointerId: 1, clientY: 500 }); // no pointerup or pointercancel ever comes
  a.ctx.answers = { '/api/playback': servers, '/api/playback/next-up': [] };
  await a.ctx.loadContinue();
  run(a, 3999);
  assert.deepEqual(a.names(), ['Test Film', 'One-Piece'], 'still waiting for the finger');
  assert.equal(a.row().inert, true);
  run(a, 4000);
  assert.deepEqual(a.names(), ['One-Piece', 'Test Film'], 'before the fix: inert and "Updating…" until the next Home');
  assert.deepEqual([a.row().inert, a.row().classList.contains('is-stale'), a.ev.watching(), a.ev.count('visibilitychange')], [false, false, 0, others]);
  assert.equal(a.row().all('card')[0].item.left, '3 min left', 'the hand-off: the server\'s point');
  // The app sent to the background with the finger down while the row waits: no wait at all.
  const b = home({ snap: remembered });
  b.ctx.paintSnapshot(NOW);
  b.ctx.state.csrf = 't';
  b.ev.fire('pointerdown', { pointerId: 2, clientY: 450 });
  b.ctx.answers = { '/api/playback': servers, '/api/playback/next-up': [] };
  await b.ctx.loadContinue();
  assert.deepEqual(b.names(), ['Test Film', 'One-Piece']);
  b.ctx.document.hidden = true;
  b.ev.fire('visibilitychange');
  assert.deepEqual(b.names(), ['One-Piece', 'Test Film'], 'hidden while it waited');
  assert.deepEqual([b.row().inert, b.ev.watching(), b.ev.count('visibilitychange')], [false, 0, others]);
  // A finger that lifts in time cancels the cap: nothing is drawn twice.
  const c = home({ snap: remembered });
  c.ctx.paintSnapshot(NOW);
  c.ctx.state.csrf = 't';
  c.ev.fire('pointerdown', { pointerId: 3, clientY: 500 });
  c.ctx.answers = { '/api/playback': servers, '/api/playback/next-up': [] };
  await c.ctx.loadContinue();
  c.ev.fire('pointerup', { pointerId: 3 });
  const drawn = c.row().replaced;
  run(c, 4000);
  assert.equal(c.row().replaced, drawn);
});

test('U18-7: a failed read or another account takes the row away and makes the shelf usable again', async () => {
  const a = home({ snap: remembered });
  a.ctx.paintSnapshot(NOW);
  a.ctx.state.csrf = 't';
  a.ctx.cachedApi = async () => { throw Object.assign(new Error('HTTP 502'), { status: 502 }); };
  await a.ctx.loadContinue();
  assert.deepEqual([a.names(), a.row().inert, a.row().classList.contains('is-stale'), a.ev.watching()], [[], false, false, 0]);
  const b = home({ snap: remembered });
  b.ctx.paintSnapshot(NOW);
  b.ctx.settleSnapshot('owner', 'kid');
  assert.deepEqual([b.names(), b.row().inert, b.ev.watching(), b.calls.heroLoading], [[], false, 0, 1]);
  // No snapshot row (nothing to continue): the shelf is never made inert.
  const c = home({ snap: { ...remembered, continue: [] } });
  c.ctx.paintSnapshot(NOW);
  assert.deepEqual([c.row().inert, c.ev.watching()], [false, 0]);
});

// ---------- U18-9: the reach note keeps its width, and recovery follows the link at once ----------
const apiError = (status) => Object.assign(new Error(`HTTP ${status}`), { status });
const signedIn = { authenticated: true, username: 'owner', csrf_token: 't' };
function reachApp() {
  const ev = events(), win = events();
  const clock = { now: 0, timers: [], id: 0 };
  const body = new El('body');
  const calls = { enter: 0, asked: [] };
  const ctx = vm.createContext({
    AbortController, // #508: every check has its own (no fallback for a browser without one)
    // A warm start (day 29 round 9): the splash goes at once, as these tests always had it.
    document: { hidden: false, body, addEventListener: ev.add, removeEventListener: ev.remove,
      documentElement: { classList: { contains: (c) => c === 'warm' } } },
    window: { addEventListener: win.add, removeEventListener: win.remove },
    navigator: { onLine: true }, Math, Array, Promise,
    $: () => null,
    h: (_tag, attrs, ...kids) => { const el = new El('', attrs?.class || ''); el.attrs = { ...(attrs || {}) }; el.append(...kids); return el; },
    setTimeout: (fn, ms) => { const id = ++clock.id; clock.timers.push({ id, fn, ms, at: clock.now + ms }); return id; },
    clearTimeout: (id) => { clock.timers = clock.timers.filter((t) => t.id !== id); },
    identitySeq: 0, setIdentity() {}, heard() {}, owedWipe() {}, // r10 LOW 4: an owed sign-out (d41 r10 tests it); day 32 r3: startApp installs the identity itself, once its ticket holds (r7: heard notes it)
    refreshSession: async () => { calls.asked.push(clock.now); const a = ctx.answer(clock.now); if (a instanceof Error) throw a; return a; },
    settleSnapshot() {}, restoreLastScreen() {}, enterApp: () => { calls.enter++; }, showAuth() {}, authMessage: () => '',
    bootPainted: null,
  });
  vm.runInContext(slice('const REACH_RETRY_MS', '// ---------- dialogs ----------'), ctx);
  const note = () => body.children.find((c) => c instanceof El && c.classList.contains('reach-note')) || null;
  // Runs the timers in time order until the app enters (or `until` ms).
  const run = async (until = 120000) => {
    while (!calls.enter && clock.timers.length) {
      clock.timers.sort((x, y) => x.at - y.at);
      const t = clock.timers.shift();
      if (t.at > until) break;
      clock.now = t.at;
      t.fn();
      await flush();
    }
  };
  return { ctx, ev, win, clock, calls, note, run };
}

test('U18-9: "Try again" never changes its words or width; a spinner covers it while a check is out', async () => {
  const a = reachApp();
  a.ctx.answer = () => apiError(502);
  await a.ctx.startApp();
  const button = a.note().children[1];
  assert.equal(button.textContent, 'Try again');
  let answer;
  a.ctx.refreshSession = () => new Promise((resolve, reject) => { answer = { resolve, reject }; });
  button.attrs.onclick();
  assert.equal(a.note().children[1], button, 'the same button');
  assert.deepEqual([button.textContent, button.attrs['aria-busy'], button.disabled], ['Try again', 'true', undefined], 'its label stays; busy, not disabled (no restyle)');
  assert.deepEqual(button.children.map((c) => c.classList.set.has('reach-label') ? 'label' : [...c.classList.set].join(' ')), ['label', 'btn-spinner reach-busy']);
  assert.equal(button.children[1].attrs['aria-hidden'], 'true');
  const first = answer;
  button.attrs.onclick();
  assert.equal(answer, first, 'a second press while it asks asks nothing');
  answer.reject(apiError(503));
  await flush();
  assert.deepEqual([button.textContent, button.attrs['aria-busy']], ['Try again', undefined]);
  // The look: the label hides (keeping its box) and the spinner shows, both only after 250 ms of asking, and the
  // spinner is out of the flow; the button doesn't shrink in the note's flex row.
  assert.match(css, /\.reach-note \.btn \{position:relative;flex:none\}/);
  assert.match(css, /\.reach-note \.reach-busy \{position:absolute;inset:0;margin:auto;visibility:hidden\}/);
  assert.match(css, /\.reach-note \.btn\[aria-busy="true"\] \.reach-label \{visibility:hidden;transition:visibility 0s \.25s\}/);
  assert.match(css, /\.reach-note \.btn\[aria-busy="true"\] \.reach-busy \{visibility:visible;transition:visibility 0s \.25s\}/);
  assert.doesNotMatch(slice('const REACH_RETRY_MS', '// ---------- dialogs ----------'), /Trying…/);
});

test('U18-9: a cut link comes back within 2 s of the link, not at the next 3/6/15 s step', async () => {
  // The user team's case: a 7 s cut came back at 9.1 s (day 17's 3 s and 6 s steps). Now 1 s, then every 2 s.
  for (const back of [3000, 7000, 12000, 25000]) {
    const a = reachApp();
    a.ctx.answer = (now) => (now >= back ? signedIn : apiError(0));
    await a.ctx.startApp();
    await a.run();
    assert.equal(a.calls.enter, 1, `cut of ${back} ms`);
    const lag = a.clock.now - back;
    assert.ok(lag >= 0 && lag <= 2000, `cut of ${back} ms: in ${lag} ms after the link`);
  }
  // After half a minute every 5 s, then 15 s and 30 s.
  const a = reachApp();
  a.ctx.answer = () => apiError(502);
  await a.ctx.startApp();
  await a.run(200000);
  const gaps = a.calls.asked.slice(1).map((t, i) => t - a.calls.asked[i]);
  assert.deepEqual(gaps.slice(0, 22), [1000, ...Array(14).fill(2000), ...Array(6).fill(5000), 15000]);
  assert.ok(gaps.slice(22).every((g) => g === 30000));
  // A busy NAS (429) keeps the slow steps.
  const busy = reachApp();
  busy.ctx.answer = () => apiError(429);
  await busy.ctx.startApp();
  await busy.run(60000);
  assert.deepEqual(busy.calls.asked.slice(1, 4).map((t, i) => t - busy.calls.asked[i]), [3000, 6000, 15000]);
});

test('U18-9: back online (or on screen) while a check is still out: a check goes out beside it at once', async () => {
  // Day 37 audit (item 4): the wake no longer aborts the check already out (a slow NAS's answer may be on its way);
  // it sends one beside it, and the first answer wins.
  for (const back of ['online', 'visibilitychange']) {
    const a = reachApp();
    a.ctx.answer = () => apiError(0);
    a.ctx.navigator.onLine = false;
    await a.ctx.startApp();
    let answer;
    a.ctx.refreshSession = () => { a.calls.asked.push(a.clock.now); return new Promise((resolve, reject) => { answer = { resolve, reject }; }); };
    a.clock.now = 1000;
    a.clock.timers.shift().fn(); // the 1 s retry goes out, and hangs (the link is still down)
    a.clock.now = 1400;
    a.ctx.navigator.onLine = true;
    a.ctx.refreshSession = async () => { a.calls.asked.push(a.clock.now); return signedIn; };
    (back === 'online' ? a.win : a.ev).fire(back); // before day 18: ignored while asking, so it waited for the next step
    await flush();
    assert.deepEqual([a.calls.enter, a.note(), a.calls.asked.at(-1)], [1, null, 1400], `${back}: in at once`);
    answer.reject(apiError(0)); // the hung one, dropped, ends late: says nothing
    await flush();
    assert.deepEqual([a.calls.enter, a.note()], [1, null]);
  }
});

// ---------- U18-8: Get & play says how soon it usually starts, honestly ----------
function words() {
  const ctx = vm.createContext({});
  vm.runInContext(`${slice('function startCost(', 'async function releaseChoices(')}\n${slice('const GET_WAIT', '// Get & play can\'t start anything')}\nthis.GET_WAIT = GET_WAIT;`, ctx);
  return ctx;
}
const release = (level) => ({ torrent_url: 'u', availability: { level }, confidence: {}, compat: { level: 'browser' }, quality: { resolution: 1080 }, title: level });
const offer = (level) => ({ complete: true, choices: [{ recommended: true, release: release(level), alternates: [] }] });

test('U18-8: a widely shared copy "starts in seconds" (it played in 4 s); minutes only for a rare copy', () => {
  const { getWait, GET_WAIT } = words();
  // Day 28 (docs/UI.md): the same three answers, in fewer words.
  assert.equal(getWait(offer('fast')), 'Usually starts in seconds.');
  assert.equal(getWait(offer('good')), GET_WAIT); // day 22 (U22-8): "within a minute" played in 4.5 s
  assert.equal(getWait(offer('slow')), 'Rarely shared: the start may take minutes.');
  // Nothing known yet: what happens, no time it can't back up.
  assert.equal(GET_WAIT, 'Plays while it downloads.');
  assert.equal(getWait(null), GET_WAIT);
  assert.equal(getWait({ complete: false, choices: [] }), GET_WAIT);
  assert.equal(getWait(offer('unknown')), GET_WAIT);
  for (const said of [GET_WAIT, getWait(offer('fast')), getWait(offer('good'))]) {
    assert.doesNotMatch(said, /minutes|Downloads first|first\./, said); // it doesn't download first, and isn't minutes
  }
  assert.equal(getWait({ complete: true, choices: [] }), 'Not available to download right now.');
});
