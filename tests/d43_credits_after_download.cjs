'use strict';
// Day 43 (owner P0, docs/CREDITS.md "Day 43: credits that land after a download"): Get & play an episode that is
// still downloading. The first /credits ask is inconclusive ({ start: null }: the server never samples a growing
// file). Before day 43 the web player asked again only in the final 300 s, so credits that start 300–600 s before the
// end (still a usable marker, upNextFrom) were found after they had started, or never offered on time. Now the
// 10 s playback-info refresh that sees the download finish asks again once, at once (an ask in flight is asked again at
// the next render after it returns), never in the final 20 s, and the 60 s retry covers the whole marker window (the
// final 660 s). A true first ask keeps its own rule. Synthetic fixtures only (Show A S1 E3 -> S1 E4).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d43_credits_after_download.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const byClass = (t, name) => t.elements.find((e) => String(e.attrs?.class ?? '').split(/\s+/).includes(name));
// A 50-minute episode whose credits start 400 s before the end: a marker upNextFrom uses (in the last 15 %, up to 600 s).
const DURATION = 3000, CREDITS = 2600;

async function setup({ duration = DURATION, credits = () => Promise.resolve({ start: null }), downloading = true } = {}) {
  const opened = [], creditsCalls = [];
  let nowMs = 1_700_000_000_000, refresh = null, done = false;
  const t = harness.player({
    position: 0,
    info: { mode: 'remux', duration,
      downloading: downloading ? { playable_seconds: duration, speed: 4_000_000, arriving: true } : null },
    nas: harness.fakeNas({ others: [] }),
    // The 10 s playback-info refresh of a download: kept here to be run by hand (refresh()), not on the clock.
    intervals: (fn, ms) => { if (ms === 10000 && fn.toString().includes('playback-info')) refresh = fn; return false; },
    context: {
      rightsRemembered: () => true, epShort: (s, e) => `S${s} E${e}`, sheetFor: () => ({ avail: {} }),
      refreshAvailability: async () => {}, localFor: () => ({ media: { id: 2 } }), downloadFor: () => null,
      pressPlay: async () => {}, titleUrl: (x) => `/api/entertainment/title/${x.kind}/${x.id}`,
      cachedApi: async () => ({ kind: 'series', id: 'tt0000001', title: 'Show A', episodes: [
        { season: 1, episode: 3, title: 'Episode Three', released: '2020-01-03' },
        { season: 1, episode: 4, title: 'Episode Four', released: '2020-01-10' }] }),
    },
  });
  vm.runInContext(harness.between('const UP_NEXT_SECONDS', '// A show\'s episodes on disk in words'), t.ctx);
  vm.runInContext(harness.between('// Season, then episode order', '// An episode row'), t.ctx);
  const OrigDate = t.ctx.Date; // the 60 s retry throttle on a clock of the test's own
  t.ctx.Date = class MockDate extends OrigDate {
    constructor(...args) { super(...(args.length ? args : [nowMs])); }
    static now() { return nowMs; }
  };
  const baseApi = t.ctx.api;
  t.ctx.api = (url, opts) => {
    // The playback-info answer once the download has finished (the player keeps its first answer as `info`).
    if (done && url.split('?')[0].endsWith('/playback-info')) return Promise.resolve({ ...t.info, downloading: null });
    if (url.endsWith('/display')) {
      return Promise.resolve({ title: 'Show A', subtitle: 'S1 E3 · Episode Three', kind: 'series', title_id: 'tt0000001',
        season: 1, episode: 3,
        next: { media_id: 2, season: 1, episode: 4, last: 4, title: 'Show A', subtitle: 'S1 · E4 · Episode Four', episode_title: 'Episode Four' },
        next_status: { season: 1, episode: 4, title: 'Episode Four', state: 'ready', media_id: 2, progress: 1, released: '2020-01-10T00:00:00.000Z' } });
    }
    if (url.endsWith('/credits')) {
      creditsCalls.push({ at: t.video()?.currentTime ?? 0, nowMs });
      return credits(creditsCalls.length);
    }
    return baseApi(url, opts);
  };
  const realOpen = t.ctx.openPlayer;
  t.ctx.openPlayer = (...args) => (args[0]?.id === 1 && !opened.length ? realOpen(...args) : void opened.push(args));
  t.ctx.openPlayer({ id: 1, title: 'Show A S01E03', kind: 'video', mtime: 1 }, null, {
    title: { kind: 'series', id: 'tt0000001', title: 'Show A', episodes: [
      { season: 1, episode: 3, title: 'Episode Three', released: '2020-01-03' },
      { season: 1, episode: 4, title: 'Episode Four', released: '2020-01-10' }] },
    season: 1, episode: 3 }, {});
  await t.flush(); await t.answer(); await t.plays(0);
  const at = async (sec, advanceMs = 0) => {
    nowMs += advanceMs;
    t.video().currentTime = sec;
    t.video().emit('timeupdate');
    await t.flush();
  };
  // The download finishes: the next playback-info refresh answers without `downloading`.
  const finish = async () => { done = true; nowMs += 10_000; await refresh(); await t.flush(); };
  const shown = () => !byClass(t, 'player-upnext').hidden;
  return { t, opened, creditsCalls, at, finish, shown, hasRefresh: () => typeof refresh === 'function' };
}
const found = { start: CREDITS, duration: DURATION };

