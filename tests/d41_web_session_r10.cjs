'use strict';
// Day 32 r7 (review of #648 r6; docs/SECURITY.md "Day 32 r7"). ONE table over the identity paths, replacing a test per
// finding: every ordering of a password sign-in, a one-tap switch, a password-prompted switch (Cancel after a failure),
// a sign-out and another tab's notice, each answered 200, 503 or timed out, with the session re-reads answered, 503 or
// timed out, interleaved with the answers in every way the gaps allow. It runs app.js's real api(), authApi, the local-op
// rule (ownsPage/opLost), reconcileSwitch, showAuth, setIdentity, authenticate, switchAccount and signOut in a fake tab
// (d41_web_session_r8's harness) against a NAS that keeps one cookie and computes each answer when the request arrives
// (an answer can be delivered after a newer request changed the cookie).
// The rule checked once settled:
//   reads answer: the page shows the NAS's account (the form when nobody), whatever the order
//   reads fail:   the page shows the last account the NAS confirmed to this tab (a 503 or a timeout tells nothing, so
//                 it never signs anybody out on screen); the form is allowed only when a session read did answer after
//                 that confirmation (a newer word from the NAS), never an older account
// plus no thrown error and at most 4 session reads per action that asks (a notice and a page call add none of their
// own), and every action's promise settles (the notice and the page 401 have none to wait for). A 503 or a timeout is
// a request the NAS never processed. M1-M3 are the review's three repros.
// What the counts prove: each row is one combination of the inputs listed for its table (the actions, their answers,
// the read answers, the start) and one choice of where every gap falls. The tables don't cover other answers, more
// actions or other gap timings; each asserts its exact row count, so a narrower walk fails rather than passes quietly.
// Day 32 r8 (review of #648 r7; docs/SECURITY.md "Day 32 r8"): the r8 table adds a 429 on a move, a 200 whose body
// is aborted by the 45 s limit or doesn't parse, and a page call's 401 ('H'), with the add path ('S'). None of those
// is a confirmed identity answer, so none may count as "signed out". D41_ALL=1 lists every failed row, not the first.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d41_web_session_r10.cjs
// D41_APP: another app.js to run these against (72c31ab1's, the r7 head, to see the r8 rows fail there).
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
const answer = (status, body, head = {}) => ({ status, ok: status < 400, headers: { get: (k) => head[k] ?? null }, json: async () => body });
const timedOut = () => new DOMException('signal timed out', 'TimeoutError');
const signedIn = (user) => ({ authenticated: true, username: user, csrf_token: `csrf-${user}`, accounts: [] });

function el(sel) {
  const attrs = new Map();
  return { sel, children: [], value: '', textContent: '', hidden: false, open: false, dataset: {}, isConnected: true, type: 'password',
    classList: { add() {}, remove() {} }, focus() {}, close() {}, select() {}, replaceWith() {},
    hasAttribute: (k) => attrs.has(k), getAttribute: (k) => attrs.get(k), setAttribute: (k, v) => attrs.set(k, String(v)),
    removeAttribute: (k) => attrs.delete(k),
    replaceChildren(...kids) { this.children = kids; } };
}

// A = signed in at the start, B = the password sign-in, C = a one-tap tile, P = a tile that asks for its password,
// D = the account another tab switched this browser to (its notice).
const A = 'sbx-a', B = 'sbx-bee', C = 'sbx-cy', P = 'sbx-pa', D = 'sbx-dee';
const TILES = [{ username: C }, { username: P, asks: true }];

function page() {
  const els = new Map();
  const $ = (sel) => { if (!els.has(sel)) els.set(sel, el(sel)); return els.get(sel); };
  const errors = [];
  const ctx = vm.createContext({
    Map, Set, Promise, Date, Math, Number, String, JSON, URLSearchParams, Object, Array, Boolean, Error, structuredClone,
    AbortController, AbortSignal, DOMException, clearTimeout, setTimeout: (fn) => (setImmediate(fn), 0),
    console: { warn() {}, log() {}, error: (...a) => errors.push(a.join(' ')) },
    globalThis: {}, location: { hash: '', pathname: '/' }, history: { replaceState() {}, state: null },
    document: { title: 'Static', body: { dataset: {} }, documentElement: { dataset: {} } },
    state: { csrf: `csrf-${A}`, username: A, admin: false, view: 'home', saved: new Map(), homeSeq: 0, accounts: TILES.slice(),
      browse: { seq: 0 }, library: { page: 1, seq: 0 } },
    sessionGeneration: 1, writeEpoch: 0, prefetching: 0, pending: new Map(), responses: new Map(), HOME_TTL: 60000, HOME_WRITES: /^$/,
    $, $$: () => [], h: (tag, attrs, ...kids) => ({ tag, attrs, kids }),
    ApiError: class ApiError extends Error { constructor(status) { super(`HTTP ${status}`); this.status = status; } },
    takePrefetch: () => null, forgetHome() {}, reauthPrompt: async () => false, forgetHomeSnapshot() {}, typeaheadForget: new Set(),
    forgetNewEpisodes() {}, stopDownloadsPolling() {}, closeMenu() {}, setChrome() {}, route() {}, toast() {},
    avatar: () => ({}), authProblem: () => null, inAppShell: () => false, lockLeft: () => 0, lockKey: () => '', authMessage: () => 'no',
    pinMessage: () => 'no', accountTiles() {}, lockAccount() {}, syncPageUrl() {}, isAbort: (ex) => ex?.name === 'AbortError', report() {},
    collectionOpen() {}, openTitle() {}, dropStaleSearch() {}, catalogSearchPath: () => '/api/catalog', firstRun() {},
    localStorage: { length: 0, key: () => null, removeItem() {} }, matchMedia: () => ({ matches: true }),
    reach: { stops: new Set(), timer: 0 }, reachEnd() {}, reached() {}, startApp() {}, clientWindow: {},
    // The password prompt: the person types it at once; a failed try shows its error and they press Cancel.
    formDialog: ({ submit }) => new Promise((resolve) => { submit({ password: 'pw' }).then(resolve, () => resolve(undefined)); }),
  });
  ctx.enterApp = () => { $('#view-login').hidden = true; };
  ctx.clearResponses = () => { ctx.sessionGeneration++; ctx.pending.clear(); ctx.responses.clear(); };
  const run = (from, to) => vm.runInContext(between(from, to), ctx);
  run('function cachedApi(', '// Home\'s three reads');
  run('async function api(', '// One controller per rendered page');
  run('let identitySeq = 0;', 'function setIdentity(');
  run('async function reconcileSwitch(', 'async function switchAccount(');
  run('async function switchAccount(', 'async function addAccount(');
  run('function announceSwitch(', 'async function addAccount(');
  run('function showAuth(', '// What the sign-in forms say');
  run('function setIdentity(', 'function accountTiles(');
  run('function forgetResumeCheckpoints(', '// The page the person is on');
  run('let lockTimer =', '$("#login-form").addEventListener');
  run('function forgetAudioPicks(', '$("#logout-btn").addEventListener');
  run('async function addAccount(', '// Day 29 round 9 (docs/UI.md)');
  // r8: each 45 s limit is a signal the test can fire (a request's own, or a check's shared one)
  ctx.limits = new Map();
  ctx.AbortSignal = { timeout: () => { const c = new AbortController(); ctx.limits.set(c.signal, c); return c.signal; } };
  return { ctx, $, errors };
}

