'use strict';
// Day 26, privacy 2, the web half (docs/SECURITY.md "Day 26: privacy 2"; user team day 26, F1). On a shared tab, A
// searched, signed out, and B signed in: B's first screen was "Results for “…”" with A's words in the search box, and
// the sign-in page kept A's search in the address bar. These run app.js's real showAuth, signOut, parseHash, the
// overlay code and route() in a fake tab whose history behaves as a browser's: each entry keeps its own URL and state
// (structured-cloned) across Back, Forward and a reload, and Back to an entry with another hash fires hashchange.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d26_privacy_web.cjs
// D26_APP: another app.js to run these against (the code before this change, to see them fail there).
// S1  a sign-out: the address, the tab's title and the name box keep nothing of A's, and B starts on Home
// S2  B's Back and Forward through A's entries never open A's search or title
// S3  the session expires (a 401, no sign-out): B still lands on Home; A, signing in again, gets the page back
// S4  the same after a reload of the expired tab (history.state survives it)
// S5  a link opened in a fresh entry (a shared title) still opens after sign-in
// S6  day 50 (docs/IOS-PLAYBACK.md "Day 50: two screens"): a watch link in a copy of the page nobody sees (Safari's
//     own preload) opens no player until the page is shown; a link to a film that's gone says so (#239)
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync(process.env.D26_APP || 'app/static/app.js', 'utf8');
const between = (from, to) => {
  const at = source.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  const end = source.indexOf(to, at);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return source.slice(at, end);
};
const WORDS = 'sandbox private words'; // what A searched (a stand-in: never a family member's words)
const SEARCH = `#/search?q=${encodeURIComponent(WORDS)}`;
const hasWords = (text) => /sandbox(\+|%20| )private/.test(String(text));

// One browser tab: its session history outlives the page (a reload builds a new page on the same entries).
function tab(start = '/') {
  const entries = [{ url: start, state: null }];
  let at = 0, onHash = () => {};
  const path = (url) => url.split('#')[0];
  const hashOf = (url) => (url.includes('#') && url.split('#')[1] ? `#${url.split('#')[1]}` : '');
  const resolve = (url) => (url === undefined || url === null ? entries[at].url
    : url.startsWith('#') ? path(entries[at].url) + url : url);
  const go = (delta) => {
    const next = at + delta;
    if (next < 0 || next >= entries.length) return false;
    const before = hashOf(entries[at].url);
    at = next;
    if (hashOf(entries[at].url) !== before) onHash();
    return true;
  };
  const location = {
    get hash() { return hashOf(entries[at].url); },
    set hash(value) { // a link or a typed address: a new entry with no state, then hashchange
      const url = resolve(value.startsWith('#') ? value : `#${value}`);
      if (url === entries[at].url) return;
      entries.splice(at + 1);
      entries.push({ url, state: null });
      at++;
      onHash();
    },
    get pathname() { return path(entries[at].url); },
    get href() { return `https://nas.example.ts.net${entries[at].url}`; },
  };
  const history = {
    get state() { return entries[at].state === null ? null : structuredClone(entries[at].state); },
    get length() { return entries.length; },
    pushState(state, _title, url) {
      entries.splice(at + 1);
      entries.push({ url: resolve(url), state: structuredClone(state ?? null) });
      at++;
    },
    replaceState(state, _title, url) { entries[at] = { url: resolve(url), state: structuredClone(state ?? null) }; },
    back: () => go(-1),
    forward: () => go(1),
  };
  return { entries, location, history, back: () => go(-1), forward: () => go(1), listen: (fn) => { onHash = fn; },
    at: () => at, url: () => entries[at].url };
}

