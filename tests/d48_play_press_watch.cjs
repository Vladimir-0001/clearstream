'use strict';
// Day 48 (bugfinder #246; docs/IOS-PLAYBACK.md "Day 48: a Play press that does nothing"). The owner pressed Play and
// nothing happened: no picture, no spinner, no message. The element's play() was refused or the film sat still with
// its data there, and every caller swallows play()'s refusal. These run app.js's real openPlayer
// (tests/player_harness.js) with the press watch's interval kept.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d48_play_press_watch.cjs
// W1  a play() refused with anything but NotAllowedError: one rebuild (play_stuck "rebuilt"), then the big Play
//     (play_stuck "gave up"); never a second rebuild for that press
// W2  NotAllowedError: the big Play at once, with focus; nothing reported
// W3  readyState under 3 (really waiting for data): left alone, no report; the ring goes after the watch's limit
// W4  data there and the time still for 3 s: rebuilt, and the rebuild plays; still for 3 s more: gave up, paused
// W5  the viewer's Pause during the watch ends it quietly
// W6  the time moving ends the watch: the ring goes, nothing is reported; the lock screen's Play is watched too
// W7  an older play()'s refusal that arrives late is not the press's: nothing is rebuilt
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const keepWatch = (fn) => fn.toString().includes('pressWatch !== w');
const playButton = (t) => t.elements.find((e) => e.tag === 'button' && /player-touch-hide/.test(e.attrs.class ?? '')
  && /^(Play|Pause)$/.test(e.getAttribute('aria-label') ?? ''));
const bigPlay = (t) => t.elements.find((e) => e.attrs?.class === 'icon-btn player-big');
const busy = (t) => playButton(t).getAttribute('aria-busy') === 'true';
const named = (name) => Object.assign(new Error(name), { name });

function reports(t) {
  const posted = [], api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (url.endsWith('/diagnostic')) posted.push(opts.json);
    return api(url, opts);
  };
  return posted;
}
const stuckReports = (posted) => posted.filter((r) => r.event === 'play_stuck');

// A film that played, then the viewer's Pause; `context` for the lock screen's handlers. The player wraps the
// element's play() when it opens, so the browser's answer is set on the prototype first: `ctl.play` (null: the
// harness's own play()) answers every later call.
async function pausedFilm({ context } = {}) {
  const t = harness.player({ position: 600, intervals: keepWatch, ...(context ? { context } : {}) });
  const proto = t.Element.prototype, real = proto.play, ctl = { play: null };
  proto.play = function play() { return ctl.play ? ctl.play.call(this) : real.call(this); };
  await t.open();
  await t.answer();
  await t.flush();
  const v = t.video();
  v.readyState = 4;
  assert.equal(v.paused, false, 'the start plays');
  playButton(t).emit('click', { detail: 1 });
  await t.flush();
  assert.equal(v.paused, true, 'the viewer paused it');
  const posted = reports(t);
  return { t, v, posted, ctl };
}

const press = async (t) => { playButton(t).emit('click', { detail: 1 }); await t.flush(); };

test('W1 a refused play() (not NotAllowedError): one rebuild, then the big Play; never a second rebuild', async () => {
  const { t, v, posted, ctl } = await pausedFilm();
  ctl.play = () => Promise.reject(named('NotSupportedError'));
  await press(t);
  assert.equal(busy(t), true, 'the ring turns at once');
  await t.advance(500, { answer: false }); // the rebuild's session not answered yet
  const first = stuckReports(posted);
  assert.equal(first.length, 1, 'the refusal is reported');
  assert.equal(first[0].error, 'NotSupportedError');
  assert.match(first[0].reason, /^rebuilt, /);
  await t.advance(2000); // the rebuild's session is answered; its play() is refused too
  const all = stuckReports(posted);
  assert.equal(all.length, 2);
  assert.match(all[1].reason, /^gave up, paused/);
  assert.equal(v.paused, true);
  assert.equal(busy(t), false, 'the ring goes');
  assert.equal(t.document.activeElement, bigPlay(t), 'the big Play has focus: one tap tries again');
  await t.advance(10000);
  assert.equal(stuckReports(posted).length, 2, 'one rebuild a press, no more');
});