// The NAS: one cookie; each request's answer computed as it arrives, delivered when the schedule releases it.
function nas(ctx, statuses, readMode) {
  const side = { cookie: A, auth: [], reads: [], readCount: 0, confirmed: A, readAfterConfirm: false };
  ctx.fetch = (path, opts = {}) => new Promise((resolve, reject) => {
    // H: a page request sent before (a Home read), answered 401 in its turn: no answer about who is signed in
    if (!path.startsWith('/api/auth/')) return side.auth.push(() => resolve(answer(401, {})));
    const what = path.replace('/api/auth/', '');
    if (what.startsWith('session')) {
      side.readCount++;
      const user = side.cookie;
      // only an answered read tells the page something newer than the last confirmation (a 503 or timeout tells nothing)
      const deliver = readMode === 'ok'
        ? () => { side.readAfterConfirm = true; resolve(answer(200, user ? signedIn(user) : { authenticated: false, accounts: TILES })); }
        : readMode === '503' ? () => resolve(answer(503, {})) : () => reject(timedOut());
      return side.reads.push(deliver);
    }
    const kind = what === 'login' ? 'L' : what === 'switch' ? 'switch' : what === 'add' ? 'S' : 'O';
    const status = statuses[kind === 'switch' ? side.switchKind : kind];
    // r8: done, then the 45 s limit fires while its body is read ('200 abort'), or the body can't be read ('200 garbled')
    // r9: or done, then the answer is lost to a network error ('done neterr') or the 45 s limit ('done timeout')
    const done = [200, '200 abort', '200 garbled', 'done neterr', 'done timeout'].includes(status);
    // r9: a sign-out or add answered 401: the session had already ended (expired) when it arrived, a confirmed "nobody";
    // an add answered 403: the CSRF token isn't the cookie's (another tab moved it), so nothing changed
    if (status === 401) side.cookie = null;
    if (kind === 'O' && side.cookie === A && (done || status === 401)) side.endedA = true;
    let body = {}, identity;
    if (done) {
      if (kind === 'L') side.cookie = B;
      if (kind === 'switch') side.cookie = side.switchKind === 'T' ? C : P;
      if (kind === 'O' || kind === 'S') side.cookie = null;
      identity = side.cookie;
      body = identity ? signedIn(identity) : { authenticated: false, accounts: TILES };
    }
    side.auth.push(() => {
      if (status === 'timeout' || status === 'done timeout') return reject(timedOut());
      if (status === 'done neterr') return reject(new TypeError('Failed to fetch'));
      // a sign-out's 401 confirms nobody (the page may show the form on it); an add's asks the session first (LOW 1)
      if (status === 401 && kind === 'O') { side.confirmed = null; side.readAfterConfirm = false; }
      if (status === 401) return resolve(answer(401, { detail: 'Authentication required' }));
      if (status === 403) return resolve(answer(403, { detail: 'Missing or invalid CSRF token' }));
      if (status === 200) { side.confirmed = identity; side.readAfterConfirm = false; }
      if (status === 429) return resolve(answer(429, { reason: 'rate' }, { 'Retry-After': '30' }));
      if (status === 200 && kind === 'O') return resolve(answer(204, body));
      const res = answer(done ? 200 : status, body);
      if (status === '200 abort') res.json = async () => { const c = ctx.limits.get(opts.signal); c.abort(timedOut()); throw timedOut(); };
      if (status === '200 garbled') res.json = async () => { throw new SyntaxError('Unexpected end of JSON input'); };
      resolve(res);
    });
  });
  return side;
}

