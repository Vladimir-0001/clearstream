'use strict';
// Day 47 (docs/STREAMING.md "Day 47: engine restart mid-play"). The P0 release proof, Dec 26: the download engine
// restarted while a copy still downloading played in Chrome; the NAS closed the stream early, the MediaSource ended,
// and hls.js 1.6 refused the next append ("bufferAppendError … MediaSource readyState: ended", non-fatal). hls.js
// settles that error itself, BEFORE the page's listener (its onErrorOut, registered as hls.js is made):
// recoverMediaError detaches the element and attaches it again, so the page hears the error on an element that already
// reads paused at 0:00 (no `pause` event: HTML's load algorithm), and `emptied` comes ~3 ms later, then the seek back to
// the spot (real Chrome: tests/d47_ended_browser.cjs). 2 of 3 runs then sat on a still picture, paused with 26–28 s
// buffered ahead, with no word until the viewer pressed Play (+206 s, +207 s). The real openPlayer in the shared harness
// (tests/player_harness.js), in that order.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d47_ended_freeze.cjs
// A  playing: after the re-attach it plays on by itself, nothing loaded again, no words
// B  the element won't play (play() takes nothing): within 3 s "Loading this part again…" and a load at the spot
// C  the person paused before the error: it stays paused, nothing loaded, no words
// D  the person presses Pause between the re-attach and the 3 s: it stays paused, nothing loaded
// E  two of these errors in one load are never "damaged" (they say nothing about the copy's bytes)
const { test } = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const SPOT = 22;
const ENDED = () => ({ type: 'mediaError', details: 'bufferAppendError', fatal: false, sourceBufferName: 'video',
  error: new Error('video SourceBuffer error. MediaSource readyState: ended'), frag: { start: SPOT + 4, duration: 4 },
  errorAction: { action: 5, flags: 0, resolved: true } }); // hls.js resolved it (recoverMediaError) before the listener

const playButton = (t) => t.elements.find((e) => e.tag === 'button' && /player-touch-hide/.test(e.attrs.class ?? ''));

// A copy still downloading, playing at SPOT with the stall watchdog running.
async function downloading() {
  const t = harness.player({ watchdog: true, info: { mode: 'remux', duration: 5400, downloading: { fraction: 0.5, playable_seconds: 2700 } } });
  t.reports = [];
  await t.open();
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { if (/\/diagnostic$/.test(url)) t.reports.push(opts.json); return api(url, opts); };
  await t.answer();
  await t.plays(0);
  const v = t.video();
  for (let s = 1; s <= SPOT; s++) { v.currentTime = s; v.emit('timeupdate'); await t.advance(1000); }
  await t.flush();
  return t;
}

// hls.js's recoverMediaError, before the page hears the error: the element is detached and attached again (paused at
// 0:00, no `pause` event: HTML's load algorithm).
const detach = (t) => Object.assign(t.video(), { paused: true, currentTime: 0, readyState: 0 });
// Then, after the page's listener: `emptied`, and the element comes back at the spot with its buffer, ready.
async function reattach(t) {
  const v = t.video();
  v.emit('emptied');
  await t.flush();
  v.readyState = 4; v.currentTime = SPOT;
  v.emit('loadedmetadata'); v.emit('seeking'); v.emit('seeked'); v.emit('canplay');
  await t.flush();
}

const ended = async (t) => { detach(t); t.client().raise(ENDED()); await t.flush(); await reattach(t); };

test('A. the stream ended under a playing film: after hls.js re-attaches it, it plays on by itself, quietly (before: a still picture, paused, until Play)', async () => {
  const t = await downloading();
  await ended(t);
  await t.advance(4000);
  assert.equal(t.video().paused, false, 'it plays on');
  assert.equal(t.requests.length, 1, 'nothing loaded again');
  assert.doesNotMatch(t.note() ?? '', /damaged|Loading this part again/i, `no words: ${t.note()}`);
});

test('B. the re-attached element will not play: within 3 s "Loading this part again…" and a load at the spot (before: no word, ever)', async () => {
  const t = await downloading();
  t.video().play = () => Promise.resolve(); // it takes nothing: stays paused
  await ended(t);
  await t.advance(4500);
  assert.equal(t.requests.length, 2, 'one load again');
  assert.ok(Math.abs(t.start(t.requests[1]) - SPOT) <= 1, `at the spot: ${t.start(t.requests[1])}`);
  assert.doesNotMatch(t.requests[1].path, /force=true/, 'the same stream kind: never a re-encode');
  assert.equal(t.reports.filter((r) => r.event === 'damaged').length, 0, 'no damage report');
});

test('C. the person paused before the error: it stays paused, nothing loaded, no words', async () => {
  const t = await downloading();
  playButton(t).emit('click', { detail: 1 }); t.video().emit('pause'); await t.flush(); // the viewer's Pause
  assert.equal(t.video().paused, true);
  await ended(t);
  await t.advance(6000);
  assert.equal(t.video().paused, true, 'still paused');
  assert.equal(t.requests.length, 1, 'nothing loaded');
  assert.doesNotMatch(t.note() ?? '', /Loading this part again|damaged/i, `no words: ${t.note()}`);
});

test('D. the person presses Pause after the re-attach, before 3 s: it stays paused, nothing loaded', async () => {
  const t = await downloading();
  await ended(t);
  assert.equal(t.video().paused, false, 'it played on');
  await t.advance(1000);
  playButton(t).emit('click', { detail: 1 }); t.video().emit('pause'); await t.flush(); // the viewer's Pause
  await t.advance(6000);
  assert.equal(t.video().paused, true, 'still paused');
  assert.equal(t.requests.length, 1, 'nothing loaded');
});

test('E. two of these errors in one load: never "damaged" (the copy\'s bytes were not refused)', async () => {
  const t = await downloading();
  detach(t); t.client().raise(ENDED()); await t.flush();
  t.client().raise(ENDED()); await t.flush();
  await reattach(t);
  await t.advance(6000);
  assert.equal(t.reports.filter((r) => r.event === 'damaged').length, 0, 'no damage report');
  assert.doesNotMatch(t.note() ?? '', /damaged|Skipping/i, `no word of damage: ${t.note()}`);
});
