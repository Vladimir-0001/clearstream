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
// P7  autoPipOffered: only a desktop browser whose Media Session knows "enterpictureinpicture", or the iPhone app
// P8  2026-12-23 (docs/IOS-PLAYBACK.md "The iPhone app keeps playing in PiP"), the owner: leaving the iPhone app while a
//     film plays keeps it playing. The shell's app-suspend (evaluateJavaScript, a user gesture) asks WebKit for PiP;
//     coming back (app-resume) returns it to the player in place. Paused, the setting off, or a browser: no request.
// P8e #164 (bugfinder finding 5, the real iPhone): an episode that ends while the app's PiP is still opening left WebKit
//     half in PiP ("entered", never "left"), and the video layer took every tap. The film's end, and the page back on
//     screen, return an app PiP to the player whatever mode WebKit reports; in the last 5 s leaving asks for no PiP.
// P8f build 14 (real iPhone, 12-26): the page is on screen ~300 ms before app-resume and WebKit lets the window be when
//     asked then; the app's mark stays while the window is open, so app-resume (either order) and a 1 s check ask
//     again. A window closed without "left" drops the mark, and a window the viewer opens is never closed by it.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const SPOT = 554.8; // 9:14, where the owner's film was
const vodSession = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: 'vod' });
const OFFERED = ['function autoPipOffered(', '\n// ----- Greedy cache'];
// with the real appFullShell (#1051 r1: the app's switch only where element full screen is)
const loadOffered = (ctx) => vm.runInContext(`${harness.between(...OFFERED)}\n${harness.between('function appFullShell(', '\nfunction tapFull(')}`, ctx);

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

// An iPhone: Apple's HLS available (nativeHls), greedy playback on ManagedMediaSource.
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

test('P7. autoPipOffered: only a desktop browser whose Media Session knows the action, or the iPhone app', () => {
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
  const app = (fullscreenEnabled) => {
    const ctx = vm.createContext({ navigator: { vendor: 'Apple Computer, Inc.', userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 26_2 like Mac OS X)' },
      document: { fullscreenEnabled }, ReactNativeWebView: { postMessage() {} } });
    loadOffered(ctx);
    return ctx.autoPipOffered();
  };
  assert.equal(app(true), true, 'the iPhone app, build 14: full screen inside the tap carries the film into PiP');
  // #1051 r1 (desk, 2): build 13 has no element full screen; its late ask opened a window for 80-90 ms, then paused
  assert.equal(app(false), false, 'build 13: no switch, no ask');
});

// The iPhone app: the shell's bridge (ReactNativeWebView) and its window events clearstream:app-suspend/app-resume,
// which bridge.ts dispatches inside the shell's evaluateJavaScript.
function inApp(t) {
  t.ctx.ReactNativeWebView = { postMessage() {} };
  const listeners = new Map();
  t.ctx.window.addEventListener = (name, fn) => listeners.set(name, [...(listeners.get(name) || []), fn]);
  t.ctx.window.removeEventListener = (name, fn) => listeners.set(name, (listeners.get(name) || []).filter((f) => f !== fn));
  t.fireApp = (what) => { for (const fn of listeners.get(`clearstream:app-${what}`) || []) fn({ type: `clearstream:app-${what}` }); };
  t.pips = [];
  t.parks = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (/\/park/.test(url)) t.parks.push(url.split('/').at(-1));
    if (/\/diagnostic$/.test(url) && opts.json?.event === 'pip') t.pips.push(`${opts.json.pip}${opts.json.trigger ? `:${opts.json.trigger}` : ''}`);
    return api(url, opts);
  };
}

// iOS opens or closes the PiP window itself: from full screen as the app leaves, or the viewer's own finger later.
function iosPip(v, on = true) {
  v.webkitPresentationMode = on ? 'picture-in-picture' : 'inline';
  v.emit('webkitpresentationmodechanged');
  v.emit(on ? 'enterpictureinpicture' : 'leavepictureinpicture');
}
// Build 14 (#1051 r1 desk 2): the app with WebKit's element full screen, which the person's Play opened. Leaving from
// there, iOS carries the film into PiP itself; the page asks nothing and only waits 3 s for it.
async function build14(t, at) {
  webkitPip(t);
  fullscreen(t);
  inApp(t);
  await playing(t, at);
  t.video().emit('play'); // the person's Play (the harness's play() fires no events)
}