async function play({ start, ops, statuses, readMode, gaps }) {
  const { ctx, $, errors } = page();
  const side = nas(ctx, statuses, readMode);
  // r9: what a sign-out wipes for the account it signs out (its audio picks; the resume checkpoints and the name go with it)
  const wiped = [], pick = ctx.forgetAudioPicks;
  ctx.forgetAudioPicks = (user) => (wiped.push(user), pick(user));
  if (start === 'form') { ctx.showAuth(); side.cookie = null; side.confirmed = null; ctx.heard?.(0, { authenticated: false, accounts: TILES.slice() }); } else { $('#view-login').hidden = true; ctx.heard?.(0, signedIn(A)); }
  const done = [];
  const begin = (op) => {
    if (op === 'L') {
      $('#login-user').value = B; $('#login-pass').value = 'pw';
      return ctx.authenticate({ preventDefault() {}, target: $('#login-form') }, false);
    }
    if (op === 'T' || op === 'P') {
      const go = ctx.switchAccount(op === 'T' ? C : P);
      // the request names its tile once it leaves authApi's line (a fetch-time hook keeps it per request)
      return go;
    }
    if (op === 'O') return ctx.signOut(false);
    if (op === 'S') return ctx.addAccount();
    if (op === 'H') return void ctx.api('/api/home').catch(() => {}); // a page request: it never holds an action
    if (readMode === 'ok') side.cookie = D; // N: another tab moved this browser's cookie, then said so
    return ctx.reconcileSwitch();
  };
  // Which switch the NAS is answering: switches leave the line in the order they were started.
  const switches = ops.filter((o) => o === 'T' || o === 'P');
  const fetch = ctx.fetch;
  ctx.fetch = (path, opts) => { if (path.endsWith('/switch')) side.switchKind = switches.shift(); return fetch(path, opts); };
  for (let i = 0; i < ops.length; i++) {
    const settled = Promise.resolve(begin(ops[i])).catch((ex) => errors.push(`${ops[i]} threw ${ex?.message}`));
    if (ops[i] !== 'N' && ops[i] !== 'H') done.push(settled); // a check whose read went stale never settles (api's stale(), by design)
    await flush();
    const gap = gaps[i];
    if (gap === 'a' && side.auth.length) side.auth.shift()();
    if (gap === 'r') side.reads.splice(0).forEach((r) => r());
    await flush();
  }
  for (let i = 0; i < 400; i++) {
    if (side.auth.length) side.auth.shift()();
    else if (side.reads.length) side.reads.splice(0).forEach((r) => r());
    else { await flush(); if (!side.auth.length && !side.reads.length) break; }
    await flush();
  }
  // an action that never finishes leaves its button busy for good (the base's stale reads do this): a broken rule too
  const hung = await Promise.race([Promise.all(done).then(() => false), flush().then(flush).then(() => true)]);
  const shown = ctx.state.username ?? null, formUp = !$('#view-login').hidden;
  const problems = [];
  if (readMode === 'ok') {
    if (shown !== side.cookie) problems.push(`shows ${shown}, the NAS says ${side.cookie}`);
  } else if (shown !== side.confirmed && !(shown === null && side.readAfterConfirm)) {
    problems.push(`shows ${shown}, the NAS last confirmed ${side.confirmed}`);
  }
  // r9 MED 1: A's session ended by a sign-out (or found expired by it) and A's page is gone: A's wipes ran
  if (start === 'app' && side.endedA && shown !== A && !wiped.includes(A)) problems.push(`A's sign-out wipes never ran (shows ${shown})`);
  if (formUp !== (shown === null)) problems.push(`the form is ${formUp ? 'up' : 'down'} with ${shown} signed in`);
  if (side.readCount > 4 * ops.length) problems.push(`${side.readCount} session reads`);
  if (hung) problems.push('an action never finished');
  problems.push(...errors);
  return problems;
}

const R8_ROWS = 4536; // 30 ordered pairs of 6 actions x their answers (L/T 4, S/O 6 since r9, N/H 1) x 3 gaps x 2 read modes x 2 starts
const name = (c) => `${c.start}: ${c.ops.map((o, i) => `${o}${c.statuses[o] ? `(${c.statuses[o]})` : ''}${c.gaps[i] && c.gaps[i] !== '-' ? ` ${c.gaps[i]}` : ''}`).join(' > ')}, reads ${c.readMode}`;

function* orderings(pool, k, prefix = []) {
  if (prefix.length === k) return yield prefix;
  for (const o of pool) if (!prefix.includes(o)) yield* orderings(pool, k, [...prefix, o]);
}
function* product(lists) {
  if (!lists.length) return yield [];
  for (const head of lists[0]) for (const rest of product(lists.slice(1))) yield [head, ...rest];
}
function* cases(k, answers, readModes, pool = ['L', 'T', 'P', 'O', 'N']) {
  for (const ops of orderings(pool, k)) {
    const asked = ops.filter((o) => o !== 'N' && o !== 'H');
    for (const st of product(asked.map((o) => (typeof answers === 'function' ? answers(o) : answers))))
      for (const gaps of product(Array.from({ length: k - 1 }, () => ['-', 'a', 'r'])))
        for (const readMode of readModes)
          for (const start of ['app', 'form'])
            yield { start, ops, statuses: Object.fromEntries(asked.map((o, i) => [o, st[i]])), readMode, gaps };
  }
}

async function table(k, answers, readModes, rows, pool) {
  const failed = [];
  let n = 0;
  for (const c of cases(k, answers, readModes, pool)) {
    n++;
    const problems = await play(c);
    if (problems.length) failed.push(`${name(c)}: ${problems.join('; ')}`);
  }
  assert.equal(n, rows, 'the table lost rows'); // r8 (r7 review LOW 2): coverage can't shrink unnoticed
  assert.equal(failed.length, 0, `${failed.length} of ${n} orderings broke the rule:\n${failed.slice(0, process.env.D41_ALL ? Infinity : 25).join('\n')}`);
}

test('M1. review MED 1: B\'s sign-in out, a prompted switch to P fails 503, Cancel: B is in', async () => {
  for (const readMode of ['ok', '503']) {
    const problems = await play({ start: 'form', ops: ['L', 'P'], statuses: { L: 200, P: 503 }, readMode, gaps: ['-'] });
    assert.deepEqual(problems, [], `reads ${readMode}`);
  }
});

test('M2. review MED 2: sign-in out, a one-tap switch queued, a notice, reads 503: the switch\'s account is in', async () => {
  for (const ops of [['L', 'T', 'N'], ['L', 'N', 'T']]) {
    const problems = await play({ start: 'form', ops, statuses: { L: 200, T: 200 }, readMode: '503', gaps: ['-', '-'] });
    assert.deepEqual(problems, [], ops.join(' > '));
  }
});

