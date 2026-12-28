// Day 30, Riptide round 5 (docs/GET-AND-PLAY.md "Day 30: Riptide round 5"): Play's tries. Production 12-03 13:57
// (getplay-ce72ca9, the round-4 re-measure's one dead press): copy 1 had nobody sharing it (dead at 19.6 s), copy 2
// never got its file details (given up at 46 s), copy 3 was a season pack that selected 0 files, and Play stopped at
// its 3 tries while a copy with 49 seeders (one that needs converting) was never tried. pressPlay on a virtual clock,
// as tests/gp_stuck.cjs. Run: node --test tests/d30_riptide_r5.cjs (PLAYNOW_SOURCE=<old app.js> for the "before").
'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { clockLimit } = require('./virtual_clock.js');
const source = fs.readFileSync(process.env.PLAYNOW_SOURCE || 'app/static/app.js', 'utf8');
const block = source.slice(source.indexOf('// ---------- press play ----------'), source.indexOf('\nfunction renderTitle('));
const MB = 1024 * 1024;

// tok-N is the N-th copy in Play's order; its hash is that many letters from "a".
const hashOf = (url) => String.fromCharCode(96 + Number(url.split('-')[1])).repeat(40);
const release = (n, seeders) => ({ title: `Show.S01.1080p.WEB-DL-GRP${n}`, provider: 'catalog_local_index', torrent_url: `tok-${n}`,
  availability: { level: 'good' }, member_label: 'Full HD 1080p', play_rank: n, seeders });
const choices = (seeders) => ({ complete: true, sources: 1, errors: [], choices: seeders.map((s, i) => ({ recommended: i === 0, release: release(i + 1, s), alternates: [] })) });
// Rows as watch.availability sends them (wait: watch.wait_facts; dead: no_peers at 20 s, no_episode from the select).
const row = (digest, { phase = 'preparing', label = 'Getting file details', wait = {}, ...more } = {}) => ({
  hash: digest, name: 'Show (2020)', size: 2048 * MB, phase, label, progress: 0, dlspeed: 0, seeds: 0, stream: null,
  wait: { stage: 'metadata', metadata: false, connected: false, age: 0, dead: null, dead_after: 20, ...wait }, ...more });
const nobody = (d, age) => age < 20 ? row(d, { wait: { age } })
  : row(d, { phase: 'error', label: 'Nobody is sharing this copy right now', wait: { age, dead: 'no_peers' } });
const noDetails = (d, age) => row(d, { wait: { connected: true, age } });
const noEpisode = (d, age) => age < 2 ? row(d, { wait: { connected: true, age } })
  : row(d, { phase: 'error', label: 'This copy doesn’t include this episode', wait: { stage: 'paused', metadata: true, connected: true, age, dead: 'no_episode' } });
const opening = (head, ready) => ({ media: { id: 9, size: 2048 * MB, kind: 'video' }, fraction: head / (2048 * MB), need_bytes: 24 * MB, ready });
const healthy = (d, age) => age < 2 ? row(d, { wait: { connected: true, age } })
  : row(d, { phase: 'downloading', label: 'Downloading', dlspeed: 3 * MB, progress: 0.001, stream: opening((age - 2) * 3 * MB, age >= 10),
    wait: { stage: 'downloading', metadata: true, connected: true, age } });