test('P8a. build 14: leaving while a film plays in full screen: iOS opens PiP, the page asks nothing; back: the player, in place', async () => {
  const t = iphoneGreedy({ autoPip: true });
  await build14(t);
  const v = t.video();
  const before = t.requests.length;
  t.fireApp('suspend'); // AppState "inactive": the page is still on screen
  assert.deepEqual(t.asked, [], 'no ask: from full screen iOS opens the window itself (#1051 r1 desk 2)');
  assert.deepEqual(t.pips, ['requested:app'], 'the wait for it is reported');
  iosPip(v);
  shown(t, true);
  await t.flush();
  assert.equal(v.paused, false, 'plays on in PiP');
  assert.equal(t.requests.length, before, 'no new session');
  assert.equal(t.clients[0].destroyed, false, 'hls.js plays on');
  assert.equal(t.feed.held, undefined, 'the feed keeps loading');
  shown(t, false);
  t.fireApp('resume');
  await t.flush();
  assert.deepEqual(t.asked, ['inline'], 'back on the player');
  assert.equal(v.paused, false);
  assert.equal(t.requests.length, before, 'same session, same place');
  assert.deepEqual(t.pips, ['requested:app', 'entered', 'left']);
});

test('P8b. paused, the setting off, or a browser: leaving asks for no PiP and waits for none', async () => {
  const paused = iphoneGreedy({ autoPip: true });
  await build14(paused);
  paused.video().pause();
  paused.fireApp('suspend');
  assert.deepEqual(paused.asked, [], 'paused stays paused');
  assert.deepEqual(paused.pips, [], 'no PiP awaited');

  const off = iphoneGreedy({ autoPip: false });
  await build14(off);
  assert.deepEqual(off.fulls, [], 'the setting off: no full screen by itself (#1051 r1 desk 2)');
  off.fireApp('suspend');
  assert.deepEqual(off.asked, [], 'the setting off');
  assert.deepEqual(off.pips, []);

  const safari = iphoneGreedy({ autoPip: true });
  webkitPip(safari);
  fullscreen(safari);
  inApp(safari);
  delete safari.ctx.ReactNativeWebView;
  await playing(safari);
  safari.video().emit('play');
  safari.fireApp('suspend');
  assert.deepEqual(safari.asked, [], 'Safari: no shell, no gesture');
  assert.deepEqual(safari.pips, []);
});

test('P8c. a PiP the viewer closed stays closed: coming back asks for nothing', async () => {
  const t = iphoneGreedy({ autoPip: true });
  await build14(t);
  const v = t.video();
  t.fireApp('suspend');
  iosPip(v);
  iosPip(v, false); // the viewer brought it back from the PiP window (or closed it)
  t.fireApp('resume');
  await t.flush();
  assert.deepEqual(t.asked, [], 'no inline ask');
});

test('P8d. iOS opens no window within 3 s: reported, and the leave parks as it would have without PiP', async () => {
  const t = iphoneGreedy({ autoPip: true });
  await build14(t);
  const v = t.video();
  t.fireApp('suspend');
  shown(t, true);
  v.paused = true; // iOS pauses a hidden page's video
  v.emit('pause');
  await t.flush();
  assert.deepEqual(t.parks, [], 'not while iOS may still open the window');
  await t.advance(3100);
  assert.deepEqual(t.asked, []);
  assert.deepEqual(t.pips, ['requested:app', 'refused:app']);
  assert.deepEqual(t.parks, ['park'], 'parked once no window came');
  shown(t, false);
  t.fireApp('resume');
  assert.deepEqual(t.asked, [], 'nothing to bring back');
});

test('P8e. #164: the film ends in an app PiP: back to the player at the end and again on screen', async () => {
  const t = iphoneGreedy({ autoPip: true });
  await build14(t);
  const v = t.video();
  t.fireApp('suspend');
  iosPip(v);
  v.ended = true;
  v.paused = true;
  v.emit('pause');
  v.emit('ended');
  assert.deepEqual(t.asked, ['inline'], 'the end returns it to the player');
  t.fireApp('resume');
  await t.flush();
  assert.deepEqual(t.asked, ['inline'], 'once');

  const shownAgain = iphoneGreedy({ autoPip: true });
  await build14(shownAgain);
  shownAgain.fireApp('suspend');
  iosPip(shownAgain.video());
  shown(shownAgain, true);
  shown(shownAgain, false); // the page comes back before the end
  assert.deepEqual(shownAgain.asked, ['inline'], 'on screen again: back on the player');

  const late = iphoneGreedy({ autoPip: true });
  await build14(late, 5657.12 - 4);
  late.fireApp('suspend');
  assert.deepEqual(late.asked, [], 'the last 5 s: nothing asked');
});

