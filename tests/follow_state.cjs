// How a followed show's episodes read in the episode list. Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const ctx = vm.createContext({});
vm.runInContext(source.slice(source.indexOf('function followState('), source.indexOf('function fmtWhen(')), ctx);

const ep = (episode, released) => ({ season: 1, episode, released });
const data = (extra = {}) => ({
  following: true,
  follow: { wanted_from: '2026-11-10', backfill: false },
  grabs: [],
  new: [],
  ...extra,
});
const read = (e, status, d) => JSON.parse(JSON.stringify(ctx.followState(e, status, d, () => 'at 14:00')));

test('not following: the library status applies', () => {
  assert.equal(ctx.followState(ep(1, '2026-11-12'), 'missing', { following: false }), null);
  assert.equal(ctx.followState(ep(1, '2026-11-12'), 'missing', null), null);
});
test('a missing episode that aired after the follow downloads soon', () =>
  assert.deepEqual(read(ep(3, '2026-11-12T00:00:00.000Z'), 'missing', data()), { status: 'queued', label: 'Downloading soon' }));
test('one that aired on the day of the follow counts too', () =>
  assert.equal(read(ep(3, '2026-11-10'), 'missing', data()).status, 'queued'));
test('one that aired before the follow stays plain missing', () =>
  assert.equal(ctx.followState(ep(1, '2026-11-01'), 'missing', data()), null));
test('after Get missing, back-catalog episodes download too', () =>
  assert.equal(read(ep(1, '2026-11-01'), 'missing', data({ follow: { wanted_from: null, backfill: true } })).status, 'queued'));
test('no copy yet says when it tries again', () =>
  assert.deepEqual(read(ep(3, '2026-11-12'), 'missing', data({ grabs: [{ season: 1, episode: 3, state: 'waiting', next_try: 1 }] })),
    { status: 'waiting', label: 'No copy yet · trying again at 14:00' }));
test('a removed download is not fetched again, and says so', () =>
  assert.match(read(ep(3, '2026-11-12'), 'missing', data({ grabs: [{ season: 1, episode: 3, state: 'removed' }] })).label, /won’t download again/));
test('an unwatched arrival is new; a watched one is plain ready', () => {
  const d = data({ new: [{ season: 1, episode: 2 }] });
  assert.deepEqual(read(ep(2, '2026-11-11'), 'ready', d), { status: 'new', label: 'New' });
  assert.equal(ctx.followState(ep(1, '2026-11-11'), 'ready', d), null);
});
test('an unaired episode downloads when it airs', () =>
  assert.equal(read(ep(9, '2026-12-01'), 'upcoming', data()).label, 'Downloads when it airs'));
test('downloading keeps its live download label', () =>
  assert.equal(ctx.followState(ep(3, '2026-11-12'), 'downloading', data()), null));