test('table: every ordering of two actions, each answered 200/503/timed out; reads answer, 503 or time out', async () => {
  await table(2, [200, 503, 'timeout'], ['ok', '503', 'timeout'], 2376);
});

test('table: every ordering of three actions, each answered 200 or 503; reads answer or 503', async () => {
  await table(3, [200, 503], ['ok', '503'], 12096);
});

// r8 (review of #648 r7, MED 1-3): answers that are no plain "no". H is a page request (a Home read) answered 401 after
// the cookie moved, S is "Add another account". Sign-in, switch and add are answered 200, 429 (a pause, Retry-After),
// done but timed out while the 200's body is read, or done with a body that can't be read; a sign-out 200 or 503.
// r9 (review of #648 r8, MED 1 and LOW 1): a sign-out may also be done with its answer lost (a network error, the 45 s
// limit, a body that can't be read) or answered 401 (the session had expired); an add answered 401 or a CSRF 403.
const r8Answers = (o) => (o === 'O' ? [200, 503, 'done neterr', 'done timeout', '200 garbled', 401]
  : [200, 429, '200 abort', '200 garbled', ...(o === 'S' ? [401, 403] : [])]);
test('table r8: every ordering of two of sign-in, switch, add, sign-out, a notice and a page 401, with the r8 answers', async () => {
  await table(2, r8Answers, ['ok', '503'], R8_ROWS, ['L', 'T', 'S', 'O', 'N', 'H']);
});

// M3, review MED 3: the receiving tab hears a notice, the NAS answers "signed out" once, then every retry times out.
test('M3. review MED 3: the first signed-out answer hides the account at once; the whole check has one 45 s limit', async () => {
  const { ctx, $ } = page();
  const limits = []; // r8 (r7 review LOW 1): each limit is a controller the test fires, and each read must carry it
  ctx.AbortSignal = { timeout: (ms) => { const c = new AbortController(); limits.push({ ms, c }); return c.signal; } };
  const timers = [];
  ctx.setTimeout = (fn, ms) => (timers.push({ fn, ms }), 0); // the retries' pauses, run by hand
  const reads = [];
  ctx.fetch = (path, opts = {}) => new Promise((resolve, reject) => {
    const signal = opts.signal;
    reads.push({ resolve, reject, signal });
    // like a browser: an aborted signal ends the request (at once if it already is)
    if (signal?.aborted) return reject(signal.reason);
    signal?.addEventListener('abort', () => reject(signal.reason));
  });
  $('#view-login').hidden = true;
  ctx.reconcileSwitch();
  await flush();
  reads.shift().resolve(answer(200, { authenticated: false, accounts: TILES })); // one valid signed-out answer
  await flush();
  assert.equal(ctx.state.username, null, 'A is still the signed-in account after the NAS said signed out');
  assert.equal($('#view-login').hidden, false, 'A\'s page stays on screen while the check retries');
  assert.equal(limits.length, 1, 'each retry got its own 45 s (up to ~180 s in all)');
  assert.equal(limits[0].ms, 45000);
  assert.equal(timers.length, 1, 'retry 1 not scheduled');
  timers.shift().fn(); // retry 1 goes out
  await flush();
  assert.equal(reads.length, 1);
  assert.equal(reads[0].signal, limits[0].c.signal, 'retry 1 does not carry the check\'s one limit');
  limits[0].c.abort(timedOut()); // the 45 s are up while it waits: that read ends, and so does the check
  await flush();
  reads.shift();
  for (let i = 0; i < 3 && timers.length; i++) { // any retry left starts already aborted and ends at once
    timers.shift().fn();
    await flush();
    const r = reads.shift();
    assert.equal(r?.signal, limits[0].c.signal, 'a later retry does not carry the check\'s limit');
    await flush();
  }
  assert.equal(reads.length, 0, 'a read is still out after the limit');
  assert.equal(timers.length, 0, 'it kept retrying after the 45 s');
  assert.equal(limits.length, 1, 'a retry got a new limit');
  assert.equal($('#view-login').hidden, false, 'the limit brought A\'s page back');
  assert.equal(ctx.state.accounts.length, TILES.length, 'the remaining tiles went');
});

// r9 (review of #648 r8, LOW 2): a check's read is answered "A", then A's session ends and a page request's 401 lands
// while that read is still on its way. The 401 can't start a second check (one is out), so the check reads once more
// before it installs A: the page shows the form, as the NAS says.
test('L2. review LOW 2: a 401 while a check reads makes it read again before it installs the account', async () => {
  const { ctx, $ } = page();
  let cookie = A;
  const reads = [], pages = [];
  ctx.fetch = (path) => new Promise((resolve) => {
    if (path.startsWith('/api/auth/session')) {
      const body = cookie ? signedIn(cookie) : { authenticated: false, accounts: TILES };
      return reads.push(() => resolve(answer(200, body)));
    }
    pages.push(() => resolve(answer(401, { detail: 'Authentication required' })));
  });
  $('#view-login').hidden = true;
  ctx.heard(0, signedIn(A));
  const check = ctx.reconcileSwitch(); // another tab's notice: the check's first read goes out, the NAS answers "A"
  await flush();
  assert.equal(reads.length, 1);
  ctx.api('/api/home').catch(() => {}); // a Home read
  await flush();
  cookie = null; // A's session ends (expired, or a sign-out elsewhere)
  pages.shift()(); // its 401 lands first
  await flush();
  reads.shift()(); // then the read's "A"
  for (let i = 0; i < 8; i++) { await flush(); reads.splice(0).forEach((r) => r()); }
  // the check settles (a base whose read went stale never does: that shows as A still up, below)
  await Promise.race([check, flush().then(flush)]);
  assert.equal(ctx.state.username, null, 'the check installed A after A\'s session ended (the 401 was ignored)');
  assert.equal($('#view-login').hidden, false, 'the form is not shown');
});

