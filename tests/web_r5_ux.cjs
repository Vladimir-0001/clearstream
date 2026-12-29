// Round 5b web QA fixes (docs/WEB-UX.md "Round 5b"): Back/reload to a deep Browse grid, the artwork control's focus
// and on-screen cards, and the TV app's device-code polling. Run: node --test tests/web_r5_ux.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const slice = (from, to, text = source) => {
  const start = text.indexOf(from), end = text.indexOf(to, start);
  assert.ok(start >= 0 && end > start, `${from} … ${to}`);
  return text.slice(start, end);
};
const savedKey = (t) => `${t.kind}/${t.id}`;
const film = (n) => ({ kind: 'movie', id: `tt${1000000 + n}`, title: `Film ${n}` });
const range = (from, to) => Array.from({ length: to - from }, (_, i) => film(from + i));
const page = (items, more = true) => ({ items, has_more: more, total: items.length, total_exact: !more, errors: [] });

// ---------- Browse: Back/reload draws every card the entry showed ----------
function storage(fail = false) {
  const map = new Map();
  return {
    map,
    getItem: (k) => { if (fail) throw new Error('SecurityError'); return map.has(k) ? map.get(k) : null; },
    setItem: (k, v) => { if (fail) throw new Error('SecurityError'); map.set(k, String(v)); },
  };
}
// `answer(skip)`: the page for one skip (or an Error). `delay`: ms before each answer (a virtual clock in `clock`).
function browse(answer, { delay = 0, clock = { now: 0 }, store = storage(), entry = 'e1' } = {}) {
  const el = () => ({ hidden: false, disabled: false, textContent: '', setAttribute() {} });
  const nodes = { '#browse-grid': el(), '#browse-next': el(), '#browse-pager': el(), '#browse-status': el(), '#browse-sort': { value: 'default' } };
  const asked = [], drawn = [];
  const ctx = vm.createContext({
    URLSearchParams, savedKey,
    state: { browse: { kind: 'movie', q: '', genre: '', skip: 0, seq: 0, items: [] }, csrf: 'x' },
    responses: new Map(),
    history: { state: { entry } },
    sessionStorage: store,
    $: (selector) => nodes[selector],
    syncPageUrl() {}, skeletons() {}, routeSignal: () => undefined, report() {},
    isAbort: (ex) => ex?.name === 'AbortError',
    requestAnimationFrame: (fn) => fn(),
    renderBrowse: (added) => drawn.push(added ? added.length : 'all'),
    cachedApi: (path) => {
      const skip = Number(new URLSearchParams(path.split('?')[1]).get('skip'));
      asked.push({ skip, at: clock.now });
      const value = answer(skip);
      return new Promise((resolve, reject) => {
        const settle = () => (value instanceof Error ? reject(value) : resolve(value));
        if (!delay) return settle();
        clock.timers.push({ at: clock.now + delay, run: settle });
      });
    },
  });
  vm.runInContext(slice('const BROWSE_PAGE = ', '// Titles you already have get'), ctx);
  return { ctx, nodes, asked, drawn, store };
}
const popular = (skip) => page(range(skip, skip + 24), skip + 24 < 240 + 24);

test('Back/reload to 240 cards asks every page at once and draws the grid once', async () => {
  const { ctx, asked, drawn, store } = browse(popular);
  await ctx.loadBrowse({ restore: 240 });
  assert.deepEqual(asked.map((a) => a.skip), [0, 24, 48, 72, 96, 120, 144, 168, 192, 216]);
  assert.equal(ctx.state.browse.items.length, 240);
  assert.equal(new Set(ctx.state.browse.items.map(savedKey)).size, 240);
  assert.deepEqual(drawn, ['all']); // one render, not ten appends
  assert.equal(ctx.state.browse.skip, 216); // Show more would carry on from the next page
  assert.equal(store.map.get('clearstream.browse.e1'), '240');
});