test('the download finishes after an inconclusive ask: credits are asked again at once and offered on time', async () => {
  const { t, opened, creditsCalls, at, finish, shown, hasRefresh } = await setup({
    credits: (n) => Promise.resolve(n === 1 ? { start: null } : found) });
  assert.ok(hasRefresh(), 'a downloading episode refreshes its playback-info');
  await at(65, 65_000);
  assert.equal(creditsCalls.length, 1, 'first ask after a minute, while still downloading');
  await at(1500, 1_435_000);
  assert.equal(creditsCalls.length, 1, 'nothing asked between the minute mark and the marker window');
  await finish();
  assert.equal(creditsCalls.length, 2, 'asked again as the finish is seen (before day 43: not until 300 s before the end)');
  assert.equal(creditsCalls[1].at, 1500);
  await at(2590, 1_090_000);
  assert.equal(shown(), false, 'no card before the credits: nothing skipped early');
  await at(2600, 10_000);
  assert.equal(shown(), true, 'the Up next card at the credits (400 s before the end)');
  await at(2616, 16_000);
  assert.equal(opened.length, 1, 'moves on after the 15 s countdown, well before the file ends');
  assert.equal(creditsCalls.length, 2, 'a marker is final: no more asks');
  t.ctx.state.player?.destroy();
});

test('the finish lands while an ask is out: once its inconclusive answer is back, the next render asks again', async () => {
  let release;
  const { t, creditsCalls, at, finish, shown } = await setup({
    credits: (n) => (n === 1 ? new Promise((resolve) => { release = resolve; }) : Promise.resolve(found)) });
  await at(65, 65_000);
  await finish();
  await at(70, 5_000);
  assert.equal(creditsCalls.length, 1, 'one ask at a time');
  release({ start: null }); // the server saw it still downloading
  await t.flush();
  assert.equal(creditsCalls.length, 1, 'nothing asked until the player renders again');
  await at(70.25, 250); // the next timeupdate
  assert.equal(creditsCalls.length, 2, 'asked again at the next render after it returns (before: only in the final 300 s)');
  await at(2600, 2_530_000);
  assert.equal(shown(), true);
  assert.equal(creditsCalls.length, 2);
  t.ctx.state.player?.destroy();
});

test('no finish seen (a stale or unknown refresh): the 60 s retry covers the whole marker window', async () => {
  const { t, creditsCalls, at, shown } = await setup({
    downloading: false, credits: (n) => Promise.resolve(n === 1 ? { start: null } : found) });
  await at(65, 65_000);
  await at(2330, 2_265_000);
  assert.equal(creditsCalls.length, 1, '670 s before the end, outside the window: no retry');
  await at(2345, 15_000);
  assert.equal(creditsCalls.length, 2, '655 s before the end: retried (before day 43: only from 300 s)');
  await at(2599, 104_000);
  assert.equal(shown(), false);
  await at(2600, 1_000);
  assert.equal(shown(), true, 'the card at the credits, not 100 s late');
  t.ctx.state.player?.destroy();
});

test('an episode that never finishes: at most one ask a minute in the window, none in the last 20 s', async () => {
  const { t, creditsCalls, at } = await setup();
  await at(65, 65_000);
  for (let s = 2300; s <= DURATION; s += 5) await at(s, 5_000);
  const retries = creditsCalls.slice(1);
  assert.ok(retries.length >= 1 && retries.length <= 11, `bounded: ${retries.length} retries over the last 700 s`);
  for (let i = 1; i < retries.length; i++) assert.ok(retries[i].nowMs - retries[i - 1].nowMs >= 60_000, 'a minute apart');
  assert.ok(retries.every((c) => c.at >= DURATION - 660 && c.at < DURATION - 20), 'only inside the window');
  t.ctx.state.player?.destroy();
});

