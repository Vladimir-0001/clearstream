'use strict';
// Day 25 P0, the player team (docs/STREAMING.md "Day 25 P0: WebKit's playhead race"). The real openPlayer in the
// shared harness (tests/player_harness.js), on the virtual clock.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d25_race.cjs
// The lean gate's one WebKit break (merge desk, gate2/p1-webkit): Linux WebKit, hls.js on ManagedMediaSource, the web
// path's config (30 s ahead, backBufferLength 30). After a wedged start (playhead held at 0.47 s over [0, 32]), the
// element's clock ran about 12 s of film a second with no `seeking`: 0.47 → 308 s in 23 s, always at the buffered
// end, with hls.js trimming its back buffer 30 s behind it ([12, 44] at 43.98). The saves sent 204-358 s, and the
// picture then held 7 s over 30 s buffered: "This copy is damaged at 5:58", then "Nothing is arriving from your NAS".
// R1  the race: a fresh load at the last spot that kept time, before a save sends the raced spot; no false word.
// R2  guards: Chrome, a viewer's seek, a faster speed, a page that slept and a short WebKit gap jump are no race.
// R3  a device that races again and again is loaded afresh at most 3 times in a viewing.
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const OFFSET = 50.02; // the session's start (the saved point), as in the gate's run
const FALSE = /damaged|Nothing is arriving|Reconnecting|stopped arriving|picture stopped/i;

// The gate's desktop WebKit (or Chrome): no native HLS, so hls.js; an event session from OFFSET, playing at 0.47 s
// with [0, 32] buffered, its clock keeping time for a few seconds.
async function playing({ apple = true } = {}) {
  const t = harness.player({ position: OFFSET, info: { mode: 'transcode' }, watchdog: true, mediaEvents: true,
    context: apple ? { navigator: { vendor: 'Apple Computer, Inc.', userAgent: 'WebKit test' } } : {} });
  t.Element.prototype.canPlayType = () => ''; // no native HLS: hls.js plays
  t.saves = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && /^\/api\/playback\//.test(url)) t.saves.push({ at: t.now(), ...(opts.json ?? {}) });
    return api(url, opts);
  };
  await t.open(); await t.answer();
  assert.ok(t.client(), 'hls.js');
  const v = t.video();
  Object.assign(v, { readyState: 4, buffered: range(0, 32) });
  v.emit('loadedmetadata'); await t.flush();
  await t.plays(0.47);
  for (let s = 1; s <= 3; s++) { await t.advance(1000, { answer: false }); v.currentTime = 0.47 + s; v.emit('timeupdate'); }
  return { t, v, asked: t.requests.length, good: 3.47 };
}

// The clock runs `rate` s of film a second, at the buffered end, hls.js's back buffer trimmed 30 s behind it; a
// timeupdate every 250 ms, no `seeking`. Stops when the player asks for a new session (or at `to`).
async function race(t, v, from, { rate = 12, to = 308 } = {}) {
  const asked = t.requests.length;
  let at = from;
  while (at < to && t.requests.length === asked) {
    await t.advance(250, { answer: false });
    at = Math.min(to, at + rate / 4);
    Object.assign(v, { currentTime: at, readyState: 2, buffered: range(Math.max(0, Math.floor(at / 2) * 2 - 30), at + 0.04) });
    v.emit('timeupdate'); await t.flush();
  }
  return t.requests.length > asked ? t.requests.at(-1) : null;
}

// Then the picture holds at `at` with 30 s buffered past it, ready 4, not paused (the gate's 33 → 40 s).
async function holds(t, v, at, ms = 10000) {
  Object.assign(v, { currentTime: at, readyState: 4, paused: false, buffered: range(at - 30, at + 30) });
  for (let s = 0; s < ms; s += 1000) await t.advance(1000, { answer: false });
}

