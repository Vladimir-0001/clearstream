'use strict';
// Day 24: adaptive quality, first step (docs/STREAMING.md "Day 24: adaptive quality, first step"). An iPhone on a
// moving mobile connection: much buffering on a 9.4 Mbit/s copy (media 78607, 6 s parts of 7.06 MB) over 2.8-7.6
// Mbit/s. Its first part took 8-21 s, then the film stopped 1.4-14 s about every 6 s until Auto stepped down after 15
// s of stops (docs/IOS-PLAYBACK.md "Day 24: iPhone starts on big films"). Now the start's own bytes decide, before
// the first stop. The real openPlayer in the shared harness (tests/player_harness.js) on the virtual clock. Run:
// LANG=en_US.UTF-8 TZ=UTC node --test tests/d24_adaptive.cjs
// A1  the iPhone app (greedy feed) resumed at 5:00 on 5 Mbit/s: Auto asks for the lower quality (ask-first, a copy) about
//     2 s into the first part, before any stop, at the resume spot; then plays it with no stop, says so once, and
//     never saves a point before 5:00 (promise 5)
// A2  at 10 Mbit/s (1.06x the film, under the 1.1x margin) it steps down too; at 11 and 20 Mbit/s it keeps full quality
// A3  a start the device holds (its first part from the feed's store, buffered) on the same slow link: no step down
// A4  desktop Chrome's hls.js (event HLS, a copy) at 5 Mbit/s: asked before the first frame too
// A6  review fix: a refused start ask (GPU busy), then the refusal's 2 minutes pass: the slow link's stops step Auto down
// U1  once stepped down at the start, the iPhone app steps back up after 3 minutes on a link at 2x the film (before:
//     the greedy feed never stepped up); a link at 1.25x stays on the lower quality (no flip-flop)
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const low = (r) => /[?&]quality=low(&|$)/.test(r.path);
const FILM = { duration: 7200, rates: { auto: null, low: 1170000 } }; // a copy: its lower quality 1.17 Mbit/s
const PART = 7_060_000, LOW_PART = 877_000; // 6 s at 9.4 and at 1.17 Mbit/s

async function vanStart(info = {}) {
  return harness.greedyApp({ position: 300, played: false, info: { ...FILM, ...info } });
}
// hls.js's startPosition, which the harness's stand-in doesn't model: a new load's element (reset to 0 by its load())
// is placed at the resume spot, as hls.js does on the whole-film timeline.
const startsAt = (t, v, spot) => {
  let seen = t.feed;
  return (u) => { if (u.feed !== seen) { seen = u.feed; if (v.currentTime < 1) v.currentTime = spot; } };
};

test('A1. the iPhone app at 5 Mbit/s: Auto asks for the lower quality from the first part\'s bytes, before any stop (before: 11 s for the first part, then a stop every 6 s until 15 s of stops)', async () => {
  const { t, v } = await vanStart();
  const asked = t.requests.length;
  const began = t.now();
  let askedAt = null, framedAtAsk = null;
  const place = startsAt(t, v, 300);
  const run = await harness.greedyLink(t, { kbps: 5000, bytes: PART, lowBytes: LOW_PART, seconds: 60, onTick: (u) => {
    place(u);
    if (askedAt === null && u.requests.slice(asked).some(low)) { askedAt = (u.now() - began) / 1000; framedAtAsk = v.readyState >= 4 && !v.paused; }
  } });
  const ask = t.requests.slice(asked).find(low);
  assert.ok(ask, `asked for the lower quality: ${t.requests.slice(asked).map((r) => r.path)}`);
  assert.match(ask.path, /only_low=true/, 'a copy: asked first, nothing started if refused');
  assert.ok(Math.abs(t.start(ask) - 300) < 0.5, `at the resume spot: ${ask.path}`);
  assert.ok(askedAt <= 4, `within 4 s of the start: ${askedAt} s`);
  assert.equal(framedAtAsk, false, 'before the first frame');
  // stops[0] is the start's own wait (greedyLink counts it from the first tick): the first frame.
  assert.ok(run.stops[0] <= 7, `the first frame at ${run.stops[0]} s (before: 11.4 s for the first part alone)`);
  assert.deepEqual(run.stops.slice(1), [], `no stop after the first frame: ${run.stops}`);
  assert.ok(run.played >= 45, `it plays: ${run.played} s of film in 60 s`);
  const said = [...new Set(run.notes.map((n) => n.note))];
  assert.ok(said.includes('Playing a lower quality because your connection is slow'), `said once it plays: ${JSON.stringify(said)}`);
  assert.ok(!said.some((n) => /Starting takes longer|Waiting for more|Trying again|damaged/.test(n)), JSON.stringify(said));
  assert.ok(!/Switching|Asking/.test(t.note()), `no ask's words left over: ${t.note()}`);
  assert.ok(t.saves.every((s) => s.position >= 299.5), `no point saved before 5:00: ${t.saves.map((s) => s.position)}`);
});

