'use strict';
// #352 test C (phone 12-28, build 14; docs/IOS-PLAYBACK.md "#352: Play from the lock screen after the small window
// closed"). Paused, out of sight 5 min, then a Play from outside the app: WebKit said playing with the picture's data
// here (readyState 4), and its clock stood. The wake watch (armWakeWatch) rebuilt the element at 2.5 s ("wake-stall
// reattach"), and the film moved at 3.1 s, over the 2 s bar. With the data here, the watch now looks after 1 s, and
// rebuilds then only a clock that stands (W5: a moving clock with frozen frames keeps the 2.5 s).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/wake_stall_352.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const IPHONE = 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_4_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148';

function reports(t) {
  const posted = [], api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (url.endsWith('/diagnostic')) posted.push(opts.json);
    return api(url, opts);
  };
  return posted;
}
const fire = async (t, name) => { for (const fn of t.docListeners.get(name) || []) fn({}); await t.flush(); };
const stall = (posted) => posted.filter((r) => r.event === 'left_reload' && /^wake-stall/.test(r.reason || ''));

// Playing at 600 s with 30 s buffered; paused by the system as it went, out of sight `away` ms; then the lock screen's
// Play and the page back on screen, as the phone's trace has them (play, playing, visible within 8 ms).
async function wakeFromOutside({ away = 318000, buffered = 30, agent = IPHONE, frames = null, rvfc = false, dead = false, busy = false } = {}) {
  const handlers = {};
  const session = { setActionHandler: (a, f) => { handlers[a] = f; }, setPositionState() {}, playbackState: 'none' };
  const t = harness.player({ position: 600, ...(dead ? { intervals: (fn) => /pressWatch !== w/.test(fn.toString()) } : {}),
    context: { navigator: { vendor: 'Google Inc.', userAgent: agent, mediaSession: session } } });
  if (busy) t.Hls.Events.FRAG_LOADING = 'hlsFragLoading';
  await t.open();
  await t.answer();
  await t.plays(600);
  const v = t.video();
  v.readyState = 4;
  v.buffered = { length: 1, start: () => 590, end: () => 600 + buffered };
  if (frames !== null) v.webkitDecodedFrameCount = frames; // W5: hls.js's frame counter, standing from here on
  const posted = reports(t);
  t.document.hidden = true;
  await fire(t, 'visibilitychange');
  v.paused = true; v.emit('pause'); await t.flush();
  await t.advance(away, { answer: false });
  if (rvfc) { // WebKit's requestVideoFrameCallback: `present(mt)` shows one frame at media time mt
    const asked = [];
    v.requestVideoFrameCallback = (fn) => asked.push(fn);
    v.cancelVideoFrameCallback = () => {};
    t.present = (mediaTime) => { const fn = asked.shift(); fn?.(0, { mediaTime }); };
  }
  if (dead) { // try 1: the page back first, then WebKit takes the Play and leaves the element paused
    t.document.hidden = false;
    await fire(t, 'visibilitychange');
    v.play = () => Promise.resolve();
    handlers.play();
    return { t, v, posted };
  }
  handlers.play();
  v.emit('playing');
  t.document.hidden = false;
  await fire(t, 'visibilitychange');
  assert.equal(v.paused, false, 'the outside Play plays');
  if (busy) { // the page back on screen: the feed downloads again, its bytes moving (flightMoving)
    const frag = { sn: 40, start: 630, duration: 6, stats: { loading: { start: 1, first: 2 }, loaded: 1000 } };
    t.client().fire('hlsFragLoading', { frag });
    t.moreBytes = () => { frag.stats.loaded += 50000; };
  }
  return { t, v, posted };
}

test('W1 the clock stands on data it has after the wake: rebuilt after 1 s, not 2.5 s', async () => {
  const { t, posted } = await wakeFromOutside();
  await t.advance(900, { answer: false });
  assert.equal(stall(posted).length, 0, 'not before 1 s: a healthy wake moved in 0.37 s on the phone');
  await t.advance(200, { answer: false });
  assert.equal(stall(posted).length, 1, 'before: the watch waited 2.5 s and the film moved at 3.1 s (phone, test C)');
});

test('W2 a healthy wake (the clock moves): nothing rebuilt, at 1 s or later', async () => {
  const { t, v, posted } = await wakeFromOutside();
  for (let s = 0; s < 4000; s += 250) { v.currentTime += 0.25; await t.advance(250, { answer: false }); }
  assert.equal(stall(posted).length, 0);
});

test('W3 no data at the spot after the wake: the watch keeps its 2.5 s', async () => {
  const { t, posted } = await wakeFromOutside({ buffered: 0 });
  await t.advance(1100, { answer: false });
  assert.equal(stall(posted).length, 0, 'data still coming: no early rebuild');
  await t.advance(1500, { answer: false });
  assert.equal(stall(posted).length, 1, 'still standing at 2.5 s: rebuilt as before');
});

