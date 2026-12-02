'use strict';
// Day 25, player (docs/STREAMING.md "Day 25: the WebKit start wedge and its buffer"). The real openPlayer in the
// shared harness (tests/player_harness.js), on the virtual clock.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d25_player.cjs
// W1  Linux WebKit's start wedge (production's image too; how often: that section): the start's seek sat at
//     "seeking" (readyState 1) with its target buffered for 4-5 s, until the 0.1 s nudge. Now WebKit's start is
//     nudged at the watchdog's next look (1-2 s); Chrome, and a seek after the first frame, keep the 4 s.
// (The ~3 s stop that follows a wedged start is not changed here: a second nudge didn't free it in the sandbox.)
// W3 WebKit's ManagedMediaSource says `endstreaming` near 30 s buffered and `startstreaming` near 10 s, and hls.js
//     paused fetching in between (the gate's runs drained, measured in that section). Under our cap it buffers on,
//     held at that cap (never hls.js's 60 s maxMaxBufferLength); the deep (Picture in Picture) buffer still takes
//     the pause.
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const playButton = (t) => t.elements.find((e) => e.tag === 'button' && /player-touch-hide/.test(e.attrs.class ?? ''));
const press = async (t) => { playButton(t).emit('click', { detail: 1 }); await t.flush(); };

// A watch link opening at 8:20.24 in WebKit with hls.js (no native HLS): hls.js has its first fragments in and seeked
// the element to 0.051, where it sits seeking with readyState 1 and 0-30 s buffered (day 15's `bs8`, the wedge).
async function wedgedStart({ apple = true, buffered = range(0, 30) } = {}) {
  const nas = harness.fakeNas({ others: [] });
  const t = harness.player({ position: 500.24, info: { mode: 'transcode' }, watchdog: true, mediaEvents: true, nas,
    context: apple ? { navigator: { vendor: 'Apple Computer, Inc.', userAgent: 'WebKit test' } } : {} });
  t.Element.prototype.canPlayType = () => ''; // no native HLS: hls.js plays
  await t.open({ paused: true }); await t.answer();
  assert.ok(t.client(), 'hls.js');
  const v = t.video();
  Object.assign(v, { readyState: 1, seeking: true, currentTime: 0.051, buffered });
  v.emit('loadedmetadata'); v.emit('seeking'); await t.flush();
  await press(t); // the viewer's Play: it waits for the seek's `seeked` (day 16)
  return { t, v };
}
const nudged = (v) => Math.abs(v.currentTime - 0.151) < 1e-9;
const lands = async (t, v) => { Object.assign(v, { seeking: false, readyState: 4 }); v.emit('seeked'); await t.flush(); };

test('W1. WebKit: the start\'s seek stuck with its target buffered is nudged within 2 s (before: at 4-5 s), and its `seeked` plays', async () => {
  for (const offset of [0, 300, 700, 999]) { // where in the watchdog's second the seek began
    const { t, v } = await wedgedStart();
    await t.advance(offset, { answer: false });
    let at = null;
    for (let ms = 0; ms <= 6000 && at === null; ms += 100) {
      await t.advance(100, { answer: false });
      if (nudged(v)) at = ms + 100;
    }
    assert.ok(at !== null && at <= 2000, `nudged ${at} ms after the watchdog's first look at the seek (before: ~4000)`);
    assert.equal(t.requests.length, 1, 'no new session for it');
    await lands(t, v);
    assert.equal(v.paused, false, 'the viewer\'s Play plays at its `seeked`');
  }
});

test('W1. the load again stays at 8 s when the nudge doesn\'t land either; once per seek', async () => {
  const { t, v } = await wedgedStart();
  await t.advance(2000, { answer: false });
  assert.ok(nudged(v));
  v.currentTime = 0.051; // still seeking, back where it stuck
  await t.advance(4000, { answer: false });
  assert.equal(v.currentTime, 0.051, 'no second nudge for the same seek');
  assert.equal(t.requests.length, 1, 'nothing reloaded before 8 s');
  await t.advance(3000, { answer: false });
  assert.equal(t.requests.length, 2, 'loaded again at 8 s, as before');
});