function setup({ releases, copy }) {
  let clock = 0, limit = Infinity;
  const later = clockLimit();
  const calls = [], played = [], made = [];
  const added = new Map();
  const node = (tag = 'div', props = {}, ...children) => {
    const n = { tag, props, children, hidden: !!props?.hidden, classList: { add() {}, remove() {} },
      replaceChildren(...c) { this.children = c; }, addEventListener() {} };
    let text = children.length === 1 && typeof children[0] === 'string' ? children[0] : '';
    Object.defineProperty(n, 'textContent', { get: () => text, set: (v) => { text = v; } });
    made.push(n);
    return n;
  };
  const dialog = { open: false, showModal() { this.open = true; }, close() { this.open = false; } };
  const nodes = { '#player-dialog': dialog, '#player-title': node(), '#player-sub': node(), '#player-slot': node(), '#player-note': node() };
  const sheet = { key: 'series/tt1', title: { kind: 'movie', id: 'tt1', title: 'Show', episodes: [] }, avail: { local: [], downloads: [] }, tracked: new Set() };
  const steps = [];
  const context = vm.createContext({
    URLSearchParams, URL, console: { warn() {} }, navigator: {}, state: { username: 'ana', admin: false, sheet }, responses: new Map(),
    Date: { now: () => clock }, setTimeout: (fn, ms) => { clock += ms ?? 0; later(fn, clock); return 0; },
    fmtSpeed: (n) => `${Math.round(n / 1024)} KB/s`, releaseUrl: () => '/api/entertainment/releases/movie/tt1?',
    document: { hidden: false, body: { append() {} }, createElement: () => ({ canPlayType: () => '' }) },
    localStorage: { getItem: () => '1', setItem() {} }, toast() {}, presentPlayer: (d) => d.showModal(),
    h: node, icon: () => node(), $: (sel) => nodes[sel] ?? null, stopCardPreview() {}, epShort: () => '',
    greedyWanted: () => false, ensureHls: () => Promise.resolve({}),
    localFor: () => null, downloadFor: () => null,
    openPlayer: (item, opener, series, opts) => { played.push([clock, item?.id, !!opener, !!series, !!opts]); },
    // The real api(path, opts) and refreshAvailability(sheet, { quiet, wait, plan }) signatures
    api: async (path, opts = {}) => {
      calls.push([clock, `${opts.method ?? 'GET'} ${path}${opts.json?.torrent_url ? ` ${opts.json.torrent_url}` : ''}`]);
      if (path.includes('/releases/')) return releases;
      if (path === '/api/torrents/from-result') {
        clock += 100;
        const digest = hashOf(opts.json.torrent_url);
        added.set(digest, clock);
        return { info_hash: digest, joined: false };
      }
      return null;
    },
    refreshAvailability: async (s, { quiet = false, wait = 0, plan = false } = {}) => {
      void quiet, wait, plan;
      if (clock > limit) dialog.open = false; // the viewer closes the player
      clock += 50;
      const age = (d) => Math.round((clock - added.get(d)) / 1000);
      s.avail = { local: [], downloads: [...added.keys()].map((d) => copy(d[0], d, age(d))) };
      const caption = made.find((n) => n.props?.role === 'status');
      if (caption && steps.at(-1) !== caption.textContent) steps.push(caption.textContent);
    },
  });
  vm.runInContext(block, context);
  const play = async (ms = 300000) => {
    limit = ms;
    await context.pressPlay(sheet, null, null);
  };
  const failed = () => {
    const body = nodes['#player-slot'].children[0]?.children.at(-1);
    if (!(body?.children?.[0]?.props?.class === 'prep-caption' && !body.children[0].props.role)) return null;
    // Texts pass (batch 6): the caption is one short line, the reason behind "Details": read both, as a person would.
    const more = body.children.find((k) => k?.props?.class === 'prep-more')?.children?.[1]?.children?.[0];
    return [body.children[0].children[0], more].filter(Boolean).join(' ');
  };
  const adds = () => calls.filter(([, c]) => c.includes('from-result')).map(([at, c]) => [Math.round(at / 1000), c.split(' ').pop()]);
  // The give-up screen's buttons (day 38)
  const buttons = () => (nodes['#player-slot'].children[0]?.children.at(-1)?.children ?? []).filter((n) => n?.tag === 'button').map((n) => n.children[0]);
  return { calls, played, steps, adds, play, failed, buttons, now: () => clock };
}

test('13:57 replayed: a copy nobody shares and a 0-file pack spend no try; after two copies without file details the best shared one is next', async () => {
  // Play's order and seeders as the lookup gave them (getplay-ce72ca9 press 24): 13, 19, 14, 19, 49.
  const t = setup({ releases: choices([13, 19, 14, 19, 49]),
    copy: (letter, d, age) => ({ a: nobody, b: noDetails, c: noEpisode, d: nobody, e: healthy }[letter](d, age)) });
  await t.play();
  // Copy 1 dead at 20 s (no try spent), copy 2 given up at 45 s: two without details, so the best shared of the next
  // three (14, 19, 49 seeders) goes next. Before: tok-3, the 0-file pack, and "No working copy found".
  assert.deepEqual(t.adds().map(([, c]) => c), ['tok-1', 'tok-2', 'tok-5'], JSON.stringify(t.adds()));
  assert.equal(t.played.length, 1, `plays; ended "${t.failed()}"`);
  assert.ok(t.played[0][0] < 90000, `ready at ${t.played[0][0]} ms`);
});