// A page in that tab: app.js's code under test, the rest of the app faked. `seen` records what each account was shown.
function page(t) {
  const els = new Map();
  const $ = (sel) => {
    if (!els.has(sel)) els.set(sel, { value: '', textContent: '', hidden: false, open: false, dataset: {},
      focus() {}, replaceChildren() {}, close() { this.open = false; }, matches: () => false, hidePopover() {} });
    return els.get(sel);
  };
  const seen = [];
  const store = new Map();
  const ctx = vm.createContext({
    Map, Set, Promise, Date, Math, Number, String, JSON, URLSearchParams, Object, structuredClone, globalThis: {},
    AbortSignal, // round 9 of #625: the sign-in line's time limit (authApi)
    location: t.location, history: t.history, sessionGeneration: 0,
    identitySeq: 0, localOp: 0, unshown: null, checking: 0, heard() {}, announceSwitch() {}, ownsPage: () => true, opLost() {}, // #648 r6-r7: identity tickets, notices, the local-op rule
    localStorage: { get length() { return store.size; }, key: (i) => [...store.keys()][i] ?? null,
      getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, String(v)), removeItem: (k) => store.delete(k) },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    document: { title: 'Static', body: { dataset: {} } },
    state: { csrf: null, username: null, admin: false, view: null, pageKey: null, saved: new Map(), homeSeq: 0, accounts: [],
      browse: { seq: 0, q: '', genre: '', skip: 0 }, library: { page: 1 }, sheet: null },
    $, $$: () => [], h: (_tag, attrs) => ({ value: attrs?.value }),
    ROUTES: { home: 'Home', movies: 'Movies', series: 'TV Shows', watchlist: 'My List', library: 'Library',
      downloads: 'Downloads', system: 'Settings', link: 'Link a TV', search: 'Search' },
    GENRES: [''], typeaheadForget: new Set(),
    api: async () => null, cachedApi: async (path) => ({ kind: path.split('/').at(-2), id: path.split('/').at(-1) }),
    titleUrl: (x) => `/api/entertainment/title/${x.kind}/${x.id}`,
    toast() {}, report() {}, clearResponses() {}, forgetHomeSnapshot() {}, forgetResumeCheckpoints() {}, forgetNewEpisodes() {}, stopDownloadsPolling() {}, closeMenu() {},
    setChrome() {}, showLock() {}, accountTiles() {}, stopCardPreview() {}, abortRouteRequests() {}, setupBrowse() {}, loadBrowse() {},
    savedBrowseShown: () => 0, loadWatchlist() {}, loadLibrary() {}, startDownloadsPolling() {},
    showCatalogs: async () => {}, loadProviders() {}, loadSystem() {}, loadAccounts() {}, openLink() {},
    requestAnimationFrame() {}, openPlayer() {},
    loadHome: () => seen.push([ctx.state.username, 'home']),
    // As app.js's loadSearch begins: both boxes, the heading and the tab's title say the words.
    loadSearch: (q) => {
      seen.push([ctx.state.username, 'search', q]);
      $('#global-q').value = $('#search-page-q').value = q;
      ctx.document.title = q ? `${q} · Search · Static` : 'Search · Static';
    },
    openTitle: (title) => { seen.push([ctx.state.username, 'title', `${title.kind}/${title.id}`]); $('#title-dialog').open = true; },
  });
  vm.runInContext(between('const OVERLAYS', 'history.scrollRestoration'), ctx);
  vm.runInContext(between('function showAuth(', '// What the sign-in forms say'), ctx);
  vm.runInContext(between('function forgetAudioPicks(', '$("#logout-btn")'), ctx);
  vm.runInContext(between('function authApi(', '// One controller per rendered page'), ctx); // round 8: sign-out goes through it
  t.listen(() => ctx.route());
  const signIn = (username) => { // authenticate(): setIdentity, then enterApp's route()
    Object.assign(ctx.state, { csrf: `csrf-${username}`, username });
    $('#login-user').value = username;
    ctx.route();
  };
  return { ctx, $, seen, signIn, since: (n) => seen.slice(n) };
}
const flush = async () => { for (let i = 0; i < 10; i++) await new Promise(setImmediate); };

// A on Home, then a search, then a title from the results (an overlay entry).
async function aSearches(t, p) {
  p.signIn('sbx-member');
  t.location.hash = SEARCH;
  p.ctx.showOverlay('title', 'movie/tt0070917');
  await p.ctx.syncOverlays(p.ctx.parseHash().params);
  assert.ok(p.seen.some(([who, what, q]) => who === 'sbx-member' && what === 'search' && q === WORDS), 'A searched');
}
// What B was shown that came from A: A's search or A's title.
const fromA = (shown) => shown.filter(([, what, q]) => (what === 'search' && hasWords(q)) || what === 'title');

test('S1. after a sign-out, the sign-in page and B\'s first screen keep nothing of A\'s', async () => {
  const t = tab(), p = page(t);
  await aSearches(t, p);
  await p.ctx.signOut();
  await flush();
  assert.ok(!hasWords(t.url()), `before: the sign-in page's address kept A's search (${t.url()})`);
  assert.ok(!hasWords(p.ctx.document.title), `the tab's title kept A's words (${p.ctx.document.title})`);
  assert.equal(p.$('#login-user').value, '', 'the name box kept A\'s account name');
  const n = p.seen.length;
  p.signIn('sbx-friend');
  const shown = p.since(n);
  assert.deepEqual(fromA(shown), [], `before: B's first screen was A's search (${JSON.stringify(shown)})`);
  assert.equal(p.ctx.state.view, 'home', 'B lands on Home');
  assert.equal(p.$('#global-q').value, '', 'B\'s search box is empty');
  assert.ok(!hasWords(t.url()) && !hasWords(p.ctx.document.title));
});