// WebKit takes the inline ask only once `t.ready` says so (on the phone: not yet when the page is just back on screen).
function slowInline(t) {
  const set = t.Element.prototype.webkitSetPresentationMode;
  t.ready = false;
  t.Element.prototype.webkitSetPresentationMode = function (mode) {
    if (mode === 'inline' && !t.ready) return void t.asked.push(mode);
    set.call(this, mode);
  };
}
const shown = (t, hidden) => {
  t.document.hidden = hidden;
  for (const fn of t.docListeners.get('visibilitychange') || []) fn();
};
async function awayInPip(t) {
  webkitPip(t);
  fullscreen(t);
  inApp(t);
  slowInline(t);
  await playing(t);
  t.video().emit('play');
  t.fireApp('suspend');
  iosPip(t.video());
  shown(t, true);
  await t.flush();
  assert.equal(t.video().webkitPresentationMode, 'picture-in-picture');
}

test('P8f. build 14: back in the app, the window closes whichever comes first; a stale mark closes nothing later', async () => {
  const pageFirst = iphoneGreedy({ autoPip: true });
  await awayInPip(pageFirst);
  shown(pageFirst, false); // on screen first: WebKit lets the window be
  assert.deepEqual(pageFirst.asked, ['inline']);
  assert.equal(pageFirst.video().webkitPresentationMode, 'picture-in-picture', 'still in the window');
  pageFirst.ready = true;
  pageFirst.fireApp('resume');
  await pageFirst.flush();
  assert.deepEqual(pageFirst.asked, ['inline', 'inline'], 'app-resume asks again');
  assert.equal(pageFirst.video().webkitPresentationMode, 'inline');
  assert.equal(pageFirst.video().paused, false, 'plays on in the page');
  assert.deepEqual(pageFirst.pips, ['requested:app', 'entered', 'left']);
  await pageFirst.advance(3000);
  assert.equal(pageFirst.asked.length, 2, 'closed: nothing more');

  const resumeFirst = iphoneGreedy({ autoPip: true });
  await awayInPip(resumeFirst);
  resumeFirst.fireApp('resume'); // app-resume while the page is still hidden
  assert.equal(resumeFirst.video().webkitPresentationMode, 'picture-in-picture');
  resumeFirst.ready = true;
  shown(resumeFirst, false);
  await resumeFirst.flush();
  assert.equal(resumeFirst.video().webkitPresentationMode, 'inline', 'on screen: asked again, closed');
  assert.deepEqual(resumeFirst.pips, ['requested:app', 'entered', 'left']);

  const late = iphoneGreedy({ autoPip: true });
  await awayInPip(late);
  shown(late, false);
  late.fireApp('resume'); // WebKit ignores both
  assert.equal(late.video().webkitPresentationMode, 'picture-in-picture');
  late.ready = true;
  await late.advance(1000);
  assert.equal(late.video().webkitPresentationMode, 'inline', 'the 1 s check closes it');
  late.ready = false;
  late.video().webkitPresentationMode = 'picture-in-picture';
  late.video().emit('webkitpresentationmodechanged'); // the viewer's own window, later
  const asked = late.asked.length;
  await late.advance(3000);
  assert.equal(late.asked.length, asked, 'the checks stop once it closed');

  // A finger closes the window while away and WebKit says nothing ("left" never comes); the film then ends away.
  const stale = iphoneGreedy({ autoPip: true });
  await awayInPip(stale);
  const v = stale.video();
  v.webkitPresentationMode = 'inline';
  stale.ready = true;
  shown(stale, false);
  stale.fireApp('resume');
  const n = stale.asked.length;
  assert.deepEqual(stale.asked, [], 'full screen and no window: nothing to close, the mark is gone');
  pipButton(stale).emit('click'); // the viewer opens a window by hand
  assert.equal(v.webkitPresentationMode, 'picture-in-picture');
  shown(stale, true);
  shown(stale, false);
  stale.fireApp('resume');
  await stale.advance(3000);
  assert.equal(v.webkitPresentationMode, 'picture-in-picture', 'the viewer\'s window stays');
  assert.deepEqual(stale.asked.slice(n), ['picture-in-picture'], 'no inline for it');
});

