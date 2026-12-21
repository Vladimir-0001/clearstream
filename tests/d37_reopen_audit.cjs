'use strict';
// Day 37 audit of the ungraceful-reopen web work (#496): docs/STREAMING.md "Day 37: reopen audit".
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d37_reopen_audit.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const harness = require('./player_harness.js');

// ---- item 2: one viewer id per live window ----
const idSrc = () => harness.between('// The viewer id (X-Clearstream-Client-Id)', 'const line = { got: 0, ms: 0, end: 0, samples: [] };')
  + harness.between("// The viewer id's duplicate check", '\n// Day 34 (docs/IDLE.md)'); // set up at the end of app.js

const store = (m = new Map()) => ({ m, getItem: (k) => m.get(k) ?? null, setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k) });

function bus() {
  const chans = new Set();
  const queue = [];
  class BC {
    constructor() { chans.add(this); this.onmessage = null; }
    postMessage(data) { for (const c of chans) if (c !== this) queue.push(() => c.onmessage?.({ data: structuredClone(data) })); }
    close() { chans.delete(this); }
  }
  return { BC, flush() { while (queue.length) queue.shift()(); } };
}

// A window: app.js's id code in its own context. `standalone`: an installed app window (display-mode: standalone).
function win({ session = store(), local, channel, timers, standalone = false, rn = false, iosStandalone = false } = {}) {
  const ctx = {
    sessionStorage: session, localStorage: local ?? store(), crypto: require('node:crypto').webcrypto,
    navigator: { standalone: iosStandalone }, ReactNativeWebView: rn ? {} : undefined, Math, Date,
    matchMedia: () => ({ matches: standalone }),
    setTimeout: (fn) => { timers?.push(fn); return 1; },
  };
  const on = {};
  ctx.window = { addEventListener: (type, fn) => { (on[type] ||= []).push(fn); } };
  if (channel) ctx.BroadcastChannel = channel.BC;
  ctx.inAppShell = () => !!ctx.ReactNativeWebView || ctx.navigator.standalone === true || ctx.matchMedia().matches;
  vm.createContext(ctx);
  vm.runInContext(`${idSrc()}\nglobalThis.__id = streamClientId;`, ctx);
  const fire = (type, e = {}) => (on[type] || []).forEach((fn) => fn({ type, ...e }));
  return { ctx, id: () => ctx.__id(), session, fire };
}

test('item 2: two installed app windows get their own viewer ids (one localStorage shared)', () => {
  const local = store(), channel = bus(), timers = [];
  const a = win({ local, channel, timers, standalone: true });
  channel.flush(); timers.splice(0).forEach((f) => f());
  const b = win({ local, channel, timers, standalone: true });
  channel.flush();
  assert.notEqual(a.id(), b.id(), 'window B shares window A\'s viewer id: B\'s film stops A\'s as its ghost');
});

test('item 2: a duplicated tab (sessionStorage copied) gets its own id; the original keeps its own', () => {
  const channel = bus(), timers = [];
  const a = win({ channel, timers });
  const first = a.id();
  channel.flush(); timers.splice(0).forEach((f) => f()); // A has been open a while
  const b = win({ session: store(new Map(a.session.m)), channel, timers }); // Duplicate tab copies sessionStorage
  channel.flush();
  assert.equal(a.id(), first, 'the original keeps its id');
  assert.notEqual(b.id(), first, 'the duplicate took the original\'s id');
  assert.equal(b.session.getItem('clearstream.client-id'), b.id(), 'and keeps its own across its reloads');
});

test('item 2: a reload or wake of the same window keeps its id (fast reopen replaces its own ghost)', () => {
  const channel = bus(), timers = [];
  const session = store();
  const old = win({ session, channel, timers });
  const first = old.id();
  channel.flush(); timers.splice(0).forEach((f) => f()); // open a while: settled, it answers asks for its id
  old.fire('pagehide'); // #508 review M1: the page being reloaded leaves first
  const reload = win({ session, channel, timers });
  channel.flush(); // the reload's ask goes out while the old page could still be on the bus
  assert.equal(reload.id(), first, 'a reload of the same tab keeps its id (the page it replaced answered "mine")');
  // A page back from the bfcache is on the bus again and answers for its id: a later duplicate still forks.
  reload.fire('pagehide', { persisted: true });
  timers.splice(0).forEach((f) => f());
  reload.fire('pageshow', { persisted: true });
  const dup = win({ session: store(new Map(session.m)), channel, timers });
  channel.flush();
  assert.notEqual(dup.id(), first, 'a duplicate of a page back from the bfcache took its id');
  const local = store();
  const app = win({ local, rn: true }).id();
  assert.equal(win({ local, rn: true }).id(), app, 'the iPhone app killed and reopened (empty sessionStorage) keeps its id');
  const home = win({ local: store(new Map(local.m)), iosStandalone: true }).id();
  assert.equal(home, app, 'an iOS Home Screen app (one window) uses the same fallback');
});