test('S2. B\'s Back and Forward through A\'s entries never open A\'s search or title', async () => {
  const t = tab(), p = page(t);
  await aSearches(t, p);
  t.location.hash = '#/movies'; // one more page of A's after the search
  await p.ctx.signOut();
  const n = p.seen.length;
  p.signIn('sbx-friend');
  t.location.hash = '#/library'; // B's own page
  for (let i = 0; i < 6 && t.back(); i++) {
    await flush();
    assert.ok(!hasWords(t.url()), `Back ${i + 1}: the address shows A's search (${t.url()})`);
    if (p.ctx.$('#title-dialog').open) assert.fail(`Back ${i + 1}: A's title is open`);
  }
  for (let i = 0; i < 6 && t.forward(); i++) {
    await flush();
    assert.ok(!hasWords(t.url()), `Forward ${i + 1}: the address shows A's search (${t.url()})`);
  }
  assert.deepEqual(fromA(p.since(n)), [], `before: Back showed B A's search and title (${JSON.stringify(p.since(n))})`);
  assert.ok(t.entries.every((e) => !hasWords(e.url) || e.state?.who !== 'sbx-friend'), 'no entry of B\'s holds A\'s words');
});

test('S3. the session expires (a 401, no sign-out): B lands on Home; A signing in again gets the search back', async () => {
  for (const next of ['sbx-friend', 'sbx-member']) {
    const t = tab(), p = page(t);
    await aSearches(t, p);
    p.ctx.$('#title-dialog').open = false;
    p.ctx.showAuth(); // what api() does with a 401
    // Day 26 (privacy 2b): before, the sign-in page's address bar showed A's search to whoever came next
    assert.ok(!hasWords(t.url()) && !t.url().includes('#'), `the sign-in page's address: ${t.url()}`);
    const n = p.seen.length;
    p.signIn(next);
    const shown = p.since(n);
    if (next === 'sbx-friend') {
      assert.deepEqual(fromA(shown), [], `before: B's first screen after A's expired session was A's search (${JSON.stringify(shown)})`);
      assert.equal(p.ctx.state.view, 'home');
      assert.ok(!hasWords(t.url()), t.url());
    } else {
      assert.ok(shown.some(([who, what, q]) => who === next && what === 'search' && q === WORDS),
        `A's own page comes back for A (principle 4): ${JSON.stringify(shown)}`);
    }
  }
});

test('S3. privacy 2b review: the expired page comes back on its own entry only, never written onto another', async () => {
  const t = tab(), p = page(t);
  await aSearches(t, p); // A's search, then A's title (its own entry)
  p.ctx.showAuth(); // the session expires on the title's entry
  t.back(); // someone presses Back on the sign-in page: the search entry
  await flush();
  p.signIn('sbx-member');
  assert.ok(!/title=/.test(t.url()), `A's title was written onto another entry: ${t.url()}`);
  assert.equal(p.ctx.state.away, null, 'the kept page is forgotten');
});

// Day 27 (PT-92): on the sign-in page, before anyone signs in, Back and Forward through A's entries. The pentest saw
// A's search in the address bar after one Back (Chrome 2 of 4 histories, WebKit 2 of 2): route() returned while
// signed out, before any address reset. Each step must land on the bare address.
async function signedOutSteps(t, label) {
  const steps = [];
  for (const [name, step] of [['Forward', t.forward], ['Back', t.back], ['Forward', t.forward]])
    for (let i = 0; i < 6 && step(); i++) {
      await flush();
      steps.push(`${name} ${i + 1}: ${t.url()}`);
      assert.ok(!t.url().includes('#'), `${label}, ${name} ${i + 1} on the sign-in page: the address is ${t.url()}`);
    }
  assert.ok(steps.length >= 3, `${label}: the steps reached A's entries (${steps})`);
}
// A's search, its title, then Back to the search: A's entries lie both behind and ahead of the one A leaves on.
async function aLeavesForward(t, p) {
  await aSearches(t, p);
  t.location.hash = '#/movies'; // one more page of A's
  t.back();
  p.ctx.showOverlay('title', 'movie/tt0070917'); // a title from the search: drops the Movies entry, as a browser does
  await p.ctx.syncOverlays(p.ctx.parseHash().params);
  t.back(); // the title closed by Back: its entry stays ahead
  await flush();
  p.ctx.$('#title-dialog').open = false;
  assert.ok(hasWords(t.url()), `A is on its search (${t.url()})`);
}

test('S3. PT-92: Back and Forward on the sign-in page, after a sign-out or an expiry, never show A\'s page', async () => {
  for (const how of ['sign-out', 'expiry']) {
    const t = tab(), p = page(t);
    await aLeavesForward(t, p);
    if (how === 'sign-out') await p.ctx.signOut();
    else p.ctx.showAuth(); // what api() does with a 401
    await flush();
    await signedOutSteps(t, how);
    p.signIn('sbx-friend'); // B, after all that, still starts clean
    assert.deepEqual(fromA(p.seen.filter(([who]) => who === 'sbx-friend')), []);
    assert.equal(p.ctx.state.view, 'home');
  }
});

