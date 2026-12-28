'use strict';
// Build 14, full screen inside the tap (docs/IOS-PLAYBACK.md "Full screen inside the tap").
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d40_tap_full.cjs
// iOS carries a playing film into the small window on a leave only from element full screen, and WebKit allows full
// screen only inside a person's tap. The film starts seconds after Play, so presentPlayer puts the player's frame in
// full screen at the tap itself, in the iPhone app only. These run app.js's real presentPlayer/tapFull in a vm, and
// the real openPlayer in the shared harness for "a reopened watch URL opens paused, never full screen".
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const SOURCE = fs.readFileSync(path.join(__dirname, '..', 'app', 'static', 'app.js'), 'utf8');
const between = (from, to) => {
  const at = SOURCE.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  const end = SOURCE.indexOf(to, at);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return SOURCE.slice(at, end);
};

const IPHONE = 'Mozilla/5.0 (iPhone; CPU iPhone OS 26_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148';
const IPAD = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148';
const ANDROID = 'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36';

// A page with the player dialog: { ua, app (the shell's ReactNativeWebView), full (element full screen on), active
// (the tap's transient activation; null = no navigator.userActivation), touch (maxTouchPoints) }.
function page({ ua = IPHONE, app = true, full = true, active = true, touch = 5, id = 'player-dialog', autoPip = true } = {}) {
  const listeners = new Map();
  const document = {
    images: [], fullscreenEnabled: full, fullscreenElement: null, hidden: false,
    addEventListener: (type, fn) => listeners.set(type, [...(listeners.get(type) || []), fn]),
    removeEventListener: (type, fn) => listeners.set(type, (listeners.get(type) || []).filter((f) => f !== fn)),
  };
  const asked = [];
  let answer = 'yes';
  const classes = new Set();
  const frame = {
    classList: { add: (c) => classes.add(c), contains: (c) => classes.has(c) },
    requestFullscreen() {
      asked.push(this);
      if (answer === 'no') return Promise.reject(new TypeError('not allowed'));
      document.fullscreenElement = frame;
      return Promise.resolve();
    },
  };
  const dialog = { id, open: false, showModal() { this.open = true; }, querySelector: (sel) => (sel === '.player-frame' ? frame : null) };
  const context = vm.createContext({
    document,
    navigator: { userAgent: ua, maxTouchPoints: touch, ...(active === null ? {} : { userActivation: { isActive: active } }) },
    artImages: new Set(),
    window: { scrollY: 0, scrollTo() {} },
    parseHash: () => ({ params: new Map([['watch', '7']]) }),
    showOverlay() {}, coverSheet() {},
    $: (sel, root) => root.querySelector(sel),
    state: { appFullOff: true, player: null },
    autoPip: () => autoPip, // System's "Keep playing in a small window" switch
    ...(app ? { ReactNativeWebView: { postMessage() {} } } : {}),
  });
  vm.runInContext(`${between('function presentPlayer(dialog', '\n// frontend-perf (round 4)')}
    this.presentPlayer = presentPlayer;`, context);
  const leave = () => { // WebKit's X or a swipe down on the full screen
    document.fullscreenElement = null;
    for (const fn of listeners.get('fullscreenchange') || []) fn();
  };
  return { context, document, dialog, frame, asked, leave, refuse: () => { answer = 'no'; }, listeners };
}
const flush = () => new Promise((r) => setImmediate(r));

test('T1. iPhone app: a tap on Play puts the player frame in full screen at once, before the film is there', async () => {
  for (const [name, ua] of [['iPhone', IPHONE], ['iPad (desktop-class UA, touch)', IPAD]]) {
    const p = page({ ua });
    p.context.presentPlayer(p.dialog);
    assert.equal(p.dialog.open, true, `${name}: the player shows`);
    assert.deepEqual(p.asked, [p.frame], `${name}: the frame (the wait, our controls and words inside), not a video`);
    assert.equal(p.context.state.appFullOff, false, `${name}: a full screen left on the last film doesn't hold for this one`);
    assert.ok(p.frame.classList.contains('app-full'), `${name}: our Close moves clear of WebKit's X during the wait too`);
    await flush();
    assert.equal(p.document.fullscreenElement, p.frame);
  }
});

