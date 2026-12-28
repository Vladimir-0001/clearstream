'use strict';
// The newest press wins (docs/IOS-PLAYBACK.md "Newest press wins"). The real openPlayer in the shared harness.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/newest_press_wins.cjs
// Another screen of the same account took this one's session (the server's 404 with X-Clearstream-Stopped: account,
// app/vod.py and transcode.py _make_account_room). The stopped player started again by itself, which took the film back
// from that screen, whose player took it back in turn. Now it waits paused for a Play; any other stop carries on.
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const SPOT = 554.8;
const TAKEN = 'Playing on another screen';

async function playingThenStopped(why, { apple = true } = {}) {
  const t = harness.player({ apple, mediaEvents: true, recordClasses: true, intervals: (fn) => fn.toString().includes('stoppedAsked'), position: SPOT, info: { mode: 'remux', audio: [{ codec: 'aac', channels: 6, default: true }] },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8?playback_token=T${i}`, start: 0, timeline: 'vod' }) });
  t.ctx.fetch = async () => ({ ok: true, status: 200, headers: { get: () => null }, json: async () => ({}), text: async () => '#EXTM3U\n' });
  await t.open(); await t.answer(); await t.plays(SPOT);
  const v = t.video();
  Object.assign(v, { readyState: 4, seeking: false });
  assert.equal(t.requests.length, 1);
  let probes = 0;
  // Every ask about the session now answers as the server does for a stopped one (the playing check's stats included).
  t.ctx.fetch = async () => (probes++, { ok: false, status: 404, headers: { get: (k) => (/x-clearstream-stopped/i.test(k) ? why : null) }, text: async () => '' });
  if (!apple) { // hls.js: its own fragment ask gets that answer (fatal after its retries)
    const stopped = { status: 404, getResponseHeader: (k) => (/x-clearstream-stopped/i.test(k) ? why : null) };
    t.client().raise({ type: 'networkError', details: 'fragLoadError', fatal: true, frag: { start: 560, duration: 2 }, response: { code: 404 }, networkDetails: stopped });
    await t.flush();
    return { t, v };
  }
  await t.advance(11000); // STOPPED_CHECK_MS
  assert.ok(probes >= 1, 'the playing check asked whether its session still stands');
  return { t, v };
}
const fire = async (t, name) => { for (const fn of t.docListeners.get(name) || []) fn({}); await t.flush(); };
const stage = (t) => t.elements.filter((e) => t.classesOf(e).includes('player-stage')).at(-1);
const loading = (t) => t.classesOf(stage(t)).includes('is-loading');
const said = (t) => String(t.ctx.$('#player-note')?.textContent ?? '').includes(TAKEN);

test('another screen of this account took the film: it waits paused, starts nothing by itself, and Play takes it back', async () => {
  const { t, v } = await playingThenStopped('account');
  assert.equal(t.requests.length, 1, 'before: the stopped player asked for a new session at once, pushing the other screen out');
  assert.equal(v.paused, true, 'paused where it was, not playing on over the other screen');
  assert.ok(said(t), `says where the film went (${TAKEN})`);
  v.play(); // the player's own plays (heldBack on coming back, a wait's end): refused until a Play press
  assert.equal(v.paused, true);
  await t.advance(120000);
  assert.equal(t.requests.length, 1, 'two minutes on, still nothing asked: no ping-pong');
  assert.equal(v.paused, true);
  t.document.hidden = true; await fire(t, 'visibilitychange'); await t.advance(60000); // away from the app and back
  t.document.hidden = false; await fire(t, 'visibilitychange'); await t.advance(30000);
  assert.equal(t.requests.length, 1, 'coming back starts nothing either');
  assert.equal(v.paused, true);
  assert.ok(said(t));
  t.ctx.fetch = async () => ({ ok: true, status: 200, headers: { get: () => null }, json: async () => ({}), text: async () => '#EXTM3U\n' });
  const play = t.elements.find((e) => e.tag === 'button' && !e.hidden && t.labelOf(e) === 'Play');
  assert.ok(play, `the Play button (${t.buttons().join(', ')})`);
  play.emit('click'); await t.flush();
  assert.equal(t.requests.length, 2, 'Play asks for a new session');
  assert.match(t.requests[1].path, /start=5[45]\d\./, 'at the spot it stopped');
  await t.answer(); await t.flush();
  const w = t.video(); w.emit('playing'); await t.flush();
  assert.equal(w, v, 'one player');
  assert.equal(w.paused, false, 'the press plays it');
  assert.ok(!said(t), 'the words go once it plays');
});

test('the small window\'s or AirPlay\'s own Play (no press of ours) takes it back too', async () => {
  const { t, v } = await playingThenStopped('account');
  // #1119 r1 (S1): before the window's Play, the takeover holds (on the base it had already asked again by itself).
  assert.equal(t.requests.length, 1, 'nothing asked before that Play');
  assert.equal(v.paused, true);
  assert.ok(said(t));
  t.ctx.fetch = async () => ({ ok: true, status: 200, headers: { get: () => null }, json: async () => ({}), text: async () => '#EXTM3U\n' });
  v.paused = false; v.emit('play'); await t.flush();
  assert.equal(t.requests.length, 2);
});

// #1119 r1 (B1): the stopped stream's own late error (Apple's player gives up on it a moment later) is no Play.
for (const code of [2, 3, 4]) {
  test(`the stopped stream's late element error (code ${code}) starts nothing by itself either`, async () => {
    const { t, v } = await playingThenStopped('account');
    v.error = { code, message: '' };
    v.emit('error'); await t.flush();
    await t.advance(60000);
    assert.equal(t.requests.length, 1, 'before: a recover, a damaged copy or a fallback asked for a second session');
    assert.equal(v.paused, true);
    assert.ok(said(t), 'the words stay, not "Reconnecting…"');
    v.error = null;
    t.ctx.fetch = async () => ({ ok: true, status: 200, headers: { get: () => null }, json: async () => ({}), text: async () => '#EXTM3U\n' });
    v.paused = false; v.emit('play'); await t.flush();
    assert.equal(t.requests.length, 2, 'a Play still takes it back');
  });
}

// #1119 r1 (S2): hls.js (other browsers) the same: it stops loading, waits paused with the words and no spinner.
test('hls.js: another screen took it: loading stops, it waits paused, no spinner, and Play takes it back', async () => {
  const { t, v } = await playingThenStopped('account', { apple: false });
  const c = t.client();
  assert.equal(c.loads.stopped, true, 'hls.js asks for nothing more');
  await t.advance(60000);
  assert.equal(t.requests.length, 1);
  assert.equal(v.paused, true);
  assert.ok(said(t));
  assert.ok(!loading(t), 'no spinner left over the paused picture');
  t.ctx.fetch = async () => ({ ok: true, status: 200, headers: { get: () => null }, json: async () => ({}), text: async () => '#EXTM3U\n' });
  v.paused = false; v.emit('play'); await t.flush();
  assert.equal(t.requests.length, 2, 'a Play asks for a new session');
});

for (const why of ['share', '1']) {
  test(`a stop that was no takeover (${why}) still carries on by itself, as before`, async () => {
    const { t, v } = await playingThenStopped(why);
    assert.equal(t.requests.length, 2, 'the restart asked for its new session at once');
    assert.ok(!said(t));
    v.paused = true;
    v.play();
    assert.equal(v.paused, false, 'the player\'s own plays work');
  });
}