// r9 (LOW 3): a page write answered "Missing or invalid CSRF token" means the cookie isn't the page's account's (another
// tab switched it): it asks the session, as a 401 does. Any other 403 (an administrator page, a step-up) asks nothing.
test('L3. review LOW 3: a page write\'s CSRF 403 asks the session; another 403 does not', async () => {
  for (const detail of ['Missing or invalid CSRF token', 'Administrator access required']) {
    const { ctx, $ } = page();
    let read = 0;
    ctx.fetch = (path) => {
      if (path.startsWith('/api/auth/session')) return (read++, Promise.resolve(answer(200, signedIn(D))));
      return Promise.resolve(answer(403, { detail }));
    };
    $('#view-login').hidden = true;
    ctx.heard(0, signedIn(A));
    await ctx.api('/api/watchlist', { method: 'POST', json: {} }).catch(() => {});
    for (let i = 0; i < 4; i++) await flush();
    if (detail.startsWith('Missing')) {
      assert.ok(read >= 1, 'a CSRF 403 asked nothing: the page keeps showing A while the cookie is D');
      assert.equal(ctx.state.username, D, 'the page does not show the cookie\'s account');
    } else {
      assert.equal(read, 0, `a "${detail}" 403 asked the session`);
      assert.equal(ctx.state.username, A);
    }
  }
});

// Day 32 r10 (review of #648 r9; docs/SECURITY.md "Day 32 r10"). A fake tab with a real localStorage-like store, a NAS
// that keeps one cookie (each read answers with the cookie it holds when answered) and requests held until released.
const R10_KEYS = { [`clearstream:resume:${A}:7`]: '1', [`clearstream.player.audio:${A}:show`]: '1' };
function store(init) {
  const m = new Map(Object.entries(init));
  return { m, get length() { return m.size; }, key: (i) => [...m.keys()][i] ?? null, getItem: (k) => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k) };
}
function nasRig(ctx, keys = R10_KEYS) {
  const q = { reads: [], pages: [], auth: [] };
  const side = { cookie: A, reads: 0 };
  ctx.localStorage = store(keys);
  ctx.fetch = (path) => new Promise((resolve, reject) => {
    if (path.startsWith('/api/auth/session')) {
      side.reads++;
      return q.reads.push(() => resolve(answer(200, side.cookie ? signedIn(side.cookie) : { authenticated: false, accounts: TILES })));
    }
    (path.startsWith('/api/auth/') ? q.auth : q.pages).push({ resolve, reject, path });
  });
  return { q, side, answerReads: async () => { for (let i = 0; i < 8; i++) { await flush(); q.reads.splice(0).forEach((r) => r()); } } };
}
const aKeys = (ctx) => Object.keys(R10_KEYS).filter((k) => ctx.localStorage.m.has(k));
function signedInPage() {
  const p = page();
  p.$('#view-login').hidden = true;
  p.ctx.heard(0, signedIn(A));
  return p;
}
// The sign-out's answer is lost (a network error): it may have happened, so it asks the session, its wipes owed.
async function lostSignOut(ctx, rig, ended = false) {
  const out = ctx.signOut();
  await flush();
  if (ended) rig.side.cookie = null;
  rig.q.auth.shift().reject(new TypeError('Failed to fetch'));
  await flush();
  return out;
}

// MED 1: two page requests answered 401 while A's session is live (Home's fan-out, a stale reply). The first starts a
// check; the second lands while its read is out, so it reads once more. Both reads say A with A's CSRF token: nothing
// changed, so the page stays exactly as it was (r9 fell into the signed-out branch: the player closed, Home re-entered).
test('R10-1. review MED 1: two 401s while A is live leave the page up: no form, no re-entry, the player and progress stay', async () => {
  const { ctx, $ } = signedInPage();
  const rig = nasRig(ctx);
  let auths = 0, enters = 0, closed = 0, cleared = 0;
  const show = ctx.showAuth, enter = ctx.enterApp;
  ctx.showAuth = (...a) => (auths++, show(...a));
  ctx.enterApp = (...a) => (enters++, enter(...a));
  const player = { id: 'player-dialog', open: true, close() { closed++; this.open = false; } };
  ctx.$$ = (sel) => (sel === 'dialog[open]' ? [player].filter((d) => d.open) : []);
  ctx.state.exitSave = { clear() { cleared++; } }; // the player's unsent progress
  ctx.api('/api/home').catch(() => {});
  ctx.api('/api/continue').catch(() => {});
  await flush();
  rig.q.pages.shift().resolve(answer(401, {}));
  await flush();
  rig.q.pages.shift().resolve(answer(401, {}));
  await flush();
  await rig.answerReads();
  assert.equal(auths, 0, 'showAuth ran on a check whose every read said A');
  assert.equal(enters, 0, 'the app was entered again (Home, from scratch)');
  assert.equal(closed, 0, 'the player closed');
  assert.equal(cleared, 0, 'the player\'s unsent progress was dropped');
  assert.equal(ctx.state.username, A);
  assert.equal(ctx.state.csrf, `csrf-${A}`);
  assert.equal($('#view-login').hidden, true, 'the form is up');
});

