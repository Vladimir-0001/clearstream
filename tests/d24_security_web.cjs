'use strict';
// Day 24 security, the web half (docs/SECURITY.md "Day 24: security"; pentest 24's PT-83 and PT-86). Run:
//   LANG=en_US.UTF-8 TZ=UTC node --test tests/d24_security_web.cjs
// P  PT-83: after a sign-out on the same tab, the next account's Play never starts at (and saves over) the last
//    account's resume point: warmStarts and warmedPlayback are cleared, and a warm start is its own generation's only.
// D  PT-86: releases the last account started in this tab aren't "In downloads" for the next one.
// L  every module-level Map or Set in app.js (and in `state`) that holds account data is in accountStores (cleared by
//    a sign-in or sign-out), or on the allow-list below with its reason.
// D24_APP: another app.js to run these against (the code before this change, to see them fail there).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync(process.env.D24_APP || 'app/static/app.js', 'utf8');
const between = (from, to) => {
  const at = source.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  const end = source.indexOf(to, at);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return source.slice(at, end);
};
const flush = async () => { for (let i = 0; i < 10; i++) await new Promise(setImmediate); };

// An element stand-in for showAuth's $ lookups: every property it sets is kept, every method is a no-op.
const element = () => new Proxy({ value: '', dataset: {}, matches: () => false }, {
  get: (t, k) => (k in t ? t[k] : () => {}),
});

// The real clearResponses, showAuth and the code under test, with the page around them faked.
function page() {
  const asked = [];
  const ctx = vm.createContext({
    Map, Set, Promise, Date, URLSearchParams, globalThis: {},
    state: { saved: new Map(), follows: new Map(), tracked: new Map(), resumeAcked: new Map(), homeSeq: 0, browse: { seq: 0 }, library: { seq: 0 }, admin: false, accounts: [] },
    // As the server answers whoever is signed in (the session cookie): `who` is the account the next ask is for.
    who: 'sbx-member', points: { 'sbx-member': 12, 'sbx-ana': 4 },
    api: (path) => {
      asked.push(`${ctx.who} ${path}`);
      const m = /^\/api\/playback\/(\d+)$/.exec(path);
      return Promise.resolve(m ? { position: ctx.points[ctx.who], duration: 1500, account: ctx.who } : { mode: 'direct' });
    },
    hevcParam: () => '', greedyWanted: () => false, ensureHls: () => Promise.resolve(), navigator: { vendor: '' },
    preloadPlayerEngine() {}, // day 29: warmPlayback's script head start is this one call now
    document: { createElement: () => ({ canPlayType: () => '' }), body: { dataset: {} } },
    forgetHomeSnapshot: () => {}, forgetNewEpisodes: () => {}, typeaheadForget: new Set(), stopDownloadsPolling: () => {},
    closeMenu: () => {}, setChrome: () => {}, showLock: () => {}, accountTiles: () => {}, location: { hash: '' },
    history: { state: null, replaceState() {} }, // day 26 (privacy 2b): showAuth reads the entry's account
    route() {}, // day 27 (PT-92): showAuth ends with route(), which, signed out, only clears the address
    $: element, $$: () => [],
    // accountStores' others, declared elsewhere in app.js.
    savingTitles: new Set(), warmedLinks: new Set(), removedDismissed: new Set(), playerNames: new Map(),
  });
  vm.runInContext(between('class ApiError extends Error {', 'function cachedApi('), ctx);
  vm.runInContext(between('function showAuth(', '// What the sign-in forms say'), ctx);
  vm.runInContext(between('const warmedPlayback', '// Day 6 (docs/IOS-PLAYBACK.md'), ctx);
  vm.runInContext(between('// Releases this tab started', 'function progressStrip('), ctx);
  vm.runInContext(between('const magnetHash =', '// ---------- downloads'), ctx);
  vm.runInContext('this.take = takeWarmStart; this.warm = warmPlayback; this.signOut = showAuth;'
    + 'this.bump = () => sessionGeneration++; this.startedReleases = startedReleases; this.warmStarts = warmStarts;'
    + 'this.warmedPlayback = warmedPlayback; this.releaseState = releaseState; this.alreadyAdded = alreadyAdded;', ctx);
  return { ctx, asked };
}

// What openPlayer does with it (app.js: `warm?.progress ?? api(/api/playback/ID)`).
const startPoint = async (p, id) => {
  const warm = p.ctx.take(id);
  return (await (warm?.progress ?? p.ctx.api(`/api/playback/${id}`))).position;
};

// ---------- P: PT-83, a warm start across a sign-out (pt24 t3a_warmstart_signout.out, t3b_warmstart_own_point.out)

test('P. PT-83: after a sign-out, the next account\'s Play asks its own point, not the last account\'s 0:12', async () => {
  const p = page();
  p.ctx.warm({ id: 7 }); // the member's title sheet for media 7 ("Resume S1 E2 · 0:12")
  await flush();
  p.ctx.signOut();
  p.ctx.who = 'sbx-ana'; // ana signs in on the same tab, 7.6 s later, and opens #/watch/7
  const asks = p.asked.length;
  assert.equal(await startPoint(p, 7), 4, 'before: ana\'s player started at the member\'s 0:12 (and saved 17.9 over her 0:04)');
  assert.deepEqual(p.asked.slice(asks), ['sbx-ana /api/playback/7'], 'ana\'s own point was asked');
  assert.equal(p.ctx.warmStarts.size + p.ctx.warmedPlayback.size, 0, 'the plans went too (5 min)');
});

