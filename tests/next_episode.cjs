// Which episode a show's Play button offers. Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const ctx = vm.createContext({});
vm.runInContext(source.slice(source.indexOf('const RESUME_FROM = '), source.indexOf('\n', source.indexOf('const RESUME_FROM = '))), ctx); // #309
vm.runInContext(source.slice(source.indexOf('function isResumable('), source.indexOf('function playButton(')), ctx);
vm.runInContext(source.slice(source.indexOf('function primaryTarget('), source.indexOf('function tag(')), ctx);
const show = { kind: 'series', episodes: [1, 2, 3].map(e => ({ season: 1, episode: e, released: '2018-03-25' }))
  .concat([{ season: 2, episode: 1, released: '2019-03-31' }, { season: 2, episode: 2, released: '2999-01-01' }]) };
const ep = (s, e, position, duration = 1800) => ({ season: s, episodes: [e], position, duration });
const pick = local => JSON.parse(JSON.stringify(ctx.primaryTarget(show, { local })));

test('nothing watched: the first episode', () => assert.deepEqual(pick([]), { season: 1, episode: 1 }));
test('an episode in progress: resume it', () => assert.deepEqual(pick([ep(1, 1, 1800), ep(1, 2, 300)]), { season: 1, episode: 2 }));
test('finished S1E1: offer S1E2', () => assert.deepEqual(pick([ep(1, 1, 1795)]), { season: 1, episode: 2 }));
test('finished a season: the next season', () => assert.deepEqual(pick([ep(1, 3, 1790)]), { season: 2, episode: 1 }));
test('the next one has not aired: back to the start', () => assert.deepEqual(pick([ep(2, 1, 1799)]), { season: 1, episode: 1 }));

// The player's Next Episode / autoplay target.
vm.runInContext(source.slice(source.indexOf('function nextEpisodeAfter('), source.indexOf('function tag(')), ctx);
const next = (title, s, e) => JSON.parse(JSON.stringify(ctx.nextEpisodeAfter(title, s, e) ?? null));
const aired = { episodes: [
  { season: 0, episode: 1, released: '2018-01-01' },
  { season: 1, episode: 1, released: '2018-03-25' }, { season: 1, episode: 2, released: '2018-04-01' },
  { season: 2, episode: 1, released: '2019-03-31' }, { season: 2, episode: 2, released: null },
  { season: 2, episode: 3, released: '2999-01-01' },
] };
test('player next: the following episode in the season', () => assert.equal(next(aired, 1, 1).episode, 2));
test('player next: the first episode of the next season', () => assert.deepEqual([next(aired, 1, 2).season, next(aired, 1, 2).episode], [2, 1]));
test('player next: a special has no next episode', () => assert.equal(next(aired, 0, 1), null));
test('player next: an episode without an air date is not offered', () => assert.equal(next(aired, 2, 1), null));
test('player next: an unaired episode is not offered', () => assert.equal(next({ episodes: aired.episodes.filter(e => e.released) }, 2, 1), null));
test('player next: the last episode has none', () => assert.equal(next(aired, 2, 3), null));

// The end card: where the credits start when the server found them, else the last 20 s.
const card = (end, at) => JSON.parse(JSON.stringify(ctx.upNextFrom(end, at)));
test('end card: at the credits when they were found', () => assert.deepEqual(card(1800, 1725), { at: 1725, credits: true }));
test('end card: without credits, the last 20 seconds', () => assert.deepEqual(card(1800, null), { at: 1780, credits: false }));
test('end card: credits too close to the end or implausibly long are not used', () => {
  assert.equal(card(1800, 1795).credits, false);
  assert.equal(card(1800, 1000).credits, false);
});
test('end card: none for a short clip', () => assert.equal(ctx.upNextFrom(100, 80), null));
// Day 24: no credits found, the server's guess (78 s before the end) places the card; it never counts down (credits: false).
const guessed = (end, at, guess) => JSON.parse(JSON.stringify(ctx.upNextFrom(end, at, guess)));
test('end card: without credits, at the server\'s guess', () => assert.deepEqual(guessed(1800, null, 1722), { at: 1722, credits: false }));
test('end card: found credits win over the guess', () => assert.deepEqual(guessed(1800, 1733, 1722), { at: 1733, credits: true }));
test('end card: a guess after the last 20 s or before the 85 % floor is not used', () => {
  assert.deepEqual(guessed(1800, null, 1790), { at: 1780, credits: false });
  assert.deepEqual(guessed(400, null, 322), { at: 380, credits: false });
});

test('a tap on the Up next card or the Resumed notice does not bring the controls back', () => {
  // Showing the controls moved the card up out from under the finger: the first tap on Play now missed.
  const c = vm.createContext({});
  vm.runInContext(source.slice(source.indexOf('// The player\'s cards that move'), source.indexOf('// Catalog names already looked up')), c);
  const inside = (sel) => ({ closest: (q) => (q.split(', ').includes(sel) ? {} : null) });
  assert.equal(c.onSteadyCard(inside('.player-upnext')), true);
  assert.equal(c.onSteadyCard(inside('.player-resumed')), true);
  assert.equal(c.onSteadyCard(inside('.player-stage')), false, 'the picture still shows the controls');
  assert.equal(c.onSteadyCard(undefined), false);
});