// MED 2: a same-account read never ends an owed wipe. The sign-out's answer is lost; a Home read's 401 lands while the
// check's first read is out; that read says A (it beat the sign-out to the NAS); the re-read says nobody: A's wipes run.
test('R10-2a. review MED 2: a lost sign-out, a 401, a read that says A, a re-read that says nobody: A\'s wipes run', async () => {
  const { ctx, $ } = signedInPage();
  const rig = nasRig(ctx);
  ctx.api('/api/home').catch(() => {}); // already out
  await flush();
  const out = await lostSignOut(ctx, rig);
  assert.equal(rig.q.reads.length, 1, 'the lost sign-out asks the session');
  rig.q.pages.shift().resolve(answer(401, {})); // lands while the read is out
  await flush();
  rig.q.reads.shift()(); // "A": the sign-out hasn't reached the NAS yet
  rig.side.cookie = null; // now it has
  await rig.answerReads();
  await out;
  assert.equal($('#view-login').hidden, false, 'the form is not shown');
  assert.deepEqual(aKeys(ctx), [], 'A\'s resume points and audio picks stay after a sign-out the NAS honoured');
});
// MED 2, with no 401: the read says A, so the page stays A and nothing is wiped yet; the next check says nobody: they run.
test('R10-2b. review MED 2: a lost sign-out read as A keeps the owe; the next check that reads nobody runs A\'s wipes', async () => {
  const { ctx, $ } = signedInPage();
  const rig = nasRig(ctx);
  const out = await lostSignOut(ctx, rig);
  await rig.answerReads(); // "A"
  await out;
  assert.equal(ctx.state.username, A, 'A\'s page did not stay up on a read that says A');
  assert.equal(aKeys(ctx).length, 2, 'A\'s data was wiped though the NAS still says A');
  rig.side.cookie = null; // the sign-out lands late (or the session expires)
  ctx.api('/api/home').catch(() => {});
  await flush();
  rig.q.pages.shift().resolve(answer(401, {}));
  await rig.answerReads();
  assert.equal($('#view-login').hidden, false, 'the form is not shown');
  assert.deepEqual(aKeys(ctx), [], 'the owed wipe was dropped by the read that said A');
});
// MED 2: the person signs in as A again (a confirmed newer sign-in): the owe ends without wiping A's data.
test('R10-2c. review MED 2: a lost sign-out, then A signs in again: the owe ends, A\'s data stays', async () => {
  const { ctx, $ } = signedInPage();
  const rig = nasRig(ctx);
  const out = await lostSignOut(ctx, rig);
  await rig.answerReads();
  await out;
  $('#login-user').value = A;
  $('#login-pass').value = 'pw';
  const login = ctx.authenticate({ preventDefault() {}, target: $('#login-form') }, false);
  await flush();
  rig.q.auth.shift().resolve(answer(200, signedIn(A)));
  await rig.answerReads();
  await login;
  rig.side.cookie = null; // a later sign-out elsewhere: not this tab's sign-out, nothing of it is owed
  ctx.api('/api/home').catch(() => {});
  await flush();
  rig.q.pages.shift().resolve(answer(401, {}));
  await rig.answerReads();
  assert.equal(aKeys(ctx).length, 2, 'a sign-out the person undid by signing in again still wiped A\'s data');
});

// LOW 3: the owed wipe settles on another account (another tab switched the cookie to D): A's data goes, D's resume
// points stay (as the ordinary check keeps the account it shows).
test('R10-3. review LOW 3: an owed wipe that settles on another account keeps that account\'s resume points', async () => {
  for (const how of ['403', 'neterr']) {
    const { ctx } = signedInPage();
    const rig = nasRig(ctx, { ...R10_KEYS, [`clearstream:resume:${D}:42`]: '1' });
    const out = ctx.signOut();
    await flush();
    rig.side.cookie = D;
    const o = rig.q.auth.shift();
    if (how === '403') o.resolve(answer(403, { detail: 'Missing or invalid CSRF token' }));
    else o.reject(new TypeError('Failed to fetch'));
    await rig.answerReads();
    await out;
    assert.equal(ctx.state.username, D, `${how}: the page shows D`);
    assert.deepEqual(aKeys(ctx), [], `${how}: A's data stays`);
    assert.ok(ctx.localStorage.m.has(`clearstream:resume:${D}:42`), `${how}: D's own resume points were wiped`);
  }
});

// LOW 4: the owe outlives the page. The sign-out's answer is lost and its check never answers; the person reloads (or
// leaves and comes back through the bfcache). The launch read (or the restore's) says nobody: A's wipes run then.
function launchable(ctx) {
  Object.assign(ctx, { watchReach() {}, reachNote: () => ({ setAttribute() {} }), cantReach() {}, reachStep: (ms) => ms,
    settleSnapshot() {}, restoreLastScreen() {}, bootPainted: false, REACH_TIMEOUT_MS: 8000, REACH_GIVE_UP_MS: 30000,
    REACH_FAST_MS: 1000, abortRouteRequests() {}, loadContinue() {}, startDownloadsPolling() {} });
  ctx.reach.stops = new Set();
  vm.runInContext(between('async function startApp(', '// ---------- dialogs ----------'), ctx);
  vm.runInContext(between('async function onBfcache(', 'window.addEventListener("pageshow"'), ctx);
}
test('R10-4a. review LOW 4: a sign-out owed when the page reloads: the launch that reads nobody runs A\'s wipes', async () => {
  for (const reads of ['nobody', 'A']) {
    const first = signedInPage();
    const rig = nasRig(first.ctx);
    lostSignOut(first.ctx, rig, reads === 'nobody'); // its check's read never answers: the person reloads
    await flush();
    const kept = first.ctx.localStorage;
    const next = page(); // the reloaded tab: nobody shown yet, the same storage
    Object.assign(next.ctx.state, { csrf: null, username: null });
    const rig2 = nasRig(next.ctx);
    next.ctx.localStorage = kept;
    rig2.side.cookie = rig.side.cookie;
    launchable(next.ctx);
    const launch = next.ctx.startApp();
    await rig2.answerReads();
    await launch;
    if (reads === 'nobody') {
      assert.equal(next.$('#view-login').hidden, false, 'the reloaded tab shows no form');
      assert.deepEqual(aKeys(next.ctx), [], 'A\'s resume points and audio picks outlived a sign-out the NAS honoured');
    } else {
      assert.equal(next.ctx.state.username, A);
      assert.equal(aKeys(next.ctx).length, 2, 'a launch that reads A wiped A\'s data');
    }
  }
});
test('R10-4b. review LOW 4: a sign-out owed when the page is frozen: the bfcache restore that reads nobody runs A\'s wipes', async () => {
  const { ctx, $ } = signedInPage();
  const rig = nasRig(ctx);
  lostSignOut(ctx, rig, true); // A's session ended; its check's read never answers (the page froze)
  await flush();
  rig.q.reads.splice(0); // the frozen check's read is gone
  launchable(ctx);
  const restore = ctx.onBfcache({ persisted: true });
  await rig.answerReads();
  await restore;
  assert.equal($('#view-login').hidden, false, 'the restored tab shows no form');
  assert.deepEqual(aKeys(ctx), [], 'A\'s resume points and audio picks outlived a sign-out the NAS honoured');
});

