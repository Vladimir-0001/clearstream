'use strict';
// 12-23 (docs/IOS-PLAYBACK.md "Pause during a reload (2026-12-23)"; the real iPhone, phone team). The real openPlayer in
// the shared harness, with an element that behaves as a browser's does on load(): the events still queued (the
// detach's own `pause`) are dropped, it is paused with no event, and a play waiting on it is refused. The phone's
// trace showed "Pause" through the wait (no `emptied` reached the buttons); E3 has the spec's `emptied` too.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/pause_during_reload.cjs
// R1  the stall repair's "Trying again…" reload of a playing start: the buttons say "Pause" through its wait, a press
//     there says "Play" and pauses, and the film stays paused when the reload's session answers (it used to start)
// R2  the same reload with no press still plays when its session answers
// E3  with `emptied` fired by the load: the wait still shows "Pause", and a press there holds it paused the same way
// R4  (desk review 1) the lock screen's / AirPods' Pause (Media Session) in the same wait holds it paused too
// R5  (desk review 3) Pause then Play in the same wait: it plays when the reload lands
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const playButton = (t) => t.elements.find((e) => e.tag === 'button' && /player-touch-hide/.test(e.attrs.class ?? ''));
const label = (t) => playButton(t).getAttribute('aria-label');
// What harness elements leave out: a real element's load() (HTML "media element load algorithm").
const realLoad = (v, emptied) => {
  let gen = 0;
  v.queue = function (name) {
    const g = gen;
    this.dispatched.push(name);
    setImmediate(() => { if (g === gen) this.emit(name); });
  };
  v.load = function () {
    gen++;
    this.currentTime = 0;
    this.error = null;
    this.paused = true;
    for (const q of this._plays.splice(0)) q.reject(Object.assign(new Error('aborted'), { name: 'AbortError' }));
    if (emptied) this.queue('emptied');
  };
};

// Opens a start that plays, then lets it sit with nothing arriving until the stall repair loads it again.
const reloading = async ({ emptied = false, context } = {}) => {
  const t = harness.player({ position: 600, info: { mode: 'transcode' }, watchdog: true, mediaEvents: true,
    nas: harness.fakeNas({ others: [] }), ...(context ? { context } : {}) });
  t.Hls.Events.LEVEL_LOADED = 'hlsLevelLoaded';
  await t.open();
  await t.answer();
  const v = t.video();
  realLoad(v, emptied);
  assert.equal(v.paused, false, 'the start plays');
  const asks = t.requests.length;
  for (let s = 0; s < 40 && t.requests.length === asks; s++) await t.advance(1000, { answer: false });
  assert.equal(t.note(), 'Trying again…');
  assert.ok(t.requests.length > asks, 'the reload asks for its session');
  assert.equal(v.paused, true, 'the reload paused the element');
  return { t, v };
};

const pauseHolds = async (options) => {
  const { t, v } = await reloading(options);
  assert.equal(label(t), 'Pause', 'the reload plays at its end, so its wait shows Pause');
  const plays = v.dispatched.filter((n) => n === 'play').length;
  playButton(t).emit('click', { detail: 1 });
  await t.flush();
  assert.equal(label(t), 'Play', 'the press did what the button showed');
  assert.equal(v.paused, true);
  for (let s = 0; s < 20; s++) await t.advance(1000); // the session answers; the stall watch keeps looking
  assert.equal(v.paused, true, 'still paused once the reload landed');
  assert.equal(v.dispatched.filter((n) => n === 'play').length, plays, 'nothing played after the Pause');
  assert.equal(label(t), 'Play');
};

test('R1 Pause during the "Trying again…" reload pauses it, and it stays paused when the reload lands', () => pauseHolds());

test('R2 with no press, the reload still plays when its session answers', async () => {
  const { t, v } = await reloading();
  for (let s = 0; s < 3; s++) await t.advance(1000);
  assert.equal(v.paused, false, 'the reload played');
  assert.equal(label(t), 'Pause');
});

test('E3 with the load\'s `emptied`, the wait still shows Pause and that press holds', () => pauseHolds({ emptied: true }));

test('R4 the lock screen\'s Pause during the reload\'s wait holds it paused when the reload lands', async () => {
  const handlers = {};
  const session = { setActionHandler: (a, f) => { handlers[a] = f; }, setPositionState() {}, playbackState: 'none' };
  const { t, v } = await reloading({ context: { navigator: { vendor: 'Google Inc.', userAgent: 'Chrome test', mediaSession: session } } });
  assert.equal(label(t), 'Pause');
  const plays = v.dispatched.filter((n) => n === 'play').length;
  handlers.pause();
  await t.flush();
  assert.equal(label(t), 'Play', 'the lock screen\'s Pause did what it showed');
  for (let s = 0; s < 20; s++) await t.advance(1000);
  assert.equal(v.paused, true, 'still paused once the reload landed');
  assert.equal(v.dispatched.filter((n) => n === 'play').length, plays, 'nothing played after the Pause');
  assert.equal(label(t), 'Play');
});

test('R5 Pause then Play in the same wait: the reload plays when it lands', async () => {
  const { t, v } = await reloading();
  playButton(t).emit('click', { detail: 1 });
  await t.flush();
  assert.equal(label(t), 'Play');
  playButton(t).emit('click', { detail: 1 });
  await t.flush();
  for (let s = 0; s < 5; s++) await t.advance(1000);
  assert.equal(v.paused, false, 'the Play pressed last won');
  assert.equal(label(t), 'Pause');
});
