'use strict';
// Day 24 P0, part 2 (docs/STREAMING.md "Day 24 P0: play after a long pause"). The real openPlayer in the shared
// harness, on a model of Firefox's media element: 5 s after a pause it lets go of its decoder, and a frame after
// that (a Play, or a seek) needs the decode from the keyframe again (DECODE_MS; the sandbox's 1080p film: 124–326 ms).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d24_wake.cjs
// W1  a 30 s pause, the viewer's return (a move over the player), then Play: the frame within 50 ms (before: DECODE_MS)
// W2  the wake's seek reaches none of the player's own seeking/seeked/timeupdate handlers: no save, no ask, no words
// W3  no wake for a pause under 5 s, nor outside Firefox; one after 5 s
// W4  at most one wake a pause, whatever comes back (moves, keys, the window's focus); a new pause has its own
// W5  a Play with no return before it is as fast as without the wake; a seek of the viewer's during the wake goes through
// W6  the `resume` report: the press → the frame, the pause's length, the wake's lead, sent once a pause
// W7  the report times the first new frame shown (requestVideoFrameCallback), not Chrome's clock jumping on play()
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const DECODE_MS = 300, RELEASE_MS = 5000;
const FIREFOX = { vendor: '', userAgent: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:161.0) Gecko/20100101 Firefox/161.0' };
const CHROME = { vendor: 'Google Inc.', userAgent: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/142.0 Safari/537.36' };
const QUIET = ['seeking', 'seeked', 'timeupdate', 'canplay', 'canplaythrough', 'loadeddata'];

// The film plays (hls.js, 200 s buffered); then the element is Firefox's model. Returns the harness with `ff`.
async function firefoxFilm({ navigator = FIREFOX } = {}) {
  const t = harness.player({ position: 600, info: { mode: 'remux', duration: 5400 }, context: { navigator } });
  t.posts = [];
  const base = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'POST' && url.endsWith('/diagnostic')) t.posts.push(opts.json);
    if (opts.method === 'PUT' && url === '/api/playback/1') t.posts.push({ event: 'save', ...opts.json });
    return base(url, opts);
  };
  const focus = []; // the window's focus listeners (the harness's window keeps none)
  t.ctx.window.addEventListener = (name, fn) => { if (name === 'focus') focus.push(fn); };
  t.ctx.window.removeEventListener = () => {};
  await t.open(); await t.answer(); await t.plays(10);
  const v = t.video();
  v.readyState = 4;
  v.buffered = { length: 1, start: () => 0, end: () => 200 };
  const clock = () => t.ctx.Date.now();
  let time = 10, warm = clock(), seekDone = 0;
  const ff = { seeks: 0, ran: new Map(), frameAt: null };
  // The DOM's dispatch: listeners in order, stopImmediatePropagation ends it. Every listener after the first one (the
  // player's wake gate, its first) is counted by event, so a test sees which of the player's own handlers ran.
  v.emit = (name, event = {}) => {
    let stopped = false;
    const e = { target: v, type: name, preventDefault() {}, stopImmediatePropagation() { stopped = true; }, ...event };
    (v.listeners.get(name) || []).slice().forEach((fn, i) => {
      if (stopped) return;
      if (i > 0 || !QUIET.includes(name)) ff.ran.set(name, (ff.ran.get(name) || 0) + 1);
      fn(e);
    });
  };
  const released = () => v.paused && clock() - warm >= RELEASE_MS;
  const later = (fn, ms) => t.ctx.setTimeout(fn, ms);
  Object.defineProperty(v, 'currentTime', { configurable: true, get: () => time, set: (to) => {
    time = to; ff.seeks++;
    v.seeking = true;
    seekDone = clock() + DECODE_MS; // a seek decodes from the keyframe, released or not
    v.emit('seeking');
    later(function ffSeekDone() { v.seeking = false; warm = clock(); v.emit('timeupdate'); v.emit('seeked'); }, DECODE_MS);
  } });
  v.play = () => {
    if (!v.paused) return Promise.resolve();
    const wait = v.seeking ? Math.max(0, seekDone - clock()) : released() ? DECODE_MS : 0;
    v.paused = false;
    v.emit('play');
    later(function ffFrame() { if (v.paused) return; ff.frameAt = clock(); time += 0.05; v.emit('timeupdate'); v.emit('playing'); }, wait);
    return Promise.resolve();
  };
  v.pause = () => { if (v.paused) return; v.paused = true; warm = clock(); v.emit('timeupdate'); v.emit('pause'); };
  ff.pause = async () => { v.pause(); await t.flush(); ff.ran.clear(); ff.seeks = 0; t.posts.length = 0; t.fetched.length = 0; };
  // The viewer's Play: the player's own button, as a mouse presses it (its pointerdown over the player first).
  ff.press = async () => {
    t.dialog().emit('pointerdown', { target: v });
    const play = t.elements.find((e) => e.tag === 'button' && !e.hidden && t.labelOf(e) === 'Play');
    assert.ok(play, `a Play button (${t.buttons()})`);
    const at = clock();
    ff.frameAt = null;
    play.emit('click', { target: play });
    for (let i = 0; i < 200 && ff.frameAt === null; i++) await t.advance(5);
    return ff.frameAt - at;
  };
  ff.back = async (how = 'pointermove') => {
    if (how === 'focus') focus.forEach((fn) => fn({ type: 'focus' }));
    else t.dialog().emit(how, { target: v, key: 'Shift' });
    await t.flush();
  };
  t.ff = ff;
  return t;
}

