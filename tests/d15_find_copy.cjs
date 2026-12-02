// Day 15 owner P0 (a screen recording): Library health's "Find another copy" opened a blank title sheet. It opens
// openTitle({ kind, id, title }), and renderTitle read `title.directors.length` on that preview, which threw before
// the sheet drew anything (the page logged "Cannot read properties of undefined (reading 'length')", no request went
// out). renderTitle now gives a preview's missing lists their empty defaults; this keeps every list it uses unguarded
// in that set. Measured in a sandbox (docs/IOS-PLAYBACK.md "Day 15 hotfix: Find another copy"): release image 6124ead, 0
// children and that error; with the fix, the sheet drew its heading and no error.
// Run: node --test tests/d15_find_copy.cjs (LANG=en_US.UTF-8 TZ=UTC, as CI).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync('app/static/app.js', 'utf8');
const start = source.indexOf('function renderTitle(');
const end = source.indexOf('\nfunction ', start + 1);
const body = source.slice(start, end);

test('every list renderTitle uses without a guard has an empty default for a bare preview', () => {
  const defaults = body.match(/title = \{ (.*?)\.\.\.title \};/);
  assert.ok(defaults, 'renderTitle starts by giving a preview its lists');
  const defaulted = new Set([...defaults[1].matchAll(/(\w+): \[\]/g)].map((m) => m[1]));
  const used = new Set([...body.matchAll(/\btitle\.(\w+)\.(?:length|join|find|map|filter|some|forEach)\b/g)].map((m) => m[1]));
  const missing = [...used].filter((name) => !defaulted.has(name));
  assert.deepEqual(missing, [], `lists used unguarded with no default: ${missing.join(', ')}`);
});

test('the defaults keep a full answer\'s lists and replace a wrong type', () => {
  const lines = body.split('\n').filter((l) => /title = \{ |for \(const key of \["directors"/.test(l)).join('\n');
  const ctx = vm.createContext({});
  vm.runInContext(`function fill(title) {\n${lines}\nreturn title; }`, ctx);
  assert.deepEqual(JSON.parse(JSON.stringify(ctx.fill({ kind: 'movie', id: 'tt1', title: 'Quiet Lodger' }))),
    { directors: [], cast: [], genres: [], episodes: [], kind: 'movie', id: 'tt1', title: 'Quiet Lodger' });
  const full = ctx.fill({ directors: ['A'], cast: ['B'], genres: ['C'], episodes: [{ season: 1, episode: 1 }] });
  assert.deepEqual([...full.directors], ['A']);
  assert.deepEqual(JSON.parse(JSON.stringify(full.episodes)), [{ season: 1, episode: 1 }]);
  assert.deepEqual([...ctx.fill({ cast: null }).cast], []);
});
