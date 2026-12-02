'use strict';
// Day 12, P0 polish team (docs/IOS-PLAYBACK.md "Day 12: jumps, skips and jitter (owner P0)"). The real openPlayer in
// the shared harness. Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d12_polish.cjs
// S1  a reload where the picture already is (Lower, a reconnect of a paused film, Auto's step down) holds the frame on
//     screen, drawn fitted onto the stage, instead of the nearest 10 s point's 320×180 scrub frame (up to 5 s away)
//     or black; it gives way to the new stream's own frame (loadeddata, seeked, playing), not while it still seeks,
//     and its pixels are freed
// R3  a reload that waited (recover's backoff, the /stats ask after a lost session, a 429's wait) starts where the
//     film played on to from its buffer meanwhile, not at the spot the trouble was seen: no jump back by the wait;
//     guards: paused, not moving, or a jump further than it could have played: the spot as before
// S2  guards: a seek elsewhere still shows the scrub frame of where it lands; no decoded frame, a draw that gives
//     nothing (WebKit's own HLS frames) or no 2d context: the scrub frame as before
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const TRICKPLAY = { interval: 10, width: 320, height: 180, columns: 5, rows: 5, count: 600,
  sheets: Array.from({ length: 24 }, (_, i) => `/s/${i}.jpg`) };

// A 2d context that records what was drawn. `alpha`: the drawn pixel's alpha (0: the draw gave nothing).
function canvases(t, { alpha = 255, none = false } = {}) {
  const drawn = [];
  t.Element.prototype.getContext = function getContext(kind) {
    if (this.tag !== 'canvas' || kind !== '2d' || none) return null;
    const canvas = this;
    return {
      drawImage: (src, x, y, w, h) => drawn.push({ src, x, y, w, h, width: canvas.width, height: canvas.height }),
      getImageData: () => ({ data: [12, 34, 56, alpha] }),
    };
  };
  return drawn;
}

// A converted film (event HLS), opened at `position` with scrub thumbnails, playing a 1080p picture on a 1280×720
// stage. `apple`: Apple's own HLS player (no hls.js).
async function playing({ position = 600, mode = 'transcode', apple = false, alpha = 255, none = false, watchdog = false } = {}) {
  // Day 13: the NAS grants the lower quality (`quality: 'low'`): an answer without it is a refusal, which now leaves
  // the film playing (warmSwitch) instead of reloading the same quality.
  const t = harness.player({ position, apple, watchdog, info: { mode }, session: (r, i) => ({ session: `s${i}`,
    playlist: `/api/media/hls/s${i}/index.m3u8`, start: t.start(r), timeline: 'event', ...(/quality=low/.test(r.path) ? { quality: 'low' } : {}) }) });
  const drawn = canvases(t, { alpha, none });
  const api = t.ctx.api;
  t.ctx.api = (url, opts) => (url.endsWith('/trickplay.json') ? Promise.resolve(TRICKPLAY) : api(url, opts));
  await t.open(); await t.answer();
  const v = t.video();
  Object.assign(v, { videoWidth: 1920, videoHeight: 1080, readyState: 4, seeking: false });
  await t.plays(0);
  v.emit('loadeddata'); await t.flush(); // the first frame: the scrub thumbnails' index is asked for now
  const still = t.elements.find((e) => e.attrs?.class === 'player-still');
  const stage = t.elements.find((e) => e.kids?.includes?.(v)); // the player's own stage (the one the still is in)
  stage.clientWidth = 1280; stage.clientHeight = 720;
  const frame = t.elements.find((e) => e.attrs?.class === 'player-seekframe');
  return { t, v, still, frame, drawn };
}
// The reload's element: emptied (as load() leaves it), then the new stream's first frame there.
const newFrame = async (t, v, at = 0) => {
  Object.assign(v, { readyState: 4, currentTime: at, seeking: false });
  v.emit('loadeddata'); await t.flush();
};

// ---------- S1