test('a fresh visit still asks page 0 only, and each Show more records the new count', async () => {
  const { ctx, asked, store } = browse(popular);
  await ctx.loadBrowse();
  assert.deepEqual(asked.map((a) => a.skip), [0]);
  assert.equal(store.map.get('clearstream.browse.e1'), '24');
  await ctx.loadBrowse({ more: true });
  assert.equal(store.map.get('clearstream.browse.e1'), '48');
  await ctx.loadBrowse({ restore: 30 }); // 30 cards → 2 pages
  assert.deepEqual(asked.map((a) => a.skip), [0, 24, 0, 24]);
});

test('a later page failing keeps the pages before it, and Show more retries from there', async () => {
  let fail = true;
  const { ctx, nodes, asked } = browse((skip) => (skip === 48 && fail ? new Error('offline') : popular(skip)));
  await ctx.loadBrowse({ restore: 120 });
  assert.equal(ctx.state.browse.items.length, 48);
  assert.equal(ctx.state.browse.hasMore, true);
  assert.equal(nodes['#browse-pager'].hidden, false);
  fail = false;
  await ctx.loadBrowse({ more: true });
  assert.equal(asked.at(-1).skip, 48);
  assert.equal(ctx.state.browse.items.length, 72);
});

test('a superseded restore (another genre chosen meanwhile) is dropped', async () => {
  const clock = { now: 0, timers: [] };
  const { ctx } = browse(popular, { delay: 300, clock });
  const first = ctx.loadBrowse({ restore: 96 });
  ctx.state.browse.seq++;
  clock.timers.splice(0).forEach((t) => t.run());
  await first;
  assert.equal(ctx.state.browse.items.length, 0);
});

test('the shown count: per entry, none for the sheet\'s entry, capped at 240, storage off is page 0', () => {
  const { ctx, store } = browse(popular);
  ctx.saveBrowseShown(96);
  assert.equal(ctx.savedBrowseShown('e1'), 96);
  assert.equal(ctx.savedBrowseShown('other'), 0);
  store.map.set('clearstream.browse.big', '9999');
  assert.equal(ctx.savedBrowseShown('big'), 240);
  ctx.history.state = { overlay: 'title' };
  ctx.saveBrowseShown(12);
  assert.equal(store.map.get('clearstream.browse.e1'), '96');
  const off = browse(popular, { store: storage(true) });
  assert.doesNotThrow(() => off.ctx.saveBrowseShown(24));
  assert.equal(off.ctx.savedBrowseShown('e1'), 0);
});

test('route() passes the entry\'s count only when the entry was scrolled', () => {
  const branch = slice('if (section === "browse") {', '} else if (view !== "search")');
  // Day 26 (privacy 2b's trim): route() reads the entry and its saved offset once, before the branch
  assert.match(slice('function route() {', 'if (section === "browse") {'),
    /const entry = changed \? scrollEntry\(\) : null, resume = entry \? savedScroll\(entry\) : 0;/);
  assert.match(branch, /loadBrowse\(\{ restore: resume \? savedBrowseShown\(entry\) : 0 \}\)/);
  // The Back-from-the-sheet path (same page key) returns before any of this, so it is unchanged.
  assert.match(slice('function route() {', 'state.pageKey = key;'), /key === state\.pageKey\) return void syncOverlays\(params\)/);
});

