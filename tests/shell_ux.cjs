// Sign-in messages, My List toasts and the toast host's placement. Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const slice = (from, to) => source.slice(source.indexOf(from), source.indexOf(to));

test('sign-in errors: the rate limit names its wait; other errors pass through', () => {
  const ctx = vm.createContext({});
  vm.runInContext(slice('function authMessage(', 'function authProblem('), ctx);
  assert.equal(ctx.authMessage({ status: 429, retryAfter: 42, message: 'Too many requests, slow down.' }),
    'Too many attempts. Try again in 42 seconds.');
  assert.equal(ctx.authMessage({ status: 429, retryAfter: 1 }), 'Too many attempts. Try again in 1 second.');
  // Wrong passwords for one account wait up to 15 minutes: named in minutes, not "873 seconds".
  assert.equal(ctx.authMessage({ status: 429, retryAfter: 873 }), 'Too many attempts. Try again in 15 minutes.');
  assert.equal(ctx.authMessage({ status: 429, retryAfter: null }), 'Too many attempts. Wait a moment and try again.');
  assert.equal(ctx.authMessage({ status: 401, message: 'Invalid username or password' }), 'Invalid username or password');
});

test('sign-in and setup forms name the first problem inline', () => {
  const fields = {};
  const ctx = vm.createContext({ $: (id) => fields[id] });
  vm.runInContext(slice('function authProblem(', 'async function authenticate('), ctx);
  const fill = (values) => Object.entries(values).forEach(([id, value]) => (fields[id] = { id, value }));
  fill({ '#login-user': '  ', '#login-pass': '' });
  const [input, message] = ctx.authProblem(false);
  assert.equal(input.id, '#login-user');
  assert.equal(message, 'Enter your username.');
  fill({ '#login-user': 'admin' });
  assert.equal(ctx.authProblem(false)[1], 'Enter your password.');
  fill({ '#login-pass': 'secret' });
  assert.equal(ctx.authProblem(false), null);
  fill({ '#setup-token': 'tok', '#setup-pass': 'short', '#setup-pass2': 'short' });
  assert.match(ctx.authProblem(true)[1], /12 characters/);
  fill({ '#setup-pass': 'long-enough-password', '#setup-pass2': 'different-password!' });
  assert.equal(ctx.authProblem(true)[0].id, '#setup-pass2');
  fill({ '#setup-pass2': 'long-enough-password' });
  assert.equal(ctx.authProblem(true), null);
});

function myList(respond) {
  const toasts = [], requests = [], states = [];
  const ctx = vm.createContext({
    state: { saved: new Map(), view: 'home' },
    responses: new Map(),
    savedKey: (t) => `${t.kind}:${t.id}`, sessionGeneration: 0, // day 32 r3: an edit belongs to its account
    asAccount: () => () => true, // day 32 r4: the account that started an edit (app.js asAccount)
    $$: () => [{ dataset: { watch: 'movie:tt1' } }],
    setWatchState: (_, saved) => states.push(saved),
    renderWatchlist: () => {},
    toast: (message, kind = 'info', action = null) => toasts.push({ message, kind, action: action?.label ?? null }),
    api: (path, { method }) => { requests.push(method); return respond(method); },
  });
  vm.runInContext(slice('const savingTitles =', '// ---------- following shows'), ctx);
  return { ctx, toasts, requests, states, title: { kind: 'movie', id: 'tt1', title: 'Arrival' } };
}

test('My List confirms only after the server accepts the change', async () => {
  let finish;
  const { ctx, toasts, states, title } = myList(() => new Promise((resolve) => (finish = resolve)));
  const pending = ctx.toggleSaved(title);
  assert.deepEqual(states, [true], 'the button flips at once');
  assert.equal(toasts.length, 0, 'no success toast before the server answers');
  finish(null);
  await pending;
  assert.deepEqual(toasts, [{ message: 'Added “Arrival” to My List.', kind: 'info', action: null }]);
  assert.ok(ctx.state.saved.has('movie:tt1'));
});

test('a rejected change rolls back with an error, and a lapsed session stays quiet', async () => {
  const failing = myList(() => Promise.reject(Object.assign(new Error('Request failed (500)'), { status: 500 })));
  await failing.ctx.toggleSaved(failing.title);
  assert.deepEqual(failing.states, [true, false]);
  assert.equal(failing.ctx.state.saved.size, 0);
  assert.deepEqual(failing.toasts.map((t) => t.kind), ['error']);
  const expired = myList(() => Promise.reject(Object.assign(new Error('Not authenticated'), { status: 401 })));
  await expired.ctx.toggleSaved(expired.title);
  assert.deepEqual(expired.states, [true, false]);
  assert.equal(expired.toasts.length, 0, 'the sign-in screen already explains a 401');
});

test('a second press during the request is ignored; removal offers Undo', async () => {
  let finish;
  const { ctx, toasts, requests, title } = myList(() => new Promise((resolve) => (finish = resolve)));
  ctx.state.saved.set('movie:tt1', title);
  const pending = ctx.toggleSaved(title);
  await ctx.toggleSaved(title);
  finish(null);
  await pending;
  assert.deepEqual(requests, ['DELETE']);
  assert.deepEqual(toasts, [{ message: 'Removed “Arrival” from My List.', kind: 'info', action: 'Undo' }]);
});

test('the toast host follows the topmost open modal dialog and re-enters the top layer', () => {
  const calls = [];
  const node = (name) => ({ name, isConnected: true, open: true, append(child) { child.parentElement = this; calls.push(`into ${name}`); } });
  const body = node('body');
  const host = {
    parentElement: body, childElementCount: 1, shown: false,
    showPopover() { this.shown = true; calls.push('show'); },
    hidePopover() { this.shown = false; calls.push('hide'); },
    matches() { return this.shown; },
  };
  const ctx = vm.createContext({ $: () => host, document: { body } });
  vm.runInContext(`${slice('const openModals =', 'new MutationObserver(')}
this.openModals = openModals;`, ctx);
  ctx.placeToasts();
  // Day 35 P0 (docs/UI.md "Day 35: the dock survives toasts"): on a page the host is never an open popover; the iPhone
  // app hid its dock for one.
  assert.deepEqual(calls.splice(0), [], 'on a page: a plain layer, no popover');
  const sheet = node('sheet'), confirm = node('confirm');
  ctx.openModals.push(sheet, confirm);
  ctx.placeToasts();
  assert.deepEqual(calls.splice(0), ['into confirm', 'show'], 'above the newest dialog, inside it so it is not inert');
  confirm.open = false;
  ctx.placeToasts();
  assert.deepEqual(calls.splice(0), ['hide', 'into sheet', 'show']);
  sheet.open = false;
  ctx.placeToasts();
  assert.deepEqual(calls.splice(0), ['hide', 'into body'], 'back on the page with a toast up: closed as a popover, shown as a layer');
  assert.equal(host.shown, false);
});
