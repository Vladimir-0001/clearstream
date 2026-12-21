'use strict';
// Day 41, episodes round 9, the web half (docs/STREAMING.md "Day 41: round 9"; the desk's review of #625 round 8).
// The sign-in line (authApi) has a time limit, and a sign-out ends on the sign-in form even when a sign-in queued
// before it answered first. Same fake tab as d41_web_session_r8 (app.js's real api(), authApi, showAuth, authenticate,
// setIdentity and signOut), with timers the test fires itself.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d41_web_session_r9.cjs
// D41_APP: another app.js to run these against (11e30e5a's, to see each fail there).
// T1  a sign-in whose request (or answer's body) never ends: past the limit it is aborted, the form says so and is
//     ready again, and the sign-in queued behind it goes out and gets in
// T2  B's sign-in on the form, "Sign out of all accounts" before it answers: the sign-in form shows, nobody signed in,
//     B's Home and saved entries gone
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
  const timers = new Map(); let timerIds = 0;
  const els = new Map();
  const $ = (sel) => { if (!els.has(sel)) els.set(sel, el(sel)); return els.get(sel); }; // a form's submit button is one element
  const ctx = vm.createContext({
    Map, Set, Promise, Date, Math, Number, String, JSON, URLSearchParams, Object, Array, Boolean, structuredClone,
    AbortController, DOMException, clearTimeout: (id) => timers.delete(id), setTimeout: (fn, ms) => (timers.set(++timerIds, { fn, ms }), timerIds), console: { warn() {}, log() {}, error() {} },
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
  // AbortSignal.timeout on the test's own timers: firing one aborts its signal as the browser does ("TimeoutError").
  ctx.AbortSignal = { timeout: (ms) => {
    const c = new AbortController();
    timers.set(++timerIds, { fn: () => c.abort(new DOMException('The operation timed out.', 'TimeoutError')), ms });
    return c.signal;
  } };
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
  return { ctx, $, run, timers };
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

const fire = (timers) => { for (const [id, t] of [...timers]) { timers.delete(id); t.fn(); } };

for (const hang of ['request', 'body']) {
  test(`T1 (${hang}). a sign-in that never ends is let go within the limit; the next queued one gets in`, async () => {
    const { ctx, $, run, timers } = page();
    run('let lockTimer =', '$("#login-form").addEventListener');
    nas(ctx, held());
    const nasFetch = ctx.fetch;
    let first, entered = 0;
    ctx.fetch = (path, opts) => { // the first sign-in hangs: no answer, or an answer whose body never finishes
      if (first || !path.endsWith('/login')) return nasFetch(path, opts);
      first = opts.signal;
      // as a browser's fetch: aborting rejects the request, or the body being read, with the signal's reason
      const stuck = () => new Promise((_, no) => opts.signal?.addEventListener('abort', () => no(opts.signal.reason)));
      return hang === 'request' ? stuck() : Promise.resolve({ ...answer(200), json: stuck });
    };
    const said = [];
    ctx.authMessage = (ex) => { said.push(`reach:${ex.status}`); return said.at(-1); };
    ctx.enterApp = () => { entered++; };
    ctx.showAuth();
    const one = signIn(ctx, $);
    await flush();
    $('button[type=submit]').removeAttribute('aria-disabled'); // a second sign-in, queued behind the stuck one
    const two = signIn(ctx, $);
    await flush();
    assert.equal(entered, 0, 'a sign-in went out past the stuck one');
    const limit = Math.max(0, ...[...timers.values()].map((t) => t.ms));
    assert.ok(limit > 27000 && limit <= 60000, `no limit past the NAS's 27 s disk wait on the stuck sign-in (longest timer ${limit} ms)`);
    fire(timers); // the limit passes
    await flush();
    await Promise.race([Promise.all([one, two]), flush()]);
    assert.equal(first?.aborted, true, 'the stuck request was never aborted');
    assert.deepEqual(said, ['reach:0'], 'the form never said the sign-in could not reach Static (the second one\'s answer clears it)');
    assert.equal(entered, 1, 'the sign-in queued behind the stuck one never got in');
    assert.equal(ctx.state.username, 'sbx-bee', 'B is not the signed-in account');
  });
}

for (const late of [false, true]) {
  test(`T2${late ? ' (B answered after the click)' : ''}. B signs in, sign out of all before it answers: the form shows, B's data goes`, async () => {
    const { ctx, $, run } = page();
    run('let lockTimer =', '$("#login-form").addEventListener');
    const logout = held(), login = late ? held() : null, side = nas(ctx, logout, login);
    ctx.state.accounts = [{ username: 'sbx-a' }];
    ctx.showAuth(); // the sign-in form is open ("Someone else…")
    ctx.enterApp = () => { $('#view-login').hidden = true; ctx.state.view = 'home'; ctx.state.saved.set('k1', { title: 'B\'s film' }); };
    const signedIn = signIn(ctx, $); // B's sign-in...
    ctx.signOut(true); // ...and "Sign out of all accounts" before it answers
    await flush();
    login?.release();
    await signedIn;
    await flush();
    logout.release(answer(204));
    await flush();
    assert.equal(side.cookie, null, 'the sign-out never deleted the cookie');
    assert.equal(ctx.state.username, null, 'B is still the signed-in account, with no cookie');
    assert.equal($('#view-login').hidden, false, 'no sign-in form: B\'s Home stayed on screen after signing out');
    assert.equal(ctx.state.view, null, 'B\'s page stayed after signing out of every account');
    assert.equal(ctx.state.saved.size, 0, 'B\'s saved entries stayed after signing out of every account');
  });
}
