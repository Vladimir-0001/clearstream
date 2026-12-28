const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
// Day 47 (docs/FRONTEND-PERFORMANCE.md "Day 47: lazy Downloads"): Downloads' rows, removal notes and magnet form are
// downloads.js's (beside the app.js it is given; the code before that change has them in app.js itself).
const DL_PATH = 'app/static/app.js'.replace(/app\.js$/, 'downloads.js');
const DL = fs.existsSync(DL_PATH) ? fs.readFileSync(DL_PATH, 'utf8') : fs.readFileSync('app/static/app.js', 'utf8');
const dlBetween = (from, to) => {
  const at = DL.indexOf(from), end = DL.indexOf(to, at);
  if (at < 0 || end <= at) throw new Error(`downloads.js has ${from} … ${to}`);
  return DL.slice(at, end);
};
// updateDownloads asks downloads.js beside the list (downloadsView): here, the functions already run in the context.
const DL_VIEW = 'var downloadsJs = null; var downloadsView = async () => ({ showRemoved: (l, r) => showRemoved(l, r), '
  + 'renderTorrents: (l, t) => renderTorrents(l, t) });';
function setup() {
  const calls = [], timers = new Map(), listeners = {};
  let next = 0;
  // getAttribute: day 21's showRemoved (PT-71's removed lines) reads what its box last said on every poll.
  const element = { setAttribute() {}, getAttribute: () => null, replaceChildren() {}, querySelector: () => true };
  const document = { hidden: false, addEventListener: (name, fn) => listeners[name] = fn };
  const ctx = vm.createContext({ state: { downloadsTimer: null }, document, AbortController,
    setTimeout: (fn, delay) => { timers.set(++next, { fn, delay }); return next; },
    clearTimeout: id => timers.delete(id), $: () => element, h: () => element, emptyState() {},
    fmtSpeed: String, renderTorrents() {}, report() {},
    api: (_path, options) => new Promise((resolve, reject) => calls.push({ resolve, reject, options })) });
  vm.runInContext(source.slice(source.indexOf('let downloadsActive ='), source.indexOf('const DOWNLOADS_JS')), ctx);
  vm.runInContext(source.slice(source.indexOf('async function loadDownloads('), source.indexOf('// Writes only what changed')), ctx);
  vm.runInContext(dlBetween('// Day 21 (PT-71', '// Rows are keyed by hash'), ctx);
  vm.runInContext(DL_VIEW, ctx);
  const respond = async (index = 0) => {
    calls[index].resolve({ transfer: {}, torrents: [] });
    await new Promise(setImmediate);
  };
  return { ctx, calls, timers, listeners, document, respond };
}
test('slow downloads never overlap; mutation refresh queues one fresh read', async () => {
  const { ctx, calls, timers, respond } = setup();
  ctx.startDownloadsPolling();
  for (let i = 0; i < 10; i++) ctx.loadDownloads(false);
  // Day 23 (U23-3): the one timer while it is asked is its stale check (DOWNLOADS_STALE_MS), never another poll.
  assert.equal(calls.length, 1); assert.deepEqual([...timers.values()].map((t) => t.delay), [6000]);
  await respond();
  assert.equal(timers.size, 1);
  const timer = [...timers.values()][0]; assert.equal(timer.delay, 0);
  timer.fn(); assert.equal(calls.length, 2);
  await respond(1);
  assert.equal([...timers.values()].at(-1).delay, 10000); // nothing downloading: check less often
  [...timers.values()].at(-1).fn();
  calls[2].resolve({ transfer: {}, torrents: [{ progress: 0.5, paused: false }] });
  await new Promise(setImmediate);
  assert.equal([...timers.values()].at(-1).delay, 3000); // something moving: every 3 s
});
test('leaving the view aborts pending reads and rejects stale completions', async () => {
  const { ctx, calls, timers, respond } = setup();
  ctx.startDownloadsPolling(); ctx.stopDownloadsPolling();
  assert.equal(calls[0].options.signal.aborted, true);
  await respond(); assert.equal(timers.size, 0);
  ctx.startDownloadsPolling(); assert.equal(calls.length, 2);
});
test('hidden views stay quiet and resume immediately when visible', async () => {
  const { ctx, calls, listeners, document, respond } = setup();
  document.hidden = true;
  ctx.startDownloadsPolling(); assert.equal(calls.length, 0);
  document.hidden = false; listeners.visibilitychange(); assert.equal(calls.length, 1);
  document.hidden = true; await respond();
  ctx.loadDownloads(false); assert.equal(calls.length, 1);
});
