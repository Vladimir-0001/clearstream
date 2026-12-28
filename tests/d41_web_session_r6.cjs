'use strict';
// Day 41, episodes round 6, the web half (docs/STREAMING.md "Day 41: round 6"; the desk's re-check of #625 round 5).
// Every exit of a request checks its session, aborts too, and that check never swallows a reset or a wipe. These run
// app.js's real api(), cachedApi, showAuth, showLock, authenticate, setIdentity, switchAccount, signOut and the
// Library suggestion path in a fake tab (the rest of the app stubbed), as d41_web_session_r5 does.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d41_web_session_r6.cjs
// D41_APP: another app.js to run these against (aedefca3's, to see each fail there).
// S1  sign out of all while a 401 ends the session first: the sign-out's wipe still runs (resume points, account tiles)
// S2  a sign-in answered after a switch to a remembered account, then a sign-out: the next sign-in form sends
// S3  a Library suggestion joined to a typeahead read the switch aborts: A's search never runs again as bee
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
const held = () => { let release; const p = new Promise((r) => { release = r; }); return { p, release }; };
const answer = (status, body) => ({ status, ok: status < 400, headers: { get: () => null }, json: async () => body });

// A page element whose attributes are real (the sign-in button's aria-disabled and aria-busy are what these read).
function el(sel) {
  const attrs = new Map();
  return { sel, children: [], value: '', textContent: '', hidden: false, open: false, dataset: {}, isConnected: true,
    classList: { add() {}, remove() {} }, focus() {}, close() {}, select() {}, replaceWith() {},
    hasAttribute: (k) => attrs.has(k), getAttribute: (k) => attrs.get(k), setAttribute: (k, v) => attrs.set(k, String(v)),
    removeAttribute: (k) => attrs.delete(k),
    replaceChildren(...kids) { this.children = kids; } };
}

function page() {
  const els = new Map();
  const $ = (sel) => { if (!els.has(sel)) els.set(sel, el(sel)); return els.get(sel); }; // a form's submit button is one element
  const ctx = vm.createContext({
    Map, Set, Promise, Date, Math, Number, String, JSON, URLSearchParams, Object, Array, Boolean, structuredClone,
    AbortController, AbortSignal, DOMException, clearTimeout, setTimeout: () => 0, console: { warn() {}, log() {}, error() {} },
    globalThis: {}, location: { hash: '', pathname: '/' }, history: { replaceState() {}, state: null },
    document: { title: 'Static', body: { dataset: {} }, documentElement: { dataset: {} } },
    state: { csrf: 'csrf-sbx-a', username: 'sbx-a', admin: false, view: 'home', saved: new Map(), homeSeq: 0, accounts: [],
      browse: { seq: 0 }, library: { page: 1, seq: 0 } },
    sessionGeneration: 1, writeEpoch: 0, prefetching: 0, pending: new Map(), responses: new Map(), HOME_TTL: 60000, HOME_WRITES: /^$/,
    $, $$: () => [], h: (tag, attrs, ...kids) => ({ tag, attrs, kids }),
    ApiError: class ApiError extends Error { constructor(status) { super(`HTTP ${status}`); this.status = status; } },
    takePrefetch: () => null, forgetHome() {}, reauthPrompt: async () => false, forgetHomeSnapshot() {}, typeaheadForget: new Set(),
    forgetNewEpisodes() {}, stopDownloadsPolling() {}, closeMenu() {}, setChrome() {}, route() {}, toast() {}, enterApp() {},
    avatar: () => ({}), authProblem: () => null, inAppShell: () => false, lockLeft: () => 0, lockKey: () => '', authMessage: () => '',
    accountTiles() {}, showLock() {}, syncPageUrl() {}, isAbort: (ex) => ex?.name === 'AbortError', report() {}, // S2 runs the real showLock
    collectionOpen() {}, openTitle() {}, dropStaleSearch() {}, catalogSearchPath: () => '/api/catalog',
    localStorage: { length: 0, key: () => null, removeItem() {} },
    reach: { stops: new Set(), timer: 0 }, reachEnd() {}, reached() {}, startApp() {}, clientWindow: {}, announceSwitch() {}, // day 32 r5 (#641)
  });
  ctx.clearResponses = () => { ctx.sessionGeneration++; ctx.pending.clear(); ctx.responses.clear(); };
  const run = (from, to) => vm.runInContext(between(from, to), ctx);
  run('function cachedApi(', '// Home\'s three reads');
  run('async function api(', '// One controller per rendered page');
  run('let identitySeq = 0;', 'function setIdentity('); // day 32 r5 (#641): the identity tickets, asAccount, refreshSession
  run('async function reconcileSwitch(', 'async function switchAccount(');
  run('function showAuth(', '// What the sign-in forms say');
  run('function setIdentity(', 'function accountTiles(');
  run('function forgetResumeCheckpoints(', '// The page the person is on');
  run('function forgetAudioPicks(', '$("#logout-btn").addEventListener');
  return { ctx, $, run };
}

