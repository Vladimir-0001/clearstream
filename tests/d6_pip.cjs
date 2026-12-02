// Day 6, PiP team (docs/IOS-PLAYBACK.md "Day 6: Picture in Picture on phones"). The owner (2026-11-22 03:42 UTC,
// iPhone, iOS 18.7, the Home Screen web app by every sign: greedy playback is on by default only there): "pip doesn't
// work on mobile browser". WebKit was asked whether it can do PiP before the element had a media player (always no), so
// the button fell back to document.pictureInPictureEnabled, which says yes in a Home Screen web app where PiP can't
// start (WebKit bug 303885). The "Keep playing in PiP when I leave the app" setting asked for PiP from visibilitychange,
// which no browser honours. And when the owner came back, an audio check ran while a re-encode was still starting, saw
// no audio track yet and reloaded the film at 0:00, twice. The real openPlayer in the shared harness
// (tests/player_harness.js), with WebKit's presentation modes (`webkitSupportsPresentationMode`,
// `webkitSetPresentationMode`, `webkitpresentationmodechanged`) or the standard API faked on the element.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d6_pip.cjs
// P1  iPhone Safari, greedy (ManagedMediaSource): WebKit says it can do PiP only once the element has a media player, so
//     the button is decided at each load's metadata; a tap asks WebKit within the gesture; nothing reloads
// P2  a Home Screen web app (WebKit bug 303885): pictureInPictureEnabled says yes, the prefixed probe no: no button
// P3  leaving the app asks for no PiP (no browser starts it from visibilitychange); nothing registered on Apple devices
// P4  Chrome on a desktop, setting on: Chrome's own leave-the-tab action asks for PiP; cleared when the player closes
// P5  Android Chrome (the standard API, MediaSource): the button asks for PiP; no leave-the-tab action (fullscreen only)
// P6  the audio check never judges a load still under way (no "no_track", no reload at 0:00)
// P7  autoPipOffered: only a desktop browser whose Media Session knows "enterpictureinpicture"
const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const SPOT = 554.8; // 9:14, where the owner's film was
const vodSession = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: 'vod' });
const OFFERED = ['function autoPipOffered(', '\n// ----- Greedy cache'];
const loadOffered = (ctx) => vm.runInContext(harness.between(...OFFERED), ctx);

// WebKit's presentation modes on the element. `player`: whether WebKit's probe says yes once the element has a media
// player (after its metadata, `hasPlayer`); false for a Home Screen web app. `asked` keeps the modes the page asked for.
function webkitPip(t, { player = true } = {}) {
  t.asked = [];
  t.standard = [];
  Object.assign(t.Element.prototype, {
    webkitSupportsPresentationMode(mode) { return !!this.hasPlayer && player && (mode === 'picture-in-picture' || mode === 'inline'); },
    webkitSetPresentationMode(mode) {
      t.asked.push(mode);
      if (!this.hasPlayer || !player) return; // WebKit returns silently
      this.webkitPresentationMode = mode;
      this.emit('webkitpresentationmodechanged');
    },
    // WebKit has the standard API too; in a Home Screen web app it fails (NotSupportedError).
    requestPictureInPicture() {
      t.standard.push('picture-in-picture');
      return Promise.reject(Object.assign(new Error('Not supported'), { name: 'NotSupportedError' }));
    },
  });
  t.document.pictureInPictureEnabled = true; // what WebKit says even where PiP can't start (bug 303885)
}
// The standard API (Chrome on Android and desktop).
function standardPip(t) {
  t.asked = [];
  t.document.pictureInPictureEnabled = true;
  t.Element.prototype.requestPictureInPicture = function requestPictureInPicture() {
    t.asked.push('picture-in-picture');
    t.document.pictureInPictureElement = this;
    this.emit('enterpictureinpicture');
    return Promise.resolve({});
  };
}
// A Media Session that knows `actions` (setActionHandler throws a TypeError for any other, as browsers do).
function mediaSession(actions = ['play', 'pause', 'seekto', 'seekbackward', 'seekforward', 'enterpictureinpicture']) {
  const handlers = new Map();
  return {
    handlers,
    setActionHandler(action, fn) {
      if (!actions.includes(action)) throw new TypeError(`unknown action ${action}`);
      if (fn) handlers.set(action, fn); else handlers.delete(action);
    },
    setPositionState() {},
  };
}

