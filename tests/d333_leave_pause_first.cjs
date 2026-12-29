'use strict';
// Bugfinder #333 (docs/IOS-PLAYBACK.md "#333: iOS pauses before the page says hidden"). The real openPlayer in the
// shared harness. Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d333_leave_pause_first.cjs
// On the iPhone web app iOS pauses the film itself 3-62 ms BEFORE the page says hidden (the test iPhone, six returns).
// The player took that pause for the viewer's, so the leave was marked "not playing", and every second return (the one
// where the page showed before iOS played it again, its picture gone) was rebuilt held paused ("wake paused reattach").
// Now that pause is the leave's own: back, it plays on. A Pause pressed (button, lock screen, headset) stays paused; a
// pause of iOS's further back than a leave's (AirPods out, a call) stays paused; 30 minutes away and PiP as before.
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const SPOT = 554.8;

function apple(mediaSession = null) {
  const t = harness.player({ apple: true, position: SPOT, info: { mode: 'remux', audio: [{ codec: 'aac', channels: 6, default: true }] },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8?playback_token=T${i}`, start: 0, timeline: 'vod' }),
    context: mediaSession ? { navigator: { vendor: 'Apple Computer, Inc.', userAgent: 'iPhone Safari', mediaSession } } : {} });
  t.Element.prototype.getContext = function getContext() { return { drawImage: () => {}, getImageData: () => ({ data: [1, 2, 3, 255] }) }; };
  t.reports = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { if (/\/diagnostic$/.test(url)) t.reports.push(opts.json); return api(url, opts); };
  t.ctx.fetch = async () => ({ ok: true, status: 200, headers: { get: () => null }, text: async () => '#EXTM3U\n' });
  return t;
}
const fire = async (t, name) => { for (const fn of t.docListeners.get(name) || []) fn({}); await t.flush(); };
const lockScreen = () => ({ handlers: {}, metadata: null, playbackState: 'none', setActionHandler(action, fn) { this.handlers[action] = fn; },
  setPositionState() {} });

// Playing at SPOT (its `play` event as a browser fires it); `before(t, v)` happens just before the leave (iOS's own
// pause, a press, AirPods out); `gap` ms later the page says hidden. Away `away` ms; on coming back the page shows
// first and the picture is gone (WebKit took the hidden page's decoders: no picture size, nothing buffered), or, with
// `playsFirst`, iOS plays the surviving element before the page shows and its decoder fails just after.
async function leave(t, { before, gap = 40, away = 10000, playsFirst = false, pip = false, hiddenFirst = false } = {}) {
  await t.open(); await t.answer(); await t.plays(SPOT);
  const v = t.video();
  Object.assign(v, { videoWidth: 1920, videoHeight: 1080, readyState: 4, seeking: false });
  Object.assign(t.elements.find((e) => e.kids?.includes?.(v)), { clientWidth: 390, clientHeight: 844 });
  v.emit('play'); v.emit('playing'); await t.flush();
  if (pip) v.webkitPresentationMode = 'picture-in-picture';
  if (hiddenFirst) t.document.hidden = true; // the page already says hidden, its visibilitychange not yet fired
  await before(t, v);
  await t.advance(gap);
  t.document.hidden = true; await fire(t, 'visibilitychange');
  await t.advance(away);
  if (playsFirst) { v.paused = false; v.emit('play'); await t.flush(); }
  else Object.assign(v, { videoWidth: 0, readyState: 0 }); // the picture gone with the decoders
  if (pip) v.webkitPresentationMode = 'inline';
  t.document.hidden = false; await fire(t, 'visibilitychange');
  await t.flush();
  if (playsFirst) { await t.decodeError(); await t.flush(); }
  Object.assign(v, { videoWidth: 1920, videoHeight: 1080, readyState: 4 }); v.currentTime = 0;
  v.emit('loadedmetadata'); await t.flush(); await t.advance(1000);
  return v;
}
const iosPause = async (t, v) => { v.pause(); v.emit('pause'); await t.flush(); }; // no press: iOS's own
const reason = (t) => t.reports.filter((r) => r.event === 'left_reload').map((r) => r.reason).join(', ');

test('#333 iOS pauses as the app goes, the page shows first, its picture gone: it plays on (before: "wake paused reattach")', async () => {
  const t = apple();
  const v = await leave(t, { before: iosPause });
  assert.equal(reason(t), 'wake reattach', 'rebuilt playing, not held');
  assert.equal(v.currentTime, SPOT, 'at the spot');
  assert.equal(v.paused, false, 'before #333: iOS\'s pause 40 ms before hidden counted as the viewer\'s, and it stayed paused');
});

test('#333 iOS pauses as the app goes and plays it again before the page shows, then the picture fails: it plays on', async () => {
  const t = apple();
  const v = await leave(t, { before: iosPause, playsFirst: true });
  assert.equal(v.paused, false);
});

test('#333 the page flips hidden, iOS pauses 3 ms later, then visibilitychange fires: it plays on (phone return 5 of 6)', async () => {
  const t = apple();
  const v = await leave(t, { before: iosPause, gap: 3, hiddenFirst: true });
  assert.equal(reason(t), 'wake reattach', 'rebuilt playing, not held');
  assert.equal(v.paused, false, 'before: a pause with the page already hidden was the viewer\'s ("wake paused reattach")');
});

test('#333 Pause pressed (the player\'s button), then Home at once: it stays paused', async () => {
  const t = apple();
  const v = await leave(t, { gap: 20, before: async (tt, vv) => {
    const button = tt.elements.find((e) => e.tag === 'button' && !e.hidden && /^(Play|Pause)$/.test(tt.labelOf(e)));
    assert.ok(button, `the play/pause button (${tt.buttons().join(', ')})`);
    button.emit('click'); await tt.flush();
    assert.equal(vv.paused, true);
    vv.emit('pause'); await tt.flush(); // as a browser fires it
  } });
  assert.equal(v.paused, true, 'nothing plays unasked');
  assert.match(reason(t), /paused/);
});

test('#333 Pause from the lock screen or a headset (media session), then Home at once: it stays paused', async () => {
  const session = lockScreen();
  const t = apple(session);
  const v = await leave(t, { gap: 20, before: async (tt, vv) => {
    assert.ok(session.handlers.pause, 'the player answers the lock screen\'s Pause');
    session.handlers.pause(); await tt.flush();
    assert.equal(vv.paused, true);
    vv.emit('pause'); await tt.flush();
  } });
  assert.equal(v.paused, true, 'nothing plays unasked');
});

test('#333 iOS paused it 2 s before Home (AirPods out, a call): it stays paused, never sound out loud', async () => {
  const t = apple();
  const v = await leave(t, { before: iosPause, gap: 2000 });
  assert.equal(v.paused, true, 'a pause that far back is no leave\'s: paused, as before');
  assert.match(reason(t), /paused/);
});

test('#333 iOS pauses as the app goes, away longer than 30 minutes: back paused at its spot (#231 r2, unchanged)', async () => {
  const t = apple();
  const v = await leave(t, { before: iosPause, away: 31 * 60 * 1000 });
  assert.equal(v.paused, true, 'nothing aloud when the phone is opened hours later');
  assert.equal(v.currentTime, SPOT);
});

test('#333 paused in the PiP window, then Home at once: it stays paused (a pause in PiP is the person\'s, unchanged)', async () => {
  const t = apple();
  const v = await leave(t, { before: iosPause, pip: true });
  assert.equal(v.paused, true);
});

test('#333 r2 (desk): the film ends, Home within 300 ms: it stays ended, never replays from 0', async () => {
  const t = apple();
  const v = await leave(t, { gap: 20, before: (tt) => tt.toEnd(5657.12) }); // the session's own timeline (start 0): the film's real end
  assert.equal(v.paused, true, 'an end is no leave\'s pause: nothing replays unasked');
  assert.doesNotMatch(reason(t), /^wake reattach$/, 'not rebuilt playing');
});
