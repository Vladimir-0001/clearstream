'use strict';
// 12-28 (bugfinder #323; docs/IOS-PLAYBACK.md "12-28: Apple's player after a return"). A member's iPhone (iOS 18.7,
// the Home Screen app, a film still downloading, so Apple's own HLS player) twice lost the show after a pause and a
// return: 2.5 s after Play the player listed no audio track ("no_track") and the audio check reloaded it (about 6 s
// without the show); the second time the clock had not moved 3.1 s after the press, with data there, and the press
// watch rebuilt it. Apple's player reads its playlist again after a pause and rebuilds its tracks; its resumes in the
// field take up to ~3.6 s. These run app.js's real openPlayer (tests/player_harness.js) on Apple's player and on hls.js.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/native_resume_grace.cjs
// G1  Apple: no track 2.5 s after a return, back 2 s later: no reload, "recovered" track_back with the wait
// G2  Apple: still no track after the grace: audio_gap (trigger resume) and one reload, as before
// G3  hls.js: no track after a return is repaired at once (unchanged)
// P1  Apple: a press with data there and the clock still for 4 s, moving at 5 s: nothing rebuilt or reported
// P2  Apple: still for 6 s: rebuilt (play_stuck), as on hls.js after 3 s
// The lead's asks: the wait shows nothing alarming, and the viewer's Pause and Play again in it count at once.
// N1  Apple, the stall watchdog on, data buffered past the clock: 5.5 s still after a press: no words, no nudge, no
//     reload, only the press's ring; rebuilt at 6 s as P2
// N2  Apple, the watchdog on: the audio grace (the clock moving) says nothing either
// A1  Apple: Pause and Play again 2 s into the press's wait, the clock not moved: rebuilt with that Play
// A2  Apple: Pause and Play again in the audio grace, still no track: repaired with that Play (trigger pressed_again)
// A3  Apple: Pause and Play again after the clock moved: a normal new watch (nothing rebuilt at once)
// D1  Apple: a quick double tap (Pause 0.25 s after the Play, Play again): no rebuild, a normal new watch (desk r1)
// C1  Apple: no track after a return with two repairs already made: no 6 s grace, the cap's report at once (desk r1)
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const kept = (fn) => /pressWatch !== w|audioDue/.test(fn.toString());
const watched = (fn) => kept(fn) || fn.toString().includes('stuckSince'); // and the stall watchdog
const ranges = (list) => ({ length: list.length, start: (i) => list[i][0], end: (i) => list[i][1] });
// Every few 250 ms steps: the words shown (t.note()) and the element's clock.
async function look(t, v, ms) {
  const notes = [], times = new Set();
  for (let i = 0; i < ms / 250; i++) {
    await t.advance(250, { answer: false });
    if (t.note()) notes.push(t.note());
    times.add(v.currentTime);
  }
  return { notes, times: [...times] };
}
const playButton = (t) => t.elements.find((e) => e.tag === 'button' && /player-touch-hide/.test(e.attrs.class ?? '')
  && /^(Play|Pause)$/.test(e.getAttribute('aria-label') ?? ''));

function reports(t) {
  const posted = [], api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (url.endsWith('/diagnostic')) posted.push(opts.json);
    return api(url, opts);
  };
  return posted;
}
const hlsAsks = (t) => t.requests.length;

// A film playing past its start check with one audio track, then the viewer's Pause for 10 s and Play again.
async function returned({ apple = true, intervals = kept } = {}) {
  const t = harness.player({ apple, position: 600, intervals });
  await t.open();
  await t.answer();
  await t.flush();
  const v = t.video();
  v.readyState = 4;
  v.audioTracks = { length: 1, 0: { enabled: true } };
  assert.equal(v.paused, false, 'the start plays');
  v.emit('playing');
  await t.advance(20000, { answer: false }); // the start check: one track, healthy
  const posted = reports(t);
  v.paused = true; v.emit('pause');
  await t.advance(10000, { answer: false });
  v.paused = false; v.emit('play'); v.emit('playing');
  return { t, v, posted };
}
const events = (posted) => posted.filter((r) => ['audio_gap', 'recovered', 'still_no_audio'].includes(r.event));

test('G1 Apple: no track 2.5 s after a return, back 2 s later: no reload, recovered track_back', async () => {
  const { t, v, posted } = await returned();
  const asks = hlsAsks(t);
  v.audioTracks = { length: 0 };
  await t.advance(4500, { answer: false });
  assert.deepEqual(events(posted), [], 'no repair while Apple\'s player rebuilds its tracks');
  v.audioTracks = { length: 1, 0: { enabled: true } };
  await t.advance(1500, { answer: false });
  const got = events(posted);
  assert.deepEqual(got.map((r) => `${r.event} ${r.reason} ${r.trigger}`), ['recovered track_back resume']);
  assert.ok(got[0].waited_ms >= 1000 && got[0].waited_ms <= 4000, `waited ${got[0].waited_ms} ms`);
  assert.equal(hlsAsks(t), asks, 'nothing reloaded');
});

