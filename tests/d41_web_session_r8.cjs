'use strict';
// Day 41, episodes round 8, the web half (docs/STREAMING.md "Day 41: round 8"; the desk's review of #625 round 7).
// Sign-in, set-up, switch, sign-out, Someone else… and the session check after a failed switch ask the NAS one at a
// time, in order (authApi): a sign-out's answer can no longer land after a newer sign-in or switch. These run app.js's
// real api(), authApi, showAuth, showLock, authenticate, setIdentity, switchAccount and signOut in a fake tab, as
// d41_web_session_r6 does, against a NAS that keeps sessions and a browser that keeps one cookie.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d41_web_session_r8.cjs
// D41_APP: another app.js to run these against (368b3f0f's, to see each fail there).
// R1  A's sign-out held, a 401 opens the form, B signs in: B's next read is still B's (the sign-out deleted B's cookie)
// R2  sign out of all held, a switch to B 404s: the sign-in form shows, and A's Home and saved entries go
// R3  on an open form, sign out of all held, B signs in before it answers: B is in (its cookie gone, or B's late
//     answer dropped by the sign-out's form)
// Day 32 r6 (review of #648 r5; docs/SECURITY.md "Day 32 r6"), each with the NAS's answer held:
// R4  MED 1: on the form, a session check already out (a notice's), sign out of all answers 204, then the check's
//     signed-in answer: the form stays, nobody signed in
// R5  MED 2: a password sign-in, then a tap on a remembered tile queued behind it: both 200, the tile's account is in
//     with no session re-read (503s there kept the form signed out)
// R6  MED 2, the other way: a notice while the sign-in is out still re-reads the session (the cross-tab recheck)
// R7  MED 2: the switch's session re-read has authApi's 45 s limit
// R8  MED 3: both sign-outs tell the other tabs once, with no name; a failed one tells nobody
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


// The NAS keeps sessions; the browser keeps the one cookie the last answer set (a sign-out's answer deletes it).
function nas(ctx, logout, login) {
  const nasSide = { live: new Set(['sbx-a']), cookie: 'sbx-a', sent: [] };
  ctx.fetch = async (path) => {
    nasSide.sent.push(path.replace('/api/auth/', ''));
    if (path.includes('/logout')) {
      if (path.endsWith('/all')) nasSide.live.clear(); else nasSide.live.delete(nasSide.cookie); // ended at once on the NAS
      const res = await logout.p;
      nasSide.cookie = null; // the answer's Set-Cookie deletes whatever cookie the browser holds by then
      return res;
    }
    if (path.endsWith('/login')) {
      nasSide.live.add('sbx-bee');
      await login?.p; // its answer held, when the test says so
      nasSide.cookie = 'sbx-bee';
      return answer(200, { authenticated: true, username: 'sbx-bee', csrf_token: 'csrf-sbx-bee' });
    }
    if (path.endsWith('/switch')) return answer(404, {}); // bee's session ended on another device
    if (path.endsWith('/session')) {
      const user = nasSide.live.has(nasSide.cookie) ? nasSide.cookie : null;
      return answer(200, user ? { authenticated: true, username: user, csrf_token: `csrf-${user}` } : { authenticated: false });
    }
    return nasSide.live.has(nasSide.cookie) ? answer(200, { items: [] }) : answer(401, {});
  };
  return nasSide;
}
const signIn = (ctx, $) => {
  $('#login-user').value = 'sbx-bee'; $('#login-pass').value = 'pw';
  return ctx.authenticate({ preventDefault() {}, target: $('#login-form') }, false);
};

for (const all of [false, true]) {
  test(`R1 (${all ? '/logout/all' : '/logout'}). A's sign-out held, a 401, B signs in: B's next read is B's`, async () => {
    const { ctx, $, run } = page();
    run('let lockTimer =', '$("#login-form").addEventListener');
    const logout = held(), side = nas(ctx, logout);
    let entered = 0;
    ctx.enterApp = () => { entered++; $('#view-login').hidden = true; }; // the app opens over the form
    ctx.signOut(all);
    await ctx.api('/api/playback').catch(() => {}); // A's session already ended on the NAS: 401, the sign-in form opens
    signIn(ctx, $); // B signs in on it
    await flush();
    logout.release(answer(204)); // only then does A's sign-out answer
    await flush();
    assert.equal(entered, 1, 'B\'s sign-in never opened the app');
    assert.equal(ctx.state.username, 'sbx-bee', 'B is not the signed-in account');
    assert.equal(side.cookie, 'sbx-bee', `A's sign-out answer deleted B's cookie (sent: ${side.sent.join(', ')})`);
    const read = await ctx.api('/api/playback').then(() => 'ok', (ex) => `HTTP ${ex.status}`);
    assert.equal(read, 'ok', 'B\'s next read was refused: B is on screen but signed out');
    assert.equal($('#view-login').hidden, true, 'the sign-in form came back over B');
  });
}

