'use strict';
// Auto next episode toast activation when /credits initially returns no verdict (e.g. episode still downloading at t=60 s)
// and later resolves once complete near the end. Synthetic fixtures only (Show A S1 E3 -> S1 E4).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d36_auto_next_credits.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const byClass = (t, name) => t.elements.find((e) => String(e.attrs?.class ?? '').split(/\s+/).includes(name));

async function setup({ duration = 1266.8, nextState = 'ready', remembered = true, creditsReplies = [] } = {}) {
  const opened = [], played = [], creditsCalls = [];
  let nowMs = 1_700_000_000_000;
  const t = harness.player({
    position: 0,
    info: { mode: 'remux', duration },
    nas: harness.fakeNas({ others: [] }),
    context: {
      rightsRemembered: () => remembered,
      epShort: (s, e) => `S${s} E${e}`,
      sheetFor: () => ({ avail: {} }),
      refreshAvailability: async () => {},
      localFor: () => (nextState === 'ready' ? { media: { id: 2 } } : null),
      downloadFor: () => null,
      pressPlay: async (...args) => played.push(args),
      titleUrl: (x) => `/api/entertainment/title/${x.kind}/${x.id}`,
      cachedApi: async () => ({
        kind: 'series', id: 'tt0000001', title: 'Show A',
        episodes: [
          { season: 1, episode: 3, title: 'Episode Three', released: '2020-01-03' },
          { season: 1, episode: 4, title: 'Episode Four', released: '2020-01-10' },
        ],
      }),
    },
  });
  vm.runInContext(harness.between('const UP_NEXT_SECONDS', '// A show\'s episodes on disk in words'), t.ctx);
  vm.runInContext(harness.between('// Season, then episode order', '// An episode row'), t.ctx);
  // Deterministic clock for the 60 s retry throttle.
  const OrigDate = t.ctx.Date;
  t.ctx.Date = class MockDate extends OrigDate {
    constructor(...args) { super(...(args.length ? args : [nowMs])); }
    static now() { return nowMs; }
  };
  const baseApi = t.ctx.api;
  t.ctx.api = (url, opts) => {
    if (url.endsWith('/display')) {
      return Promise.resolve({
        title: 'Show A', subtitle: 'S1 E3 · Episode Three', kind: 'series', title_id: 'tt0000001', season: 1, episode: 3,
        next: nextState === 'ready'
          ? { media_id: 2, season: 1, episode: 4, last: 4, title: 'Show A', subtitle: 'S1 · E4 · Episode Four', episode_title: 'Episode Four' }
          : null,
        next_status: {
          season: 1, episode: 4, title: 'Episode Four', state: nextState,
          media_id: nextState === 'ready' ? 2 : null, progress: nextState === 'ready' ? 1 : null,
          released: '2020-01-10T00:00:00.000Z',
        },
      });
    }
    if (url.endsWith('/credits')) {
      const idx = creditsCalls.length;
      creditsCalls.push({ at: t.video()?.currentTime ?? 0, nowMs });
      const reply = creditsReplies[Math.min(idx, creditsReplies.length - 1)] ?? { start: null };
      return Promise.resolve(reply);
    }
    return baseApi(url, opts);
  };
  const realOpen = t.ctx.openPlayer;
  t.ctx.openPlayer = (...args) => (args[0]?.id === 1 && !opened.length ? realOpen(...args) : void opened.push(args));
  const series = {
    title: {
      kind: 'series', id: 'tt0000001', title: 'Show A',
      episodes: [
        { season: 1, episode: 3, title: 'Episode Three', released: '2020-01-03' },
        { season: 1, episode: 4, title: 'Episode Four', released: '2020-01-10' },
      ],
    },
    season: 1, episode: 3,
  };
  t.ctx.openPlayer({ id: 1, title: 'Show A S01E03', kind: 'video', mtime: 1 }, null, series, {});
  await t.flush(); await t.answer(); await t.plays(0);
  const go = byClass(t, 'upnext-go');
  const fills = [];
  go.style = { setProperty: (name, value) => { if (name === '--fill') fills.push(value); } };
  const at = async (sec, advanceMs = 0) => {
    nowMs += advanceMs;
    t.video().currentTime = sec;
    t.video().emit('timeupdate');
    await t.flush();
  };
  const card = () => ({
    shown: !byClass(t, 'player-upnext').hidden,
    title: byClass(t, 'upnext-title').textContent,
    go: !go.hidden ? t.text(go) : null,
  });
  return { t, opened, played, creditsCalls, fills, at, card };
}