test('W1. a 30 s pause, the viewer back over the player, then Play: the frame within 50 ms', async () => {
  const t = await firefoxFilm();
  await t.ff.pause();
  await t.advance(30_000);
  await t.ff.back('pointermove');
  await t.advance(1000); // the hand on its way to Play
  const ms = await t.ff.press();
  assert.ok(ms <= 50, `the frame ${ms} ms after Play (before: ${DECODE_MS}, the decode from the keyframe)`);
  assert.equal(t.video().paused, false);
});

test('W2. the wake\'s seek reaches none of the player\'s seek handlers: no save, no ask, no words, hls.js untouched', async () => {
  const t = await firefoxFilm();
  const client = t.client(), starts = client.loads.starts;
  await t.ff.pause();
  await t.advance(30_000);
  const note = t.note();
  t.fetched.length = 0; t.posts.length = 0; t.ff.ran.clear();
  await t.ff.back('pointermove');
  await t.advance(1000);
  assert.equal(t.ff.seeks, 1, 'one seek to the frame on screen (before: none)');
  assert.equal(t.video().currentTime, 10, 'to the same spot');
  for (const name of QUIET) assert.equal(t.ff.ran.get(name) ?? 0, 0, `no ${name} handler of the player's ran`);
  assert.deepEqual(t.posts, [], 'no save, no report');
  assert.deepEqual(t.fetched, [], 'no /stats, no playlist ask');
  assert.equal(client.loads.starts, starts, 'hls.js not started again');
  assert.equal(t.note(), note, 'no words');
  assert.equal(t.requests.length, 1, 'no new session');
});

test('W3. no wake under 5 s paused, nor outside Firefox; one after 5 s', async () => {
  const short = await firefoxFilm();
  await short.ff.pause();
  await short.advance(3000);
  await short.ff.back('pointermove');
  assert.equal(short.ff.seeks, 0, '3 s paused: its decoder is still there');
  await short.advance(3000);
  await short.ff.back('pointermove');
  assert.equal(short.ff.seeks, 1, '6 s paused: woken (before: never)');
  const chrome = await firefoxFilm({ navigator: CHROME });
  await chrome.ff.pause();
  await chrome.advance(30_000);
  await chrome.ff.back('pointermove');
  assert.equal(chrome.ff.seeks, 0, 'Chrome keeps its decoder (the sandbox): a seek would only add the decode');
});

test('W4. at most one wake a pause, whatever comes back; a new pause has its own', async () => {
  const t = await firefoxFilm();
  await t.ff.pause();
  await t.advance(10_000);
  for (const how of ['pointermove', 'focus', 'pointerdown', 'keydown', 'pointermove']) {
    await t.ff.back(how);
    await t.advance(7000); // past the wake's own landing, and Firefox's next release
  }
  assert.equal(t.ff.seeks, 1, 'one wake for the whole pause (before: none)');
  await t.ff.press();
  await t.advance(3000);
  await t.ff.pause();
  await t.advance(10_000);
  await t.ff.back('keydown');
  assert.equal(t.ff.seeks, 1, 'the next pause wakes again, once');
});