// Day 32 r11 (review of #648 r10; docs/SECURITY.md "Day 32 r11"). MED 1: the exit save's PUT is refused with a stale
// CSRF token while a bfcache restore's session read is out. The restore's read answers it (same account, a fresh
// token) and re-sends the exit save. r9-r10 started a check on that 403, which voided the restore: the exit position
// was never sent again (exit_save_browser.js's "stale exit 403 before restore reply" in real Chrome; this is CI's view).
test('R11-1. review MED 1: a stale-CSRF 403 during a bfcache restore: the restore\'s read answers, the exit save is re-sent', async () => {
  const { ctx } = signedInPage();
  const rig = nasRig(ctx);
  ctx.state.csrf = 'csrf-before-the-freeze';
  let sent = 0;
  ctx.state.exitSave = { busy: false, send() { sent++; }, clear() {} };
  launchable(ctx);
  const restore = ctx.onBfcache({ persisted: true });
  await flush();
  assert.ok(ctx.state.restoring, 'the restore is under way');
  const put = ctx.api('/api/progress/7', { method: 'PUT', json: { position: 149 } }).catch((ex) => ex);
  await flush();
  rig.q.pages.shift().resolve(answer(403, { detail: 'Missing or invalid CSRF token' }));
  assert.equal((await put).status, 403);
  await rig.answerReads();
  await restore;
  assert.equal(rig.side.reads, 1, 'the 403 started a check beside the restore\'s own read');
  assert.equal(sent, 1, 'the exit save was never re-sent with the fresh token (the restore was voided)');
  assert.equal(ctx.state.csrf, `csrf-${A}`);
  assert.equal(ctx.state.username, A);
});
// r11 MED 1: outside a restore, the r9 rule stands: a page write's stale-CSRF 403 asks the session.
test('R11-1b. review MED 1: with no restore out, a page write\'s stale-CSRF 403 still asks the session', async () => {
  const { ctx } = signedInPage();
  const rig = nasRig(ctx);
  ctx.api('/api/progress/7', { method: 'PUT', json: {} }).catch(() => {});
  await flush();
  rig.side.cookie = D;
  rig.q.pages.shift().resolve(answer(403, { detail: 'Missing or invalid CSRF token' }));
  await rig.answerReads();
  assert.equal(rig.side.reads >= 1, true, 'the 403 asked nothing');
  assert.equal(ctx.state.username, D);
});

// LOW 2: two tabs share storage. Tab 1's sign-out answer is lost (the NAS still holds A): it owes A's wipes. Tab 2
// signs in as A (a confirmed newer sign-in): the owe ends and the shared flag goes. A's session expires later; tab 1's
// check reads nobody: A's data stays (r10 wiped it from tab 1's memory of the owe).
test('R11-2. review LOW 2: an owe another tab settled (A signed in again there) wipes nothing in this tab', async () => {
  const one = signedInPage();
  const rig1 = nasRig(one.ctx);
  const out = await lostSignOut(one.ctx, rig1);
  await rig1.answerReads(); // "A": the owe stands
  await out;
  assert.ok(one.ctx.localStorage.m.has('clearstream.signout.owed'), 'the owe was not shared');
  const two = page();
  Object.assign(two.ctx.state, { csrf: null, username: null });
  two.$('#view-login').hidden = false;
  const rig2 = nasRig(two.ctx);
  two.ctx.localStorage = one.ctx.localStorage;
  two.$('#login-user').value = A;
  two.$('#login-pass').value = 'pw';
  const login = two.ctx.authenticate({ preventDefault() {}, target: two.$('#login-form') }, false);
  await flush();
  rig2.q.auth.shift().resolve(answer(200, signedIn(A)));
  await rig2.answerReads();
  await login;
  assert.equal(one.ctx.localStorage.m.has('clearstream.signout.owed'), false, 'tab 2\'s sign-in did not end the owe');
  rig1.side.cookie = null; // A's session expires
  one.ctx.api('/api/home').catch(() => {});
  await flush();
  rig1.q.pages.shift().resolve(answer(401, {}));
  await rig1.answerReads();
  assert.equal(one.$('#view-login').hidden, false, 'tab 1 shows no form');
  assert.equal(aKeys(one.ctx).length, 2, 'tab 1 wiped A\'s data for a sign-out A undid in tab 2');
});
// r11 LOW 2: where storage takes nothing (private mode), the owe lives in memory alone and still runs.
test('R11-2b. review LOW 2: storage that refuses writes: the in-memory owe still runs on a read of nobody', async () => {
  const { ctx, $ } = signedInPage();
  const rig = nasRig(ctx);
  ctx.localStorage.setItem = () => { throw new DOMException('quota', 'QuotaExceededError'); };
  const out = await lostSignOut(ctx, rig);
  await rig.answerReads(); // "A"
  await out;
  rig.side.cookie = null;
  ctx.api('/api/home').catch(() => {});
  await flush();
  rig.q.pages.shift().resolve(answer(401, {}));
  await rig.answerReads();
  assert.equal($('#view-login').hidden, false);
  assert.deepEqual(aKeys(ctx), [], 'a private-mode owe was dropped');
});