test('a stale viewer: a closed player neither asks again nor renders after the finish', async () => {
  let release;
  const { t, creditsCalls, at, finish } = await setup({
    credits: (n) => (n === 1 ? new Promise((resolve) => { release = resolve; }) : Promise.resolve(found)) });
  await at(65, 65_000);
  await finish();
  t.ctx.state.player?.destroy();
  release({ start: null });
  await t.flush();
  await at(80, 10_000); // a late timeupdate on the closed player's video
  assert.equal(creditsCalls.length, 1, 'nothing asked for a player that is gone');
});

// Review of #731 (lead, day 43): clearing creditsAskedAt made the finish re-ask look like a first ask, and a first ask
// has no final-20 s rule, so a finish seen with 10 s left asked again.
test('a finish seen in the final 20 s does not ask again', async () => {
  const { t, creditsCalls, at, finish } = await setup();
  await at(65, 65_000);
  await at(2990, 2_925_000);
  assert.equal(creditsCalls.length, 1, 'no retry in the final 20 s');
  await finish();
  await at(2991, 1_000);
  assert.equal(creditsCalls.length, 1, 'a finish with 10 s left asks nothing (before the review fix: asked again)');
  t.ctx.state.player?.destroy();
});

test('a finish seen while an ask is out, whose answer returns in the final 20 s: nothing asked again', async () => {
  let release;
  const { t, creditsCalls, at, finish } = await setup({
    credits: (n) => (n === 1 ? Promise.resolve({ start: null }) : n === 2 ? new Promise((resolve) => { release = resolve; }) : Promise.resolve(found)) });
  await at(65, 65_000);
  await at(2970, 2_905_000); // a retry goes out with 30 s left
  assert.equal(creditsCalls.length, 2);
  await finish();
  await at(2985, 5_000); // its answer comes back late, with 15 s left
  release({ start: null });
  await t.flush();
  await at(2985.25, 250);
  await at(2990, 5_000);
  assert.equal(creditsCalls.length, 2, 'the finish is not asked about inside the final 20 s');
  t.ctx.state.player?.destroy();
});

test('a true first ask keeps its own rule: a finish before the first ask asks nothing early', async () => {
  const { t, creditsCalls, at, finish } = await setup();
  await at(20, 20_000);
  await finish();
  await at(30, 10_000);
  assert.equal(creditsCalls.length, 0, 'never asked: the finish does not start one before the minute mark');
  await at(61, 31_000);
  assert.equal(creditsCalls.length, 1, 'the first ask after a minute, as before');
  t.ctx.state.player?.destroy();
});

test('a 22-minute episode counts the initial request separately from up to eleven timed retries', async () => {
  const duration = 22 * 60;
  const { t, at, creditsCalls } = await setup({ duration });
  await at(61, 61_000);
  assert.equal(creditsCalls.length, 1);
  await at(660, 599_000);
  assert.equal(creditsCalls.length, 1, 'the retry window opens strictly below 660 s remaining');
  for (let sec = 661; sec <= duration; sec++) await at(sec, 1000);
  const retries = creditsCalls.slice(1);
  assert.equal(retries.length, 11);
  for (const [i, call] of retries.entries()) {
    assert.ok(call.nowMs - creditsCalls[i].nowMs >= 60_000);
    assert.ok(call.at < duration - 20);
  }
  t.ctx.state.player?.destroy();
});

for (const left of [20, 21]) {
  test(`download finish with exactly ${left} seconds left respects the retry cutoff`, async () => {
    const { t, at, finish, creditsCalls } = await setup();
    await at(65, 65_000);
    // The seek changes the media position while the minute timer is still running.
    await at(DURATION - left, 1000);
    assert.equal(creditsCalls.length, 1);
    await finish();
    assert.equal(creditsCalls.length, left === 21 ? 2 : 1);
    t.ctx.state.player?.destroy();
  });
}

test('a short episode with a known marker stops asking even after the download finishes', async () => {
  const duration = 480;
  const { t, at, finish, creditsCalls } = await setup({
    duration, credits: () => Promise.resolve({ start: 440, duration }) });
  await at(5, 5000);
  assert.equal(creditsCalls.length, 1, 'short episodes can ask before the first minute');
  await finish();
  await at(200, 195_000);
  assert.equal(creditsCalls.length, 1);
  t.ctx.state.player?.destroy();
});