test('T2. Safari, Android, build 13 and a Mac: no full screen at the tap (as before)', () => {
  for (const [name, opts] of [
    ['Safari on the iPhone (no app shell)', { app: false }],
    ['Android app', { ua: ANDROID }],
    ['build 13 (no element full screen)', { full: false }],
    ['a Mac without touch', { ua: IPAD, touch: 0 }],
    ['the iPhone app with the small-window switch off (#1051 r1, desk 2)', { autoPip: false }],
  ]) {
    const p = page(opts);
    p.context.presentPlayer(p.dialog);
    assert.equal(p.dialog.open, true, `${name}: the player shows`);
    assert.deepEqual(p.asked, [], `${name}: no full screen`);
    assert.ok(!p.frame.classList.contains('app-full'), `${name}: no app-full class`);
    assert.equal(p.context.state.appFullOff, true, `${name}: the person's choice is untouched`);
  }
});

test('T3. no tap (activation spent, or not a tap at all): nothing is asked, and the last choice stands', () => {
  const p = page({ active: false });
  p.context.presentPlayer(p.dialog);
  assert.deepEqual(p.asked, []);
  assert.equal(p.context.state.appFullOff, true);
  const q = page({ active: null }); // no navigator.userActivation: WebKit decides (a refusal is caught)
  q.refuse();
  q.context.presentPlayer(q.dialog);
  assert.equal(q.asked.length, 1);
});

test('T4. a paused open (a reopened watch URL), a trailer dialog, a frame already full screen: no request', () => {
  const paused = page();
  paused.context.presentPlayer(paused.dialog, false);
  assert.deepEqual(paused.asked, [], 'paused: no full screen');
  assert.equal(paused.context.state.appFullOff, true, 'paused: the last choice stands');
  const trailer = page({ id: 'trailer-dialog' });
  trailer.context.presentPlayer(trailer.dialog);
  assert.deepEqual(trailer.asked, [], 'only the player dialog goes full screen (trailers and Home previews never)');
  const already = page();
  already.document.fullscreenElement = already.frame;
  already.context.presentPlayer(already.dialog);
  assert.deepEqual(already.asked, [], 'already full screen: no second request');
});

test('T5. the X during the wait: the film stays inline (appFullOff), once; the player takes over after it starts', async () => {
  const wait = page();
  wait.context.presentPlayer(wait.dialog);
  await flush();
  wait.leave();
  assert.equal(wait.context.state.appFullOff, true, 'left during the wait: not pulled back when the film plays');
  assert.equal((wait.listeners.get('fullscreenchange') || []).length, 0, 'the listener goes with it');

  const playing = page();
  playing.context.presentPlayer(playing.dialog);
  await flush();
  playing.context.state.player = {}; // the film started: the player's own markFull counts the X from here
  playing.leave();
  assert.equal(playing.context.state.appFullOff, false, 'not counted twice');

  const away = page();
  away.context.presentPlayer(away.dialog);
  await flush();
  away.document.hidden = true; // the person left the app during the wait (iOS closes the full screen)
  away.leave();
  assert.equal(away.context.state.appFullOff, false, 'leaving the app is not "I want it inline"');

  const refused = page();
  refused.refuse();
  refused.context.presentPlayer(refused.dialog);
  await flush();
  assert.equal((refused.listeners.get('fullscreenchange') || []).length, 0, 'a refused request leaves no listener');
});

test('T6. openPlayer: a tap asks for full screen, a reopened watch URL (paused) does not', async () => {
  for (const [paused, want] of [[false, true], [true, false]]) {
    const seen = [];
    const t = harness.player({ context: { presentPlayer: (d, full = true) => { seen.push(full); d.showModal(); } } });
    await t.open({ paused });
    assert.deepEqual(seen, [want], `paused ${paused}`);
  }
});
