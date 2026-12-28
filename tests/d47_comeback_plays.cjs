'use strict';
// Day 47, bugfinder #231 (docs/IOS-PLAYBACK.md "Day 47: back, it plays on"). The real openPlayer in the shared harness.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d47_comeback_plays.cjs
// iOS pauses the film itself as the app goes. The player took that pause for the viewer's, so a picture rebuilt on
// coming back sat paused under "Loading this part again…". Now: playing as it went, it plays on; iOS refusing to start it
// by itself, the normal paused player with its big Play (never the loading words); Pause pressed before leaving, paused.
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const SPOT = 554.8;
const LEFT_WORDS = 'Loading this part again…';

function apple() {
  const t = harness.player({ apple: true, position: SPOT, info: { mode: 'remux', audio: [{ codec: 'aac', channels: 6, default: true }] },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8?playback_token=T${i}`, start: 0, timeline: 'vod' }) });
  t.Element.prototype.getContext = function getContext() { return { drawImage: () => {}, getImageData: () => ({ data: [1, 2, 3, 255] }) }; };
  t.reports = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { if (/\/diagnostic$/.test(url)) t.reports.push(opts.json); return api(url, opts); };
  t.ctx.fetch = async () => ({ ok: true, status: 200, headers: { get: () => null }, text: async () => '#EXTM3U\n' });
  return t;
}
const fire = async (t, name) => { for (const fn of t.docListeners.get(name) || []) fn({}); await t.flush(); };
function stageClasses(t) {
  const stage = t.elements.filter((e) => /(^|\s)player-stage(\s|$)/.test(e.attrs.class ?? '')).at(-1);
  assert.ok(stage, 'the player\'s stage');
  const set = new Set(String(stage.attrs.class).split(/\s+/));
  stage.classList = {
    add: (...c) => c.forEach((x) => set.add(x)), remove: (...c) => c.forEach((x) => set.delete(x)),
    toggle: (c, on = !set.has(c)) => (on ? set.add(c) : set.delete(c), on), contains: (c) => set.has(c),
  };
  return set;
}
const refuse = () => Promise.reject(Object.assign(new Error('The request is not allowed by the user agent.'), { name: 'NotAllowedError' }));

// Playing at SPOT; the app goes (iOS pauses the film a moment later), comes back after 30 s, and the picture can't be
// decoded any more: the player rebuilds it on the same session.
async function leaveAndComeBack(t, { pressPause = false, refused = false, away = 30000, broken = true } = {}) {
  await t.open(); await t.answer(); await t.plays(SPOT);
  const v = t.video();
  Object.assign(v, { videoWidth: 1920, videoHeight: 1080, readyState: 4, seeking: false });
  Object.assign(t.elements.find((e) => e.kids?.includes?.(v)), { clientWidth: 390, clientHeight: 844 });
  const classes = stageClasses(t);
  if (pressPause) {
    // The play/pause button (its label follows play events, which this element doesn't fire): a press while playing.
    const button = t.elements.find((e) => e.tag === 'button' && !e.hidden && /^(Play|Pause)$/.test(t.labelOf(e)));
    assert.ok(button, `the play/pause button (${t.buttons().join(', ')})`);
    button.emit('click'); await t.flush();
    assert.equal(v.paused, true);
    v.emit('pause'); await t.flush(); // as a browser fires it (this element's pause() fires nothing)
  }
  t.document.hidden = true; await fire(t, 'visibilitychange');
  await t.advance(600);
  if (!v.paused) { v.pause(); v.emit('pause'); await t.flush(); } // iOS's own pause, not the viewer's
  await t.advance(away);
  t.document.hidden = false; await fire(t, 'visibilitychange');
  await t.advance(1000);
  if (!broken) return { v, classes };
  if (refused) v.play = refuse;
  await t.decodeError();
  await t.flush();
  v.currentTime = 0; v.emit('loadedmetadata'); await t.flush();
  return { v, classes };
}

test('#231 playing as the app went: the picture rebuilt on coming back plays on (before: paused under the loading words)', async () => {
  const t = apple();
  const { v } = await leaveAndComeBack(t);
  assert.equal(t.reports.find((r) => r.event === 'left_reload')?.reason, 'decode reattach');
  assert.equal(v.currentTime, SPOT, 'back at the spot');
  assert.equal(v.paused, false, 'before #231: iOS\'s own pause counted as the viewer\'s, and it stayed paused');
});

test('#231 iOS refusing to start it by itself: the big Play, never "Loading this part again…"; nothing loads again', async () => {
  const t = apple();
  const { v, classes } = await leaveAndComeBack(t, { refused: true });
  await t.flush();
  assert.equal(v.paused, true);
  assert.notEqual(t.note(), LEFT_WORDS, 'the loading words over a picture that waits for a tap');
  assert.ok(classes.has('is-paused') && !classes.has('is-loading'), `the paused player and its big Play (${[...classes]})`);
  assert.ok(t.reports.some((r) => r.event === 'autoplay_refused'), 'reported as before');
  const asked = t.requests.length;
  await t.advance(9000);
  assert.equal(t.requests.length, asked, 'the 8 s late timer loads nothing more: it waits for the tap');
});

test('#231 Pause pressed before leaving: it stays paused on coming back', async () => {
  const t = apple();
  const { v } = await leaveAndComeBack(t, { pressPause: true });
  assert.equal(v.paused, true, 'nothing plays unasked');
});

const LONG = 31 * 60 * 1000;

test('#231 r2 away longer than 30 minutes: the rebuilt picture comes back paused at its spot, with the big Play', async () => {
  const t = apple();
  const { v, classes } = await leaveAndComeBack(t, { away: LONG });
  await t.flush();
  assert.equal(v.paused, true, 'nothing aloud when the phone is opened hours later');
  assert.equal(v.currentTime, SPOT, 'at the spot');
  assert.notEqual(t.note(), LEFT_WORDS, 'never the loading words over a picture that waits for a tap');
  assert.ok(classes.has('is-paused') && !classes.has('is-loading'), `the paused player and its big Play (${[...classes]})`);
});

test('#231 r2 away longer than 30 minutes, the picture survived: iOS starting it by itself is paused again', async () => {
  const t = apple();
  const { v } = await leaveAndComeBack(t, { away: LONG, broken: false });
  v.paused = false; v.emit('play'); await t.flush(); // WebKit resuming the surviving picture, no press
  assert.equal(v.paused, true, 'paused again at once');
  assert.equal(v.currentTime, SPOT);
  await t.advance(6000);
  assert.equal(v.paused, true);
});

test('#231 r2 within 30 minutes, the picture survived: iOS starting it by itself is left alone', async () => {
  const t = apple();
  const { v } = await leaveAndComeBack(t, { away: 29 * 60 * 1000, broken: false });
  v.paused = false; v.emit('play'); await t.flush();
  assert.equal(v.paused, false);
});

test('#231 r2 another screen took the session while the phone was away: back, it waits paused, never aloud at the old spot', async () => {
  // Playing as the app went; the picture broke out of sight and loaded again there, held (heldBack plays it on return).
  // Meanwhile the same account played this film on another screen, which took this session's place.
  const t = apple();
  await t.open(); await t.answer(); await t.plays(SPOT);
  const v = t.video();
  Object.assign(v, { videoWidth: 1920, videoHeight: 1080, readyState: 4, seeking: false });
  t.document.hidden = true; await fire(t, 'visibilitychange');
  await t.advance(600);
  v.pause(); v.emit('pause'); await t.flush(); // iOS's own pause
  await t.decodeError(); await t.flush();
  await t.answer(); await t.flush();
  const w = t.video(); Object.assign(w, { readyState: 4 }); w.emit('loadedmetadata'); await t.flush();
  let probes = 0;
  t.ctx.fetch = async (url) => /index\.m3u8/.test(String(url)) && ++probes
    ? { ok: false, status: 404, headers: { get: (k) => (/x-clearstream-stopped/i.test(k) ? '1' : null) }, text: async () => '' }
    : { ok: true, status: 200, headers: { get: () => null }, text: async () => '#EXTM3U\n' };
  await t.advance(60000);
  t.document.hidden = false; await fire(t, 'visibilitychange');
  await t.flush(); await t.advance(1000);
  assert.equal(probes, 1, 'the return asked whether its session still stands');
  assert.equal(t.requests.length, 3, 'the stopped restart asks once, as before (its answer says the reason or the film)');
  assert.equal(t.video(), v, 'one player');
  assert.equal(v.paused, true, 'before: heldBack played it, and the stopped restart loaded it playing aloud at the old spot');
  await t.advance(30000);
  assert.equal(v.paused, true);
});

test('day 50 + #231: playing as the app went, another screen took it while away: back, heldBack plays nothing; Play starts it', async () => {
  // docs/IOS-PLAYBACK.md "Day 50: two screens". The stop is heard out of sight (Apple's player's check of its session,
  // before iOS's pause), so nothing loads then. Nothing was held this leave, so heldBack has nothing to play: back, it
  // waits under the note; only the viewer's Play starts a session (the held case is the #231 r2 test above).
  const t = apple();
  await t.open(); await t.answer(); await t.plays(SPOT);
  const v = t.video();
  Object.assign(v, { videoWidth: 1920, videoHeight: 1080, readyState: 4, seeking: false });
  t.document.hidden = true; await fire(t, 'visibilitychange');
  await t.advance(600);
  v.pause(); v.emit('pause'); await t.flush(); // iOS's own pause
  t.ctx.fetch = async () => ({ ok: false, status: 404, headers: { get: (k) => (/x-clearstream-stopped/i.test(k) ? 'account' : null) }, text: async () => '' });
  await t.advance(60000);
  const asks = t.requests.length;
  t.document.hidden = false; await fire(t, 'visibilitychange');
  await t.flush(); await t.advance(1000);
  assert.equal(t.requests.length, asks, 'no session asked on return');
  assert.equal(v.paused, true, 'it waits: never aloud over the other screen');
  assert.match(t.note(), /Playing on another screen\. Press Play to watch here\./);
  t.ctx.fetch = async () => ({ ok: true, status: 200, headers: { get: () => null }, text: async () => '#EXTM3U\n' });
  t.elements.find((e) => e.tag === 'button' && !e.hidden && t.labelOf(e) === 'Play').emit('click'); v.emit('play'); await t.flush(); // this element fires no play event itself
  assert.equal(t.requests.length, asks + 1, 'Play asks for one session here');
});
