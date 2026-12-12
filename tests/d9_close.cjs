'use strict';
// Day 9, graceful-close team (docs/IOS-PLAYBACK.md "Day 9: closing without saying goodbye"). The owner: "most errors
// come from a no graceful close". The real openPlayer in the player harness (tests/player_harness.js).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d9_close.cjs
// G1  leaving the page with the film paused parks its native-VOD session at once: POST …/park, keepalive, once a leave
// G2  iOS pauses a hidden page's video itself (after visibilitychange): parked then; PiP and a film playing out of
//     sight are never parked (day 34: an event-HLS session is, kept 10 min by the NAS)
// G3  closing the page (pagehide, not kept) still ends it (DELETE, keepalive), with no park first; a page kept for Back
//     (pagehide persisted) is parked
// G4  while parked, the paused player's 30 s probe doesn't revive it out of sight; coming back asks once (revives it)
// G5  a session that ended while the page was away: the words on coming back are the leave's, not "Reconnecting…"
// G6  a film playing when the link dropped comes back playing once the link does (every try after the first read the
//     load's own detach as the viewer's pause, and the film came back paused, with no word)
// G7  one probe of the session at a time, and none (nor a DELETE) once it answered gone: back after a long leave, one
//     404 (it was two, and a DELETE of the gone session)
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const SPOT = 600;
const vodSession = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8?playback_token=t${i}`, start: 0, timeline: 'vod' });

// The owner's iPhone app: Apple's HLS, greedy playback through hls.js on ManagedMediaSource, a native-VOD session.
function iphone(options = {}) {
  const feed = { name: 'clearstream-frag:1', stored: 0, position() {}, start() {}, destroy() {}, ranges: () => [] };
  const winListeners = new Map();
  const t = harness.player({ apple: true, position: SPOT, session: vodSession, ...options,
    intervals: options.intervals ?? ((fn) => fn.toString().includes('probeSession')),
    context: { greedyWanted: () => true, greedyFeed: () => feed, ...options.context } });
  t.ctx.window.ManagedMediaSource = class {};
  t.ctx.window.addEventListener = (name, fn) => winListeners.set(name, [...(winListeners.get(name) || []), fn]);
  t.winListeners = winListeners;
  t.calls = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { t.calls.push({ url, method: opts.method ?? 'GET', keepalive: !!opts.keepalive }); return api(url, opts); };
  t.parks = () => t.calls.filter((c) => /\/park$/.test(c.url));
  t.deletes = () => t.calls.filter((c) => c.method === 'DELETE' && /\/api\/media\/hls\//.test(c.url));
  return t;
}
const fireDoc = async (t, name) => { for (const fn of t.docListeners.get(name) || []) fn({}); await t.flush(); };
const fireWin = async (t, name, event) => { for (const fn of t.winListeners.get(name) || []) fn(event); await t.flush(); };
const hide = async (t) => { t.document.hidden = true; t.document.visibilityState = 'hidden'; await fireDoc(t, 'visibilitychange'); };
const show = async (t) => { t.document.hidden = false; t.document.visibilityState = 'visible'; await fireDoc(t, 'visibilitychange'); };
const pauses = async (t) => { const v = t.video(); v.paused = true; v.emit('pause'); await t.flush(); };
async function playing(t, at = SPOT) {
  await t.open();
  await t.answer();
  await t.plays(at);
}

test('G1. leaving with the film paused parks its native-VOD session at once, keepalive, once a leave', async () => {
  const t = iphone();
  await playing(t);
  await pauses(t);
  await hide(t);
  assert.deepEqual(t.parks(), [{ url: '/api/media/hls/s0/park', method: 'POST', keepalive: true }]);
  await fireDoc(t, 'freeze'); // the same leave (Chrome's page lifecycle)
  assert.equal(t.parks().length, 1, 'once a leave');
  await show(t);
  await t.plays(SPOT + 1);
  await pauses(t);
  await hide(t);
  assert.equal(t.parks().length, 2, 'the next leave parks it again');
  assert.deepEqual(t.deletes(), [], 'never ended: the viewer may come back to it');
});

test('G2. iOS pauses the hidden page\'s film itself: parked then; never in PiP or playing out of sight (event HLS too since day 34)', async () => {
  const t = iphone();
  await playing(t);
  await hide(t); // still playing: a desktop tab, or iOS about to pause it
  assert.equal(t.parks().length, 0, 'a film playing out of sight is in use');
  await pauses(t); // iOS paused it
  assert.equal(t.parks().length, 1);

  const pip = iphone();
  await playing(pip);
  pip.video().webkitPresentationMode = 'picture-in-picture';
  await hide(pip);
  await pauses(pip); // paused in the PiP window: its picture is still on screen
  assert.equal(pip.parks().length, 0, 'Picture in Picture is no leave');

  const desk = iphone({ session: (r, i) => ({ ...vodSession(r, i), timeline: 'event' }) });
  await playing(desk);
  await pauses(desk);
  await hide(desk);
  // Day 34 P0: event HLS is parked too (the NAS keeps it 10 min: app/transcode.py park_hls), where it was left to the
  // 75 s rule that ended it under a frozen phone (tests/d34_reopen.cjs).
  assert.equal(desk.parks().length, 1, 'event HLS: the NAS can\'t revive it, but keeps it for its page\'s return');
});

test('G3. closing the page still ends the session (DELETE, keepalive) with no park; a page kept for Back is parked', async () => {
  const t = iphone();
  await playing(t);
  await pauses(t);
  await fireWin(t, 'pagehide', { persisted: false });
  assert.equal(t.parks().length, 0);
  assert.deepEqual(t.deletes(), [{ url: '/api/media/hls/s0', method: 'DELETE', keepalive: true }]);

  const kept = iphone();
  await playing(kept);
  await pauses(kept);
  await fireWin(kept, 'pagehide', { persisted: true });
  assert.equal(kept.parks().length, 1, 'kept for Back: it may never come back');
  assert.deepEqual(kept.deletes(), []);
});

test('G4. while parked, the paused player\'s probe doesn\'t revive it out of sight; coming back asks once', async () => {
  const t = iphone();
  await playing(t);
  await pauses(t);
  await t.advance(31000);
  const probes = () => t.fetched.filter((u) => /\/api\/media\/hls\/s0\/index\.m3u8$/.test(u)).length;
  assert.equal(probes(), 1, 'paused on the page: its 30 s probe keeps the session');
  await hide(t);
  await t.advance(95000);
  assert.equal(probes(), 1, 'parked out of sight (a desktop tab runs its timers): no probe revives it');
  await show(t);
  assert.equal(probes(), 2, 'back: one ask, which revives it (app/vod.py revive)');
});

test('G5. a session that ended while the page was away: the leave\'s words on coming back, not "Reconnecting…"', async () => {
  // The sandbox's desktop Chrome on an event-HLS film (docs/IOS-PLAYBACK.md, the table's "paused, then away 95 s").
  let gone = false;
  const t = harness.player({ position: SPOT, playlist: () => (gone ? { ok: false, status: 404 } : { ok: true, status: 200 }) });
  await playing(t);
  await pauses(t);
  await hide(t);
  gone = true; // the NAS ended it: nobody asked anything of it for 75 s
  await show(t);
  assert.equal(t.note(), 'Loading this part again…');
  assert.doesNotMatch(t.note(), /Reconnecting/);
  await t.advance(20000);
  assert.ok(t.requests.length >= 2, 'a new session at the same spot');
  assert.equal(t.video().paused, true, 'paused, as the viewer left it');
});

test('G6. a film playing when the link dropped comes back playing once the link does', async () => {
  let offline = false;
  const t = harness.player({
    position: SPOT,
    playlist: () => { if (offline) throw new TypeError('Failed to fetch'); return { ok: true, status: 200 }; },
    session: (r, i) => (offline ? Object.assign(new Error('network'), { status: 0 })
      : { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: 'event' }),
  });
  await t.open();
  await t.answer();
  await t.plays(10);
  offline = true;
  t.client().raise({ type: 'networkError', details: 'fragLoadError', fatal: true, response: { code: 0 } });
  await t.flush();
  await t.advance(12000); // two tries fail while the link is down
  assert.ok(t.requests.length >= 2, `it tried again (${t.requests.length} session asks)`);
  offline = false;
  await t.advance(20000);
  assert.equal(t.video().paused, false, 'the film plays on: the viewer never paused it');
});

test('G7. one probe at a time: the overdue 30 s probe and the return\'s ask are one request for a gone session', async () => {
  const t = harness.player({ position: SPOT, intervals: (fn) => fn.toString().includes('probeSession') });
  await playing(t);
  await pauses(t);
  await hide(t);
  const asked = [];
  t.ctx.fetch = (url) => new Promise((resolve) => asked.push({ url, resolve }));
  await t.advance(31000); // the paused player's probe goes out as the page comes back (its timer, overdue)
  await show(t); // and the return asks too
  const probes = asked.filter((a) => /\/index\.m3u8$/.test(a.url));
  assert.equal(probes.length, 1, `one ask for the session (${probes.length})`);
  const deletes = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { if (opts.method === 'DELETE') deletes.push(url); return api(url, opts); };
  probes[0].resolve({ ok: false, status: 404, headers: { get: () => null } });
  await t.flush();
  assert.equal(t.note(), 'Loading this part again…');
  await hide(t);
  await show(t); // back again before the new session: no second ask for the gone one
  assert.equal(asked.filter((a) => /\/s0\/index\.m3u8$/.test(a.url)).length, 1, 'no second ask for a gone session');
  await t.advance(3000);
  assert.ok(t.requests.length >= 2, 'a new session at the same spot');
  assert.deepEqual(deletes, [], 'no DELETE for a session the NAS already ended');
});
