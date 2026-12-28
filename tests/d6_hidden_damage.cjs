// Day 6, damage team (docs/IOS-PLAYBACK.md "Day 6: leaving the app is not damage"). An iPhone (2026-11-22 03:42:24
// UTC, the Home Screen web app, hls.js on ManagedMediaSource, greedy), media 78529 at 9:14: the app left the screen,
// a decode error came, and the player's repair called it damage. It dropped the healthy remux session, re-encoded,
// churned five sessions in a minute, skipped 15 s, and at 03:48:54 reported the film damaged at 554 s to library
// health, though the film plays through there. iOS takes a hidden page's decoders away. The real openPlayer in the
// shared harness (tests/player_harness.js).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d6_hidden_damage.cjs
// L1  a decode error while the page is hidden: one load at the same spot, same mode, paused; no re-encode, no skip,
//     no report, no word of damage; the film plays on from there when the owner is back
// L2  a decode error 1 s after the page is visible again: the same, and it plays
// L3  a decode error while visible with no recent leave (or 6 s after coming back): the damage path as before, whose
//     first step since #83 is a load at the same spot in calm words (tests/d83_decode_same_spot.cjs), then the re-encode
// L4  the load made while hidden fails again at the same spot while visible: the damage path; within the first
//     seconds back it gets one load of its own first (a load made out of sight proves nothing)
// L5  that load fails again while still hidden: nothing more out of sight; one paused load when the page is back
// L6  Picture in Picture: its picture is decoded on screen, so a hidden page in PiP is not "away" (a real damage is
//     still damage there), but the first seconds after PiP opens or closes are a turn like coming back
// L7  the page cache (pagehide/pageshow with `persisted`): the same as leaving and coming back
// L8  a repair already under way, or an encoder that stopped twice, keeps its own rules
const { test } = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const SPOT = 554.8; // 9:14, where the owner's film was
const vodSession = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: 'vod' });

// An iPhone: Apple's HLS available, greedy playback through hls.js on ManagedMediaSource, a remuxed HEVC film.
// `winListeners`: the page's window listeners (pagehide, pageshow), which the harness otherwise drops.
function iphone(options = {}) {
  const feed = { name: 'clearstream-frag:1', stored: 666, position() {}, start() {}, destroy() {}, ranges: () => [] };
  const winListeners = new Map();
  const t = harness.player({ apple: true, position: SPOT, session: vodSession, info: { mode: 'remux', audio: [{ codec: 'aac', channels: 6, default: true }] },
    ...options, context: { greedyWanted: () => true, greedyFeed: () => feed, ...options.context } });
  t.ctx.window.ManagedMediaSource = class {};
  t.ctx.window.addEventListener = (name, fn) => winListeners.set(name, [...(winListeners.get(name) || []), fn]);
  t.winListeners = winListeners;
  // Every report the player sends (POST /diagnostic), and the damaged ones.
  t.reports = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { if (/\/diagnostic$/.test(url)) t.reports.push(opts.json); return api(url, opts); };
  t.damage = () => t.reports.filter((r) => r.event === 'damaged');
  return t;
}
async function playing(t, at = SPOT) {
  await t.open();
  await t.answer();
  await t.plays(at);
}
const fireDoc = async (t, name) => { for (const fn of t.docListeners.get(name) || []) fn({}); await t.flush(); };
const hide = async (t) => { t.document.hidden = true; t.document.visibilityState = 'hidden'; await fireDoc(t, 'visibilitychange'); };
const show = async (t) => { t.document.hidden = false; t.document.visibilityState = 'visible'; await fireDoc(t, 'visibilitychange'); };
const fireWin = async (t, name, event) => { for (const fn of t.winListeners.get(name) || []) fn(event); await t.flush(); };
// iOS's error for a decoder it took away (what the element reports: MEDIA_ERR_DECODE).
const decodeError = (t) => t.decodeError();
const reencodes = (t) => t.requests.filter((r) => /force=true/.test(r.path)).length;
const notDamage = (t, label) => {
  assert.doesNotMatch(t.note(), /damage/i, `${label}: no word of damage ("${t.note()}")`);
  assert.equal(reencodes(t), 0, `${label}: no re-encode`);
  assert.deepEqual(t.damage(), [], `${label}: no damage report`);
  assert.equal(t.card(), undefined, `${label}: no card`);
};