test('A2. 10 Mbit/s for a 9.4 Mbit/s film (1.06x, under the 1.1x margin) steps down at the start too; 11 Mbit/s (1.17x) and 20 Mbit/s keep the film\'s own quality', async () => {
  const tight = await vanStart();
  const asked = tight.t.requests.length;
  // `step: 50`: the link's 250 ms ticks land a tick's bytes after the watchdog's look, so 2 s of bytes read 12 % slow.
  await harness.greedyLink(tight.t, { kbps: 10000, bytes: PART, lowBytes: LOW_PART, seconds: 6, step: 50, until: (u) => u.requests.slice(asked).some(low) });
  assert.ok(tight.t.requests.slice(asked).some(low), 'stepped down at 10 Mbit/s');

  for (const kbps of [11000, 20000]) {
    const fast = await vanStart();
    const before = fast.t.requests.length;
    const run = await harness.greedyLink(fast.t, { kbps, bytes: PART, lowBytes: LOW_PART, seconds: 40, step: 50 });
    assert.ok(!fast.t.requests.slice(before).some(low), `no lower quality at ${kbps} kbit/s: ${fast.t.requests.slice(before).map((r) => r.path)}`);
    assert.ok(run.framed && run.played >= 25, `plays the film's own quality at ${kbps} kbit/s: ${run.played} s`);
  }
});

test('A3. a start the device holds (its first part from the store, buffered; WebKit waits for the next) on 5 Mbit/s: no step down', async () => {
  const { t } = await vanStart();
  t.feed.served = { stored: 1, fetched: 0 };
  const asked = t.requests.length;
  await harness.greedyLink(t, { kbps: 5000, bytes: PART, lowBytes: LOW_PART, seconds: 12, ahead: 6, holdFirst: 1 });
  assert.ok(!t.requests.slice(asked).some(low), `nothing asked: ${t.requests.slice(asked).map((r) => r.path)}`);
});

test('A4. desktop Chrome (hls.js, event HLS, a copy) at 5 Mbit/s: the lower quality is asked before the first frame', async () => {
  const t = harness.player({ watchdog: true, mediaEvents: true, position: 300, limit: 7200,
    info: { mode: 'remux', convertible: true, ...FILM },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: t.start(r), timeline: 'event', quality: low(r) ? 'low' : 'auto' }) });
  await t.open(); await t.answer();
  const asked = t.requests.length;
  const run = await t.slowLink({ kbps: 5000, bytes: PART / 3, seconds: 8, until: (u) => u.requests.slice(asked).some(low) });
  const ask = t.requests.slice(asked).find(low);
  assert.ok(ask && /only_low=true/.test(ask.path), `asked first: ${t.requests.slice(asked).map((r) => r.path)}`);
  assert.ok(run.seconds <= 5, `within 5 s: ${run.seconds} s`);
});