// QA's repro, replayed: 240 cards, scrollY 8141 (33.9 px of page per card at that width), each answer 300 ms.
// restoreScroll polls every 100 ms for up to 8 s. Before: only page 0 was asked, so it waited the whole budget and
// landed at the end of what loaded. After: the target exists once the ten parallel answers are in.
async function replay(restore) {
  const clock = { now: 0, timers: [] };
  const { ctx } = browse(popular, { delay: 300, clock });
  vm.runInContext(slice('function restoreScroll(', 'const ADMIN_ROUTES'), ctx);
  const loading = ctx.loadBrowse({ restore });
  const perCard = 8141 / 240;
  let at = null;
  const wait = async (ms) => {
    clock.now += ms;
    for (const t of clock.timers.filter((t) => t.at <= clock.now)) {
      clock.timers.splice(clock.timers.indexOf(t), 1);
      t.run();
    }
    await new Promise((r) => setImmediate(r)); // let loadBrowse take the answers
  };
  await ctx.restoreScroll(8141, {
    pageHeight: () => Math.round(ctx.state.browse.items.length * perCard),
    scrollTo: (y) => (at = { y, ms: clock.now }), wait, busy: () => ctx.state.browse.loading,
  });
  await wait(0);
  await loading;
  return at;
}
test('replayed QA repro: Back to 240 cards lands at 8141 within 0.3 s instead of 8 s at the top', async () => {
  const before = await replay(0), after = await replay(240);
  // Round 5b: it landed at { y: 814, ms: 8000 }, the end of the 24 cards page 0 holds (QA saw 3222). Day 18 (U18-1):
  // a page drawn too short for the place it was left stays where it is: no late jump at all.
  assert.equal(before, null);
  assert.deepEqual(after, { y: 8141, ms: 300 });
});

// ---------- artwork control ----------
function artwork({ sheetOpen = true, fresh = { kind: 'movie', id: 'tt1', title: 'Planet Earth', poster: 'https://img/p.jpg' } } = {}) {
  const focused = [], rendered = [], postered = [];
  const newButton = { focus: () => focused.push('new poster button') };
  const newBody = { querySelector: () => newButton };
  const again = { open: false };
  const nodes = { '#title-dialog': { open: sheetOpen }, '#title-content .artwork-mark': again };
  const ctx = vm.createContext({
    savedKey, titleUrl: (t) => `/api/entertainment/title/${t.kind}/${t.id}`,
    state: { sheet: { key: 'movie/tt1' } },
    $: (selector, root) => (root === again ? newBody : root ? root.querySelector(selector) : nodes[selector]),
    api: async (_path, { json }) => ({ poster: json.poster ?? false, backdrop: json.backdrop ?? false }),
    cachedApi: async () => fresh,
    forgetTitleArt() {}, toast() {}, renderTitle() {},
    renderArtworkMark: (title, body, mark) => rendered.push({ title, body, mark }),
    markCardPosters: (title, url) => postered.push(url),
  });
  vm.runInContext(slice('async function markArtwork(', 'function renderTitle('), ctx);
  vm.runInContext(slice('function waitOn(', '// A press that may wait'), ctx); // #335 part 2 PR B: the mark's button shows its wait with it
  return { ctx, focused, rendered, postered, again, newBody };
}

test('"Poster is wrong" puts focus on the redrawn control, not <body>', async () => {
  const { ctx, focused, rendered, again, newBody } = artwork();
  const button = { disabled: false };
  await ctx.markArtwork({ kind: 'movie', id: 'tt1', title: 'Planet Earth' }, { querySelector: () => null }, 'poster', true, button);
  assert.equal(again.open, true);
  assert.equal(rendered.at(-1).body, newBody);
  assert.deepEqual(focused, ['new poster button']);
});

test('the sheet already closed: the control is redrawn in place and its button refocused', async () => {
  const { ctx, focused, rendered } = artwork({ sheetOpen: false });
  const oldBody = { querySelector: (sel) => (sel === '[data-part="backdrop"]' ? { focus: () => focused.push('backdrop') } : null) };
  await ctx.markArtwork({ kind: 'movie', id: 'tt1', title: 'Planet Earth' }, oldBody, 'backdrop', true, { disabled: false });
  assert.equal(rendered.at(-1).body, oldBody);
  assert.deepEqual(focused, ['backdrop']);
});

test('cards on screen follow a poster mark: placeholder, then the image again; backdrop leaves them', async () => {
  const { ctx, postered } = artwork();
  const title = { kind: 'movie', id: 'tt1', title: 'Planet Earth' };
  await ctx.markArtwork(title, { querySelector: () => null }, 'poster', true, {});
  await ctx.markArtwork(title, { querySelector: () => null }, 'poster', false, {});
  await ctx.markArtwork(title, { querySelector: () => null }, 'backdrop', true, {});
  assert.deepEqual(postered, [null, 'https://img/p.jpg']);
  const offline = artwork({ fresh: null });
  await offline.ctx.markArtwork(title, { querySelector: () => null }, 'poster', false, {});
  assert.deepEqual(offline.postered, []); // no URL to show again: the card is left as it is
});

