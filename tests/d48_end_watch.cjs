'use strict';
// Day 48 (docs/IOS-PLAYBACK.md "Day 48: an end the iPhone never announces"): on the iPhone's greedy path
// (ManagedMediaSource) the element reaches the film's end and reads `ended`, but fires neither `ended` nor `pause`
// (phone, 12-26: a 20 s episode at 20.03 s, ended true, paused false, no event). The stall watchdog's tick reads the
// element's own `ended` (endWatch) and ends it the way the element should have, once. The real openPlayer in the
// shared harness (tests/player_harness.js), its stall watchdog running.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d48_end_watch.cjs
// E1  an end with no events: within ~3 s the film is paused, the end card and "Watch again" show, `ended` ran once
//     (before: "Pause" and the last frame for good)
// E2  an end the element announces itself (native HLS, desktop): nothing runs a second time
// E3  standing still just before the end without `ended` (a copy still downloading, #181): nothing happens
// E4  the person's Pause at the very end of such an end: "Watch again" follows, `ended` once
// E5  Watch again, then the next unannounced end: ended again, once more
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const answering = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`,
  start: +/start=([\d.]+)/.exec(r.path)[1], timeline: 'event' });
const endCard = (t) => t.elements.find((e) => e.attrs?.class === 'player-end');
const named = (t, label) => t.elements.filter((e) => e.tag === 'button' && e.getAttribute('aria-label') === label);

// A film playing from 10:00 with the stall watchdog on; every `ended` the element hears is counted.
async function playing() {
  const t = harness.player({ position: 600, info: { mode: 'remux' }, watchdog: true, session: answering });
  await t.open(); await t.answer(); await t.plays(0);
  const v = t.video(), emit = v.emit.bind(v);
  t.ends = 0;
  v.emit = (name, event) => { if (name === 'ended') t.ends++; emit(name, event); };
  return t;
}
// The element reaches the end of this load (the film's end) and says nothing: ended, still "playing".
const silentEnd = (t) => {
  const v = t.video();
  v.currentTime = t.info.duration - t.start(t.requests.at(-1)); // this load's timeline starts at its ask's start
  v.ended = true;
};

test('E1. an end with no `ended` and no `pause`: paused, the end card and Watch again within 3 s, `ended` once', async () => {
  const t = await playing();
  silentEnd(t);
  await t.advance(1000);
  assert.equal(t.ends, 0, 'one look is not enough: the element\'s own `ended` may still be on its way');
  await t.advance(3000);
  const v = t.video();
  assert.equal(v.paused, true, 'before: still "playing" on the last frame');
  assert.equal(t.ends, 1);
  assert.equal(endCard(t).hidden, false, 'before: no end card');
  assert.ok(named(t, 'Watch again').length >= 2, t.buttons().join(' · '));
  await t.advance(10000);
  assert.equal(t.ends, 1, 'once');
});

test('E2. an end the element announces (`ended`, `pause`): nothing runs twice', async () => {
  const t = await playing();
  await t.toEnd();
  assert.equal(t.ends, 1);
  await t.advance(10000);
  assert.equal(t.ends, 1, 'endWatch heard it: no second `ended`');
  assert.ok(named(t, 'Watch again').length >= 2);
});

test('E3. standing still just short of the end, not ended (a copy still downloading): nothing happens', async () => {
  const t = await playing();
  const v = t.video();
  v.currentTime = t.info.duration - t.start(t.requests.at(-1)) - 0.2;
  await t.advance(5000);
  assert.equal(t.ends, 0, 'only the element\'s own `ended` counts, never "close to the end"');
  assert.equal(named(t, 'Watch again').length, 0);
});

test('E4. Pause pressed on an unannounced end: Watch again follows, `ended` once', async () => {
  const t = await playing();
  silentEnd(t);
  const v = t.video();
  v.paused = true; v.emit('pause'); await t.flush(); // the person's Pause on what still looked like a playing film
  assert.equal(named(t, 'Watch again').length, 0, 'not yet: no end heard');
  await t.advance(3000);
  assert.equal(t.ends, 1);
  assert.ok(named(t, 'Watch again').length >= 2, t.buttons().join(' · '));
  await t.advance(10000);
  assert.equal(t.ends, 1);
});

test('E5. Watch again after it, then the next unannounced end: ended once more', async () => {
  const t = await playing();
  silentEnd(t);
  await t.advance(4000);
  assert.equal(t.ends, 1);
  await t.replay();
  await t.answer(); await t.plays(0);
  assert.equal(named(t, 'Watch again').length, 0, 'playing again');
  silentEnd(t);
  const v = t.video();
  v.paused = false;
  await t.advance(4000);
  assert.equal(t.ends, 2, 'the replay\'s end is its own');
  assert.ok(named(t, 'Watch again').length >= 2, t.buttons().join(' · '));
});