test('A5. every graphics card session in use: the NAS refuses the start\'s ask (nothing started), the copy\'s start plays on, the refusal is said once it plays, and Auto doesn\'t ask again', async () => {
  const BUSY = 'Every graphics card session is in use on another screen. This one keeps the original quality.';
  const t = harness.player({ watchdog: true, mediaEvents: true, position: 300, limit: 7200,
    info: { mode: 'remux', convertible: true, ...FILM },
    nas: harness.fakeNas({ others: [], timeline: 'vod', lowRefused: true, lowCode: 'gpu_busy', lowWords: BUSY }),
    context: { navigator: harness.GREEDY_NAVIGATOR, greedyWanted: () => true,
      greedyFeed: (options) => (t.feed = { name: 'n', stored: 0, options, position() {}, start() {}, destroy() {}, ranges: () => [],
        asking: () => (t.feed.askedAt ? t.now() - t.feed.askedAt : 0) }) } });
  t.ctx.window.ManagedMediaSource = class {};
  await t.open(); await t.answer();
  const v = t.video(), feed = t.feed, asked = t.requests.length;
  v.currentTime = 300;
  const run = await harness.greedyLink(t, { kbps: 5000, bytes: PART, lowBytes: LOW_PART, seconds: 40 });
  const after = t.requests.slice(asked);
  assert.equal(after.length, 1, `one ask: ${after.map((r) => r.path)}`);
  assert.ok(low(after[0]) && /only_low=true/.test(after[0].path), after[0].path);
  assert.equal(t.feed, feed, 'the copy\'s own load plays on (no restart for the refusal)');
  assert.ok(run.framed, 'the copy\'s start plays');
  const said = [...new Set(run.notes.map((n) => n.note))];
  assert.ok(!said.some((n) => /Switching|Playing a lower quality/.test(n)), `nothing claims a lower quality: ${JSON.stringify(said)}`);
  assert.ok(said.some((n) => n.includes(BUSY)), `the NAS's words, once: ${JSON.stringify(said)}`);
});

test('A6. review fix: a refused start ask doesn\'t hold Auto for the film: once the refusal\'s 2 minutes are past, the slow link\'s stops step it down (before: never again, a stop every 6 s to the end)', async () => {
  const BUSY = 'Every graphics card session is in use on another screen. This one keeps the original quality.';
  const t = harness.player({ watchdog: true, mediaEvents: true, position: 300, limit: 7200,
    info: { mode: 'remux', convertible: true, ...FILM },
    nas: harness.fakeNas({ others: [], timeline: 'vod', lowRefused: true, lowCode: 'gpu_busy', lowWords: BUSY }),
    context: { navigator: harness.GREEDY_NAVIGATOR, greedyWanted: () => true,
      greedyFeed: (options) => (t.feed = { name: 'n', stored: 0, options, position() {}, start() {}, destroy() {}, ranges: () => [],
        asking: () => (t.feed.askedAt ? t.now() - t.feed.askedAt : 0) }) } });
  t.ctx.window.ManagedMediaSource = class {};
  await t.open(); await t.answer();
  t.video().currentTime = 300;
  const asks = [], began = t.now();
  let seen = t.requests.length;
  await harness.greedyLink(t, { kbps: 5000, bytes: PART, seconds: 240, onTick: (u) => {
    for (const r of u.requests.slice(seen)) if (low(r)) asks.push({ s: (u.now() - began) / 1000, at: u.start(r) });
    seen = u.requests.length;
  } });
  assert.ok(asks.length >= 2, `the start's ask, then Auto's step down: ${JSON.stringify(asks)}`);
  assert.ok(asks[0].s <= 5 && Math.abs(asks[0].at - 300) < 0.5, `the start's: ${JSON.stringify(asks[0])}`);
  assert.ok(asks[1].s >= asks[0].s + 120, `not while the refusal holds (2 minutes): ${JSON.stringify(asks)}`);
  assert.ok(asks[1].at > 300, `at the spot the film reached: ${JSON.stringify(asks[1])}`);
});

test('U1. after a start step down the iPhone app steps back up once the link holds 2x the film for 3 minutes; at 1.25x it stays lower', async () => {
  // `step: 50`: the link's 250 ms ticks read a 0.88 MB part at 19 Mbit/s as 14.0 (two ticks), under the 1.5x of 14.1.
  for (const [kbps, up] of [[19000, true], [12500, false]]) {
    const { t, v } = await vanStart();
    await harness.greedyLink(t, { kbps: 5000, bytes: PART, lowBytes: LOW_PART, seconds: 15, onTick: startsAt(t, v, 300) });
    assert.ok(low(t.requests.at(-1)), 'stepped down at the start');
    const asked = t.requests.length;
    const run = await harness.greedyLink(t, { kbps, bytes: PART, lowBytes: LOW_PART, seconds: 240, step: 50, until: (u) => u.requests.length > asked });
    const again = t.requests.slice(asked);
    if (up) {
      assert.ok(again.length === 1 && !low(again[0]), `back to the film's own quality: ${again.map((r) => r.path)}`);
      assert.ok(run.seconds >= 165, `only after 3 minutes at the lower quality (about 9 s of them in the first run): ${run.seconds} s`);
    } else assert.deepEqual(again.map((r) => r.path), [], `a 1.25x link stays lower: ${again.map((r) => r.path)}`);
  }
});