test('R1. WebKit: film time racing ahead of the clock loads afresh where it last kept time; no false word, no raced save', async () => {
  const { t, v, asked, good } = await playing();
  const began = t.now();
  const again = await race(t, v, good);
  if (!again) await holds(t, v, 308); // the old rule's path: a held picture over 30 s buffered
  assert.doesNotMatch(t.note(), FALSE, `no false word (said: "${t.note()}")`);
  const raced = t.saves.filter((s) => s.position > OFFSET + good + 1);
  assert.deepEqual(raced, [], `no save past the last spot that kept time (${OFFSET + good} s)`);
  assert.ok(again, 'a fresh load (new session) for the race');
  assert.equal(t.requests.length, asked + 1, 'one new session');
  assert.ok(Math.abs(t.start(again) - (OFFSET + good)) < 0.01, `at the last spot that kept time (asked ${t.start(again)})`);
  assert.ok(t.now() - began <= 1000, `within a second of the race's start (${t.now() - began} ms)`);
  assert.ok(t.saves.some((s) => Math.abs(s.position - (OFFSET + good)) < 0.01), 'that spot saved');
  // The fresh load plays on, its clock keeping time: nothing more is done or said.
  await t.answer();
  const w = t.video();
  Object.assign(w, { readyState: 4, buffered: range(0, 30) });
  w.emit('loadedmetadata'); await t.flush();
  await t.plays(0);
  for (let s = 1; s <= 10; s++) { await t.advance(1000, { answer: false }); w.currentTime = s; w.emit('timeupdate'); }
  assert.equal(t.requests.length, asked + 1, 'no further load');
  assert.doesNotMatch(t.note(), FALSE, `still no false word (said: "${t.note()}")`);
});

test('R2. guards: Chrome, a viewer\'s seek, 2x speed, a page that slept and a 2 s WebKit gap jump are no race', async () => {
  const c = await playing({ apple: false });
  assert.equal(await race(c.t, c.v, c.good, { to: 60 }), null, 'Chrome: unchanged (no race seen there)');
  // A seek of the viewer's (or hls.js's): `seeking` first, and its target is where the clock is kept from.
  const s = await playing();
  Object.assign(s.v, { seeking: true, currentTime: 900 }); s.v.emit('seeking'); s.v.emit('timeupdate'); await s.t.flush();
  Object.assign(s.v, { seeking: false, buffered: range(900, 930) }); s.v.emit('timeupdate'); s.v.emit('seeked'); await s.t.flush();
  for (let n = 1; n <= 4; n++) { await s.t.advance(1000, { answer: false }); s.v.currentTime = 900 + n; s.v.emit('timeupdate'); }
  assert.equal(s.t.requests.length, s.asked, 'a seek is no race');
  // 2x speed: 2 s of film a second.
  const f = await playing();
  f.v.playbackRate = 2;
  for (let n = 1; n <= 20; n++) { await f.t.advance(250, { answer: false }); f.v.currentTime = f.good + n * 0.5; f.v.emit('timeupdate'); }
  assert.equal(f.t.requests.length, f.asked, '2x speed is no race');
  // No timeupdate for 60 s (a page held back, Picture in Picture) while the film played on: film and clock moved together.
  const p = await playing();
  p.v.buffered = range(0, 90);
  for (let n = 1; n <= 60; n++) { await p.t.advance(1000, { answer: false }); p.v.currentTime = p.good + n; }
  p.v.emit('timeupdate'); await p.t.flush();
  assert.equal(p.t.requests.length, p.asked, 'a page that slept is no race');
  // WebKit stepping over a 2 s gap by itself (no `seeking`): under RACE_S.
  const g = await playing();
  await g.t.advance(250, { answer: false });
  g.v.currentTime = g.good + 2.25; g.v.emit('timeupdate');
  for (let n = 1; n <= 8; n++) { await g.t.advance(250, { answer: false }); g.v.currentTime = g.good + 2.25 + n * 0.25; g.v.emit('timeupdate'); }
  assert.equal(g.t.requests.length, g.asked, 'a short gap jump is no race');
  assert.doesNotMatch(g.t.note(), FALSE);
});

test('R3. a device that races after every load is loaded afresh at most 3 times in a viewing', async () => {
  const { t, v, asked, good } = await playing();
  let at = good, loads = 0;
  for (let n = 0; n < 5; n++) {
    const again = await race(t, v, at, { to: at + 60 });
    if (!again) break;
    loads++;
    await t.answer();
    const w = t.video();
    Object.assign(w, { readyState: 4, buffered: range(0, 30) });
    w.emit('loadedmetadata'); await t.flush();
    await t.plays(0);
    for (let s = 1; s <= 2; s++) { await t.advance(1000, { answer: false }); w.currentTime = s; w.emit('timeupdate'); }
    at = 2;
  }
  assert.equal(loads, 3, 'three fresh loads, then left as it is');
  assert.equal(t.requests.length, asked + 3);
});
