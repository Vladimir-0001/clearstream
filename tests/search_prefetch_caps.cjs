// Hover prefetch load limits (docs/LOCAL-INDEX.md "Load limits"). Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');

function setup(api) {
  const calls = [], timers = new Map();
  let next = 0;
  const context = vm.createContext({ URLSearchParams, state: {}, document: { hidden: false }, navigator: {},
    setTimeout: fn => { timers.set(++next, fn); return next; }, clearTimeout: id => timers.delete(id),
    api: path => { calls.push(path); return api(path); } });
  vm.runInContext(source.slice(source.indexOf('const responses ='), source.indexOf('\nasync function api(')), context);
  vm.runInContext(source.slice(source.indexOf('const titleUrl ='), source.indexOf('const GENRES =')), context);
  const dwell = async (title) => {
    const handlers = {};
    context.warmOnIntent({ isConnected: true, addEventListener: (name, fn) => handlers[name] = fn }, title);
    handlers.pointerenter({ type: 'pointerenter', pointerType: 'mouse' });
    const ready = [...timers.values()]; timers.clear(); ready.forEach(fn => fn());
    await new Promise(setImmediate);
  };
  return { context, calls, dwell, releases: () => calls.filter(p => p.includes('/releases/')) };
}
const movie = (n) => ({ kind: 'movie', id: `tt${String(1000000 + n)}` });
const byPath = (path) => ({ kind: 'movie', id: /tt\d+/.exec(path)[0] });

test('sweeping a shelf sends at most 20 release prefetches a minute', async () => {
  const { dwell, releases } = setup(async path => path.includes('/title/') ? byPath(path) : {});
  for (let i = 0; i < 40; i++) await dwell(movie(i));
  assert.equal(releases().length, 20);
  assert.ok(releases().every(p => p.includes('prefetch=true')));
});

test('at most two dwells are warmed at once', async () => {
  const { dwell, calls } = setup(() => new Promise(() => {})); // metadata that never answers
  for (let i = 0; i < 6; i++) await dwell(movie(i));
  assert.equal(calls.length, 2);
});

test('a prefetch the server skipped is retried by a later dwell; a served one is not', async () => {
  let skip = true;
  const { dwell, releases } = setup(async path => path.includes('/title/') ? byPath(path) : (skip ? { prefetch: 'skipped' } : {}));
  await dwell(movie(1)); await dwell(movie(1));
  assert.equal(releases().length, 2);
  skip = false;
  await dwell(movie(1)); await dwell(movie(1));
  assert.equal(releases().length, 3);
});

test('opening the sheet is never capped by hover prefetch', async () => {
  const { context, dwell, releases } = setup(async path => path.includes('/title/') ? byPath(path) : {});
  for (let i = 0; i < 25; i++) await dwell(movie(i));
  await context.warmReleases(movie(99));
  assert.ok(releases().at(-1).endsWith('tt1000099?&wait=0&play=true'));
});