test('W1 guards: Chrome keeps the 4 s; nothing buffered at the target is not nudged', async () => {
  const c = await wedgedStart({ apple: false });
  await t3(c.t, 3000);
  assert.equal(c.v.currentTime, 0.051, 'Chrome: nothing before 4 s');
  await t3(c.t, 2000);
  assert.ok(nudged(c.v), 'Chrome: at 4-5 s, as before');
  const e = await wedgedStart({ buffered: range(0, 0.04) });
  await t3(e.t, 6000);
  assert.equal(e.v.currentTime, 0.051, 'still loading its target: left to load');
});
async function t3(t, ms) { await t.advance(ms, { answer: false }); }

test('W1 guard: a seek after the first frame (the viewer\'s own) keeps the 4 s in WebKit too', async () => {
  const { t, v } = await wedgedStart();
  await t3(t, 2000);
  await lands(t, v);
  await t.plays(0.2);
  for (let s = 1; s <= 5; s++) { v.currentTime = 0.2 + s; v.emit('timeupdate'); await t3(t, 1000); }
  Object.assign(v, { seeking: true, readyState: 1, currentTime: 20 }); v.emit('seeking'); await t.flush();
  await t3(t, 3000);
  assert.equal(v.currentTime, 20, 'not nudged before 4 s');
  await t3(t, 2000);
  assert.ok(Math.abs(v.currentTime - 20.1) < 1e-9, `nudged at 4-5 s, as before (${v.currentTime})`);
});

// The iPhone app's greedy player on ManagedMediaSource: hls.js's buffer controller calls pauseBuffering() on
// `endstreaming` and resumeBuffering() on `startstreaming` (hls.js 1.6.13, its _onEndStreaming/_onStartStreaming).
async function iphoneApp() {
  const feed = { name: 'clearstream-frag:1', stored: 0, complete: false, position() {}, start() {}, ranges: () => [], hold() {},
    destroy() {}, lean() {} };
  const t = harness.player({ apple: true, position: 600, mediaEvents: false,
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8?playback_token=t${i}`, start: 0, timeline: 'vod' }),
    context: { greedyWanted: () => true, greedyFeed: () => feed,
      GREEDY_BUFFER: { maxBufferLength: 30, maxMaxBufferLength: 60 },
      GREEDY_DEEP_BUFFER: { maxBufferLength: 900, maxMaxBufferLength: 900 } } });
  t.ctx.window.ManagedMediaSource = class {};
  await t.open(); await t.answer(); await t.plays(600);
  return t;
}
const pip = async (t, on) => { const v = t.video(); v.webkitPresentationMode = on ? 'picture-in-picture' : 'inline'; v.emit('webkitpresentationmodechanged'); await t.flush(); };

test('W3. WebKit\'s `endstreaming` under the 30 s cap: hls.js buffers on to its cap (before: nothing asked until `startstreaming` near 10 s)', async () => {
  const t = await iphoneApp();
  const c = t.client();
  assert.equal(c.config.maxBufferLength, 30);
  assert.equal(c.config.maxMaxBufferLength, 60);
  c.pauseBuffering(); // `endstreaming`
  assert.equal(c.bufferingEnabled, true, 'still buffering: maxBufferLength stops it at 30 s');
  assert.equal(c.config.maxMaxBufferLength, 30, 'held at its 30 s cap: hls.js never grows it to 60 s (review of #141)');
  c.resumeBuffering(); // `startstreaming`
  assert.equal(c.bufferingEnabled, true);
});

test('W3. the deep buffer (Picture in Picture) still takes WebKit\'s pause, also one said before it began, and leaving it buffers on', async () => {
  const t = await iphoneApp();
  const c = t.client();
  await pip(t, true);
  assert.equal(c.config.maxBufferLength, 900, 'deep');
  c.pauseBuffering();
  assert.equal(c.bufferingEnabled, false, 'paused as WebKit asked: 900 s is past its own limits');
  c.resumeBuffering();
  assert.equal(c.bufferingEnabled, true, '`startstreaming` resumes');
  await pip(t, false);
  c.pauseBuffering(); // said under the 30 s cap: not taken
  assert.equal(c.bufferingEnabled, true);
  await pip(t, true);
  assert.equal(c.bufferingEnabled, false, 'deep again while WebKit still says enough: its pause now');
  await pip(t, false);
  assert.equal(c.bufferingEnabled, true, 'back under the 30 s cap: buffering on');
});