// The owner's iPhone: Apple's HLS available (nativeHls), greedy playback on ManagedMediaSource.
function iphoneGreedy(options = {}) {
  const feed = { name: 'clearstream-frag:1', stored: 666, position() {}, start() {}, destroy() { this.destroyed = true; }, ranges: () => [] };
  const t = harness.player({ apple: true, position: SPOT, session: vodSession, info: { mode: 'remux', audio: [{ codec: 'aac', channels: 6, default: true }] },
    ...options, context: { greedyWanted: () => true, greedyFeed: () => feed, autoPip: () => !!options.autoPip, ...options.context } });
  t.ctx.window.ManagedMediaSource = class {};
  loadOffered(t.ctx);
  t.feed = feed;
  return t;
}
const pipButton = (t) => t.elements.find((e) => e.attrs?.['aria-label'] === 'Mini player'); // day 29: named as shown
// The element gets its media player (hls.js attached its MediaSource) and its metadata, then plays at `at`.
async function playing(t, at = SPOT) {
  await t.open();
  await t.answer();
  const v = t.video();
  v.hasPlayer = true;
  v.readyState = 1;
  v.emit('loadedmetadata');
  await t.plays(at);
}

test('P1. iPhone Safari, greedy: the button is decided at the metadata; a tap asks WebKit; nothing reloads', async () => {
  const t = iphoneGreedy();
  webkitPip(t);
  await t.open();
  assert.equal(pipButton(t).hidden, true, 'no media player yet: WebKit can\'t say');
  await t.answer();
  const v = t.video();
  assert.equal(t.clients.length, 1, 'hls.js on ManagedMediaSource');
  v.hasPlayer = true;
  v.readyState = 1;
  v.emit('loadedmetadata');
  assert.equal(pipButton(t).hidden, false, 'WebKit offers PiP for this element');
  await t.plays(SPOT);
  const before = t.requests.length;
  pipButton(t).emit('click');
  await t.flush();
  assert.deepEqual(t.asked, ['picture-in-picture'], 'asked within the tap, the prefixed way');
  assert.deepEqual(t.standard, [], 'not the standard API that fails in a Home Screen app');
  assert.equal(v.webkitPresentationMode, 'picture-in-picture');
  assert.equal(t.requests.length, before, 'no new session');
  assert.equal(t.clients[0].destroyed, false, 'hls.js plays on in PiP');
  pipButton(t).emit('click');
  assert.deepEqual(t.asked, ['picture-in-picture', 'inline'], 'a second tap brings it back');
});

test('P2. a Home Screen web app (WebKit bug 303885): pictureInPictureEnabled says yes, WebKit no: no button', async () => {
  const t = iphoneGreedy();
  webkitPip(t, { player: false });
  await playing(t);
  assert.equal(pipButton(t).hidden, true, 'no button that can\'t work');
});

test('P3. leaving the app asks for no PiP, setting on: no browser starts it from visibilitychange', async () => {
  const t = iphoneGreedy({ autoPip: true });
  webkitPip(t);
  await playing(t);
  const v = t.video();
  t.document.hidden = true;
  for (const fn of t.docListeners.get('visibilitychange') || []) fn();
  await t.flush();
  assert.deepEqual(t.asked, [], 'no prefixed request');
  assert.deepEqual(t.standard, [], 'no standard request');
  assert.equal(v.attrs.autopictureinpicture, undefined, 'no attribute WebKit doesn\'t have');
});

const chrome = (userAgent, session) => ({ vendor: 'Google Inc.', userAgent, mediaSession: session });

test('P4. Chrome on a desktop, setting on: its leave-the-tab action asks for PiP; cleared when the player closes', async () => {
  const session = mediaSession();
  const t = harness.player({ position: SPOT, session: vodSession,
    context: { autoPip: () => true, navigator: chrome('Mozilla/5.0 (X11; Linux x86_64) Chrome/140.0 Safari/537.36', session) } });
  loadOffered(t.ctx);
  standardPip(t);
  await t.open();
  await t.answer();
  await t.plays(SPOT);
  const action = session.handlers.get('enterpictureinpicture');
  assert.equal(typeof action, 'function', 'registered');
  action();
  assert.deepEqual(t.asked, ['picture-in-picture']);
  action(); // already in PiP
  assert.deepEqual(t.asked, ['picture-in-picture']);
  t.ctx.state.player.destroy();
  assert.equal(session.handlers.has('enterpictureinpicture'), false, 'cleared');
});