test('W5. Play with no return first is as fast as without the wake; a viewer\'s seek during the wake goes through', async () => {
  const cold = await firefoxFilm();
  await cold.ff.pause();
  await cold.advance(30_000);
  const ms = await cold.ff.press(); // its pointerdown is the return: the seek starts with the press
  assert.ok(ms <= DECODE_MS, `${ms} ms: no slower than Firefox's own decode at Play (${DECODE_MS})`);
  const seek = await firefoxFilm();
  await seek.ff.pause();
  await seek.advance(30_000);
  await seek.ff.back('pointermove');
  seek.ff.ran.clear();
  seek.video().currentTime = 40; // the viewer's seek bar, while the wake's seek still decodes
  await seek.advance(1000);
  assert.ok((seek.ff.ran.get('seeking') ?? 0) > 0 && (seek.ff.ran.get('seeked') ?? 0) > 0,
    `the viewer's seek reaches the player's handlers: ${[...seek.ff.ran]}`);
});

test('W6. the resume report: press → frame, the pause, the wake\'s lead; once a pause', async () => {
  const t = await firefoxFilm();
  await t.ff.pause();
  await t.advance(30_000);
  await t.ff.back('pointermove');
  await t.advance(1000);
  await t.ff.press();
  await t.advance(100);
  const [report, ...more] = t.posts.filter((x) => x.event === 'resume');
  assert.ok(report, `a resume report (before: none): ${JSON.stringify(t.posts)}`);
  assert.equal(more.length, 0, 'one');
  assert.ok(report.resume_ms <= 50, `resume_ms ${report.resume_ms}`);
  assert.ok(report.paused_ms >= 31_000 && report.paused_ms < 32_000, `paused_ms ${report.paused_ms}`);
  assert.ok(report.woke_ms >= 1000 && report.woke_ms < 1100, `woke_ms ${report.woke_ms}`);
  assert.equal(report.trigger, 'woke');
  assert.match(report.agent, /Firefox\/161/);
  const chrome = await firefoxFilm({ navigator: CHROME });
  await chrome.ff.pause();
  await chrome.advance(1000);
  await chrome.ff.press();
  assert.deepEqual(chrome.posts.filter((x) => x.event === 'resume'), [], 'a 1 s pause: no report');
  await chrome.advance(3000);
  await chrome.ff.pause();
  await chrome.advance(20_000);
  await chrome.ff.press();
  await chrome.advance(100);
  const [cold] = chrome.posts.filter((x) => x.event === 'resume');
  assert.equal(cold?.trigger, 'cold', 'no wake: "cold", woke_ms none');
  assert.equal(cold.woke_ms, null);
});

test('W7. the report times the first new frame shown, not a clock that jumps on play() (Chrome)', async () => {
  const t = await firefoxFilm({ navigator: CHROME });
  const v = t.video(), perf = () => t.ctx.performance.now();
  let frames = [];
  v.requestVideoFrameCallback = (cb) => { frames.push(cb); return frames.length; };
  // Chrome's element: its clock is 0.1 s on at once, and the next frame comes FRAME_MS after Play.
  const FRAME_MS = 150, play = v.play;
  v.play = () => {
    const out = play();
    const time = v.currentTime;
    Object.defineProperty(v, 'currentTime', { configurable: true, get: () => time + 0.1, set() {} });
    t.ctx.setTimeout(function chromeFrame() {
      const due = frames; frames = [];
      for (const cb of due) cb(perf(), { mediaTime: time + 0.042, presentedFrames: 1 });
    }, FRAME_MS);
    return out;
  };
  await t.ff.pause();
  await t.advance(20_000);
  await t.ff.press();
  await t.advance(400);
  const [report] = t.posts.filter((x) => x.event === 'resume');
  assert.ok(report, 'a resume report');
  assert.ok(report.resume_ms >= FRAME_MS - 5 && report.resume_ms <= FRAME_MS + 20,
    `resume_ms ${report.resume_ms}: the frame at ${FRAME_MS} ms (before: the clock's jump, under 20 ms)`);
});