test('W4 a short hide (5 s, no sleep) or a desktop browser: the watch keeps its 2.5 s', async () => {
  for (const [name, opts] of [['a short hide', { away: 5000 }], ['a desktop browser', { agent: 'Chrome test' }]]) {
    const { t, posted } = await wakeFromOutside(opts);
    await t.advance(1100, { answer: false });
    assert.equal(stall(posted).length, 0, `${name}: no early rebuild`);
    await t.advance(1500, { answer: false });
    assert.equal(stall(posted).length, 1, `${name}: still standing at 2.5 s: rebuilt as before`);
  }
});

test('W5 (#1237 r1, desk) the clock moves but hls.js shows no new frame (sound back, picture late): 2.5 s, as before', async () => {
  const { t, v, posted } = await wakeFromOutside({ frames: 100 });
  assert.ok(t.client(), 'played by hls.js');
  for (let s = 0; s < 1100; s += 100) { v.currentTime += 0.1; await t.advance(100, { answer: false }); }
  assert.equal(stall(posted).length, 0, 'not at 1 s: the clock moves (before: rebuilt at 1 s, the sound cut)');
  for (let s = 0; s < 1500; s += 100) { v.currentTime += 0.1; await t.advance(100, { answer: false }); }
  assert.equal(stall(posted).length, 1, 'frames still frozen at 2.5 s: rebuilt as before');
});

test('W6 (#1237 r1) other signs of a film really playing keep the 2.5 s: a new frame shown, a rate of 0', async () => {
  for (const [name, change] of [['a new frame decoded', (v) => { v.webkitDecodedFrameCount += 24; }], ['a rate of 0', (v) => { v.playbackRate = 0; }]]) {
    const { t, v, posted } = await wakeFromOutside({ frames: 100 });
    change(v);
    await t.advance(1100, { answer: false });
    assert.equal(stall(posted).length, 0, `${name}: no rebuild at 1 s`);
  }
});

// #1237 r2 (phone, test C on 9de64f8fe: 3.83 s and 3.17 s, both on the 2.5 s path; scratch/p352c-testc/post_5.json):
// about 5 ms after the outside Play WebKit presents ONE frame at the media time it stood on (mt 9.057, ct 9.06), and in
// a later try the clock crept 0.1 s, then both stood. Before: `presented > shown` and the creep counted as a film
// playing, so the 1 s look handed off to 2.5 s.
test('W7 (#1237 r2) one redrawn frame at the same media time, a 0.1 s creep, then standing: rebuilt after 1 s', async () => {
  for (const [name, creep, frames] of [['the redraw', 0, null], ['the redraw and a creep', 0.1, null], ['hls.js counting frames', 0.1, 100]]) {
    const { t, v, posted } = await wakeFromOutside({ rvfc: true, frames });
    t.present(600); // the frame it stood on, shown again
    v.currentTime += creep;
    await t.advance(900, { answer: false });
    assert.equal(stall(posted).length, 0, `${name}: not before 1 s`);
    await t.advance(200, { answer: false });
    assert.equal(stall(posted).length, 1, `${name}: rebuilt at 1 s (before: at 2.5 s)`);
  }
});

test('W8 (#1237 r2) still a film playing: a frame of new film shown, or a clock moving at the look, keeps the 2.5 s', async () => {
  const shown = await wakeFromOutside({ rvfc: true });
  shown.t.present(600);
  await shown.t.advance(400, { answer: false });
  shown.t.present(600.4); // new film on screen
  await shown.t.advance(700, { answer: false });
  assert.equal(stall(shown.posted).length, 0, 'a frame of new film: no rebuild at 1 s');
  const moving = await wakeFromOutside();
  await moving.t.advance(600, { answer: false });
  for (let s = 0; s < 500; s += 100) { moving.v.currentTime += 0.1; await moving.t.advance(100, { answer: false }); }
  assert.equal(stall(moving.posted).length, 0, 'the clock moving in the last 300 ms: no rebuild at 1 s');
});