test('S1. sign out of all while a 401 ends the session first: the sign-out\'s wipe still runs', async () => {
  const { ctx, $ } = page();
  const logout = held(), keys = new Set(['clearstream:resume:1:42']); // A's resume point on this device
  ctx.localStorage = { key: (i) => [...keys][i], get length() { return keys.size; }, removeItem: (k) => keys.delete(k) };
  ctx.state.accounts = [{ username: 'sbx-bee' }]; // a remembered account's tile
  // #648 r8: the 401 is no answer about the session: the check it starts reads it (sent after the sign-out: nobody left)
  ctx.fetch = async (path) => (path.endsWith('/logout/all') ? logout.p
    : path.startsWith('/api/auth/session') ? answer(200, { authenticated: false, accounts: [] }) : answer(401, {}));
  let settled = false;
  ctx.signOut(true).then(() => { settled = true; });
  await ctx.api('/api/playback').catch(() => {}); // a playback read answers 401 meanwhile: showAuth ends the session
  logout.release(answer(204)); // then the NAS answers the sign-out: every session ended
  await flush();
  assert.equal(settled, true, 'the sign-out never finished (its answer was dropped as stale)');
  assert.equal(keys.size, 0, 'A\'s resume point stayed on the device after signing out of every account');
  assert.equal(ctx.state.accounts.length, 0, 'the signed-out accounts\' tiles stayed');
  assert.equal($('#login-all').hidden, true, '"Sign out of all" still shows with no accounts left');
});

test('S2. a sign-in answered after a switch to a remembered account, then a sign-out: the next sign-in sends', async () => {
  const { ctx, $, run } = page();
  run('let lockTimer =', '$("#login-form").addEventListener');
  run('async function switchAccount(', 'async function addAccount(');
  const login = held(), button = $('button[type=submit]');
  ctx.state.accounts = [{ username: 'sbx-bee' }];
  ctx.showAuth();
  let posts = 0;
  ctx.fetch = async (path) => (path.endsWith('/login') ? (posts++, login.p)
    : path.endsWith('/switch') ? answer(200, { username: 'sbx-bee', csrf_token: 'csrf-sbx-bee' }) : answer(204));
  const submit = () => {
    $('#login-user').value = 'sbx-a'; $('#login-pass').value = 'pw';
    return ctx.authenticate({ preventDefault() {}, target: $('#login-form') }, false);
  };
  submit(); // A's sign-in is out...
  const switched = ctx.switchAccount('sbx-bee'); // ...when the person taps bee's tile instead
  login.release(answer(401, {})); // A's sign-in answers (round 8: the switch is sent after it, authApi's one queue)
  await switched;
  await flush();
  await ctx.signOut(false); // bee signs out: the sign-in form again
  await flush();
  submit();
  await flush();
  assert.equal(posts, 2, 'the next sign-in sent nothing: the button kept the dropped sign-in\'s aria-disabled');
  assert.equal(button.hasAttribute('aria-disabled'), false, 'the sign-in button stays disabled');
  assert.equal(button.getAttribute('aria-busy'), undefined, 'the sign-in button still says busy');
});

for (const stage of ['fetch', 'body']) {
  test(`S3 (${stage}). a Library suggestion joined to a typeahead read the switch aborts: A's search never runs as bee`, async () => {
    const { ctx, run } = page();
    run('const librarySearchPath', '// Full results page.');
    const typeahead = new AbortController(), calls = [];
    ctx.typeaheadForget.add(() => typeahead.abort()); // the account switch drops the typeahead's reads
    ctx.fetch = async (path, { signal }) => {
      calls.push(`${ctx.state.username === 'sbx-bee' ? 'bee' : 'A'} ${path}`);
      if (calls.length > 1) return answer(200, { items: [] });
      const cut = new Promise((resolve, reject) => signal.addEventListener('abort', () => reject(signal.reason)));
      return stage === 'fetch' ? cut : { ...answer(200), json: () => cut }; // aborted in the fetch, or in the body read
    };
    ctx.searchGroup('library', 'Q1', typeahead.signal, true).catch(() => {}); // A's typeahead asks the Library
    ctx.openSearchHit('library', { name: 'Q1', key: 'k' }, {}); // A taps a Library suggestion: joins that read
    await flush();
    ctx.showAuth(); // A's session ends (a switch to bee)
    ctx.setIdentity({ username: 'sbx-bee', csrf_token: 'csrf-sbx-bee' });
    await flush();
    assert.deepEqual(calls, ['A /api/library?q=Q1&catalog=1&typing=1'], 'A\'s Library search ran again in bee\'s session');
    assert.equal(ctx.location.hash, '', `bee was sent to A's search results: ${ctx.location.hash}`);
  });
}