test('P. PT-83: a warm start is its own session generation\'s only, whatever is left in the Map', async () => {
  const p = page();
  p.ctx.warm({ id: 7 });
  p.ctx.bump(); // an account change that didn't go through showAuth's clears
  p.ctx.who = 'sbx-ana';
  assert.equal(p.ctx.take(7), null, 'before: the member\'s warm start was handed to the next generation');
});

test('P. the same account\'s warm start still saves Play its round trips (docs/PLAYBACK-LATENCY.md)', async () => {
  const p = page();
  p.ctx.warm({ id: 7 });
  const points = () => p.asked.filter((a) => a.includes('/api/playback/')).length;
  const asks = points();
  assert.equal(await startPoint(p, 7), 12);
  assert.equal(points(), asks, 'Play asked nothing: the sheet\'s answer was used');
  assert.equal(p.ctx.take(7), null, 'used once');
});

// ---------- D: PT-86, a release started in this tab

test('D. PT-86: a release the last account started isn\'t "In downloads" for the next one', () => {
  const p = page();
  const r = { torrent_url: 'https://indexer.test/t/1', title: 'Big Buck Bunny 1080p' };
  p.ctx.startedReleases.set(r.torrent_url, { hash: null, at: Date.now() }); // the release dialog's Download (member)
  assert.equal(p.ctx.alreadyAdded(r, new Set()), true);
  assert.equal(p.ctx.releaseState(r, { downloads: [] }), 'Downloading');
  p.ctx.signOut();
  assert.equal(p.ctx.alreadyAdded(r, new Set()), false, 'before: ana\'s search showed the member\'s release "In downloads"');
  assert.equal(p.ctx.releaseState(r, { downloads: [] }), null);
});

// ---------- L: the rule, "showAuth clears every per-account Map or Set"

// Module-level Maps and Sets that hold no account data, each with why.
const ALLOWED = {
  artImages: 'weak references to DOM images for request cancellation; no account response cache',
  ART_HOSTS: 'a constant: the artwork hosts',
  ADMIN_ROUTES: 'a constant: route names',
  typeaheadForget: 'the typeaheads\' forget callbacks, which showAuth runs (day 23 B1)',
  watchlistCards: 'its cards are kept only for `owner` (state.username), and dropped for anyone else',
  viewerQuestions: 'the open question\'s waiters; showAuth closes every dialog',
  reach: 'the boot check\'s state: its AbortControllers in flight (stops), each removed when its check settles; no account data',
  warming: 'the logo URLs whose ask is in flight (day 33), each removed when its answer settles; no response is kept',
};

const registry = () => [...between('const accountStores = () => [', '];').slice('const accountStores = () => ['.length)
  .matchAll(/[\w$.]+/g)].map((m) => m[0]);

test('L. every module-level Map or Set is in accountStores or allowed with a reason', () => {
  const listed = registry(), unregistered = [];
  for (const line of source.split('\n')) {
    const m = /^(?:const|let|var) ([\w$]+) = (.*)$/.exec(line);
    if (m && /\bnew (?:Map|Set|WeakMap|WeakSet)\(/.test(m[2]) && !listed.includes(m[1]) && !(m[1] in ALLOWED))
      unregistered.push(m[1]);
  }
  assert.deepEqual(unregistered, [], 'a Map or Set a sign-out doesn\'t clear: add it to accountStores, or allow it here with why');
  for (const name of ['warmStarts', 'warmedPlayback', 'startedReleases', 'responses', 'pending', 'warmed', 'warmedLinks',
    'removedDismissed', 'playerNames', 'savingTitles'])
    assert.ok(listed.includes(name), `${name} is in accountStores (before: ${name} outlived a sign-out)`);
  assert.match(between('function clearResponses(', '\n}'), /accountStores\(\)\.forEach\(\(store\) => store\.clear\(\)\)/);
  assert.match(between('function showAuth(', '\n}'), /^\s*clearResponses\(\);/m);
});

test('L. state\'s Maps and Sets are cleared by a sign-out', () => {
  const literal = between('const state = {', '\n};');
  const keys = [...literal.matchAll(/^\s+([\w$]+): new (?:Map|Set)\(/gm)].map((m) => m[1]);
  assert.ok(keys.includes('saved') && keys.includes('follows') && keys.includes('tracked'), keys.join());
  const body = between('function showAuth(', '\n}'), listed = registry();
  for (const key of keys)
    assert.ok(listed.includes(`state.${key}`) || body.includes(`state.${key}.clear();`), `a sign-out clears state.${key}`);
});

test('L. a sign-out empties every registered store', async () => {
  const p = page();
  p.ctx.warm({ id: 7 });
  p.ctx.startedReleases.set('x', { hash: null, at: Date.now() });
  await flush();
  p.ctx.state.follows.set('tt0111161', {});
  const stores = vm.runInContext('accountStores()', p.ctx);
  assert.ok(stores.some((s) => s.size > 0));
  p.ctx.signOut();
  assert.deepEqual(stores.map((s) => s.size), stores.map(() => 0));
});
