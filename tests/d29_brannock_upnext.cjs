'use strict';
// Brannock S1 E1's observed beta /display shape, with synthetic media IDs. Real player/card/handoff.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d29_brannock_upnext.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const harness = require('./player_harness.js');
const byClass = (t, name) => t.elements.find((e) => String(e.attrs?.class ?? '').split(/\s+/).includes(name));
const duration = 3243.563, credits = 3179.563;
const named = {
  title: 'Brannock', subtitle: 'S1 E1 · Welcome to Dunmore', kind: 'series', title_id: 'tt8100010', season: 1, episode: 1,
  next: { media_id: 2, season: 1, episode: 2, last: 2, title: 'Brannock', subtitle: 'S1 · E2 · Second Wind', episode_title: 'Second Wind' },
  next_status: { season: 1, episode: 2, title: 'Second Wind', state: 'ready', media_id: 2, progress: 1, released: '2022-02-04T11:00:00.000Z' },
};
const title = { kind: 'series', id: 'tt8100010', title: 'Brannock', episodes: [
  { season: 1, episode: 1, title: 'Welcome to Dunmore', released: '2022-02-04' },
  { season: 1, episode: 2, title: 'Second Wind', released: '2022-02-04' },
] };

async function episode({ catalog = async () => title, display = named } = {}) {
  const opened = [], played = [];
  const t = harness.player({ info: { duration }, context: {
    titleUrl: (t) => `/api/entertainment/title/${t.kind}/${t.id}`, cachedApi: catalog,
    epShort: (s, e) => `S${s} E${e}`, sheetFor: () => ({ avail: {} }), refreshAvailability: async () => {},
    localFor: () => ({ media: { id: 2 } }), downloadFor: () => null,
    pressPlay: async (...args) => played.push(args),
  } });
  vm.runInContext(harness.between('const UP_NEXT_SECONDS', '// A show\'s episodes on disk in words'), t.ctx);
  vm.runInContext(harness.between('// Season, then episode order', '// An episode row'), t.ctx); // nextEpisodeAfter's sort
  const api = t.ctx.api;
  t.ctx.api = (url, opts) => url.endsWith('/display') ? Promise.resolve(display)
    : url.endsWith('/credits') ? Promise.resolve({ start: credits, duration }) : api(url, opts);
  const realOpen = t.ctx.openPlayer;
  t.ctx.openPlayer = (...args) => args[0].id === 1 ? realOpen(...args) : void opened.push(args);
  await t.open(); await t.answer(); await t.plays(60);
  t.at = async (at) => { t.video().currentTime = at; t.video().emit('timeupdate'); await t.flush(); };
  t.up = () => ({ shown: !byClass(t, 'player-upnext').hidden, title: byClass(t, 'upnext-title').textContent,
    go: !byClass(t, 'upnext-go').hidden });
  return { t, opened, played };
}

for (const [name, catalog] of [
  ['failed', async () => { throw new Error('catalog unavailable'); }],
  ['pending', () => new Promise(() => {})],
  ['empty', async () => ({ ...title, episodes: [] })],
]) test(`Brannock: ready S1 E2 card survives a ${name} catalog lookup and autoplays that file`, async () => {
  const { t, opened, played } = await episode({ catalog });
  assert.equal(t.up().shown, false, 'no card during the episode');
  await t.at(credits); await t.at(credits + 1);
  assert.deepEqual(t.up(), { shown: true, title: 'S1 E2 · Second Wind', go: true });
  await t.at(credits + 17);
  assert.equal(opened.length, 1, 'autoplay opens the server-authorized local successor');
  assert.equal(opened[0][0].id, 2);
  assert.equal(opened[0][3].known.title, 'Brannock');
  assert.equal(played.length, 0, 'no catalog availability/release lookup for that file');
  t.ctx.state.player?.destroy();
});

test('healthy catalog fast-paths ready displayNext.media with series preserved, and falls back to pressPlay without displayNext', async () => {
  const { t, opened, played } = await episode();
  await t.at(credits); await t.at(credits + 17);
  assert.equal(opened.length, 1, 'ready displayNext.media fast-paths openPlayer without refreshAvailability stall');
  assert.equal(opened[0][0].id, 2);
  assert.equal(opened[0][2]?.season, 1);
  assert.equal(opened[0][2]?.episode, 2);
  assert.equal(played.length, 0);
  t.ctx.state.player?.destroy();

  const u = await episode({ display: { ...named, next: null } });
  await u.t.at(credits); await u.t.at(credits + 17);
  assert.equal(u.played.length, 1, 'without displayNext.media, healthy catalog uses pressPlay');
  assert.deepEqual({ ...u.played[0][1] }, { season: 1, episode: 2 });
  u.t.ctx.state.player?.destroy();
});

test('an unavailable immediate episode takes precedence over a later ready file', async () => {
  const { t, opened } = await episode({ catalog: async () => { throw new Error('catalog unavailable'); },
    display: { ...named, next: { ...named.next, media_id: 3, episode: 3, last: 3 },
      next_status: { ...named.next_status, state: 'missing', media_id: null } } });
  await t.at(credits); await t.at(credits + 17);
  assert.deepEqual(t.up(), { shown: true, title: 'S1 E2 isn’t in your library yet', go: false });
  assert.equal(opened.length, 0, 'never skips the unavailable S1 E2 for S1 E3');
  t.ctx.state.player?.destroy();
});

test('where no VPN was ever set up, the missing next episode gets the reason and nothing to press, healthy catalog or not', async () => {
  const missing = (more) => ({ ...named, next: null, next_status: { ...named.next_status, state: 'missing', media_id: null, ...more } });
  const off = { no_vpn: 'Downloads are off until a VPN is set up.' };
  for (const over of [{}, { catalog: async () => { throw new Error('catalog unavailable'); } }]) {
    const { t, opened, played } = await episode({ ...over, display: missing(off) });
    await t.at(credits); await t.at(credits + 17);
    assert.deepEqual(t.up(), { shown: true, title: 'S1 E2 isn’t in your library yet. Downloads are off until a VPN is set up.', go: false });
    assert.deepEqual([opened.length, played.length], [0, 0], 'no countdown into a download the server refuses');
    t.ctx.state.player?.destroy();
  }
  const u = await episode({ display: missing({}) });
  await u.t.at(credits); await u.t.at(credits + 1);
  assert.deepEqual(u.t.up(), { shown: true, title: 'S1 E2 isn’t in your library yet', go: true }, 'with a VPN: as before');
  u.t.ctx.state.player?.destroy();
});