// #1237 r2, try 1 (phone, 9de64f8fe: moving at 3.83 s): the outside Play left the element paused on data it had; the
// press watch rebuilt it at 3 s (play_stuck "rebuilt, paused"). After a real sleep it does so at 1 s; a short hide or
// a desktop keeps the 3 s.
test('W9 (#1237 r2) the outside Play leaves the film paused after a sleep: the press is rebuilt after 1 s, not 3 s', async () => {
  const stuckAt = (posted) => posted.filter((r) => r.event === 'play_stuck');
  const { t, v, posted } = await wakeFromOutside({ dead: true });
  assert.equal(v.paused, true);
  await t.advance(800, { answer: false });
  assert.equal(stuckAt(posted).length, 0, 'not before 1 s');
  await t.advance(500, { answer: false });
  assert.equal(stuckAt(posted).length, 1, 'rebuilt by 1.3 s (before: at 3 s)');
  assert.match(stuckAt(posted)[0].reason, /^rebuilt, paused/);
  for (const [name, opts] of [['a short hide', { away: 5000 }], ['a desktop browser', { agent: 'Chrome test' }]]) {
    const other = await wakeFromOutside({ dead: true, ...opts });
    await other.t.advance(1500, { answer: false });
    assert.equal(stuckAt(other.posted).length, 0, `${name}: no rebuild at 1.5 s`);
    await other.t.advance(1800, { answer: false });
    assert.equal(stuckAt(other.posted).length, 1, `${name}: rebuilt at 3 s, as before`);
  }
});

// #352 batch 8 (phone, 1210b3264, test C try 1: 3.37 s; scratch/kf352/b8/post_1.json): WebKit played the element itself as
// the page came back, at readyState 4, showed one frame at the media time it stood on, and the clock stood. The 1 s look
// handed off to 2.5 s (left_reload "wake-stall reattach" at +2.69 s), where try 2, the same page trace, was rebuilt at
// 0.96 s. The page coming back starts the feed's downloads again, and WebKit can queue decoded frames without showing one.
const reasons = (posted) => stall(posted).map((r) => r.reason);
const busyLook = async (t, ms) => { for (let s = 0; s < ms; s += 100) { t.moreBytes?.(); await t.advance(100, { answer: false }); } };

test('W10 (batch 8) a download in flight for film past the spot, the clock standing on data it has: rebuilt after 1 s', async () => {
  const { t, posted } = await wakeFromOutside({ busy: true });
  await busyLook(t, 900);
  assert.equal(stall(posted).length, 0, 'not before 1 s');
  await busyLook(t, 200);
  assert.deepEqual(reasons(posted), ['wake-stall 1s reattach'], 'rebuilt at 1 s (before: the download kept the 2.5 s)');
});

test('W11 (batch 8) frames decoded again with none shown, the clock standing on data it has: rebuilt after 1 s', async () => {
  const { t, v, posted } = await wakeFromOutside({ rvfc: true, frames: 100 });
  t.present(600); // the frame it stood on, shown again (pf at mt 8.542 in the trace)
  v.webkitDecodedFrameCount += 24; // WebKit's queue filled again: decoded, never shown
  await t.advance(900, { answer: false });
  assert.equal(stall(posted).length, 0, 'not before 1 s');
  await t.advance(200, { answer: false });
  assert.deepEqual(reasons(posted), ['wake-stall 1s reattach'], 'rebuilt at 1 s (before: the decoded count kept the 2.5 s)');
});

test('W12 (batch 8, lead) a film that is really slow keeps its 2.5 s: no data at the spot while a download comes', async () => {
  for (const [name, opts, setup] of [['nothing buffered', { busy: true, buffered: 0 }, null],
    ['readyState 3, a little buffered', { busy: true, buffered: 0.3 }, (v) => { v.readyState = 3; }]]) {
    const { t, v, posted } = await wakeFromOutside(opts);
    setup?.(v);
    await busyLook(t, 1100);
    assert.equal(stall(posted).length, 0, `${name}: no rebuild at 1 s`);
    await busyLook(t, 2000);
    assert.equal(stall(posted).length, 0, `${name}: the download still moving at 2.5 s: no rebuild then either, as before`);
  }
});

test('W13 (batch 8) the reload says what handed the look off to 2.5 s', async () => {
  const noData = await wakeFromOutside({ buffered: 0 });
  await noData.t.advance(2600, { answer: false });
  const short = await wakeFromOutside({ away: 5000 });
  await short.t.advance(2600, { answer: false });
  const moving = await wakeFromOutside({ frames: 100 });
  for (let s = 0; s < 2600; s += 100) { moving.v.currentTime += 0.1; await moving.t.advance(100, { answer: false }); }
  const quick = await wakeFromOutside();
  await quick.t.advance(1100, { answer: false });
  assert.deepEqual([reasons(noData.posted), reasons(short.posted), reasons(moving.posted), reasons(quick.posted)],
    [['wake-stall nodata reattach'], ['wake-stall noslept reattach'], ['wake-stall moving reattach'], ['wake-stall 1s reattach']]);
  for (const r of [...reasons(noData.posted), ...reasons(moving.posted)]) assert.ok(r.length <= 40, `the server keeps 40 characters: ${r}`);
});