// Day 32 r12 (review of #648 r11; docs/SECURITY.md "Day 32 r12"). MED: "Sign out everyone" on the sign-in page runs
// with nobody shown, so a lost answer owes `{"owed":1,"user":null}`: every account's resume points go once the session
// says nobody. r11's string-user check dropped that owe without running it and left the flag for good.
const RESUME_A = `clearstream:resume:${A}:7`;
function signInPageAfter(prev) {
  const p = page();
  Object.assign(p.ctx.state, { username: null });
  p.$('#view-login').hidden = false;
  const rig = nasRig(p.ctx);
  if (prev) { p.ctx.localStorage = prev.ctx.localStorage; rig.side.cookie = prev.rig.side.cookie; }
  return { ...p, rig };
}
async function lostSignOutAll(ctx, rig) {
  const out = ctx.signOut(true);
  await flush();
  rig.side.cookie = null; // the NAS honoured it
  rig.q.auth.shift().reject(new TypeError('Failed to fetch'));
  await flush();
  return out;
}
test('R12-1a. review MED: a lost sign-out-all from the sign-in page still wipes resume points (same tab)', async () => {
  const p = signInPageAfter();
  const out = await lostSignOutAll(p.ctx, p.rig);
  assert.equal(p.ctx.localStorage.getItem('clearstream.signout.owed'), JSON.stringify({ owed: 1, user: null }));
  await p.rig.answerReads(); // nobody
  await out;
  assert.equal(p.ctx.localStorage.m.has(RESUME_A), false, 'the resume point outlived a sign-out-all the NAS honoured');
  assert.equal(p.ctx.localStorage.m.has('clearstream.signout.owed'), false, 'the owed flag stayed after its wipe');
});
test('R12-1b. review MED: a lost sign-out-all from the sign-in page, then a reload that reads nobody, wipes resume points', async () => {
  const first = signInPageAfter();
  first.ctx.signOut(true);
  await flush();
  first.rig.side.cookie = null;
  first.rig.q.auth.shift().reject(new TypeError('Failed to fetch'));
  await flush(); // its check's read never answers: the person reloads
  const next = signInPageAfter(first);
  next.ctx.state.csrf = null;
  launchable(next.ctx);
  const launch = next.ctx.startApp();
  await next.rig.answerReads();
  await launch;
  assert.equal(next.ctx.localStorage.m.has(RESUME_A), false, 'the resume point outlived a sign-out-all owed across a reload');
  assert.equal(next.ctx.localStorage.m.has('clearstream.signout.owed'), false, 'the owed flag stayed after its wipe');
});
test('R12-1c. review MED: a malformed owed flag wipes nothing and is removed', async () => {
  for (const bad of ['{"owed":1,"user":5}', '{"owed":1}', '{nope']) {
    const { ctx } = signedInPage();
    const rig = nasRig(ctx);
    ctx.localStorage.setItem('clearstream.signout.owed', bad);
    rig.side.cookie = null;
    ctx.api('/api/home').catch(() => {});
    await flush();
    rig.q.pages.shift().resolve(answer(401, {}));
    await rig.answerReads();
    assert.equal(ctx.localStorage.m.has('clearstream.signout.owed'), false, `the malformed flag ${bad} stayed`);
    assert.equal(ctx.localStorage.m.has(RESUME_A), true, `the malformed flag ${bad} wiped A's resume point`);
  }
});

// LOW: a stale-CSRF 403 lands during a bfcache restore (r11 leaves it to the restore's read), and that read then
// fails (a 503). The session is still asked once (r11 asked nothing; the page kept the old identity and token).
test('R12-2. review LOW: a stale-CSRF 403 during a restore whose read then fails still asks the session', async () => {
  const { ctx } = signedInPage();
  const rig = nasRig(ctx);
  ctx.state.csrf = 'csrf-before-the-freeze';
  let held;
  const f = ctx.fetch;
  ctx.fetch = (path, ...rest) => {
    if (!held && path.startsWith('/api/auth/session')) { rig.side.reads++; return new Promise((r) => { held = () => r(answer(503, {})); }); }
    return f(path, ...rest);
  };
  launchable(ctx);
  const restore = ctx.onBfcache({ persisted: true });
  await flush();
  const put = ctx.api('/api/progress/7', { method: 'PUT', json: { position: 149 } }).catch((ex) => ex);
  await flush();
  rig.side.cookie = D;
  rig.q.pages.shift().resolve(answer(403, { detail: 'Missing or invalid CSRF token' }));
  assert.equal((await put).status, 403);
  held();
  await restore;
  await rig.answerReads();
  assert.equal(rig.side.reads, 2, 'no session check followed the failed restore read');
  assert.equal(ctx.state.restoring, null);
  assert.equal(ctx.state.username, D);
  assert.equal(ctx.state.csrf, `csrf-${D}`);
});
// r12 LOW guard: a restore read that fails with no 403 swallowed starts no check (as before r11).
test('R12-2b. review LOW: a failed restore read with no stale 403 starts no check', async () => {
  const { ctx } = signedInPage();
  const rig = nasRig(ctx);
  let held;
  const f = ctx.fetch;
  ctx.fetch = (path, ...rest) => {
    if (!held && path.startsWith('/api/auth/session')) { rig.side.reads++; return new Promise((r) => { held = () => r(answer(503, {})); }); }
    return f(path, ...rest);
  };
  launchable(ctx);
  const restore = ctx.onBfcache({ persisted: true });
  await flush();
  held();
  await restore;
  await rig.answerReads();
  assert.equal(rig.side.reads, 1, 'a failed restore read started a check');
  assert.equal(ctx.state.username, A);
});
