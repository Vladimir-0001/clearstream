'use strict';
// Day 32 round 2 (docs/UI.md "Day 32: New episodes, one card per show"): Home's New episodes row reads
// /api/follows/new?group=show through cachedApi, and a play-then-return inside HOME_TTL (60 s) listed the show in both
// rows because forgetHome() (every HOME_WRITES call: the player's saved position, a follow) never dropped that key.
// These run app.js's own HOME_READS / HOME_WRITES / forgetHome and read the two places that must use them.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d32_new_episodes_cache.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const slice = (from, to) => {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start, `${from} … ${to}`);
  return source.slice(start, end);
};
const home = () => {
  const ctx = vm.createContext({ responses: new Map(), pending: new Map(), writeEpoch: 0 });
  vm.runInContext(slice('const HOME_READS =', 'async function api('), ctx);
  return ctx;
};

test('every path the New episodes row reads through the cache is one forgetHome drops', () => {
  const ctx = home();
  const read = slice('async function loadNewEpisodes', 'function forgetNewEpisodes').match(/cachedApi\("([^"]+)"/g).map((m) => m.slice(11, -1));
  assert.deepEqual(read, ['/api/follows/new?group=show']);
  for (const path of read) {
    ctx.responses.set(path, { at: 1, value: [] });
    ctx.pending.set(path, Promise.resolve([]));
  }
  vm.runInContext('forgetHome()', ctx);
  for (const path of read) assert.ok(!ctx.responses.has(path) && !ctx.pending.has(path), `before: ${path} stayed cached`);
});

test('a played episode\'s save and a follow change both reach forgetHome', () => {
  const ctx = home();
  for (const write of ['/api/playback/103', '/api/follows/tt0000100', '/api/playback/103/restore']) {
    assert.ok(vm.runInContext(`HOME_WRITES.test(${JSON.stringify(write)})`, ctx), write);
  }
});

test('the player closing redraws New episodes beside Continue watching', () => {
  assert.match(source, /if \(state\.view === "home"\) \{ loadContinue\(\); loadNewEpisodes\(\); \}/);
});

test('HOME_READS lists only paths something reads through cachedApi (day 33: the plain /api/follows/new was dead)', () => {
  // Settings reads the plain path through api(), which keeps nothing, so forgetHome() had nothing to drop for it.
  const listed = vm.runInContext('HOME_READS', home());
  assert.ok(listed.length >= 4);
  for (const path of listed) {
    assert.ok(source.includes(`cachedApi("${path}"`), `${path} is in HOME_READS but nothing reads it through cachedApi`);
  }
});