test('S3. PT-92: the expired page still comes back for A after Back and Forward on the sign-in page', async () => {
  const t = tab(), p = page(t);
  await aLeavesForward(t, p);
  p.ctx.showAuth(); // expires on the search entry
  p.ctx.showAuth(); // a second 401 from the same expiry keeps the page
  t.back();
  await flush();
  t.forward(); // back on the expired entry
  await flush();
  const n = p.seen.length;
  p.signIn('sbx-member');
  assert.ok(p.since(n).some(([who, what, q]) => who === 'sbx-member' && what === 'search' && q === WORDS),
    `A's own page comes back for A (principle 4): ${JSON.stringify(p.since(n))}`);
});

test('S3. PT-92: a TV link entry keeps its address on the sign-in page', async () => {
  const t = tab(), p = page(t);
  p.signIn('sbx-member');
  t.location.hash = '#/link';
  t.location.hash = SEARCH;
  await p.ctx.signOut();
  t.back();
  await flush();
  assert.equal(t.url(), '/#/link');
});

test('S4. the same after a reload of the expired tab: the entry still says it was A\'s', async () => {
  const t = tab(), p = page(t);
  await aSearches(t, p);
  t.back(); // the search entry, under the title's
  const reloaded = page(t); // a new page on the same history: signed out, B signs in
  reloaded.ctx.showAuth();
  assert.ok(!hasWords(t.url()), `privacy 2b: the reloaded sign-in page's address: ${t.url()}`);
  await signedOutSteps(t, 'reloaded'); // PT-92: the title's entry ahead, Home behind
  reloaded.signIn('sbx-friend');
  assert.deepEqual(fromA(reloaded.seen), [], `before: B was shown A's search (${JSON.stringify(reloaded.seen)})`);
  assert.equal(reloaded.ctx.state.view, 'home');
});

test('S5. a title link opened in a fresh entry still opens after sign-in (no regression)', async () => {
  const t = tab('/#/title/movie/tt0070917'), p = page(t);
  p.ctx.showAuth();
  p.signIn('sbx-friend');
  await flush();
  assert.ok(p.seen.some(([who, what, id]) => who === 'sbx-friend' && what === 'title' && id === 'movie/tt0070917'),
    JSON.stringify(p.seen));
});

// A watch link's page: `hidden` (a copy nobody sees), the film's answer `media` (a status: the api's refusal).
function watchPage(t, { hidden, media }) {
  const p = page(t), heard = {}, opened = [], toasts = [];
  Object.assign(p.ctx.document, { visibilityState: hidden ? 'hidden' : 'visible',
    addEventListener: (name, fn) => { (heard[name] ??= new Set()).add(fn); },
    removeEventListener: (name, fn) => { heard[name]?.delete(fn); } });
  p.ctx.api = async (url) => {
    if (url !== '/api/media/81') return null;
    if (typeof media === 'number') throw Object.assign(new Error('Not found'), { status: media });
    return media;
  };
  p.ctx.openPlayer = (item) => opened.push(item.id);
  p.ctx.toast = (text) => toasts.push(text);
  const show = async () => { p.ctx.document.visibilityState = 'visible'; for (const fn of [...(heard.visibilitychange ?? [])]) fn(); await flush(); };
  return { p, opened, toasts, show, heard };
}

test('S6. day 50: a watch link in a page nobody sees opens no player until it is shown', async () => {
  const t = tab(), { p, opened, show, heard } = watchPage(t, { hidden: true, media: { id: 81 } });
  p.signIn('sbx-member');
  const sync = p.ctx.syncOverlays(new URLSearchParams('watch=81'));
  await flush();
  assert.deepEqual(opened, [], 'before: the hidden copy opened the player too (owner log 02:11Z, two loads 91 ms apart)');
  await show();
  await sync;
  assert.deepEqual(opened, [81], 'shown: it opens once');
  assert.equal(heard.visibilitychange?.size ?? 0, 0, 'nothing left listening');
});

test('S6. day 50: a shown page opens at once; a link to a film that\'s gone says so (#239)', async () => {
  const shown = watchPage(tab(), { hidden: false, media: { id: 81 } });
  shown.p.signIn('sbx-member');
  await shown.p.ctx.syncOverlays(new URLSearchParams('watch=81'));
  assert.deepEqual(shown.opened, [81]);
  const gone = watchPage(tab(), { hidden: false, media: 404 });
  gone.p.signIn('sbx-member');
  await gone.p.ctx.syncOverlays(new URLSearchParams('watch=81'));
  assert.deepEqual(gone.opened, []);
  assert.deepEqual(gone.toasts, ['Not available any more.'], 'before: nothing at all');
});
