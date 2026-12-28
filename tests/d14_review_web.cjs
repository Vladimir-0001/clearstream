'use strict';
// Day 14 review fixes: web (docs/IOS-PLAYBACK.md "Day 14 review fixes: web"). The real openPlayer in the shared
// harness, on the shared fake NAS (tests/player_harness.js `fakeNas`).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d14_review_web.cjs
// W1  an ended playlist (#EXT-X-ENDLIST: hls.js asks for it no more) has no heartbeat: a next fragment whose first byte
//     takes over 2.5 s (a NAS disk hiccup) doesn't say the connection is lost (linkQuiet); a live one still does
// W2  a Pause from the native fullscreen controls (only the element's own `pause`) during a re-attach after a background
//     return holds the load again paused; the reset's own `pause` doesn't count (reattach)
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const WAITING = 'Nothing is arriving. Waiting for the connection…';

// ---------- W1: an ended playlist has no heartbeat

// A converted film (event HLS, desktop hls.js) playing at 10:10 on the fake NAS, with the stall watchdog; its last
// playlist answer `live` (still written) or not (#EXT-X-ENDLIST). Then the picture plays out what it has and waits at
// 10.5 for the next fragment, whose answer's headers come after `headersMs`.
async function hiccup({ live, headersMs = 4000 }) {
  const nas = harness.fakeNas({ others: [] });
  const t = harness.player({ position: 600, info: { mode: 'transcode' }, watchdog: true, mediaEvents: true, nas });
  t.Hls.Events.LEVEL_LOADED = 'hlsLevelLoaded'; // hls.js's playlist answers (the real one has it; the fake leaves it out)
  await t.open(); await t.answer();
  const v = t.video();
  Object.assign(v, { readyState: 4, seeking: false, buffered: { length: 1, start: () => 0, end: () => 12 } });
  t.client().fire('hlsLevelLoaded', { details: { live, edge: 20, fragments: [] } });
  await t.fragLoaded(0, 6); await t.fragLoaded(6, 6);
  await t.plays(10);
  await t.waits(10.5);
  const frag = t.fragment({ start: 12, duration: 6, headersMs, kbps: 80_000 });
  const seen = [];
  for (let s = 1; s <= 4; s++) { await t.advance(1000, { answer: false }); seen.push(t.note()); }
  return { t, v, frag, seen };
}

test('W1. an ended playlist, the next fragment\'s first byte 4 s late: no "nothing is arriving" (before: at ~3 s)', async () => {
  const { seen, frag } = await hiccup({ live: false });
  assert.ok(!seen.includes(WAITING), `the connection is fine: ${JSON.stringify(seen)}`);
  assert.equal(frag.attempts, 1, 'one ask, answered late: no timeout, no error');
});

// Day 16, player 2 (U16-6): which words, the player's /healthz probe says; the fake NAS answers it: the NAS's.
test('W1. guard: a live playlist that stopped answering, the same fragment: the words still come (day 14, player 2)', async () => {
  const { seen } = await hiccup({ live: true });
  assert.ok(seen.slice(0, 3).includes('Your library is slow to answer. Still loading…'), `within 3 s: ${JSON.stringify(seen)}`);
});

// ---------- W2: the native fullscreen Pause during a re-attach

// Back from the background with a decode error (tests/d14_player2.cjs P1's iPhone app: greedy hls.js on native VOD):
// hls.js re-attaches on the same session, plays, and loads again if nothing shows within 4 s (reattach). `reset`: what
// the element does during hls.js's detach and attach (recoverMediaError), before the player plays it again.
async function reattaching({ reset = null } = {}) {
  const feed = { name: 'clearstream-frag:1', stored: 666, position() {}, start() {}, destroy() {}, ranges: () => [] };
  const nas = harness.fakeNas({ others: [], timeline: 'vod' });
  const t = harness.player({ apple: true, position: 554.8, info: { mode: 'remux' }, nas,
    context: { greedyWanted: () => true, greedyFeed: () => feed } });
  t.ctx.window.ManagedMediaSource = class {};
  t.Element.prototype.getContext = function getContext() { return { drawImage() {}, getImageData: () => ({ data: [1, 2, 3, 255] }) }; };
  const fire = async (name) => { for (const fn of t.docListeners.get(name) || []) fn({}); await t.flush(); };
  await t.open(); await t.answer(); await t.plays(554.8);
  const v = t.video();
  Object.assign(v, { videoWidth: 1920, videoHeight: 1080, readyState: 4, seeking: false });
  Object.assign(t.elements.find((e) => e.kids?.includes?.(v)), { clientWidth: 390, clientHeight: 844 });
  t.document.hidden = true; await fire('visibilitychange');
  await t.advance(30000);
  t.document.hidden = false; await fire('visibilitychange');
  await t.advance(1000);
  if (reset) {
    const client = t.client(), recover = client.recoverMediaError.bind(client);
    client.recoverMediaError = () => { recover(); reset(v); };
  }
  await t.decodeError();
  assert.equal(t.client().recovered, 1, 're-attached');
  if (!reset) assert.equal(v.paused, false, 'and playing');
  return { t, v };
}
// The native fullscreen controls' Pause: the element pauses itself and fires `pause`; no toggle, no media session.
const nativePause = async (t, v) => { v.paused = true; v.emit('pause'); await t.flush(); };