// ---- item 3: only a sign-out or an account switch forgets saved watch points ----
function storageOf(entries) {
  const m = new Map(entries);
  return { m, get length() { return m.size; }, key: (i) => [...m.keys()][i] ?? null, getItem: (k) => m.get(k) ?? null,
    setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k) };
}

test('item 3: a 401 (showAuth -> forgetHomeSnapshot) keeps the unflushed watch point; it flushes after the same account signs in', async () => {
  const ls = storageOf([['clearstream:resume:alice:42', JSON.stringify({ position: 320, duration: 3600, updated_at: Date.now() / 1000 - 10 })],
    ['clearstream.home', '{}']]);
  const flushed = [];
  const ctx = vm.createContext({
    Date, Array, Number, JSON, encodeURIComponent, localStorage: ls, globalThis: {},
    state: { username: null, csrf: null, view: 'home' }, sessionGeneration: 1,
    api: async (url, opts) => { flushed.push({ url, opts }); return null; }, forgetHome() {}, loadContinue() {},
    SNAPSHOT_KEY: 'clearstream.home', LAST_SCREEN_KEY: 'clearstream.last-screen', clearTimeout() {},
  });
  vm.runInContext(harness.between('async function flushResumeCheckpoints(', 'function enterApp(')
    + harness.between('async function putCheckpoint(', '// Day 29 P0 (docs/STREAMING.md'), ctx);
  vm.runInContext(harness.between('let lastScreenTimer = 0;', '// The page the person is on'), ctx);
  ctx.forgetHomeSnapshot(); // what showAuth runs on any 401 (an expired sign-in after the phone slept)
  assert.equal(ls.m.has('clearstream.home'), false, 'the remembered Home still goes');
  assert.equal(ls.m.has('clearstream:resume:alice:42'), true, 'a 401 erased the last unflushed watch point');
  ctx.state.username = 'alice'; ctx.state.csrf = 'tok'; // signed in again, the same account
  await ctx.flushResumeCheckpoints();
  assert.deepEqual(flushed.map((f) => [f.url, f.opts.json.position]), [['/api/playback/42', 320]]);
  ls.m.set('clearstream:resume:alice:7', '{}');
  ctx.forgetResumeCheckpoints();
  assert.equal([...ls.m.keys()].some((k) => k.startsWith('clearstream:resume:')), false, 'a sign-out forgets them');
});

test('item 3: sign-out and an account switch forget the watch points before showAuth', () => {
  for (const [from, to] of [['async function signOut(', '$("#logout-btn")'], ['async function switchAccount(', 'async function addAccount(']]) {
    const body = harness.between(from, to);
    // Round 8: a failed switch's session check may also open the form (no account left); the order checked is the success path's.
    const forget = body.indexOf('forgetResumeCheckpoints('), auth = body.lastIndexOf('showAuth()');
    assert.ok(forget > 0 && forget < auth, `${from} forgets the watch points before showAuth`);
  }
});

// ---- item 4: a slow session check lands; a wake never aborts a check already out ----
const flush = () => new Promise((r) => setImmediate(r));
function bootCheck() {
  const docEv = new Map(), winEv = new Map(), timers = [], asks = [];
  let tid = 0;
  const out = { entered: 0, notes: [] };
  const ctx = vm.createContext({
    AbortController, Promise, Math, Array, Set,
    document: { hidden: false, body: { append: (n) => out.notes.push(n) },
      addEventListener: (k, f) => docEv.set(k, [...(docEv.get(k) || []), f]),
      removeEventListener: (k, f) => docEv.set(k, (docEv.get(k) || []).filter((x) => x !== f)) },
    window: { addEventListener: (k, f) => winEv.set(k, [...(winEv.get(k) || []), f]),
      removeEventListener: (k, f) => winEv.set(k, (winEv.get(k) || []).filter((x) => x !== f)) },
    navigator: { onLine: true }, $: () => null,
    h: (_t, a, ...kids) => { const n = { attrs: a || {}, children: kids.map((k) => (typeof k === 'string' ? { textContent: k } : k)), busy: false, removed: false,
      setAttribute(k) { if (k === 'aria-busy') n.busy = true; }, removeAttribute(k) { if (k === 'aria-busy') n.busy = false; }, remove() { n.removed = true; } }; return n; },
    setTimeout: (fn, ms) => { const id = ++tid; timers.push({ id, fn, ms }); return id; },
    clearTimeout: (id) => { const i = timers.findIndex((t) => t.id === id); if (i >= 0) timers.splice(i, 1); },
    identitySeq: 0, setIdentity() {}, heard() {}, owedWipe() {}, // r10 LOW 4: an owed sign-out (d41 r10 tests it); day 32 r3: startApp installs the identity itself, once its ticket holds (r7: heard notes it)
    refreshSession: (signal) => new Promise((resolve, reject) => {
      const ask = { signal, answer: () => resolve({ authenticated: true, username: 'owner', csrf_token: 'tok' }),
        fail: () => reject(Object.assign(new Error('Failed to fetch'), { status: 0 })) };
      signal?.addEventListener('abort', () => reject(Object.assign(new Error('Aborted'), { name: 'AbortError' })), { once: true });
      asks.push(ask);
    }),
    settleSnapshot() {}, restoreLastScreen() {}, enterApp: () => { out.entered++; }, showAuth() {}, authMessage: () => '',
    bootPainted: 'owner', REACH_RETRY_MS: [3000], REACH_FAST_MS: [1000, 2000],
  });
  vm.runInContext(harness.between('const REACH_TIMEOUT_MS', '// ---------- dialogs ----------'), ctx);
  const fire = async (ms) => { const t = timers.find((x) => x.ms === ms); assert.ok(t, `a ${ms} ms timer`); timers.splice(timers.indexOf(t), 1); t.fn(); await flush(); };
  const wake = async (type) => { for (const fn of [...(winEv.get(type) || docEv.get(type) || [])]) fn({ type }); await flush(); };
  const noteText = () => { const n = out.notes.at(-1); return n && !n.removed ? n.children[0].textContent : null; };
  return { ctx, asks, timers, out, fire, wake, noteText };
}