test('R2. sign out of all held, a switch to B 404s: the sign-in form shows, A\'s Home and saved entries go', async () => {
  const { ctx, $, run } = page();
  ctx.setTimeout = (fn) => (setImmediate(fn), 0); // day 32 r5 (#641): the failed switch's session re-read retries (100-1000 ms)
  run('function refreshSession(', 'function setIdentity(');
  run('async function switchAccount(', 'async function addAccount(');
  const logout = held();
  nas(ctx, logout);
  ctx.state.accounts = [{ username: 'sbx-bee' }];
  ctx.state.saved.set('k1', { title: 'A\'s saved film' }); // A's saved entries and Home on screen
  $('#view-login').hidden = true;
  ctx.signOut(true); // "Sign out of all accounts"...
  const switched = ctx.switchAccount('sbx-bee'); // ...and a tap on bee's tile before it answers
  await flush();
  logout.release(answer(204));
  await switched;
  await flush();
  assert.equal($('#view-login').hidden, false, 'no sign-in form: A\'s Home stayed on screen after signing out');
  assert.equal(ctx.state.saved.size, 0, 'A\'s saved entries stayed after signing out of every account');
  assert.equal(ctx.state.view, null, 'A\'s page stayed after signing out of every account');
  assert.equal(ctx.state.username, null, 'someone is still the signed-in account');
});

for (const late of [false, true]) {
  test(`R3${late ? ' (B answered last)' : ''}. on an open form, sign out of all held, B signs in before it answers: B is in`, async () => {
    const { ctx, $, run } = page();
    run('let lockTimer =', '$("#login-form").addEventListener');
    const logout = held(), login = late ? held() : null, side = nas(ctx, logout, login);
    ctx.state.accounts = [{ username: 'sbx-a' }]; // A stays signed in on this device, one tap away
    ctx.showAuth(); // the sign-in form is open ("Someone else…")
    let entered = 0;
    ctx.enterApp = () => { entered++; $('#view-login').hidden = true; }; // the app opens over the form
    ctx.signOut(true); // "Sign out of all accounts" on the form...
    signIn(ctx, $); // ...and B signs in before it answers
    await flush();
    logout.release(answer(204));
    await flush();
    login?.release();
    await flush();
    assert.equal(entered, 1, 'B\'s sign-in was dropped: the sign-out\'s form started over it');
    assert.equal(ctx.state.username, 'sbx-bee', 'B is not the signed-in account');
    assert.equal(ctx.state.csrf, 'csrf-sbx-bee', 'B\'s session has no CSRF token');
    assert.equal(side.cookie, 'sbx-bee', 'A\'s sign-out answer deleted B\'s cookie');
    assert.equal($('#view-login').hidden, true, 'the sign-in form stayed over B');
  });
}

// Day 32 r6 (review of #648 r5). A NAS whose answers the test holds and releases one by one, in order.
function heldNas(ctx) {
  const out = [];
  ctx.fetch = (path, opts = {}) => new Promise((resolve) => out.push({ path: path.replace('/api/auth/', ''), opts, resolve }));
  return {
    out,
    async answer(path, status, body) {
      for (let i = 0; i < 50 && !out.some((r) => r.path === path); i++) await flush();
      const at = out.findIndex((r) => r.path === path);
      assert.ok(at >= 0, `no ${path} request (sent: ${out.map((r) => r.path).join(', ')})`);
      out.splice(at, 1)[0].resolve(answer(status, body));
      await flush();
    },
  };
}
const signedIn = (user) => ({ authenticated: true, username: user, csrf_token: `csrf-${user}`, accounts: [] });

test('R4. MED 1: on the form, a session check out, its signed-in answer, then sign out of all: the form is what stays', async () => {
  const { ctx, $ } = page();
  const net = heldNas(ctx);
  ctx.enterApp = () => { $('#view-login').hidden = true; };
  ctx.state.accounts = [{ username: 'sbx-a' }];
  ctx.showAuth();
  ctx.reconcileSwitch(); // a notice's check (another tab), its read out
  await flush();
  ctx.signOut(true); // "Sign out of all accounts" on the form
  await net.answer('session?reconcile=1', 200, signedIn('sbx-a')); // A was in when it was read
  await net.answer('logout/all', 204);
  await flush();
  assert.equal(ctx.state.username, null, 'A is still in after "Sign out of all accounts"');
  assert.equal($('#view-login').hidden, false, 'the sign-in form is gone');
});