test('a 0-file pack and a copy nobody shares leave Play its three real tries', async () => {
  // Copy 1 lacks the episode (at once), copy 2 has nobody (20 s): neither is a try. Copies 3 and 4 never get their
  // details (each a try, 45 s), copy 5 works. Before: Play stopped after copy 3.
  const t = setup({ releases: choices([30, 30, 30, 30, 30]),
    copy: (letter, d, age) => ({ a: noEpisode, b: nobody, c: noDetails, d: noDetails, e: healthy }[letter](d, age)) });
  await t.play();
  assert.deepEqual(t.adds().map(([, c]) => c), ['tok-1', 'tok-2', 'tok-3', 'tok-4', 'tok-5']);
  assert.equal(t.played.length, 1, `plays; ended "${t.failed()}"`);
  assert.ok(t.steps.includes('Copy 4 didn’t work: its file details hadn’t arrived after 45 s. Trying copy 5 of 5…'), JSON.stringify(t.steps));
});

test('the desk\'s review: a pack without the episode that already has data still spends no try', async () => {
  // A 0-file pack keeps downloading (nothing to turn off), so some of it can arrive before Play reads the answer.
  // Before: copyHasData made it a real try, and Play stopped after copy 3.
  const packWithData = (d, age) => ({ ...noEpisode(d, age), progress: age < 2 ? 0 : 0.002 });
  const t = setup({ releases: choices([30, 30, 30, 30, 30]),
    copy: (letter, d, age) => ({ a: packWithData, b: nobody, c: noDetails, d: noDetails, e: healthy }[letter](d, age)) });
  await t.play();
  assert.deepEqual(t.adds().map(([, c]) => c), ['tok-1', 'tok-2', 'tok-3', 'tok-4', 'tok-5']);
  assert.equal(t.played.length, 1, `plays; ended "${t.failed()}"`);
});

test('the free tries stop at two, and an episode no copy has still says so (round 4\'s words)', async () => {
  const t = setup({ releases: choices([30, 30, 30, 30, 30, 30, 30]), copy: (letter, d, age) => noEpisode(d, age) });
  await t.play();
  assert.equal(t.adds().length, 5, '3 tries + 2 free, never all 7');
  assert.equal(t.failed(), 'No copy has this episode.');
});

test('guard: one copy without details keeps Play\'s order (the best shared comes only after two)', async () => {
  const t = setup({ releases: choices([13, 5, 49]),
    copy: (letter, d, age) => ({ a: nobody, b: healthy, c: healthy }[letter](d, age)) });
  await t.play();
  assert.deepEqual(t.adds().map(([, c]) => c), ['tok-1', 'tok-2'], 'copy 2 in Play\'s order, not the 49-seeder copy 3');
  assert.equal(t.played.length, 1);
});

test('day 38 P0: a copy that stays stopped though the server starts it again ends with why and Try again, never a dead end', async () => {
  // Production 12-09: a stopped copy's wait said "This download is paused" for ever, no reason, no button. The server
  // now starts it again (docs/SELF-HEALING.md "Day 38"); if it still doesn't move, Play gives up as for a stuck copy.
  const stopped = (d, age) => row(d, { phase: 'paused', label: 'Paused', progress: 0.3, wait: { stage: 'paused', metadata: true, connected: true, age } });
  const t = setup({ releases: choices([30]), copy: (letter, d, age) => stopped(d, age) });
  await t.play();
  assert.equal(t.failed(), 'No working copy found. Copy 1: it wouldn’t start. Try again later or choose a different version.',
    `before: the wait went on until the viewer closed it, saying ${JSON.stringify(t.steps)}`);
  assert.ok(t.steps.includes('This download was resting. Starting it again…'), JSON.stringify(t.steps));
  assert.ok(t.now() < 150000, `gave up at ${t.now()} ms`);
  const body = t.buttons();
  assert.ok(body.includes('Try again'), JSON.stringify(body));
});