test('markCardPosters swaps only that title\'s cards and keeps their badges', () => {
  const card = (t) => {
    const poster = { badges: [`badge:${t.id}`], replaceWith(next) { this.replacedBy = next; } };
    return { _title: t, poster };
  };
  const a = card({ kind: 'movie', id: 'tt1', title: 'Planet Earth', poster: 'https://img/wrong.jpg' });
  const b = card({ kind: 'series', id: 'tt1', title: 'Planet Earth (series)', poster: 'x' }); // same id, other kind
  const c = card({ kind: 'movie', id: 'tt2', title: 'Other', poster: 'y' });
  const plain = { _title: null };
  const ctx = vm.createContext({
    savedKey, document: {},
    $: (sel, root) => (sel === '.poster' ? root.poster : null),
    $$: (sel, root) => (sel === '.card' ? [a, b, c, plain] : sel === '.poster-badge' ? root.badges : []),
    posterEl: (name, url, kind) => ({ name, url, kind, kids: [], append(...k) { this.kids.push(...k); } }),
  });
  vm.runInContext(slice('function markCardPosters(', 'async function markArtwork('), ctx);
  ctx.markCardPosters({ kind: 'movie', id: 'tt1' }, null);
  assert.deepEqual({ ...a.poster.replacedBy, append: undefined }, { name: 'Planet Earth', url: null, kind: 'movie', kids: ['badge:tt1'], append: undefined });
  assert.equal(a._title.poster, null); // reopening the card's sheet starts from the same art
  assert.equal(b.poster.replacedBy, undefined);
  assert.equal(c.poster.replacedBy, undefined);
});

test('the control\'s buttons carry their part, so the redrawn one can be found', () => {
  assert.match(slice('function renderArtworkMark(', 'function forgetTitleArt('), /"data-part": part/);
});

// ---------- TV app: device-code polling ----------
const tvSource = fs.readFileSync('apps/tv-web/www/js/app.js', 'utf8');
const CS = require('../apps/tv-web/www/js/core.js');
function tvPoll(replies) {
  const sent = [], logged = [];
  const ctx = vm.createContext({
    JSON, Object,
    fetch: async (path, init) => {
      sent.push({ path, body: JSON.parse(init.body) });
      const r = replies.shift();
      return { status: r.status, json: async () => r.body ?? null };
    },
    console: { error: (...a) => logged.push(a), warn: (...a) => logged.push(a), log: (...a) => logged.push(a) },
  });
  vm.runInContext(slice('function devicePollPost(', '// ---------- focus and spatial navigation', tvSource), ctx);
  return { post: ctx.devicePollPost, sent, logged };
}

test('TV polling: 428 and 200 "pending" are both "not yet", nothing is logged, and the poll asks for the quiet answer', async () => {
  const { post, sent, logged } = tvPoll([
    { status: 428, body: { detail: 'Waiting for approval.', status: 'pending' } },
    { status: 200, body: { status: 'pending' } },
    { status: 200, body: { authenticated: true, csrf_token: 'c', username: 'kid' } },
  ]);
  const r = await CS.pollDeviceLogin(post, 'dc', { wait: () => Promise.resolve() });
  assert.equal(r.status, 'ok');
  assert.equal(sent.length, 3);
  assert.deepEqual(sent[0], { path: '/api/auth/device/poll', body: { quiet_pending: true, device_code: 'dc' } });
  assert.deepEqual(logged, []);
});

test('TV polling: the call site uses devicePollPost, and the TV app has no console logging of its own', () => {
  assert.match(tvSource, /CS\.pollDeviceLogin\(devicePollPost, d\.device_code/);
  assert.doesNotMatch(tvSource, /console\.(error|warn)/);
});