test('R4 (held past the sign-out). the check answers after sign out of all: still nobody', async () => {
  const { ctx } = page();
  const net = heldNas(ctx);
  let entered = 0;
  ctx.enterApp = () => { entered++; };
  ctx.state.accounts = [{ username: 'sbx-a' }];
  ctx.showAuth();
  ctx.reconcileSwitch();
  await flush();
  ctx.signOut(true);
  await net.answer('logout/all', 204);
  await net.answer('session?reconcile=1', 200, signedIn('sbx-a')); // computed before, delivered after
  assert.equal(ctx.state.username, null, 'the late check signed A back in');
  assert.equal(entered, 0);
  assert.deepEqual(net.out.map((r) => r.path), [], 'it read again');
});

test('R5. MED 2: a password sign-in, a tile tap queued behind it, both 200: the tile\'s account is in, no re-read', async () => {
  const { ctx, $, run } = page();
  run('let lockTimer =', '$("#login-form").addEventListener');
  run('async function switchAccount(', 'async function addAccount(');
  const net = heldNas(ctx);
  ctx.state.accounts = [{ username: 'sbx-a' }];
  ctx.showAuth();
  const shown = [];
  ctx.enterApp = () => { shown.push(ctx.state.username); $('#view-login').hidden = true; };
  signIn(ctx, $); // bee's password sign-in, out
  await flush();
  let switched = false;
  ctx.switchAccount('sbx-a').then(() => { switched = true; }); // A's one-tap tile, queued behind it
  await flush();
  await net.answer('login', 200, signedIn('sbx-bee'));
  await net.answer('switch', 200, signedIn('sbx-a'));
  await flush();
  assert.deepEqual(net.out.map((r) => r.path), [], 'a session re-read went out: the sign-in voided the switch');
  assert.equal(switched, true, 'the switch never settled');
  assert.equal(ctx.state.username, 'sbx-a', 'the tile\'s account is not in');
  assert.equal(shown.at(-1), 'sbx-a');
});

test('R6. MED 2, a notice while the sign-in is out: the sign-in re-reads its session (the cross-tab recheck stays)', async () => {
  const { ctx, $, run } = page();
  run('let lockTimer =', '$("#login-form").addEventListener');
  const net = heldNas(ctx);
  ctx.showAuth();
  signIn(ctx, $);
  await flush();
  ctx.reconcileSwitch(); // another tab moved the cookies while bee's sign-in was out
  await flush();
  await net.answer('login', 200, signedIn('sbx-bee'));
  await net.answer('session?reconcile=1', 200, signedIn('sbx-cy')); // the notice's read, older than the sign-in
  assert.equal(net.out.filter((r) => r.path === 'session?reconcile=1').length, 1, 'the sign-in did not read its session again');
  await net.answer('session?reconcile=1', 200, signedIn('sbx-cy'));
  assert.equal(ctx.state.username, 'sbx-cy', 'the page did not follow the newest cookie');
});

test('R7. MED 2: the switch\'s session re-read is let go after 45 s, as authApi\'s requests are', async () => {
  const { ctx } = page();
  const limits = [];
  ctx.AbortSignal = { timeout: (ms) => (limits.push(ms), new AbortController().signal) };
  const net = heldNas(ctx);
  ctx.reconcileSwitch();
  await flush();
  assert.equal(net.out.length, 1);
  assert.ok(net.out[0].opts.signal, 'the session re-read has no signal: it can hold the page forever');
  assert.deepEqual(limits, [45000]);
});

for (const [all, status] of [[false, 204], [true, 204], [false, 503], [true, 503]]) {
  test(`R8. MED 3: ${all ? 'sign out of all' : 'sign out'} answered ${status}: ${status < 400 ? 'the other tabs hear it once, no name' : 'nobody is told'}`, async () => {
    const { ctx, run } = page();
    const heard = [];
    ctx.clientWindow = { channel: { postMessage: (m) => heard.push(m) } };
    run('function announceSwitch(', 'async function addAccount(');
    const net = heldNas(ctx);
    ctx.signOut(all);
    await net.answer(all ? 'logout/all' : 'logout', status, {});
    assert.equal(JSON.stringify(heard), JSON.stringify(status < 400 ? [{ switched: true }] : []));
  });
}