test('S1. Lower while playing at 10:03: the frame on screen is held, fitted, not the 10:00 scrub frame', async () => {
  const { t, v, still, frame, drawn } = await playing();
  assert.ok(still, 'before: no still; the reload showed the scrub frame of 10:00 (3 s back), 320×180 scaled up');
  v.currentTime = 3; // 10:03
  await t.choose('Quality', 'Lower');
  await t.answer(); // day 13: the film plays on until the answer's stream holds the spot (warmSwitch)
  assert.ok(t.requests.some((r) => /quality=low/.test(r.path) && /start=603\.00/.test(r.path)), 'the reload at 10:03');
  assert.equal(still.hidden, false, 'the frame on screen holds');
  assert.equal(frame.hidden, true, 'no scrub frame over it');
  assert.equal(drawn.length, 1);
  assert.equal(drawn[0].src, v, 'drawn from the picture itself');
  assert.deepEqual([drawn[0].width, drawn[0].height], [1280, 720], 'the stage\'s own size');
  assert.deepEqual([drawn[0].x, drawn[0].y, drawn[0].w, drawn[0].h], [0, 0, 1280, 720], 'fitted as object-fit: contain');
  await t.answer();
  await newFrame(t, v);
  assert.equal(still.hidden, true, 'the new stream\'s own frame takes over');
  assert.deepEqual([still.width, still.height], [0, 0], 'its pixels freed');
});

test('S1. a 4:3 held picture keeps its aspect and leaves letterboxing to CSS contain', async () => {
  const { t, v, still, drawn } = await playing();
  Object.assign(v, { videoWidth: 1440, videoHeight: 1080, currentTime: 1 });
  await t.choose('Quality', 'Lower');
  await t.answer(); // day 13 (warmSwitch)
  assert.equal(still.hidden, false);
  assert.deepEqual([drawn[0].width, drawn[0].height], [960, 720]);
  assert.deepEqual([drawn[0].x, drawn[0].y, drawn[0].w, drawn[0].h], [0, 0, 960, 720]);
});

test('S1. the still waits while the new stream still seeks to the spot, and goes at seeked', async () => {
  const { t, v, still } = await playing();
  v.currentTime = 3;
  await t.choose('Quality', 'Lower');
  await t.answer();
  // The new stream's keyframe, before its seek lands (sandbox: one frame up to a fragment back, then the spot).
  Object.assign(v, { readyState: 4, currentTime: 0, seeking: true });
  v.emit('loadeddata'); v.emit('playing'); await t.flush();
  assert.equal(still.hidden, false, 'not while it seeks: the keyframe a fragment back would flash');
  v.seeking = false; v.currentTime = 3;
  v.emit('seeked'); await t.flush();
  assert.equal(still.hidden, true);
});

test('S1. a paused film whose session ended reloads under its own frame, still paused', async () => {
  const { t, v, still, frame } = await playing();
  v.currentTime = 42.5; v.pause(); v.emit('pause'); await t.flush();
  t.ctx.fetch = async () => ({ ok: false, status: 404, headers: { get: () => null }, text: async () => '' });
  for (const fn of t.docListeners.get('visibilitychange') ?? []) { t.document.hidden = true; fn(); t.document.hidden = false; fn(); }
  await t.flush();
  await t.advance(20_000);
  const ask = t.requests.at(-1);
  assert.match(ask.path, /start=642\.50/, 'reloaded where it was');
  assert.equal(still.hidden, false, 'its own frame, not the 10:40 scrub frame');
  assert.equal(frame.hidden, true);
  assert.equal(v.paused, true, 'nothing plays unasked');
});

test('S1. Auto\'s own step down on a slow link (a reload where the picture waits) holds the frame too', async () => {
  const { t, still, frame } = await playing({ watchdog: true });
  const run = await t.stepDown({ kbps: 700, within: 240_000 });
  assert.ok(run.request, 'Auto asked for the lower quality');
  await t.answer(); // day 13 (warmSwitch)
  assert.equal(t.start(run.request).toFixed(2), (600 + run.at).toFixed(2), 'where the picture waits');
  assert.equal(still.hidden, false, 'the waiting frame holds');
  assert.equal(frame.hidden, true);
});

// ---------- S2

test('S2. guard: a seek that reloads elsewhere shows the scrub frame of where it lands, not the old frame', async () => {
  const { t, v, still, frame } = await playing();
  v.currentTime = 3;
  const bar = t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range' && e.attrs?.class?.includes?.('seek'))
    ?? t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
  bar.value = 1500; bar.emit('input'); bar.emit('change'); await t.flush();
  assert.match(t.requests.at(-1).path, /start=1500\.00/);
  assert.equal(still.hidden, true, 'the old frame is not where it lands');
  assert.equal(frame.hidden, false, 'the scrub frame of 25:00');
  assert.equal(frame.style.backgroundImage, 'url("/s/6.jpg")');
});

