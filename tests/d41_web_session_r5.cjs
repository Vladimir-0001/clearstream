'use strict';
// Day 41, episodes round 5, the web half (docs/STREAMING.md "Day 41: round 5"; the desk's re-check of #625 round 4).
// A request belongs to the session it was asked in, the session checks too. These run app.js's real api(),
// refreshSession, loadLibrary, showAuth and reachEnd in a fake tab (the rest of the app stubbed), as d26 does.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d41_web_session_r5.cjs
// D41_APP: another app.js to run these against (b658b375's, to see each fail there).
// R1  A's session check answered after bee signed in never settles: A's name and admin flag don't come back
// R2  A's Library drawn, Next Up still out, bee's sign-in inside the 300 ms wait: none of A's cards (nor Undo) are drawn
// R3  reachEnd drops the checks it ends: one that went stale (never settles) doesn't keep a reload's check out
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync(process.env.D41_APP || 'app/static/app.js', 'utf8');
const between = (from, to) => {
  const at = source.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  const end = source.indexOf(to, at);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return source.slice(at, end);
};
const flush = async () => { for (let i = 0; i < 10; i++) await new Promise(setImmediate); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const held = () => { let release; const p = new Promise((r) => { release = r; }); return { p, release }; };

// A page element: what replaceChildren/prepend put in it is kept, each swap noted.
function el(sel) {
  return { sel, children: [], swaps: [], value: '', textContent: '', hidden: false, open: false, dataset: {}, disabled: false,
    isConnected: true, classList: { add() {}, remove() {} }, setAttribute() {}, focus() {}, close() {}, matches: () => false,
    hidePopover() {}, replaceWith() {},
    replaceChildren(...kids) { this.children = kids; this.swaps.push(kids); },
    prepend(...kids) { this.children.unshift(...kids); this.swaps.push(kids); } };
}
const words = (node) => (node == null ? '' : typeof node !== 'object' ? String(node)
  : [node.text, ...(node.kids || [])].map(words).join(' '));

function page() {
  const els = new Map();
  const $ = (sel) => { if (!els.has(sel)) els.set(sel, el(sel)); return els.get(sel); };
  const ctx = vm.createContext({
    Map, Set, Promise, Date, Math, Number, String, JSON, URLSearchParams, Object, Array, Boolean, structuredClone,
    AbortController, AbortSignal, DOMException, setTimeout, clearTimeout, console: { warn() {}, log() {}, error() {} },
    globalThis: {}, location: { hash: '', pathname: '/' }, history: { replaceState() {} },
    document: { title: 'Static', body: { dataset: {} }, documentElement: { dataset: {} } },
    state: { csrf: 'csrf-sbx-a', username: 'sbx-a', admin: true, view: 'library', saved: new Map(), homeSeq: 0, accounts: [],
      browse: { seq: 0 }, library: { page: 1, seq: 0 } },
    sessionGeneration: 1, HOME_TTL: 60000, HOME_WRITES: /^$/,
    $, $$: () => [], h: (tag, attrs, ...kids) => ({ tag, attrs, kids }),
    ApiError: class ApiError extends Error { constructor(status) { super(`HTTP ${status}`); this.status = status; } },
    takePrefetch: () => null, forgetHome() {}, reauthPrompt: async () => false,
    clearResponses() { ctx.sessionGeneration++; }, forgetHomeSnapshot() {}, typeaheadForget: new Set(), forgetNewEpisodes() {},
    stopDownloadsPolling() {}, closeMenu() {}, setChrome() {}, accountTiles() {}, showLock() {}, route() {},
    syncPageUrl() {}, libraryOverview: () => [], skeletons() {}, syncLibraryFilterButton() {}, routeSignal: () => new AbortController().signal,
    libraryFiltersActive: () => false, isAbort: (ex) => ex?.name === 'AbortError', report() {}, emptyState() {}, clearLibraryFilters() {},
    collectionShow: (g) => ({ tag: 'show', text: g.name }), collectionMovie: (g) => ({ tag: 'film', text: g.name }),
    continueCards: () => [], epShort: (s, e) => `S${s} E${e}`,
    // A's resume card carries its Undo (Hide, then Undo's DELETE and restore POST): drawn, it would act as bee.
    continueCard: (media) => ({ tag: 'card', text: `${media.title} Undo` }),
    shelf: (label, cards) => ({ tag: 'shelf', text: label, kids: cards }),
  });
  return { ctx, $ };
}

test('R1. A\'s session check answered after bee signed in never settles: A\'s name and admin flag stay out', async () => {
  const { ctx } = page();
  const answer = held(), identities = [];
  ctx.fetch = () => answer.p;
  ctx.setIdentity = (s) => { identities.push(s.username); Object.assign(ctx.state, { username: s.username, admin: s.admin }); };
  vm.runInContext(between('async function api(', '// One controller per rendered page'), ctx);
  vm.runInContext(between('function refreshSession(', 'function setIdentity('), ctx);
  let settled = null;
  ctx.refreshSession().then((s) => { settled = ['answered', s.username]; }, (ex) => { settled = ['failed', ex.message]; });
  await flush();
  // A's session ends and bee signs in meanwhile (setIdentity's new session; bee is not an administrator).
  ctx.sessionGeneration++;
  Object.assign(ctx.state, { username: 'sbx-bee', admin: false, csrf: 'csrf-sbx-bee' });
  answer.release({ ok: true, status: 200, headers: { get: () => null },
    json: async () => ({ authenticated: true, username: 'sbx-a', admin: true, csrf_token: 'csrf-sbx-a' }) });
  await flush(); await sleep(50); await flush();
  assert.equal(settled, null, `A's late session check settled in bee's session: ${settled}`);
  assert.deepEqual(identities, [], 'A\'s identity was set in bee\'s session');
  assert.equal(ctx.state.username, 'sbx-bee');
  assert.equal(ctx.state.admin, false, 'A\'s admin flag came back for bee');
});

test('R2. A\'s Library is in, Next Up still out, bee signs in inside the 300 ms wait: none of A\'s cards are drawn', async () => {
  const { ctx, $ } = page();
  const library = { total: 1, errors: [], downloads_available: false, stats: { contributors: [], files: 1, empty: '' },
    items: [{ kind: 'series', name: 'Sandbox Show', title: { id: 'tt0000041' },
      resume: { media: { id: 41 }, season: 2, episodes: [3] }, files: [{ media: { id: 41 } }] }] };
  ctx.api = async () => library;
  ctx.cachedApi = (path) => (path === '/api/playback/next-up' ? new Promise(() => {}) : Promise.resolve([])); // Next Up never answers
  // 4b: the Library's helpers sit above LIBRARY_NEXTS_MS.
  vm.runInContext(between(source.includes('const LIBRARY_CLOSE_WAIT_MS') ? 'const LIBRARY_CLOSE_WAIT_MS' : 'const LIBRARY_NEXTS_MS', '// Day 37 lean'), ctx);
  vm.runInContext(between('function showAuth(', '// What the sign-in forms say'), ctx);
  const grid = $('#library-grid');
  ctx.loadLibrary();
  await flush(); // A's library answered; the grid waits up to 300 ms for Next Up
  assert.equal(grid.swaps.length, 0, 'the grid waits for Next Up');
  ctx.showAuth(); // A's session ends (a sign-out, a 401, a switch to bee)
  const mark = grid.swaps.length;
  await sleep(400); await flush();
  const drawn = grid.swaps.slice(mark).map((kids) => kids.map(words).join(' ')).join(' | ');
  assert.doesNotMatch(drawn, /Sandbox Show|Undo/, `A's Library was drawn after the session ended: ${drawn}`);
});

test('R3. reachEnd drops the checks it ends, so one gone stale (never settles) doesn\'t hold a reload\'s check back', () => {
  const ctx = vm.createContext({ Set, clearTimeout, reach: { stops: new Set(), calm: 0, giveUp: 0, tries: 0 } });
  vm.runInContext(between('function reachEnd(', 'async function startApp'), ctx);
  const own = new AbortController(), stale = new AbortController();
  ctx.reach.stops.add(stale).add(own);
  ctx.reachEnd(own);
  assert.equal(stale.signal.aborted, true, 'the other check is aborted');
  assert.deepEqual([...ctx.reach.stops], [own], 'the ended check is still counted in reach.stops (onBfcache, startApp\'s two-at-most)');
});