// ---------- L1-L2: leaving the app

test('L1. a decode error while the page is hidden: one load at the same spot, same mode, paused; no damage', async () => {
  const t = iphone();
  await playing(t);
  await hide(t);
  await decodeError(t);
  assert.equal(t.requests.length, 2, 'one load');
  assert.equal(t.start(t.requests[1]), SPOT, 'at the same spot');
  assert.doesNotMatch(t.requests[1].path, /force=true/, 'same mode: the remux, not a forced re-encode');
  assert.equal(t.note(), 'Loading this part again…');
  notDamage(t, 'hidden');
  await t.answer();
  assert.equal(t.video().paused, true, 'nobody is watching: it waits paused, as iOS left it');
  await t.advance(60000);
  assert.equal(t.requests.length, 2, 'nothing more while away (no repair step timer)');
  // Back on the page: the owner presses play and the film plays on through 9:14.
  await show(t);
  await t.plays(SPOT);
  await t.advance(10000);
  const v = t.video();
  for (let i = 0; i < 20; i++) { v.currentTime += 1; v.emit('timeupdate'); }
  await t.advance(30000);
  assert.equal(t.requests.length, 2);
  notDamage(t, 'played on');
  assert.equal(t.note(), '', 'the words went once it played');
});

test('L2. a decode error 1 s after the page is visible again: the same load, and it plays', async () => {
  const t = iphone();
  await playing(t);
  await hide(t);
  await t.advance(30000);
  await show(t);
  await t.advance(1000);
  await decodeError(t);
  // Day 12, player 3: the session is still good, so hls.js re-attaches the element at the spot (no new session).
  assert.equal(t.requests.length, 1);
  assert.equal(t.client().recovered, 1);
  assert.equal(t.note(), 'Loading this part again…');
  await t.answer();
  assert.equal(t.video().paused, false, 'the owner is looking at it: it plays');
  notDamage(t, 'back 1 s');
});

// ---------- L3: no leave, the damage path as before

test('L3. a decode error while visible with no recent leave: the spot again (#83), then re-encoded from the spot, as before', async () => {
  const t = iphone();
  await playing(t);
  await decodeError(t);
  assert.equal(t.requests.length, 2);
  assert.doesNotMatch(t.requests[1].path, /force=true/, '#83: the same spot, fresh, first');
  assert.equal(t.note(), 'Loading this part again…');
  await t.answer();
  await decodeError(t);
  assert.equal(t.requests.length, 3);
  assert.match(t.requests[2].path, /force=true/, 'the repair\'s next step: a re-encode');
  assert.equal(t.note(), 'This copy is damaged at 9:14. Re-encoding it to play past the damage…');
});

test('L3. 6 s after coming back the grace is over: the damage path', async () => {
  const t = iphone();
  await playing(t);
  await hide(t);
  await t.advance(30000);
  await show(t);
  await t.advance(6000);
  await decodeError(t);
  assert.doesNotMatch(t.requests.at(-1).path, /force=true/, '#83: the damage path\'s first step, the spot again');
  await t.answer();
  await decodeError(t);
  assert.match(t.requests.at(-1).path, /force=true/);
  assert.match(t.note(), /^This copy is damaged at 9:14\./);
});