// Build 14 (docs/IOS-PLAYBACK.md "Build 14: full screen keeps playing in PiP"): WebKit's element fullscreen, on in
// build 14 only. `on`: what document.fullscreenEnabled says (build 13 and the iPhone's Safari say false).
function fullscreen(t, { on = true } = {}) {
  t.fulls = [];
  t.exits = 0;
  t.document.fullscreenEnabled = on;
  t.document.fullscreenElement = null;
  const changed = () => { for (const fn of t.docListeners.get('fullscreenchange') || []) fn(); };
  t.Element.prototype.requestFullscreen = function requestFullscreen() {
    t.fulls.push(this);
    t.document.fullscreenElement = this;
    changed();
    return Promise.resolve();
  };
  t.document.exitFullscreen = () => {
    t.exits += 1;
    t.document.fullscreenElement = null;
    changed();
    return Promise.resolve();
  };
}
// The player's stage: the one that listens for taps (app.js makes others with the same class).
const stageOf = (t) => t.elements.findLast((e) => String(e.attrs?.class || '').startsWith('player-stage') && e.listeners?.get('click')?.length);

test('P9a. build 14: a play goes full screen; leaving keeps PiP; back: the page player, and a tap re-arms full screen', async () => {
  const t = iphoneGreedy({ autoPip: true });
  webkitPip(t);
  fullscreen(t);
  inApp(t);
  await playing(t);
  const v = t.video();
  v.emit('play'); // the person's Play (the harness's play() fires no events)
  assert.equal(t.fulls.length, 1, 'the play went full screen');
  assert.equal(t.fulls[0], t.$('.player-frame'), 'the player frame (our controls and words inside), not the bare video');
  t.fireApp('suspend');
  assert.deepEqual(t.asked, [], 'from full screen iOS opens PiP itself; our late ask is left out');
  v.webkitPresentationMode = 'picture-in-picture';
  v.emit('enterpictureinpicture');
  t.document.hidden = true;
  for (const fn of t.docListeners.get('visibilitychange') || []) fn();
  await t.flush();
  assert.equal(v.paused, false, 'plays on in PiP');
  t.document.hidden = false;
  for (const fn of t.docListeners.get('visibilitychange') || []) fn();
  t.fireApp('resume');
  await t.flush();
  assert.deepEqual(t.asked, ['inline'], 'back on the player');
  assert.equal(t.exits, 1, 'our full screen closed quietly: iOS offers PiP again only from one the person opens');
  assert.equal(t.ctx.state.appFullOff, undefined, 'not counted as the person leaving full screen');
  assert.equal(v.paused, false, 'the film plays on in the page');
  stageOf(t).emit('click', { target: stageOf(t) });
  assert.equal(t.fulls.length, 2, 'a tap on the playing film: full screen again');
});

test('P9c. build 14 inline (the person left full screen): leaving asks for no PiP, so no window can stay over the app', async () => {
  const t = iphoneGreedy({ autoPip: true });
  webkitPip(t);
  fullscreen(t);
  inApp(t);
  await playing(t);
  const v = t.video();
  v.emit('play');
  assert.equal(t.fulls.length, 1, 'the play went full screen');
  await t.document.exitFullscreen(); // the person's X
  assert.equal(t.document.fullscreenElement, null);
  t.fireApp('suspend');
  assert.deepEqual(t.asked, [], 'no late ask from inline: iOS kept such a window only half the time, and it lingered');
  assert.deepEqual(t.pips, [], 'nothing reported as requested');
  t.fireApp('resume');
  await t.flush();
  assert.deepEqual(t.asked, [], 'nothing to send back inline');
});

// Build 14 (phone 12-26, docs/IOS-PLAYBACK.md "Who paused it"): a leave from inline makes iOS pause the film, not the
// person. Back, WebKit plays it on by itself; if the element was lost meanwhile and the page loads it again, that load
// plays on too, from the same second. A film the person paused before leaving stays paused.
const playButtons = (t) => t.elements.filter((e) => e.tag === 'button' && /(^| )(player-big|player-touch-hide)( |$)/.test(e.attrs.class)
  && ['Play', 'Pause', 'Watch again'].includes(e.getAttribute('aria-label')));