test('W2. a native fullscreen Pause during the re-attach, then nothing shows: the load again stays paused (before: it played)', async () => {
  const { t, v } = await reattaching();
  await t.advance(1500);
  await nativePause(t, v);
  await t.advance(2600);
  assert.equal(t.requests.length, 2, 'the load again');
  await t.answer(); await t.advance(3000);
  assert.equal(v.paused, true, 'before: played, though the viewer had paused');
});

test('W2. a native fullscreen Pause, then its Play, during the re-attach: the load again plays', async () => {
  const { t, v } = await reattaching();
  await t.advance(1500);
  await nativePause(t, v);
  v.paused = false; v.emit('play'); await t.flush();
  await t.advance(2600);
  assert.equal(t.requests.length, 2);
  await t.answer(); await t.advance(3000);
  assert.equal(v.paused, false);
});

// The load algorithm (hls.js's detach and attach call media.load()) sets `paused` at once and queues its `pause`
// before the new source's `loadstart`. Here the player's play() after it is refused once, so the element is still paused
// when the re-attach's 4 s are up, with that `pause` behind it. An AbortError (the load interrupting play()) is no
// person's answer: the load again comes. A NotAllowedError on coming back is iOS waiting for a tap (day 47, #231: the
// reload's play is refused the same way on an iPhone, and it sat paused under the loading words).
const resetPauses = (name) => (el) => {
  el.paused = true;
  const play = el.play;
  el.play = function refused() {
    el.play = play;
    return Promise.reject(Object.assign(new Error('play() refused'), { name }));
  };
  Promise.resolve().then(() => { el.emit('pause'); el.emit('loadstart'); });
};

test('W2. guard: the reset\'s own pause (queued before its loadstart) is no press: the load again plays', async () => {
  const { t, v } = await reattaching({ reset: resetPauses('AbortError') });
  assert.equal(v.paused, true, 'the re-attach\'s play was refused');
  await t.advance(4100);
  assert.equal(t.requests.length, 2, 'the load again');
  await t.answer(); await t.advance(3000);
  assert.equal(v.paused, false, 'it plays, as before: the viewer pressed nothing');
});

test('W2. guard, #231: iOS refusing the re-attach\'s play on coming back: the big Play, no load again; its tap plays', async () => {
  const { t, v } = await reattaching({ reset: resetPauses('NotAllowedError') });
  assert.equal(v.paused, true, 'the re-attach\'s play was refused');
  await t.advance(9000);
  assert.equal(t.requests.length, 1, 'nothing loads again: it waits for the tap');
  assert.notEqual(t.note(), 'Loading this part again…');
  const play = t.elements.find((e) => e.tag === 'button' && !e.hidden && t.labelOf(e) === 'Play');
  assert.ok(play, `the big Play (${t.buttons().join(', ')})`);
  play.emit('click', { detail: 1 }); await t.flush();
  assert.equal(v.paused, false, 'the reset\'s own pause held nothing: one tap plays');
});

test('W2. guard: no Pause during the re-attach: the load again plays (as before)', async () => {
  const { t, v } = await reattaching();
  await t.advance(4100);
  assert.equal(t.requests.length, 2);
  await t.answer(); await t.advance(3000);
  assert.equal(v.paused, false);
});