test('L3. a converted film (Chrome, hls.js, no leave): again, re-encoded, then skipped 6 s and reported (#83; it skipped 15 s at once)', async () => {
  const t = harness.player({ info: { mode: 'transcode' }, position: 600 });
  const reports = [];
  await t.open();
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { if (/\/diagnostic$/.test(url)) reports.push(opts.json); return api(url, opts); };
  await t.answer();
  await t.plays(0);
  const v = t.video();
  v.currentTime = 30;
  v.emit('timeupdate');
  await decodeError(t);
  assert.equal(t.start(t.requests[1]), 630, '#83: the same spot again');
  assert.equal(t.note(), 'Loading this part again…');
  await t.answer();
  await decodeError(t);
  assert.equal(t.start(t.requests[2]), 630);
  assert.match(t.requests[2].path, /force=true/, 'a fresh re-encode there');
  await t.answer();
  await decodeError(t);
  assert.equal(t.start(t.requests[3]), 636, 'then the smallest skip');
  assert.equal(t.note(), 'This copy is damaged at 10:30. Skipping past it…');
  await t.answer();
  await t.plays(0);
  v.currentTime = 5;
  v.emit('timeupdate');
  await t.flush();
  assert.deepEqual(reports.filter((r) => r.event === 'damaged').map((r) => [r.damaged_at, r.reason]), [[630, 'skipped']]);
});

// ---------- L4-L5: the load again fails again

test('L4. the load made while hidden fails again at the same spot while visible: the damage path', async () => {
  const t = iphone();
  await playing(t);
  await hide(t);
  await decodeError(t);
  await t.answer();
  await t.advance(30000);
  await show(t);
  await t.advance(3000);
  await t.plays(SPOT); // the owner presses play
  await t.advance(3000);
  await decodeError(t); // 6 s back, at 9:14 again
  assert.equal(t.requests.length, 3);
  assert.match(t.requests[2].path, /force=true/, 'now the repair: a re-encode');
  assert.equal(t.note(), 'This copy is damaged at 9:14. Re-encoding it to play past the damage…');
});

test('L4. within the first seconds back, the hidden load\'s failure gets one load of its own; the next is damage', async () => {
  const t = iphone();
  await playing(t);
  await hide(t);
  await decodeError(t);
  await t.answer();
  await show(t);
  await t.plays(SPOT);
  await t.advance(1000);
  await decodeError(t);
  // Day 12, player 3: first a re-attach on the same session (no new one), then one load of its own; the next is damage.
  assert.equal(t.requests.length, 2, 're-attached');
  assert.equal(t.client().recovered, 1);
  notDamage(t, 'back, re-attached');
  await t.plays(SPOT);
  await t.advance(500);
  await decodeError(t);
  assert.equal(t.requests.length, 3, 'one load after coming back');
  assert.doesNotMatch(t.requests[2].path, /force=true/);
  notDamage(t, 'back, first failure');
  await t.answer();
  await t.plays(SPOT);
  await t.advance(1000);
  await decodeError(t);
  assert.equal(t.requests.length, 4);
  assert.match(t.requests[3].path, /force=true/, 'its load on coming back failed too: the copy');
  assert.match(t.note(), /^This copy is damaged at 9:14\./);
});

test('L5. the hidden load fails again while still hidden: nothing more out of sight; one paused load when back', async () => {
  const t = iphone();
  await playing(t);
  await hide(t);
  await decodeError(t);
  await t.answer();
  await t.plays(SPOT); // hls.js placed it (it never plays out of sight on an iPhone; the harness needs a position)
  t.video().paused = true;
  await decodeError(t);
  assert.equal(t.requests.length, 2, 'no second load out of sight');
  await t.advance(120000);
  assert.equal(t.requests.length, 2);
  notDamage(t, 'still hidden');
  await show(t);
  // Day 12, player 3: once the page is back, hls.js re-attaches the element on the same session (no new one).
  assert.equal(t.requests.length, 2, 'once the page is back: no new session');
  assert.equal(t.client().recovered, 1, 're-attached');
  await t.answer();
  // Day 47, #231 (docs/IOS-PLAYBACK.md "Day 47: back, it plays on"): it was playing as the page went, and no Pause was
  // pressed since, so it plays on (before: paused under "Loading this part again…").
  assert.equal(t.video().paused, false, '#231: playing as it went, it plays on');
  notDamage(t, 'back');
  await t.plays(SPOT);
  await t.advance(6000);
  await decodeError(t);
  assert.match(t.requests.at(-1).path, /force=true/, 'then a failure is the damage path');
});