async function leftLost(pressed, { pip = false, remote = null, full = true } = {}) {
  const t = iphoneGreedy({ autoPip: true, ...(remote && { context: { navigator: { vendor: 'Apple Computer, Inc.', userAgent: 'iPhone Safari', mediaSession: remote } } }) });
  webkitPip(t);
  fullscreen(t, { on: full });
  inApp(t);
  const lefts = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (/\/diagnostic$/.test(url) && opts.json?.event === 'left_reload') lefts.push(opts.json);
    return api(url, opts);
  };
  await playing(t);
  const v = t.video();
  Object.assign(v, { readyState: 4, videoWidth: 1920, videoHeight: 1080 });
  v.buffered = { length: 1, start: () => 0, end: () => SPOT + 60 };
  if (pressed) {
    playButtons(t)[0].emit('click', { detail: 1 });
    v.emit('pause');
    await t.flush();
    assert.equal(v.paused, true, 'the person paused it');
  }
  if (pip) v.emit('play'); // full screen: iOS carries it into PiP on leaving
  t.fireApp('suspend');
  if (pip) {
    iosPip(v);
    v.paused = true;
    v.emit('pause'); // the person's pause in the window: no press on our page
  } else if (!pressed) {
    v.paused = true;
    v.emit('pause'); // iOS's own pause, ~1 s after the app left (inline: no window)
  }
  if (remote) remote.handlers.get('pause')(); // then a Pause from the lock screen or a headset, on the paused film
  shown(t, true);
  await t.flush();
  Object.assign(v, { readyState: 0, videoWidth: 0 }); // the decoders are gone after a long leave
  v.buffered = { length: 0 };
  shown(t, false);
  t.fireApp('resume');
  await t.flush();
  return { t, v, lefts };
}

test('P9d. build 14: a film iOS paused on leaving plays on after a reload on return; one the person paused stays paused', async () => {
  const ios = await leftLost(false);
  assert.equal(ios.lefts.length, 1, 'the lost element loads again');
  assert.doesNotMatch(ios.lefts[0].reason, /paused/, 'not held: the person never paused it');
  const asks = ios.t.requests.length;
  if (asks > 1) await ios.t.answer();
  await ios.t.flush();
  assert.equal(ios.v.paused, false, 'it plays on by itself, without a press');

  const person = await leftLost(true);
  assert.equal(person.lefts.length, 1);
  assert.match(person.lefts[0].reason, /paused/, 'held: the person paused it before leaving');
  if (person.t.requests.length > 1) await person.t.answer();
  await person.t.flush();
  assert.equal(person.v.paused, true, 'it stays paused');
});

// #1051 r1 desk 1: a pause by the person is kept, whichever way it came while away.
test('P9e. a pause in the PiP window (no press on the page) is kept: a reload on return stays paused', async () => {
  const pip = await leftLost(false, { pip: true });
  assert.equal(pip.lefts.length, 1, 'the lost element loads again');
  assert.match(pip.lefts[0].reason, /paused/, 'held: the person paused it in the window');
  if (pip.t.requests.length > 1) await pip.t.answer();
  await pip.t.flush();
  assert.equal(pip.v.paused, true, 'it stays paused');
});

test('P9f. a remote Pause after iOS already paused the film on leaving (no second pause event) is kept', async () => {
  const session = mediaSession();
  const remote = await leftLost(false, { remote: session });
  assert.equal(remote.lefts.length, 1);
  assert.match(remote.lefts[0].reason, /paused/, 'held: the remote Pause counts though the element was paused already');
  if (remote.t.requests.length > 1) await remote.t.answer();
  await remote.t.flush();
  assert.equal(remote.v.paused, true, 'it stays paused');
});

// #1051 r1 desk 3: a paused film out of sight is parked whichever way PiP ends.
test('P9g. paused out of sight in a PiP window the viewer then closes: parked at once; no PiP at all: parked without the 3 s wait', async () => {
  const t = iphoneGreedy({ autoPip: true });
  await build14(t);
  const v = t.video();
  t.fireApp('suspend');
  iosPip(v);
  shown(t, true);
  v.paused = true;
  v.emit('pause');
  await t.advance(80);
  assert.deepEqual(t.parks, [], 'in the window: not parked');
  iosPip(v, false); // the viewer closes the window, the app still away
  await t.flush();
  assert.deepEqual(t.parks, ['park'], 'parked on the window\'s close');
  await t.advance(3100);
  assert.deepEqual(t.parks, ['park'], 'once');

  const none = iphoneGreedy({ autoPip: true });
  webkitPip(none, { player: false }); // no PiP here: the prefixed probe says no, the standard API refuses
  fullscreen(none);
  inApp(none);
  await playing(none);
  none.video().emit('play');
  assert.equal(none.fulls.length, 1, 'full screen still');
  none.fireApp('suspend');
  await none.flush();
  assert.deepEqual(none.pips, ['requested:app', 'refused:app'], 'refused at once, no 3 s wait');
  shown(none, true);
  none.video().paused = true;
  none.video().emit('pause');
  await none.flush();
  assert.deepEqual(none.parks, ['park'], 'parked without waiting');
});