test('G2 Apple: still no track after the grace: audio_gap and one reload, as before', async () => {
  const { t, v, posted } = await returned();
  const asks = hlsAsks(t);
  v.audioTracks = { length: 0 };
  await t.advance(7000, { answer: false });
  assert.deepEqual(events(posted), [], 'within the grace');
  await t.advance(3000, { answer: false });
  const got = events(posted);
  assert.deepEqual(got.map((r) => `${r.event} ${r.reason} ${r.trigger}`), ['audio_gap no_track resume']);
  assert.equal(hlsAsks(t), asks + 1, 'one reload');
});

test('G3 hls.js: no track after a return is repaired at once (unchanged)', async () => {
  const { t, v, posted } = await returned({ apple: false });
  const asks = hlsAsks(t);
  v.audioTracks = { length: 0 };
  await t.advance(3000, { answer: false });
  assert.deepEqual(events(posted).map((r) => `${r.event} ${r.reason} ${r.trigger}`), ['audio_gap no_track resume']);
  assert.equal(hlsAsks(t), asks + 1, 'one reload');
});

// A film that played on Apple's player, then the viewer's Pause and a Play press with data there (readyState 4).
async function pressed({ intervals = kept } = {}) {
  const t = harness.player({ apple: true, position: 600, intervals });
  await t.open();
  await t.answer();
  await t.flush();
  const v = t.video();
  v.readyState = 4;
  v.emit('playing'); // it played a while
  for (let i = 0; i < 8; i++) { v.currentTime += 0.25; v.emit('timeupdate'); await t.advance(250, { answer: false }); }
  playButton(t).emit('click', { detail: 1 });
  await t.flush();
  assert.equal(v.paused, true, 'the viewer paused it');
  v.emit('pause');
  v.buffered = ranges([[v.currentTime - 5, v.currentTime + 40]]); // data there, 40 s of it
  await t.advance(10000, { answer: false });
  const posted = reports(t);
  playButton(t).emit('click', { detail: 1 });
  await t.flush();
  assert.equal(v.paused, false, 'the press played');
  return { t, v, posted };
}
const stuck = (posted) => posted.filter((r) => r.event === 'play_stuck');

test('P1 Apple: the clock still for 4 s after a press, moving at 5 s: nothing rebuilt or reported', async () => {
  const { t, v, posted } = await pressed();
  const asks = hlsAsks(t);
  await t.advance(4000, { answer: false });
  assert.deepEqual(stuck(posted), [], 'Apple\'s player still resuming at 4 s');
  await t.advance(1000, { answer: false });
  v.currentTime += 0.5; v.emit('timeupdate');
  await t.advance(10000, { answer: false });
  assert.deepEqual(stuck(posted), []);
  assert.equal(hlsAsks(t), asks, 'nothing rebuilt');
});

test('P2 Apple: still for 6 s after a press: rebuilt', async () => {
  const { t, posted } = await pressed();
  await t.advance(5500, { answer: false });
  assert.deepEqual(stuck(posted), [], 'not before 6 s');
  await t.advance(1000, { answer: false });
  const got = stuck(posted);
  assert.equal(got.length, 1);
  assert.match(got[0].reason, /^rebuilt, playing/);
  assert.ok(got[0].waited_ms >= 6000, `waited ${got[0].waited_ms} ms`);
});

const busy = (t) => playButton(t).getAttribute('aria-busy') === 'true';

test('N1 Apple, the watchdog on, data there: 5.5 s still after a press shows nothing alarming; rebuilt at 6 s', async () => {
  const { t, v, posted } = await pressed({ intervals: watched });
  const asks = hlsAsks(t), at = v.currentTime;
  assert.ok(busy(t), 'the press\'s ring');
  const { notes, times } = await look(t, v, 5500);
  assert.deepEqual(notes, [], 'no words while Apple\'s player resumes');
  assert.deepEqual(times, [at], 'no nudge');
  assert.equal(hlsAsks(t), asks, 'no reload');
  assert.deepEqual(stuck(posted), []);
  assert.ok(busy(t), 'the ring all along');
  await t.advance(1000, { answer: false });
  assert.match(stuck(posted)[0]?.reason ?? '', /^rebuilt, playing/, 'the press watch rebuilds at 6 s');
});