test('item 4: a slow NAS answer after 12 s lands; at 8 s a calm "Still connecting" shows and nothing is aborted', async () => {
  const b = bootCheck();
  b.ctx.startApp();
  await b.fire(8000);
  assert.equal(b.asks[0].signal.aborted, false, 'the 8 s timer aborted a slow but healthy check (then retried into a loop)');
  assert.match(b.noteText() || '', /Still connecting/);
  b.asks[0].answer(); // the slow disk let go at 12 s
  await flush();
  assert.equal(b.out.entered, 1, 'the slow answer lands');
  assert.equal(b.noteText(), null, 'the note goes once it lands');
  assert.equal(b.asks.length, 2, 'one check beside it at 8 s');
  assert.equal(b.asks[1].signal.aborted, true, 'the other check is dropped');
});

test('item 4: a resume event while a check is out never aborts it; a wedged one is outrun', async () => {
  for (const type of ['clearstream:app-resume', 'visibilitychange', 'online']) {
    const b = bootCheck();
    b.ctx.startApp();
    await b.wake(type);
    assert.equal(b.asks[0].signal.aborted, false, `${type} aborted a check already out`);
    assert.equal(b.asks.length, 2, `${type} sends a check beside it`);
    await b.wake(type);
    assert.equal(b.asks.length, 2, 'two at most');
    b.asks[1].answer(); // the first was a half-open socket from before the sleep: the new one answers
    await flush();
    assert.equal(b.out.entered, 1);
    assert.equal(b.asks[0].signal.aborted, true, 'the wedged one is dropped');
  }
});

test('item 4: with no answer at all, the give-up says it can\'t reach the library and retries', async () => {
  const b = bootCheck();
  b.ctx.startApp();
  await b.fire(8000);
  await b.fire(40000);
  assert.match(b.noteText() || '', /Can’t reach your library/);
  assert.equal(b.out.entered, 0);
  assert.ok(b.timers.some((t) => t.ms === 1000), 'a retry is scheduled');
  await b.fire(1000);
  b.asks.at(-1).answer();
  await flush();
  assert.equal(b.out.entered, 1);
});

test('#508 review M2: a second check that fails fast while the first hangs asks again on the fast steps', async () => {
  const b = bootCheck();
  b.ctx.startApp();
  await b.fire(8000); // the first hangs (a half-open socket after an iOS wake): "Still connecting", one beside it
  assert.equal(b.asks.length, 2);
  b.asks[1].fail(); // the link was down for that one
  await flush();
  assert.match(b.noteText() || '', /Still connecting/, 'one failure beside a check still out says nothing');
  assert.ok(b.timers.some((t) => t.ms === 1000), 'no retry until the 40 s give-up (the base asked again within 9-11 s)');
  await b.fire(1000);
  assert.equal(b.asks.length, 3, 'the retry goes out beside the hung one');
  assert.equal(b.asks[0].signal.aborted, false, 'never aborting it');
  b.asks[2].fail();
  await flush();
  assert.ok(b.timers.some((t) => t.ms === 2000), 'the next fast step');
  await b.fire(2000);
  b.asks[3].answer();
  await flush();
  assert.equal(b.out.entered, 1);
  assert.equal(b.asks[0].signal.aborted, true, 'the hung one is dropped once one answers');
});

