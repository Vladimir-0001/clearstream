'use strict';
// #352 (owner bug; docs/IOS-PLAYBACK.md "#352: Play from the lock screen after the small window closed"). The owner
// left the small window, used the phone, pressed Play on the lock screen and got a stall. Production's log showed
// sound back in 240 ms, then a pause 5 s later with the page hidden, and nothing to tell who paused or how long the
// page had slept. These run app.js's real openPlayer (tests/player_harness.js) and check the three log events added:
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/lock_play_352.cjs
// L1  the page slept 200 s: `woke` with the sleep's length, where it was seen and whether it played
// L2  a desktop browser's hidden tab (throttled timers, no sleep): no `woke`
// L3  the lock screen's Play, then a pause nobody asked for 5 s later: `remote_play` "paused again" with the time to
//     sound, the sleep it ended and the pause's source, and a `pause` report with the same source
// L4  the lock screen's Play that keeps playing: `remote_play` "playing" after 15 s with the time to sound
// L5  the lock screen's Play that never moves: `remote_play` "no sound" after 10 s
// L6  the page's own pause() names its caller in the `pause` report
// L7  (#1223 r1) the page slept during the look after a lock-screen Play: `remote_play` "slept", no "no sound"
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const beat = (fn) => fn.toString().includes('SLEEP_MS');

function reports(t) {
  const posted = [], api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (url.endsWith('/diagnostic')) posted.push(opts.json);
    return api(url, opts);
  };
  return posted;
}
const of = (posted, event) => posted.filter((r) => r.event === event);

// A film playing at 600 s with the lock screen's handlers and the sleep beat kept; `userAgent` an iPhone's or Chrome's.
async function playing({ userAgent = 'Chrome test' } = {}) {
  const handlers = {};
  const session = { setActionHandler: (a, f) => { handlers[a] = f; }, setPositionState() {}, playbackState: 'none' };
  const t = harness.player({ position: 600, intervals: beat,
    context: { navigator: { vendor: 'Google Inc.', userAgent, mediaSession: session } } });
  await t.open();
  await t.answer();
  await t.plays(600);
  const v = t.video();
  v.readyState = 4;
  const posted = reports(t);
  return { t, v, handlers, posted };
}
// Paused by something that is not the page (WebKit, the system): the element's own pause, no pause() call.
const systemPause = async (t, v) => { v.paused = true; v.emit('pause'); await t.flush(); };
// The film plays on for `ms`, its time moving with the clock.
const moves = async (t, v, ms) => {
  for (let s = 0; s < ms; s += 250) { v.currentTime += 0.25; await t.advance(250, { answer: false }); }
};

test('L1 the page slept 200 s: `woke` with the sleep, where it was seen and whether it played', async () => {
  const { t, posted } = await playing();
  await t.sleep(200000);
  const woke = of(posted, 'woke');
  assert.equal(woke.length, 1, 'one `woke` for the sleep');
  assert.ok(woke[0].waited_ms >= 200000 && woke[0].waited_ms < 203000, `the sleep's length (${woke[0].waited_ms} ms)`);
  assert.equal(woke[0].trigger, 'visible');
  assert.equal(woke[0].reason, 'playing');
  await t.advance(10000, { answer: false });
  assert.equal(of(posted, 'woke').length, 1, 'the beat after the wake is no sleep');
});

test('L2 a desktop browser\'s hidden tab: no `woke` (throttled timers, no sleep)', async () => {
  const { t, posted } = await playing();
  t.document.hidden = true;
  await t.sleep(60000);
  assert.equal(of(posted, 'woke').length, 0);
});

test('L3 Play on the lock screen, then a pause nobody asked for: `remote_play` "paused again" and its `pause`', async () => {
  const { t, v, handlers, posted } = await playing();
  await systemPause(t, v);
  await t.sleep(200000);
  handlers.play();
  await t.flush();
  assert.equal(v.paused, false, 'the lock screen\'s Play plays');
  await moves(t, v, 5000);
  await systemPause(t, v);
  const [remote] = of(posted, 'remote_play');
  assert.ok(remote, '`remote_play` reported');
  assert.equal(remote.reason, 'paused again');
  assert.equal(remote.paused_by, 'system');
  assert.ok(remote.resume_ms > 0 && remote.resume_ms <= 500, `time to sound (${remote.resume_ms} ms)`);
  assert.ok(remote.woke_ms >= 200000, `the sleep it ended (${remote.woke_ms} ms)`);
  assert.ok(remote.waited_ms >= 4000 && remote.waited_ms <= 5500, `played for (${remote.waited_ms} ms)`);
  const pauses = of(posted, 'pause');
  assert.equal(pauses.length, 1, 'the pause after the press is reported (the one before was in sight, not after a press)');
  assert.equal(pauses[0].paused_by, 'system');
  assert.match(pauses[0].reason, /^ahead \d+\.\d$/);
});

test('L4 Play on the lock screen that keeps playing: `remote_play` "playing" after 15 s', async () => {
  const { t, v, handlers, posted } = await playing();
  await systemPause(t, v);
  handlers.play();
  await t.flush();
  await moves(t, v, 16000);
  const remote = of(posted, 'remote_play');
  assert.equal(remote.length, 1);
  assert.equal(remote[0].reason, 'playing');
  assert.ok(remote[0].resume_ms > 0 && remote[0].resume_ms <= 500);
  assert.equal(remote[0].woke_ms, null, 'no sleep before this press');
});

test('L5 Play on the lock screen that never moves: `remote_play` "no sound" after 10 s', async () => {
  const { t, v, handlers, posted } = await playing();
  await systemPause(t, v);
  handlers.play();
  await t.flush();
  await t.advance(9500, { answer: false });
  assert.equal(of(posted, 'remote_play').length, 0, 'not before 10 s');
  await t.advance(1000, { answer: false });
  const remote = of(posted, 'remote_play');
  assert.equal(remote.length, 1);
  assert.equal(remote[0].reason, 'no sound');
  assert.equal(remote[0].resume_ms, null);
});

test('L6 the page\'s own pause() out of sight names its caller', async () => {
  const { t, v, posted } = await playing();
  t.document.hidden = true;
  (function holdForTest() { v.pause(); })();
  v.emit('pause');
  await t.flush();
  const [pause] = of(posted, 'pause');
  assert.ok(pause, '`pause` reported for a hidden page');
  assert.equal(pause.paused_by, 'hold');
  assert.equal(pause.trigger, 'hidden');
  assert.match(pause.reason, /^ahead \d+\.\d holdForTest:\d+$/);
});

test('L7 (#1223 r1) the page slept during the look after the lock screen\'s Play: `remote_play` "slept", not "no sound"', async () => {
  const { t, v, handlers, posted } = await playing();
  await systemPause(t, v);
  handlers.play();
  await t.flush();
  await t.sleep(200000); // no pause event: the page's JS stops with it
  const remote = of(posted, 'remote_play');
  assert.equal(remote.length, 1);
  assert.equal(remote[0].reason, 'slept', 'before: "no sound", a warning, with the sleep in it');
  assert.equal(remote[0].resume_ms, null);
});
