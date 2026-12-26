'use strict';
// Bug #56 (docs/IOS-PLAYBACK.md "Bug #56: a start refused out of sight"). The real openPlayer in the shared harness.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/b56_native_start_away.cjs
// An iPhone's own player (native HLS) starts a copied (remux) film, the app leaves the screen before the first frame,
// and iOS takes the decoder: "media error 3" with nothing played. Before: the player forced a GPU re-encode at once,
// out of sight (12-17 and 12-23, production). Now: the start waits for the page, then the same copy plays.
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const forced = (r) => /[?&]force=true(&|$)/.test(r.path);

function apple(isApple = true, mode = 'remux') {
  const t = harness.player({ apple: isApple, watchdog: true, position: 0, info: { mode, audio: [{ codec: 'eac3', channels: 6, default: true }] },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8?playback_token=T${i}`, start: 0, timeline: 'vod' }) });
  t.reports = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { if (/\/diagnostic$/.test(url)) t.reports.push(opts.json); return api(url, opts); };
  const win = new Map(); // the app's own window events (clearstream:app-resume), as d34_reopen.cjs's wakePlayer
  t.ctx.window.addEventListener = (name, fn) => win.set(name, [...(win.get(name) || []), fn]);
  t.ctx.window.removeEventListener = (name, fn) => win.set(name, (win.get(name) || []).filter((f) => f !== fn));
  t.fireWin = async (name) => { for (const fn of [...(win.get(name) || [])]) fn({}); await t.flush(); };
  return t;
}
const fire = async (t, name, ev = {}) => { for (const fn of t.docListeners.get(name) || []) fn(ev); await t.flush(); };
const events = (t) => t.reports.map((r) => r.event);

async function awayThenRefused(t) {
  await t.open(); await t.answer();
  t.document.hidden = true; await fire(t, 'visibilitychange'); // the app left the screen while the start loads
  await t.advance(700);
  await t.decodeError(); // iOS took the decoder: nothing has played
  t.video().paused = false; // the spec leaves `paused` as play() set it (the harness's Chrome error pauses)
  await t.answer();
}

test('#56. a start refused while the app is away: no re-encode out of sight (before: a forced convert at once)', async () => {
  const t = apple();
  await awayThenRefused(t);
  assert.ok(!t.requests.some(forced), `before: a forced re-encode (${t.requests.map((r) => r.path).join(' | ')})`);
  assert.equal(t.requests.length, 1, 'nothing asked while out of sight');
  assert.ok(events(t).includes('native_failed'), 'still reported');
  assert.ok(!events(t).includes('left_reload'), 'no load out of sight');
  await t.advance(60000); // the stall watchdog's repairs wait too
  assert.ok(!t.requests.some(forced), 'a stall repair (startFailures > 2) forced it out of sight');
});

test('#56. back on the page: the same copy loads again and plays (the viewer pressed Play)', async () => {
  const t = apple();
  await awayThenRefused(t);
  t.document.hidden = false; await fire(t, 'visibilitychange');
  await t.answer();
  assert.ok(!t.requests.some(forced), `before: a forced re-encode (${t.requests.map((r) => r.path).join(' | ')})`);
  assert.equal(t.requests.length, 2, 'one fresh ask of the same copy');
  assert.equal(t.start(t.requests[1]), 0);
  assert.equal(t.note(), 'Loading this part again…');
  const left = t.reports.find((r) => r.event === 'left_reload');
  assert.equal(left?.reason, 'start', 'reported as the device\'s failure, not paused');
  await t.plays(0);
  assert.equal(t.video().paused, false, 'it plays');
});

test('#56. the same copy refused again with the page in view: the converted copy, as before', async () => {
  const t = apple();
  await awayThenRefused(t);
  t.document.hidden = false; await fire(t, 'visibilitychange');
  await t.answer();
  await t.advance(500);
  await t.decodeError();
  await t.answer();
  assert.ok(forced(t.requests.at(-1)), `a second refusal in view is the copy's (${t.requests.map((r) => r.path).join(' | ')})`);
});

test('#56. a start refused with the page in view (no leave): the converted copy at once, as before', async () => {
  const t = apple();
  await t.open(); await t.answer();
  await t.advance(LEFT_GRACE_MS_PLUS());
  await t.decodeError();
  await t.answer();
  assert.ok(forced(t.requests.at(-1)), t.requests.map((r) => r.path).join(' | '));
});

test('#56 r2. the app says it is back (app-resume) before the page shows: the start loads once the page shows', async () => {
  const t = apple();
  await awayThenRefused(t);
  await t.fireWin('clearstream:app-resume'); // React Native's AppState "active" before WKWebView flips document.hidden
  await t.answer();
  assert.equal(t.requests.length, 1, 'nothing loads while the page is still hidden');
  t.document.hidden = false; await fire(t, 'visibilitychange');
  await t.answer();
  assert.equal(t.requests.length, 2, `the same copy once the page shows (before r2: stranded on the words, ${t.requests.length} asks)`);
  assert.ok(!t.requests.some(forced));
  await t.plays(0);
  assert.equal(t.video().paused, false, 'it plays');
  await t.advance(60000); // and the stall watchdog is back on duty, as on any start
  assert.ok(!t.card());
});

test('#56 r2. not Apple\'s player (a background tab elsewhere): a start\'s decode error converts at once, as before', async () => {
  const t = apple(false, 'direct'); // desktop Chrome, the direct copy in a background tab
  await t.open(); await t.answer().catch(() => {});
  assert.equal(t.video().getAttribute('src'), '/api/media/1/stream');
  t.document.hidden = true; await fire(t, 'visibilitychange');
  await t.advance(700);
  await t.decodeError();
  await t.answer().catch(() => {});
  assert.equal(t.requests.length, 1, 'the converted copy at once (before r2: parked until the tab shows)');
  assert.notEqual(t.video().getAttribute('src'), '/api/media/1/stream');
  assert.ok(t.reports.some((r) => r.event === 'native_failed'));
  assert.ok(!t.reports.some((r) => r.event === 'left_reload'));
});

test('#56 r2. Pause pressed before the first frame: back on the page, the same copy loads and stays paused', async () => {
  const t = apple();
  await t.open(); await t.answer();
  t.video().paused = false;
  for (const fn of t.docListeners.get('keydown') || []) fn({ key: ' ', target: t.document.body, preventDefault() {} });
  await t.flush();
  assert.equal(t.video().paused, true, 'the viewer paused it');
  t.document.hidden = true; await fire(t, 'visibilitychange');
  await t.advance(700);
  await t.decodeError();
  await t.answer();
  t.document.hidden = false; await fire(t, 'visibilitychange');
  await t.answer(); await t.advance(2000);
  assert.equal(t.requests.length, 2, 'the same copy again');
  assert.ok(!t.requests.some(forced));
  assert.equal(t.video().paused, true, 'nothing starts by itself after the viewer\'s Pause');
  assert.match(t.reports.find((r) => r.event === 'left_reload')?.reason ?? '', /start paused/);
});

// Past LEFT_GRACE_MS (app.js) after the page opened: a failure then is not the leave's.
function LEFT_GRACE_MS_PLUS() { return 20000; }

// Real iPhone (iOS 18.4.1, 12-23): leaving says app-suspend first; the page is hidden only 0.74-0.82 s later (iOS's own
// pause at ~0.6 s). Coming back, the page shows first and app "active" follows 144-278 ms later.
async function suspendThenRefused(t, after = 300) {
  await t.open(); await t.answer();
  t.video().paused = false; // play() asked; no frame yet
  await t.fireWin('clearstream:app-suspend'); // the page still says visible
  await t.advance(after);
  await t.decodeError();
  t.video().paused = false;
  await t.answer();
}
const lefts = (t) => t.reports.filter((r) => r.event === 'left_reload').length;

test('#56 r2. refused after app-suspend, before the page says hidden: parked; visible then active loads it once', async () => {
  const t = apple();
  await suspendThenRefused(t);
  assert.ok(!t.requests.some(forced), `before: a forced re-encode (${t.requests.map((r) => r.path).join(' | ')})`);
  assert.equal(t.requests.length, 1, 'nothing asked while leaving');
  t.document.hidden = true; await fire(t, 'visibilitychange'); await t.advance(5000);
  assert.equal(t.requests.length, 1, 'nothing asked out of sight');
  t.document.hidden = false; await fire(t, 'visibilitychange'); await t.answer();
  await t.advance(200); await t.fireWin('clearstream:app-resume'); await t.answer();
  assert.equal(t.requests.length, 2, `one fresh ask of the same copy (${t.requests.map((r) => r.path).join(' | ')})`);
  assert.ok(!t.requests.some(forced));
  assert.equal(lefts(t), 1, 'app "active" after the page showed loads nothing more');
  await t.plays(0);
  assert.equal(t.video().paused, false, 'it plays');
});

test('#56 r2. the same leave, active before visible: still one load, once the page shows', async () => {
  const t = apple();
  await suspendThenRefused(t);
  t.document.hidden = true; await fire(t, 'visibilitychange'); await t.advance(5000);
  await t.fireWin('clearstream:app-resume'); await t.answer();
  assert.equal(t.requests.length, 1, 'nothing while the page is still hidden');
  t.document.hidden = false; await fire(t, 'visibilitychange'); await t.answer();
  assert.equal(t.requests.length, 2);
  assert.ok(!t.requests.some(forced));
  assert.equal(lefts(t), 1);
});

test('#56 r2. never hidden (Control Center over a start): app "active" loads the parked start', async () => {
  const t = apple();
  await suspendThenRefused(t);
  assert.equal(t.requests.length, 1);
  await t.advance(1500); await t.fireWin('clearstream:app-resume'); await t.answer();
  assert.equal(t.requests.length, 2, 'the same copy again');
  assert.ok(!t.requests.some(forced));
  await t.plays(0);
  assert.equal(t.video().paused, false);
});

test('#56 r2. app-suspend long past with the page still in view (Face ID): a refused start converts, as before', async () => {
  const t = apple();
  await suspendThenRefused(t, 2500);
  assert.ok(t.requests.some(forced), 'converted at once');
});