test('S2. guard: a draw that gives nothing (WebKit\'s own HLS frames), or no 2d context: the scrub frame', async () => {
  for (const opts of [{ alpha: 0 }, { none: true }]) {
    const { t, v, still, frame } = await playing(opts);
    v.currentTime = 3;
    await t.choose('Quality', 'Lower');
    await t.answer(); // day 13 (warmSwitch)
    assert.equal(still.hidden, true, JSON.stringify(opts));
    assert.deepEqual([still.width, still.height], [0, 0], 'nothing kept');
    assert.equal(frame.hidden, false, 'the scrub frame, as before');
  }
});

test('S2. guard: nothing decoded yet (readyState 1) or no picture size: the scrub frame', async () => {
  for (const change of [{ readyState: 1 }, { videoWidth: 0 }]) {
    const { t, v, still, frame } = await playing();
    Object.assign(v, { currentTime: 3, ...change });
    await t.choose('Quality', 'Lower');
    await t.answer(); // day 13 (warmSwitch)
    assert.equal(still.hidden, true, JSON.stringify(change));
    assert.equal(frame.hidden, false);
  }
});

// ---------- R3: a reload that waited starts where the film played on to

// A converted film from 10:00 whose session is lost at 10:10 (hls.js's fatal fragment error; the NAS's /stats then
// says 404, as during a deploy's restart), while the element plays on from its buffer, `step` seconds of film per
// 250 ms (0: it doesn't move; paused: the viewer paused).
async function lost({ step = 0.25, paused = false, jumpTo = null, sized = false } = {}) {
  const t = harness.player({ position: 600, info: { mode: 'transcode' },
    playlist: (url) => (/\/stats/.test(url) ? { ok: false, status: 404 } : { ok: true, status: 200 }) });
  canvases(t);
  await t.open(); await t.answer(); await t.plays(10);
  const v = t.video();
  Object.assign(v, { readyState: 4, videoWidth: 1920, videoHeight: 1080 });
  if (sized) Object.assign(t.elements.find((e) => e.kids?.includes?.(v)), { clientWidth: 1280, clientHeight: 720 });
  if (paused) { v.pause(); v.emit('pause'); await t.flush(); }
  t.client().raise({ type: 'networkError', details: 'fragLoadError', fatal: true, frag: { start: 30, duration: 6 }, response: { code: 404 } });
  await t.flush();
  assert.equal(t.note(), 'Reconnecting…');
  for (let i = 1; i <= 40 && t.requests.length === 1; i++) {
    if (!paused) v.currentTime = jumpTo !== null && i === 2 ? jumpTo : v.currentTime + step;
    await t.advance(250);
  }
  assert.equal(t.requests.length, 2, 'one reload');
  return { t, v, ask: t.requests[1].path };
}

test('R3. a lost session while the film plays on from its buffer reloads from the frame on screen, not 1 s back', async () => {
  const { ask } = await lost();
  assert.match(ask, /start=611\.00/, 'before: start=610.00, the spot of the error: the picture jumped back by the 1 s wait');
});

test('R3. that reload holds the frame on screen (it starts where the picture is), not the 10:10 scrub frame', async () => {
  const { t } = await lost({ sized: true });
  const still = t.elements.find((e) => e.attrs?.class === 'player-still');
  const frame = t.elements.find((e) => e.attrs?.class === 'player-seekframe');
  assert.equal(still.hidden, false);
  assert.equal(frame.hidden, true);
});

test('R3. guard: paused meanwhile, the reload starts at the paused spot and stays paused', async () => {
  const { v, ask } = await lost({ paused: true });
  assert.match(ask, /start=610\.00/);
  assert.equal(v.paused, true, 'nothing plays unasked');
});

test('R3. guard: a picture that didn\'t move, or one that jumped further than it could have played: the spot as before', async () => {
  assert.match((await lost({ step: 0 })).ask, /start=610\.00/);
  assert.match((await lost({ jumpTo: 300 })).ask, /start=610\.00/, 'a jump of 290 s is no playing on');
});