test('N2 Apple, the watchdog on: the audio grace says nothing', async () => {
  const { t, v, posted } = await returned({ intervals: watched });
  v.buffered = ranges([[v.currentTime - 5, v.currentTime + 60]]);
  v.audioTracks = { length: 0 };
  const notes = [];
  for (let i = 0; i < 22; i++) { // 5.5 s, the clock moving with the picture
    v.currentTime += 0.25; v.emit('timeupdate');
    await t.advance(250, { answer: false });
    if (t.note()) notes.push(t.note());
  }
  assert.deepEqual(notes, []);
  assert.deepEqual(events(posted), []);
});

// The viewer's Pause and Play on the player's button (their events as a browser fires them).
async function again(t, v) {
  playButton(t).emit('click', { detail: 1 });
  await t.flush();
  assert.equal(v.paused, true, 'paused');
  v.emit('pause');
  await t.advance(500, { answer: false });
  playButton(t).emit('click', { detail: 1 });
  await t.flush(); // a Play that rebuilds reloads the element (paused until the new load plays)
  if (!v.paused) { v.emit('play'); v.emit('playing'); }
}

test('A1 Apple: Pause and Play again 2 s into the press\'s wait, the clock not moved: rebuilt with that Play', async () => {
  const { t, v, posted } = await pressed();
  const asks = hlsAsks(t);
  await t.advance(2000, { answer: false });
  await again(t, v);
  const got = stuck(posted);
  assert.equal(got.length, 1, 'at once');
  assert.match(got[0].reason, /^rebuilt, .*pressed again$/);
  assert.ok(got[0].waited_ms < 250, `waited ${got[0].waited_ms} ms`);
  assert.equal(hlsAsks(t), asks + 1, 'one reload');
});

test('A2 Apple: Pause and Play again in the audio grace, still no track: repaired with that Play', async () => {
  const { t, v, posted } = await returned();
  const asks = hlsAsks(t);
  v.audioTracks = { length: 0 };
  await t.advance(3000, { answer: false }); // the grace began at 2.5 s
  assert.deepEqual(events(posted), []);
  await again(t, v);
  await t.advance(1000, { answer: false });
  assert.deepEqual(events(posted).map((r) => `${r.event} ${r.reason} ${r.trigger}`), ['audio_gap no_track pressed_again']);
  assert.equal(hlsAsks(t), asks + 1, 'one reload');
});

test('A3 Apple: Pause and Play again after the clock moved: a normal new watch', async () => {
  const { t, v, posted } = await pressed();
  await t.advance(2000, { answer: false });
  v.currentTime += 0.5; v.emit('timeupdate'); // it played
  await again(t, v);
  await t.advance(4000, { answer: false });
  assert.deepEqual(stuck(posted), [], 'nothing rebuilt at once');
  assert.ok(busy(t), 'its own watch');
});

test('D1 Apple: Pause 0.25 s after the Play and Play again: no rebuild, a normal new watch', async () => {
  const { t, v, posted } = await pressed();
  const asks = hlsAsks(t);
  await t.advance(250, { answer: false });
  await again(t, v);
  await t.advance(4000, { answer: false });
  assert.deepEqual(stuck(posted), [], 'a double tap is no dead press');
  assert.equal(hlsAsks(t), asks, 'nothing rebuilt');
  assert.ok(busy(t), 'its own watch');
});

test('C1 Apple: no track after a return, two repairs already made: the cap\'s report at once, no grace', async () => {
  const { t, v, posted } = await returned();
  for (let i = 0; i < 2; i++) { // two returns, each with no track past its grace: repaired (one reload each)
    if (i) { v.paused = true; v.emit('pause'); await t.advance(2000, { answer: false }); v.paused = false; v.emit('play'); v.emit('playing'); }
    v.audioTracks = { length: 0 };
    await t.advance(10000, { answer: false });
    v.paused = false; v.readyState = 4; v.audioTracks = { length: 1, 0: { enabled: true } }; v.emit('playing');
    await t.advance(3000, { answer: false });
  }
  const gaps = events(posted).filter((r) => r.event === 'audio_gap').length;
  assert.equal(gaps, 2, `two repairs: ${JSON.stringify(events(posted).map((r) => r.event))}`);
  const asks = hlsAsks(t);
  v.paused = true; v.emit('pause');
  await t.advance(2000, { answer: false });
  v.paused = false; v.emit('play'); v.emit('playing');
  v.audioTracks = { length: 0 };
  await t.advance(3000, { answer: false });
  assert.deepEqual(events(posted).filter((r) => r.event === 'still_no_audio').map((r) => `${r.reason} ${r.trigger}`), ['no_track resume']);
  assert.equal(hlsAsks(t), asks, 'no third reload');
});
