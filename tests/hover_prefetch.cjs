// Request-count assertions for expensive speculative work. Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const movie = { kind: 'movie', id: 'tt1375666' };
function setup(extra = {}) {
  const calls = [], timers = new Map();
  let next = 0;
  const context = vm.createContext({ URLSearchParams, document: { hidden: false }, navigator: {},
    setTimeout: fn => { timers.set(++next, fn); return next; }, clearTimeout: id => timers.delete(id),
    api: async path => { calls.push(path); return path.includes('/title/') ? movie : {}; },
    // Day 24: clearResponses empties accountStores(), app.js's other per-account Maps and Sets.
    state: { follows: new Map(), tracked: new Map(), resumeAcked: new Map() }, savingTitles: new Set(), startedReleases: new Map(), warmedLinks: new Set(),
    removedDismissed: new Set(), warmedPlayback: new Map(), warmStarts: new Map(), playerNames: new Map(), ...extra });
  vm.runInContext(source.slice(source.indexOf('const responses ='), source.indexOf('\nasync function api(')), context);
  vm.runInContext(source.slice(source.indexOf('const titleUrl ='), source.indexOf('const GENRES =')), context);
  return { context, calls, timers, flush: async () => { const ready = [...timers.values()]; timers.clear(); ready.forEach(fn => fn()); await new Promise(setImmediate); } };
}
function card(ctx) {
  const handlers = {};
  ctx.warmOnIntent({ isConnected: true, addEventListener: (name, fn) => handlers[name] = fn }, movie);
  return handlers;
}
test('rendering any number of cards starts zero release searches', async () => {
  const { context, calls, flush } = setup();
  for (let i = 0; i < 100; i++) card(context);
  await flush();
  assert.equal(calls.length, 0);
});
test('brief hover does no work; a dwell asks only the local index, once, and never the public sources', async () => {
  const { context, calls, flush } = setup();
  const handlers = card(context);
  const mouse = { type: 'pointerenter', pointerType: 'mouse' };
  handlers.pointerenter(mouse); handlers.pointerleave();
  await flush(); assert.equal(calls.length, 0);
  handlers.pointerenter(mouse); await flush();
  handlers.focus(); await flush();
  // docs/LOCAL-INDEX.md: metadata, then one prefetch of the NAS's own index (prefetch=true: no public fan-out).
  assert.deepEqual(calls, ['/api/entertainment/title/movie/tt1375666', '/api/entertainment/releases/movie/tt1375666?&wait=0&prefetch=true']);
  assert.ok(calls.filter(path => path.includes('/releases/')).every(path => path.includes('prefetch=true')));
});
test('a finger passing over cards (touch or pen) prefetches nothing; keyboard focus still does', async () => {
  const { context, calls, flush } = setup();
  for (const pointerType of ['touch', 'pen']) {
    card(context).pointerenter({ type: 'pointerenter', pointerType }); await flush();
  }
  assert.equal(calls.length, 0);
  card(context).focus({ type: 'focus' }); await flush();
  assert.equal(calls.filter(path => path.includes('/title/')).length, 1);
});
test('opening the title (not hovering it) is what starts the release lookup', async () => {
  const { context, calls } = setup();
  await context.warmReleases(movie);
  assert.deepEqual(calls, ['/api/entertainment/title/movie/tt1375666', '/api/entertainment/releases/movie/tt1375666?&wait=0&play=true']); // play: skips the server-wide queue
});
test('hidden and data-saving tabs do no speculative work', async () => {
  for (const extra of [{ document: { hidden: true } }, { navigator: { connection: { saveData: true } } }]) {
    const { context, calls, flush } = setup(extra);
    card(context).focus(); await flush(); assert.equal(calls.length, 0);
  }
});
test('logout prevents delayed metadata from chaining a provider search', async () => {
  // Day 41 r4: the rule lives in the real api() (an answer from a passed session never settles), so this drives it
  // with each fetch held by hand; a stand-in api() that answers anyway would test nothing of the app's.
  let resolve;
  const calls = [];
  const { context } = setup({ fetch: path => { calls.push(path); return new Promise(r => resolve = r); },
    takePrefetch: () => null, HOME_WRITES: /^$/, forgetHome() {}, showAuth() {}, console: { warn() {} } });
  vm.runInContext(source.slice(source.indexOf('async function api('), source.indexOf('\n// One controller per rendered page')), context);
  context.warmReleases(movie);
  await new Promise(setImmediate);
  context.clearResponses(); resolve({ status: 200, ok: true, json: async () => movie });
  for (let i = 0; i < 5; i++) await new Promise(setImmediate);
  assert.deepEqual(calls, [`/api/entertainment/title/movie/${movie.id}`], 'the signed-out session searched nothing');
});
test('HLS loads once on demand and retries network failures', async () => {
  const scripts = [];
  const { context } = setup({ window: {}, document: { createElement: () => ({ remove() {} }), head: { append: script => scripts.push(script) } } });
  assert.equal(scripts.length, 0);
  const first = context.ensureHls(), second = context.ensureHls();
  assert.equal(first, second); assert.equal(scripts.length, 1);
  scripts[0].onerror(); await assert.rejects(first);
  const retry = context.ensureHls(); assert.equal(scripts.length, 2);
  context.window.Hls = { isSupported: () => true }; scripts[1].onload();
  assert.equal(await retry, context.window.Hls);
});