// ---------- L6-L7: Picture in Picture and the page cache

test('L6. Picture in Picture: hidden but in PiP is no leave; the first seconds after PiP opens or closes are', async () => {
  const pip = (t, on) => {
    const v = t.video();
    t.document.pictureInPictureElement = on ? v : null;
    v.emit(on ? 'enterpictureinpicture' : 'leavepictureinpicture');
  };
  // Swiped home in PiP: 10 s on, a decode error is the copy's (its picture is decoded in the PiP window).
  let t = iphone();
  await playing(t);
  pip(t, true);
  await hide(t);
  await t.advance(10000);
  await decodeError(t);
  assert.equal(t.requests.length, 2, 'in PiP: the damage path (no re-attach), its first step the spot again (#83)');
  await t.answer();
  await decodeError(t);
  assert.match(t.requests.at(-1).path, /force=true/, 'in PiP: the damage path');
  // 1 s after PiP opened: the layer moved, a turn.
  t = iphone();
  await playing(t);
  pip(t, true);
  await t.advance(1000);
  await decodeError(t);
  assert.equal(t.requests.length, 1, 'day 12, player 3: re-attached on the same session');
  assert.equal(t.client().recovered, 1, 'PiP opened: the same mode');
  notDamage(t, 'PiP opened');
  // 1 s after PiP closed.
  t = iphone();
  await playing(t);
  pip(t, true);
  await t.advance(10000);
  pip(t, false);
  await t.advance(1000);
  await decodeError(t);
  assert.equal(t.requests.length, 1, 'day 12, player 3: re-attached on the same session');
  assert.equal(t.client().recovered, 1);
  notDamage(t, 'PiP closed');
});

test('L7. the page cache: pagehide (kept) and pageshow are a leave and a return', async () => {
  const t = iphone();
  await playing(t);
  await fireWin(t, 'pagehide', { persisted: true });
  await decodeError(t);
  assert.equal(t.requests.length, 2, 'kept in the page cache: a load at the spot');
  assert.doesNotMatch(t.requests[1].path, /force=true/);
  notDamage(t, 'pagehide');
  await t.answer();
  await t.advance(30000);
  await fireWin(t, 'pageshow', { persisted: true });
  await t.plays(SPOT);
  await t.advance(1000);
  await decodeError(t);
  assert.equal(t.requests.length, 2, 'its first seconds back: day 12, player 3: re-attached, no new session');
  assert.equal(t.client().recovered, 1);
  notDamage(t, 'pageshow');
});

// ---------- L8: other rules kept

test('L8. a repair already under way keeps its steps; its step timer waits while the page is hidden', async () => {
  const t = iphone();
  await playing(t);
  await decodeError(t); // a real damage, visible: the spot again (#83)
  await t.answer();
  await decodeError(t); // then the repair's re-encode
  assert.equal(reencodes(t), 1);
  await t.answer();
  await hide(t);
  await t.advance(120000);
  assert.equal(t.requests.length, 3, 'nothing plays out of sight: no next step from the step timer');
  // Day 7 (docs/IOS-PLAYBACK.md "Day 7: player"): the step itself failing while hidden is the device's too: the same
  // step loads again (the re-encode at the spot), not the next one (it was "Skipping past it…" until day 6).
  await decodeError(t);
  assert.equal(t.requests.length, 4);
  assert.equal(reencodes(t), 2, 'the same step: the re-encode again');
  assert.equal(t.start(t.requests[3]), SPOT);
  assert.equal(t.note(), 'Loading this part again…');
});