test('W2 NotAllowedError: the big Play at once, nothing reported', async () => {
  const { t, posted, ctl } = await pausedFilm();
  ctl.play = () => Promise.reject(named('NotAllowedError'));
  await press(t);
  await t.advance(500);
  assert.deepEqual(stuckReports(posted), []);
  assert.equal(busy(t), false);
  assert.equal(t.document.activeElement, bigPlay(t));
});

test('W3 really waiting for data (readyState under 3): left alone, no report', async () => {
  const { t, v, posted } = await pausedFilm();
  v.readyState = 2;
  await press(t);
  assert.equal(v.paused, false);
  await t.advance(10000, { answer: false });
  assert.deepEqual(stuckReports(posted), [], 'a wait for data is not a dead press');
  assert.equal(busy(t), true, 'the ring still turns while it waits');
  await t.advance(25000, { answer: false });
  assert.deepEqual(stuckReports(posted), []);
  assert.equal(busy(t), false, 'the watch ends at its limit');
});

test('W4 data there and the time still: rebuilt and played, then gave up and paused', async () => {
  const { t, v, posted } = await pausedFilm();
  const asks = t.requests.length;
  await press(t);
  assert.equal(v.paused, false, 'the press played');
  await t.advance(3500, { answer: false });
  const first = stuckReports(posted);
  assert.equal(first.length, 1);
  assert.deepEqual([first[0].error, first[0].reason], ['', 'rebuilt, playing']);
  assert.ok(t.requests.length > asks, 'the rebuild asks for its session');
  await t.answer();
  await t.flush();
  v.readyState = 4;
  assert.equal(v.paused, false, 'the rebuild plays');
  assert.equal(busy(t), true);
  await t.advance(3500, { answer: false });
  const all = stuckReports(posted);
  assert.equal(all.length, 2);
  assert.match(all[1].reason, /^gave up, /);
  assert.equal(v.paused, true, 'it rests paused');
  assert.equal(busy(t), false);
  assert.equal(t.document.activeElement, bigPlay(t));
});

test('W5 the viewer\'s Pause ends the watch quietly', async () => {
  const { t, v, posted } = await pausedFilm();
  await press(t);
  await t.advance(1000, { answer: false });
  await press(t); // Pause
  assert.equal(v.paused, true);
  assert.equal(busy(t), false);
  await t.advance(10000, { answer: false });
  assert.deepEqual(stuckReports(posted), []);
});

test('W6 the time moving ends the watch; the lock screen\'s Play is watched the same way', async () => {
  const handlers = {};
  const session = { setActionHandler: (a, f) => { handlers[a] = f; }, setPositionState() {}, playbackState: 'none' };
  const { t, v, posted } = await pausedFilm({ context: { navigator: { vendor: 'Google Inc.', userAgent: 'Chrome test', mediaSession: session } } });
  handlers.play();
  await t.flush();
  assert.equal(v.paused, false);
  assert.equal(busy(t), true, 'the lock screen\'s Play turns the ring too');
  v.currentTime += 0.5;
  v.emit('timeupdate');
  assert.equal(busy(t), false, 'it plays: the ring goes');
  await t.advance(10000, { answer: false });
  assert.deepEqual(stuckReports(posted), []);
});

test('W7 an older play()\'s late refusal is not the press\'s', async () => {
  const { t, v, posted, ctl } = await pausedFilm();
  let refuseOld;
  ctl.play = () => new Promise((_, reject) => { refuseOld = reject; });
  v.play(); // a play() from before the press, still pending
  ctl.play = null;
  v.readyState = 2; // the press then waits for data
  await press(t);
  refuseOld(named('NotSupportedError'));
  await t.advance(2000, { answer: false });
  assert.deepEqual(stuckReports(posted), [], 'nothing rebuilt for an old call');
  assert.equal(busy(t), true);
});

