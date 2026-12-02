// Play on one episode of a season pack someone downloads whole plays that episode's file, not the one being
// fetched (docs/DOWNLOADS.md "Season packs"). Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { clockLimit } = require('./virtual_clock.js');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const lookups = source.slice(source.indexOf('function localFor('), source.indexOf('// "Resume" / "Stopped at"'));
const block = source.slice(source.indexOf('// ---------- press play ----------'), source.indexOf('\nfunction renderTitle('));

const HASH = 'a'.repeat(40);
const plain = v => JSON.parse(JSON.stringify(v)); // values from the vm context, compared here
const media = id => ({ id, size: 3000, browser_playable: true });
// Season 2 downloading whole: episode 1 done, 2 being fetched (the row's stream), 3 not yet, no episode 4.
const pack = (third = { ready: false }) => ({
  hash: HASH, phase: 'downloading', progress: 0.4, season: 2, seasons: [2], episodes: [],
  stream: {
    ready: true, media: media(2), fraction: 0.5,
    episodes: [
      { season: 2, episode: 1, ready: true, media: media(1), fraction: 1 },
      { season: 2, episode: 2, ready: true, media: media(2), fraction: 0.5 },
      { season: 2, episode: 3, ...third },
    ],
  },
});

function lookup() {
  const context = vm.createContext({});
  vm.runInContext(lookups + block.slice(0, block.indexOf('// One press from any title')), context);
  return context;
}

test('a whole pack row stands for the asked episode with that episode’s stream', () => {
  const { downloadFor } = lookup();
  const avail = { local: [], downloads: [pack()] };
  const first = downloadFor(avail, { season: 2, episode: 1 });
  assert.equal(first.stream.media.id, 1); // finished: plays from disk, not the file being fetched
  assert.deepEqual(plain([first.season, first.seasons, first.episodes, first.hash]), [2, [2], [1], HASH]);
  assert.equal(downloadFor(avail, { season: 2, episode: 2 }).stream.media.id, 2);
  const third = downloadFor(avail, { season: 2, episode: 3 });
  assert.equal(third.stream, null); // downloading, but nothing of it to play yet
  assert.deepEqual(plain(third.episodes), [3]);
  assert.equal(downloadFor(avail, { season: 2, episode: 4 }), null); // not in this pack: not downloading
  assert.equal(downloadFor(avail, { season: 3, episode: 1 }), null);
  assert.equal(avail.downloads[0].episodes.length, 0, 'the answer itself is left as it was');
});

test('rows without a per-episode list match as before', () => {
  const { downloadFor } = lookup();
  const old = { ...pack(), stream: { ready: true, media: media(2) } };
  assert.equal(downloadFor({ local: [], downloads: [old] }, { season: 2, episode: 4 }), old);
  const single = { hash: 'b'.repeat(40), phase: 'downloading', season: 2, seasons: [2], episodes: [3], stream: pack().stream };
  assert.equal(downloadFor({ local: [], downloads: [single] }, { season: 2, episode: 3 }), single);
  assert.equal(downloadFor({ local: [], downloads: [single] }, { season: 2, episode: 1 }), null);
  const film = { hash: 'c'.repeat(40), phase: 'downloading', season: null, seasons: [], episodes: [], stream: null };
  assert.equal(downloadFor({ local: [], downloads: [film] }, null), film);
  // A pack without the episode no longer hides another download that has it.
  const other = { ...single, hash: 'd'.repeat(40), episodes: [4] };
  assert.equal(downloadFor({ local: [], downloads: [pack(), other] }, { season: 2, episode: 4 }), other);
});

function player(availability) {
  const played = [], calls = [];
  let clock = 0;
  const later = clockLimit();
  const node = (tag = 'div', props = {}, ...children) => ({ tag, props, children, textContent: '', classList: { add() {}, remove() {} }, replaceChildren(...c) { this.children = c; } });
  const dialog = { open: false, showModal() { this.open = true; }, close() { this.open = false; } };
  const nodes = { '#player-dialog': dialog, '#player-title': node(), '#player-sub': node(), '#player-slot': node(), '#player-note': node() };
  const title = { kind: 'series', id: 'tt1', title: 'Show', episodes: [{ season: 2, episode: 3, title: 'Three' }] };
  const sheet = { key: 'series/tt1', title, avail: availability(0), tracked: new Set() };
  const state = { username: 'ana', sheet, playerToken: null, player: null };
  let polls = 0;
  const context = vm.createContext({
    state, URLSearchParams, navigator: {}, toast() {}, console: { warn() {} },
    presentPlayer: d => d.showModal(),
    document: { hidden: false, body: { append() {} } },
    Date: { now: () => clock },
    setTimeout: (fn, ms) => { clock += ms; later(fn, clock); return 0; },
    localStorage: { getItem: () => '1', setItem() {} },
    responses: new Map(), releaseUrl: () => '/x?', epShort: (s, e) => `S${s} · E${e}`,
    h: node, icon: () => node(), $: sel => nodes[sel] ?? null, stopCardPreview() {},
    openPlayer: item => { played.push(item.id); },
    refreshAvailability: async s => { s.avail = availability(++polls); },
    api: async (path, opts = {}) => { calls.push(`${opts.method ?? 'GET'} ${path}`); return null; },
  });
  vm.runInContext(lookups + block, context);
  return { context, sheet, played, calls, polls: () => polls };
}

test('Play on an episode of the pack waits for that episode, never playing the file being fetched', async () => {
  // The pack's own stream (episode 2) is ready from the start; episode 3's opening arrives on the third poll.
  const t = player(n => ({ local: [], downloads: [pack(n >= 3 ? { ready: true, media: media(3), fraction: 0.01 } : { ready: false })] }));
  await t.context.pressPlay(t.sheet, { season: 2, episode: 3 }, null);
  assert.deepEqual(t.played, [3]);
  assert.equal(t.polls(), 3);
  assert.ok(!t.calls.some(c => c.includes('/from-result') || c.endsWith('/cancel')), 'someone’s pack: nothing added or cancelled');
});

test('Play on a finished episode of the pack plays it at once', async () => {
  const t = player(() => ({ local: [], downloads: [pack()] }));
  await t.context.pressPlay(t.sheet, { season: 2, episode: 1 }, null);
  assert.deepEqual(t.played, [1]);
  assert.equal(t.polls(), 0);
});
