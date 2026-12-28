'use strict';
// 12-28, q4c (docs/IOS-PLAYBACK.md "12-28: a jump while the line is gone"): Phone's realistic run on the iPhone app
// (8 Mbit/s, 1080p). A jump landed at 20:00 while the player held 20:06–20:36, and the line went for 60 s: the 6 s
// hole stood for the whole minute (the watchdog steps only holes under 5 s), and the wait said three things (2 s,
// 15 s, 35 s). Now, while the line is known gone, the watchdog steps a hole up to LOST_HOLE_S (12 s) and plays what it
// holds; the wait keeps the lost-connection words.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/q4c_lost_hole.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const QUIET = 'Nothing is arriving. Waiting for the connection…';
const ranges = (list) => ({ length: list.length, start: (i) => list[i][0], end: (i) => list[i][1] });

// The iPhone app's greedy path at `at` after a jump, waiting, with `held` buffered ([from, to] pairs). `cut`: the line
// goes (every fetch rejects, the feed's own too, as on the iPhone) right away. The element plays what it holds while
// it isn't paused (250 ms steps). Returns the notes shown and the positions.
async function jumped({ at = 1200, held = [[1206, 1236]], cut = true, seconds = 20 } = {}) {
  const { t, v } = await harness.greedyApp({ position: at, info: { duration: 3600 } });
  const route = t.ctx.fetch;
  t.cut = cut;
  t.hlsAsks = [];
  t.ctx.fetch = (url, opts = {}) => {
    if (t.cut) return Promise.reject(new TypeError('Load failed'));
    return route(url, opts);
  };
  const list = held.map((r) => [...r]);
  v.currentTime = at; v.buffered = ranges(list); v.readyState = 2; v.paused = false; v.emit('waiting');
  if (cut) await t.feed.options.fetcher('/seg', {}).catch(() => {}); // the feed's next fragment: no route
  const notes = [], began = t.now();
  let here = v.currentTime;
  while (t.now() - began < seconds * 1000) {
    if (Math.abs(v.currentTime - here) > 0.001) { here = v.currentTime; v.emit('seeking'); v.emit('seeked'); }
    const reach = list.find(([a, b]) => a <= here + 0.001 && here < b - 0.25)?.[1];
    if (!v.paused && reach !== undefined) { here += 0.25; v.currentTime = here; v.readyState = 4; v.emit('timeupdate'); }
    await t.advance(250, { answer: false });
    const n = t.note();
    if (n && notes.at(-1) !== n) { notes.push(n); if (process.env.Q4C_LOG) console.log((t.now() - began) / 1000, JSON.stringify(n)); }
  }
  return { t, v, notes };
}

test('Q1. the line gone, a 6 s hole after the jump: the watchdog steps it and the film plays what it holds', async () => {
  const { v } = await jumped();
  assert.ok(v.currentTime > 1206, `plays from 20:06 (at ${v.currentTime.toFixed(2)})`);
});

test('Q2. the line up: a 6 s hole still waits for its film (the 5 s rule as before)', async () => {
  const { v } = await jumped({ cut: false, seconds: 8 });
  assert.ok(v.currentTime < 1201, `stays at 20:00 (at ${v.currentTime.toFixed(2)})`);
});

test('Q3. the line gone, a hole of 15 s: not stepped (more than a few seconds of film skipped)', async () => {
  const { v } = await jumped({ held: [[1215, 1245]], seconds: 12 });
  assert.ok(v.currentTime < 1201, `stays at 20:00 (at ${v.currentTime.toFixed(2)})`);
});

test('Q4. the line gone for 60 s: one calm message for the whole wait', async () => {
  const { notes } = await jumped({ held: [[1200, 1210]], seconds: 60 });
  const said = new Set(notes.map((n) => n.split('\n').at(-1)));
  assert.deepEqual([...said].filter((n) => n !== QUIET), [], `only the lost-connection words: ${JSON.stringify([...said])}`);
});

// The iPhone's real cut (Phone's q4c run): the line swallows every request, no error and no answer, until it is back.
// The feed's fragment had started (bytes, then none). Session asks stay open the whole minute. Returns the notes and
// the hls asks (with their signals) made by the page.
async function swallowed({ seconds = 60, after = 20 } = {}) {
  const { t, v } = await harness.greedyApp({ position: 1200, info: { duration: 3600 } });
  const route = t.ctx.fetch, api = t.ctx.api;
  let cut = true;
  const asks = [];
  t.ctx.api = (url, opts = {}) => { if (/\/hls\?/.test(String(url))) asks.push(opts.signal); return api(url, opts); };
  t.ctx.fetch = (url, opts = {}) => (cut ? new Promise(() => {}) : route(url, opts));
  v.currentTime = 1200; v.buffered = ranges([[1200, 1210]]); v.readyState = 2; v.paused = false; v.emit('waiting');
  const first = t.ctx.performance.now();
  for (const loaded of [0, 40000]) t.feed.options.onBytes?.({ i: 201, kind: 'media', first, loaded, size: 825000, done: 0, duration: 6 });
  let here = 1200;
  const notes = [];
  for (let i = 0; i < (seconds + after) * 4; i++) {
    if (i === seconds * 4) cut = false;
    if (here < 1209.75 && !v.paused) { here += 0.25; v.currentTime = here; v.readyState = 4; v.emit('timeupdate'); }
    await t.advance(250, { answer: !cut });
    const n = t.note();
    if (n && notes.at(-1) !== n) notes.push(n);
  }
  return { notes, asks };
}

test('Q5. requests swallowed for 60 s (no error, no answer): one calm message for the whole wait', async () => {
  const { notes } = await swallowed();
  const said = new Set(notes.map((n) => n.split('\n').at(-1)));
  assert.deepEqual([...said], [QUIET], `only the lost-connection words: ${JSON.stringify([...said])}`);
});

test('Q6. requests swallowed, then all answered at once: one hls start on reconnect (a new ask ends the one before)', async () => {
  const { asks } = await swallowed();
  assert.ok(asks.length >= 1, 'the page asks again for its film');
  const live = asks.filter((s) => !s?.aborted).length;
  assert.equal(live, 1, `asks still open when the line came back: ${live} of ${asks.length}`);
});