test('downloading episode: /credits retry near the end activates Up next at credits start and autoplays', async () => {
  const { t, opened, creditsCalls, fills, at, card } = await setup({
    duration: 1266.8,
    nextState: 'ready',
    creditsReplies: [
      { start: null }, // t = 65 s: still downloading, no verdict yet
      { start: 1164.8, duration: 1266.8 }, // t = 1000 s: download complete, credits detected
    ],
  });
  // First ask after 1 minute while still downloading: no verdict yet.
  await at(65, 65_000);
  assert.equal(creditsCalls.length, 1);
  assert.equal(card().shown, false);

  // Near the end (end - t < 300 s, > 60 s after first ask): retries /credits and receives detected start.
  await at(1000, 935_000);
  assert.equal(creditsCalls.length, 2, 'retries /credits after an inconclusive downloading response');
  assert.equal(card().shown, false, 'still hidden before credits start');

  // Reaches detected credits start (1164.8 s): toast activates immediately and counts down 15 s to autoplay.
  await at(1165, 165_000);
  assert.equal(card().shown, true, 'Up next toast activates right at credits start');
  assert.equal(card().title, 'S1 E4 · Episode Four');
  await at(1172, 7_000);
  assert.ok(fills.some((f) => parseFloat(f) > 0), 'countdown ring progresses');
  await at(1181, 9_000);
  assert.equal(opened.length, 1, 'auto-advances to S1 E4 after 15 s countdown');
  assert.equal(opened[0][0].id, 2);
  t.ctx.state.player?.destroy();
});

test('missing next episode with rights remembered: retries /credits and auto-triggers Get & play', async () => {
  const { t, played, creditsCalls, at, card } = await setup({
    duration: 1266.8,
    nextState: 'missing',
    remembered: true,
    creditsReplies: [
      { start: null },
      { start: 1164.8, duration: 1266.8 },
    ],
  });
  await at(65, 65_000);
  assert.equal(creditsCalls.length, 1);
  await at(1020, 955_000);
  assert.equal(creditsCalls.length, 2);
  await at(1165, 145_000);
  assert.equal(card().shown, true);
  assert.equal(card().go, 'Get & play S1 E4');
  await at(1181, 16_000);
  assert.equal(played.length, 1, 'auto-triggers Get & play for missing next episode');
  assert.deepEqual({ ...played[0][1] }, { season: 1, episode: 4 });
  t.ctx.state.player?.destroy();
});

test('a cached no-credits verdict (with guess) does not retry /credits', async () => {
  const { t, creditsCalls, at } = await setup({
    duration: 1266.8,
    creditsReplies: [{ start: null, duration: 1266.8, guess: 1188.8 }],
  });
  await at(65, 65_000);
  await at(1000, 935_000);
  await at(1100, 100_000);
  assert.equal(creditsCalls.length, 1, 'a real no-credits verdict with guess is final');
  t.ctx.state.player?.destroy();
});

test('short clip with { start: null, guess: null } stops retrying after 1 ask', async () => {
  const { t, creditsCalls, at } = await setup({
    duration: 140,
    creditsReplies: [{ start: null, duration: 140, guess: null }],
  });
  await at(65, 65_000);
  await at(110, 65_000);
  assert.equal(creditsCalls.length, 1, '"guess" in r marks verdict final even when guess is null');
  t.ctx.state.player?.destroy();
});

test('late-arrival /credits when t > r.start activates Up next immediately and counts down 15 s', async () => {
  const { t, opened, creditsCalls, at, card } = await setup({
    duration: 1266.8,
    nextState: 'ready',
    creditsReplies: [
      { start: null },
      { start: 1164.8, duration: 1266.8 },
    ],
  });
  await at(65, 65_000);
  assert.equal(creditsCalls.length, 1);
  // Retry fires after playback has already passed r.start (t = 1170 > 1164.8).
  await at(1170, 1_105_000);
  assert.equal(creditsCalls.length, 2);
  assert.equal(card().shown, true, 'toast activates immediately on late credits arrival');
  // Countdown runs 15 s from arrival time (1170 -> 1186).
  await at(1180, 10_000);
  assert.equal(opened.length, 0, 'still counting down at +10 s');
  await at(1186, 6_000);
  assert.equal(opened.length, 1, 'auto-advances after 15 s countdown from late arrival');
  t.ctx.state.player?.destroy();
});

test('60 s retry throttle and creditsAsking in-flight dedup prevent request storms', async () => {
  let resolveSlow;
  let calls = 0;
  const { t, at } = await setup({ duration: 1266.8, creditsReplies: [{ start: null }] });
  const prevApi = t.ctx.api;
  t.ctx.api = (url, opts) => {
    if (!url.endsWith('/credits')) return prevApi(url, opts);
    calls++;
    if (calls === 1) return new Promise((resolve) => { resolveSlow = resolve; });
    return Promise.resolve({ start: null });
  };
  // Multiple timeupdates while first /credits is in flight must dedup to 1 request.
  await at(1000, 1_000_000);
  await at(1005, 5_000);
  await at(1010, 5_000);
  assert.equal(calls, 1, 'creditsAsking deduplicates concurrent /credits calls');
  resolveSlow({ start: null });
  await t.flush();
  // Wait 30 s (total 40 s < 60 s throttle): must not retry yet.
  await at(1040, 30_000);
  assert.equal(calls, 1, 'respects 60 s retry throttle');
  // Wait another 25 s (total 65 s >= 60 s after first ask): retries once.
  await at(1065, 25_000);
  assert.equal(calls, 2, 'retries after 60 s throttle elapses');
  // Another 20 s later (< 60 s): does not retry.
  await at(1085, 20_000);
  assert.equal(calls, 2);
  t.ctx.state.player?.destroy();
});