test('P5. Android Chrome (standard API, MediaSource): the button asks for PiP, nothing reloads, no leave action', async () => {
  const session = mediaSession();
  const t = harness.player({ position: SPOT, session: vodSession,
    context: { autoPip: () => true, greedyWanted: () => true, greedyFeed: () => ({ name: 'n', stored: 0, position() {}, start() {}, destroy() {} }),
      navigator: chrome('Mozilla/5.0 (Linux; Android 15; Pixel 9) Chrome/140.0 Mobile Safari/537.36', session) } });
  loadOffered(t.ctx);
  standardPip(t);
  await t.open();
  await t.answer();
  await t.plays(SPOT);
  assert.equal(pipButton(t).hidden, false);
  const before = t.requests.length;
  pipButton(t).emit('click');
  await t.flush();
  assert.deepEqual(t.asked, ['picture-in-picture']);
  assert.equal(t.requests.length, before, 'MediaSource plays in PiP on Chrome');
  assert.equal(t.clients.at(-1).destroyed, false);
  assert.equal(session.handlers.has('enterpictureinpicture'), false, 'Android: only a fullscreen video goes to PiP by itself');
});

test('P6. the audio check never judges a load still under way: no "no_track", no reload at 0:00', async () => {
  const t = iphoneGreedy();
  await playing(t);
  const reports = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { if (/\/diagnostic$/.test(url)) reports.push(opts.json); return api(url, opts); };
  // A new load at the spot (here: the server pruned what hls.js asked for, 410), answered; its first picture not yet in.
  t.client().raise({ type: 'networkError', details: 'fragLoadError', fatal: false, response: { code: 410 } });
  await t.flush();
  await t.answer();
  assert.match(t.requests.at(-1).path, /start=554\.80/);
  const v = t.video();
  assert.equal(v.paused, false, 'play() was asked for');
  assert.equal(v.currentTime, 0, 'the element reads 0:00 until the load places it');
  v.audioTracks = { length: 0 }; // what WebKit shows before the new source's metadata
  const before = t.requests.length;
  assert.equal(t.ctx.state.player.checkAudio('periodic'), '', 'nothing to judge yet');
  await t.flush();
  assert.equal(t.requests.length, before, 'no reload');
  assert.deepEqual(reports.map((r) => r.event), [], 'no audio_gap');
  // Once it plays, a real fault is still found, and repaired at the film's point.
  await t.plays(SPOT + 2);
  assert.equal(t.ctx.state.player.checkAudio('periodic'), 'no_track');
  await t.flush();
  assert.match(t.requests.at(-1).path, /start=556\.80/);
});

test('P7. autoPipOffered: only a desktop browser whose Media Session knows the action', () => {
  const offered = (navigator) => {
    const ctx = vm.createContext({ navigator });
    loadOffered(ctx);
    return ctx.autoPipOffered();
  };
  const desktop = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/140.0 Safari/537.36';
  assert.equal(offered(chrome(desktop, mediaSession())), true, 'Chrome 134+ on a desktop');
  assert.equal(offered(chrome(desktop, mediaSession(['play', 'pause']))), false, 'an older Chrome, Firefox: unknown action');
  assert.equal(offered(chrome(desktop, undefined)), false, 'no Media Session');
  assert.equal(offered(chrome('Mozilla/5.0 (Linux; Android 15) Chrome/140.0 Mobile Safari/537.36', mediaSession())), false, 'Android');
  assert.equal(offered({ vendor: 'Apple Computer, Inc.', userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X)', mediaSession: mediaSession() }), false, 'iPhone');
  assert.equal(offered({ vendor: 'Apple Computer, Inc.', userAgent: 'Mozilla/5.0 (Macintosh) Version/26.5 Safari/605.1.15', mediaSession: mediaSession() }), false, 'Safari on a Mac');
});