// #1051 r1 desk 4: the return's callbacks belong to their own transition.
test('P9h. back before the window opened, a late window still closes; a full screen reopened between the two exits closes once; a closed player closes nothing', async () => {
  const early = iphoneGreedy({ autoPip: true });
  await build14(early);
  early.fireApp('suspend');
  early.fireApp('resume'); // back before iOS opened the window
  iosPip(early.video()); // it opens late
  await early.flush();
  assert.deepEqual(early.asked, ['inline'], 'the late window goes back to the page');
  assert.equal(early.video().webkitPresentationMode, 'inline');

  const twice = iphoneGreedy({ autoPip: true });
  await awayInPip(twice);
  twice.ready = true;
  shown(twice, false);
  twice.fireApp('resume');
  const v = twice.video();
  if (v.webkitPresentationMode === 'picture-in-picture') iosPip(v, false);
  else v.emit('leavepictureinpicture');
  await twice.advance(150);
  assert.equal(twice.exits, 1, 'our full screen closed after the window');
  stageOf(twice).emit('click', { target: stageOf(twice) });
  assert.equal(twice.fulls.length, 2, 'a tap: full screen again');
  await twice.advance(2100);
  assert.equal(twice.exits, 1, 'the 2 s fallback of the old return closes nothing');

  const closed = iphoneGreedy({ autoPip: true });
  await awayInPip(closed);
  closed.fireApp('resume'); // still in the window: the exit waits for its close
  closed.ctx.state.player.destroy(); // the close itself leaves full screen (once)
  const atClose = closed.exits;
  closed.document.fullscreenElement = closed.fulls.at(-1); // the same frame full screen again after the close (the next film)
  await closed.advance(2100);
  assert.equal(closed.exits, atClose, 'the closed player\'s return closes no full screen later');
});

// #1051 r2 (lead): build 13 (no element full screen) keeps its old leave: none of build 14's pause rules apply there.
// Day 47, #231 (lead, docs/IOS-PLAYBACK.md "Day 47: back, it plays on"): a film playing as the app went plays on when
// its picture is rebuilt on return, on every build; a Pause pressed since (the remote one below) still holds it.
test('P9i. build 13: nothing is asked on leaving; a film playing as it went plays on when rebuilt (#231), a remote Pause holds it', async () => {
  const ios = await leftLost(false, { full: false });
  assert.deepEqual(ios.t.asked, [], 'no PiP asked on leaving');
  assert.deepEqual(ios.t.fulls, [], 'no full screen');
  assert.equal(ios.lefts.length, 1, 'the lost element loads again');
  assert.doesNotMatch(ios.lefts[0].reason, /paused/, '#231: iOS\'s own pause on leaving is not the viewer\'s');
  if (ios.t.requests.length > 1) await ios.t.answer();
  await ios.t.flush();
  assert.equal(ios.v.paused, false, '#231: it plays on');

  const remote = await leftLost(false, { full: false, remote: mediaSession() });
  assert.match(remote.lefts[0].reason, /paused/, 'held');
  if (remote.t.requests.length > 1) await remote.t.answer();
  await remote.t.flush();
  assert.equal(remote.v.paused, true, 'stays paused');
});

test('P9b. build 13 and Safari: no element fullscreen, or no app shell: the switch is off, and nothing is asked', async () => {
  for (const [name, on, app] of [['build 13', false, true], ['Safari on the iPhone', true, false]]) {
    const t = iphoneGreedy({ autoPip: true });
    webkitPip(t);
    fullscreen(t, { on });
    if (app) inApp(t);
    await playing(t);
    t.video().emit('play');
    stageOf(t).emit('click', { target: stageOf(t) });
    assert.deepEqual(t.fulls, [], `${name}: no full screen by itself`);
    if (app) {
      t.fireApp('suspend');
      assert.deepEqual(t.asked, [], `${name}: no ask on leaving (#1051 r1 desk 2: its ask paused the film after 80-90 ms)`);
      assert.deepEqual(t.pips, [], `${name}: no PiP awaited`);
      t.fireApp('resume');
      assert.equal(t.exits, 0, `${name}: nothing to close`);
    }
  }
});