// The server's /stats for the player's session: `says(session)`, the answer (null: none). Returns the sessions asked.
function serverSays(t, says) {
  const asked = [], api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    const m = /^\/api\/media\/hls\/([^/?]+)\/stats$/.exec(url);
    if (m) { asked.push(m[1]); return Promise.resolve(says(m[1])); }
    return api(url, opts);
  };
  return asked;
}
const moves = async (t, v) => { v.readyState = 4; v.currentTime += 1; v.emit('timeupdate'); await t.flush(); };

test('W8 #238 the playlist only, no init since the press: rebuilt once, and the rebuild plays', async () => {
  const { t, v, posted } = await pausedFilm();
  const asked = serverSays(t, () => ({ timeline: 'vod', produced: 3, asked_ago: 600 })); // its last ask: before the press
  v.readyState = 1;
  await press(t);
  await t.advance(7500, { answer: false });
  assert.deepEqual(stuckReports(posted), [], 'nothing before 8 s');
  assert.deepEqual(asked, [], 'the server not asked yet either');
  await t.advance(1000, { answer: false });
  const first = stuckReports(posted);
  assert.equal(first.length, 1);
  assert.equal(first[0].reason, 'rebuilt, playing, nothing asked');
  await t.answer();
  await t.flush();
  await moves(t, v);
  assert.equal(v.paused, false, 'the rebuild plays');
  assert.equal(busy(t), false, 'the ring goes');
  await t.advance(30000, { answer: false });
  assert.equal(stuckReports(posted).length, 1, 'once a press');
});

test('W9 #238 a slow line (an init asked, the data 15 s late): never rebuilt', async () => {
  const { t, v, posted } = await pausedFilm();
  const asked = serverSays(t, () => ({ timeline: 'vod', produced: 3, asked_ago: 2 })); // asked after the press
  v.readyState = 1;
  await press(t);
  await t.advance(15000, { answer: false });
  assert.deepEqual(stuckReports(posted), [], 'a slow answer is not a dead press');
  assert.equal(asked.length, 1, 'asked once: something was asked, today\'s rules from there');
  assert.equal(busy(t), true, 'the ring still turns');
  await moves(t, v);
  assert.equal(busy(t), false);
  await t.advance(20000, { answer: false });
  assert.deepEqual(stuckReports(posted), []);
});

test('W10 #238 a conversion starting (nothing made yet): never rebuilt', async () => {
  const { t, v, posted } = await pausedFilm();
  const asked = serverSays(t, () => ({ timeline: 'event', produced: 0, asked_ago: null }));
  v.readyState = 1;
  await press(t);
  await t.advance(35000, { answer: false });
  assert.deepEqual(stuckReports(posted), [], 'a conversion\'s start is not a dead press');
  assert.ok(asked.length >= 2, 'asked again while it starts');
  assert.equal(busy(t), false, 'the watch ends at its limit, as before');
});

test('W11 #238 the second try asks nothing either: the big Play and one short line', async () => {
  const { t, v, posted } = await pausedFilm();
  const asked = serverSays(t, () => ({ timeline: 'vod', produced: 3, asked_ago: null }));
  v.readyState = 1;
  await press(t);
  await t.advance(8500, { answer: false });
  assert.equal(stuckReports(posted).length, 1);
  await t.answer();
  await t.flush();
  v.readyState = 1;
  const rebuilt = asked.length;
  await t.advance(7000, { answer: false });
  assert.equal(stuckReports(posted).length, 1, 'the rebuild\'s own 8 s');
  await t.advance(2000, { answer: false });
  const all = stuckReports(posted);
  assert.equal(all.length, 2);
  assert.match(all[1].reason, /^gave up, .*nothing asked$/);
  assert.notEqual(asked.at(-1), asked[rebuilt - 1], 'the rebuild\'s session was asked');
  assert.equal(v.paused, true);
  assert.equal(busy(t), false);
  assert.equal(t.document.activeElement, bigPlay(t), 'the big Play');
  assert.match(t.note(), /Didn’t start\. Press Play to try again\./, 'one short line');
  await press(t); // a new press: the line goes
  assert.doesNotMatch(t.note(), /Didn’t start/);
});