// Round 7 (docs/STREAMING.md "Day 41: round 7"; the desk's review of #625 round 6): the sign-out's answer, landing after
// a 401 opened the form and B signed in on it, never ends what came after. On 5a3c80fd its showAuth started a session
// again: B's sign-in was dropped (enterApp never ran, the password stayed) although the NAS had set B's cookie.
// S4  A's sign-out held, a 401, B's sign-in held, the sign-out answers, then B's sign-in: B is in
// S5  the same, B's sign-in answered first: B stays in. Round 8 (authApi, one queue): B's sign-in is only sent once
//     the sign-out has answered, in S4 and S5 alike, so a late sign-out answer can never land after B's.
// S6  A's sign-out held, a 401, the sign-out answers on the open form: A's name goes, what the person typed stays
for (const all of [false, true]) {
  for (const first of ['logout', 'login']) {
    const name = first === 'logout' ? 'S4' : 'S5', path = all ? '/logout/all' : '/logout';
    test(`${name} (${path}). the sign-out answers ${first === 'logout' ? 'before' : 'after'} B's sign-in: B is in`, async () => {
      const { ctx, $, run } = page();
      run('let lockTimer =', '$("#login-form").addEventListener');
      const logout = held(), login = held();
      const keys = new Set(['clearstream:resume:sbx-a:42', 'clearstream:resume:sbx-bee:7']); // A's and B's points here
      ctx.localStorage = { key: (i) => [...keys][i], get length() { return keys.size; }, removeItem: (k) => keys.delete(k) };
      ctx.state.accounts = [{ username: 'sbx-bee' }];
      let entered = 0;
      ctx.enterApp = () => { entered++; };
      const sent = [];
      ctx.fetch = async (p) => (sent.push(p), p.includes('/logout') ? logout.p : p.endsWith('/login') ? login.p
        : p.startsWith('/api/auth/session') ? answer(200, { authenticated: false, accounts: all ? [] : [{ username: 'sbx-bee' }] })
          : answer(401, {})); // #648 r8: the 401's check reads the session (signed out): that opens the form
      let signedOut;
      ctx.signOut(all).then((done) => { signedOut = done; });
      await ctx.api('/api/playback').catch(() => {}); // a playback read answers 401: its session check opens the form
      await flush();
      $('#login-user').value = 'sbx-bee'; $('#login-pass').value = 'pw';
      ctx.authenticate({ preventDefault() {}, target: $('#login-form') }, false); // B signs in
      await flush();
      const answers = [() => { sent.push('logout answered'); logout.release(answer(204)); },
        () => login.release(answer(200, { authenticated: true, username: 'sbx-bee', csrf_token: 'csrf-sbx-bee' }))];
      if (first === 'login') answers.reverse();
      for (const release of answers) { release(); await flush(); }
      assert.equal(signedOut, true, 'the sign-out never finished');
      assert.equal(entered, 1, 'B\'s sign-in was dropped: the app never opened although the NAS signed B in');
      assert.equal(ctx.state.username, 'sbx-bee', 'B is not the signed-in account');
      assert.equal(ctx.state.csrf, 'csrf-sbx-bee', 'B\'s session has no CSRF token');
      assert.equal($('#login-pass').value, '', 'the password stayed in the form');
      assert.ok(!keys.has('clearstream:resume:sbx-a:42'), 'A\'s resume point stayed after A signed out');
      assert.ok(sent.indexOf('/api/auth/login') > sent.indexOf('logout answered'), `B's sign-in was sent before A's sign-out answered: ${sent}`);
      if (all) assert.equal(ctx.state.accounts.length, 0, 'the signed-out accounts\' tiles stayed');
    });
  }
}

for (const typed of [false, true]) {
  test(`S6. the sign-out answers on the form a 401 opened${typed ? ', a name typed' : ''}: ${typed ? 'what was typed stays' : 'A\'s name goes'}`, async () => {
    const { ctx, $, run } = page();
    run('let lockTimer =', '$("#login-form").addEventListener');
    const logout = held();
    ctx.fetch = async (p) => (p.includes('/logout') ? logout.p // #648 r8: the 401's check reads the session: signed out
      : p.startsWith('/api/auth/session') ? answer(200, { authenticated: false, accounts: [] }) : answer(401, {}));
    $('#login-user').value = 'sbx-a'; // the name A signed in with, still in the form
    let signedOut;
    ctx.signOut().then((done) => { signedOut = done; });
    await ctx.api('/api/playback').catch(() => {}); // a playback read answers 401: its session check opens the form
    await flush();
    const gen = ctx.sessionGeneration;
    if (typed) { $('#login-user').value = 'sbx-bee'; $('#login-pass').value = 'pw'; } // someone starts to sign in
    logout.release(answer(204));
    await flush();
    assert.equal(signedOut, true, 'the sign-out never finished');
    assert.equal(ctx.sessionGeneration, gen, 'the sign-out started the form again over the open one');
    assert.equal($('#login-user').value, typed ? 'sbx-bee' : '', typed ? 'the name being typed was wiped' : 'A\'s name stayed after A signed out');
    assert.equal($('#login-pass').value, typed ? 'pw' : '', 'the password being typed was wiped');
  });
}