test('#508 review m4: an account switch keeps the account switched to its own watch points', () => {
  const point = JSON.stringify({ position: 1, duration: 9, updated_at: 1 });
  const ls = storageOf([['clearstream:resume:alice:1', point], ['clearstream:resume:bob:2', point], ['other', '1']]);
  const ctx = vm.createContext({ localStorage: ls, encodeURIComponent, Date, JSON });
  vm.runInContext(harness.between('function forgetResumeCheckpoints(', '// The page the person is on'), ctx);
  ctx.forgetResumeCheckpoints('bob'); // alice switches to bob
  assert.deepEqual([...ls.m.keys()].sort(), ['clearstream:resume:bob:2', 'other'], 'the switch erased bob\'s own points');
  ctx.forgetResumeCheckpoints(); // a sign-out
  assert.deepEqual([...ls.m.keys()], ['other']);
  assert.match(harness.between('async function switchAccount(', 'async function addAccount('), /forgetResumeCheckpoints\(name\)/);
});

// ---- day 37 lean team: #508 follow-ups (docs/STREAMING.md "Day 37: reopen audit", follow-ups) ----
test('#508 follow-up a: two checks answering together enter the app once', async () => {
  const b = bootCheck();
  b.ctx.startApp();
  await b.wake('visibilitychange'); // a wake sends a second check beside the first
  assert.equal(b.asks.length, 2);
  b.asks[0].answer(); b.asks[1].answer(); // both answers are in before either await resumes
  await flush();
  assert.equal(b.out.entered, 1, 'enterApp ran once per answer (the dropped check had already answered)');
});

test('#508 follow-up c: a check that failed beside one that answered leaves the next wait at the first step', async () => {
  const b = bootCheck();
  b.ctx.startApp();
  await b.wake('online'); // a second check beside the first, no note shown
  b.asks[1].fail(); // it fails while the first is still out: a fast retry step is taken (no note)
  await flush();
  b.asks[0].answer();
  await flush();
  assert.equal(b.out.entered, 1);
  b.ctx.startApp(); // later (the next wake): no answer at all this time
  await b.fire(8000);
  await b.fire(40000);
  assert.ok(b.timers.some((t) => t.ms === 1000), `the retry waits the first step, not a later one: ${b.timers.map((t) => t.ms)}`);
});

test('#508 follow-up b: a sign-out forgets every watch point, an account named "undefined" too', () => {
  const point = JSON.stringify({ position: 1, duration: 9, updated_at: 1 });
  const ls = storageOf([['clearstream:resume:undefined:1', point], ['clearstream:resume:alice:2', point], ['other', '1']]);
  const ctx = vm.createContext({ localStorage: ls, encodeURIComponent, Date, JSON });
  vm.runInContext(harness.between('function forgetResumeCheckpoints(', '// The page the person is on'), ctx);
  ctx.forgetResumeCheckpoints(); // a sign-out keeps no account's points
  assert.deepEqual([...ls.m.keys()], ['other'], 'a sign-out kept the points of an account named "undefined"');
});

test('#508 follow-up d: signOut runs and calls forgetResumeCheckpoints with no argument, before showAuth', async () => {
  const calls = [];
  const el = () => ({ value: 'x', type: 'text', open: false, setAttribute() {}, replaceChildren() {}, close() {} });
  const ctx = vm.createContext({
    state: { username: 'alice', accounts: [{ username: 'bob' }] }, location: { pathname: '/' }, sessionGeneration: 0,
    history: { replaceState() {} }, $: el, icon: () => ({}), toast: (m) => calls.push(['toast', m]),
    api: async () => ({}), forgetAudioPicks() {}, AbortSignal, // round 9 of #625 (authApi)
    identitySeq: 0, localOp: 0, unshown: null, checking: 0, heard() {}, announceSwitch() {}, ownsPage: () => true, opLost() {}, // #648 r6-r7: identity tickets, notices, the local-op rule
    forgetResumeCheckpoints: (...args) => calls.push(['forget', args.filter((a) => a !== undefined).length]), showAuth: () => calls.push(['showAuth']), // r10 LOW 3: an owed wipe may pass a name to keep; a sign-out passes none
  });
  vm.runInContext(harness.between('function authApi(', '// One controller per rendered page'), ctx); // round 8: sign-out goes through it
  vm.runInContext(harness.between('async function signOut(', '$("#logout-btn")'), ctx);
  assert.equal(await ctx.signOut(), true);
  assert.deepEqual(calls, [['forget', 0], ['showAuth']], 'a sign-out passes no account to keep, then shows sign-in');
  calls.length = 0;
  await ctx.signOut(true); // Sign out of all accounts: the same
  assert.deepEqual(calls, [['forget', 0], ['showAuth']]);
});
