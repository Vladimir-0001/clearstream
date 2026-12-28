'use strict';
// Bugfinder #205: Play pressed at the download's edge (docs/STREAMING.md "December 26: Play at the edge"). The real
// openPlayer in the shared harness (tests/player_harness.js) on the virtual clock: a 4:30 episode still downloading,
// Apple's own player (the real iPhone app: no hls.js), whose element ends where the downloaded part stops (iOS fires
// `pause` and `ended` there). The edge wait (day 22, edgeEndWait) holds with the spinner and "Waiting for…".
// Before: Play there called el.play() on the ended element; WebKit restarts an ended element at its own 0:00, so the
// wait's look saw it playing and left: no words, no spinner, a black silent "playing" from the session's start.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/edge_play_205.cjs
// P1  Play at the edge keeps the wait (spinner + words, no restart at the session's 0:00, the place never saved
//     earlier) and it plays on by itself from the spot once more has downloaded
// P2  the family's path: Play on a film that really ended (no download) still plays it again
// P3  an edge in the last 10 s is not the end: no "Watch again" or end card, and Play waits there too
// P4  an edge in the last 5 s of an episode does not start the next one (Up next's end); its true end still does
// P5  the lock screen's / a headset's Play (Media Session) at the edge keeps the wait as the page's Play does (#1047 r1)
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const APPLE = { vendor: 'Apple Computer, Inc.', userAgent: 'Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 clearstream-app' };
const IGNORE = ['audioCheck', 'slowStart', 'hideResumed', 'deferredFallback', 'hideChrome'];
const stageClasses = (t) => t.classesOf(t.elements.filter((e) => t.classesOf(e).includes('player-stage')).find((e) => t.classesOf(e).includes('is-active')));
const playButton = (t) => t.elements.find((e) => e.tag === 'button' && /player-touch-hide/.test(e.attrs.class ?? '') && /^(Play|Pause|Watch again)$/.test(e.attrs['aria-label'] ?? ''));
const press = async (t) => { playButton(t).emit('click', { detail: 1 }); await t.flush(); };
const down = (s, more = {}) => ({ fraction: s / 270, playable_seconds: s, ...more });

// Apple's own player at `position`, `edge` seconds downloaded. play() on an ended element restarts it at its own 0:00
// first, as WebKit does (HTML's play() steps); `w.restarts` counts those.
async function apple({ position = 100, edge = 134, downloading = true, session = null } = {}) {
  const t = harness.player({ watchdog: true, mediaEvents: true, recordClasses: true, position, limit: 7200, ignore: IGNORE,
    intervals: (fn) => /stuckSince|playback-info/.test(fn.toString()), context: { navigator: session ? { ...APPLE, mediaSession: session } : APPLE },
    info: { mode: 'remux', duration: 270, downloading: downloading ? down(edge) : null } });
  const w = { t, answer: { ...t.info, downloading: downloading ? down(edge, { speed: 150000, arriving: true }) : null }, restarts: 0 };
  t.saves = [];
  const api = t.ctx.api;
  let opened = false;
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && /^\/api\/playback\//.test(url)) t.saves.push(opts.json?.position);
    return opened && url.split('?')[0].endsWith('/playback-info') ? Promise.resolve(w.answer) : api(url, opts);
  };
  await t.open(); await t.answer();
  opened = true;
  assert.equal(t.client(), undefined, 'Apple\'s own player (no hls.js)');
  const v = t.video();
  const play = v.play.bind(v);
  v.play = () => {
    if (v.ended) { w.restarts += 1; v.ended = false; v.currentTime = 0; v.emit('seeking'); v.emit('timeupdate'); }
    return play();
  };
  v.readyState = 4;
  await t.plays(0);
  for (let i = 0; i < 20; i++) { v.currentTime += 0.25; v.emit('timeupdate'); await t.advance(250); }
  w.v = v;
  // The element reaches `to` (this session's timeline) and ends itself there, as Apple's player does.
  w.ends = async (to) => { v.currentTime = to; v.paused = true; v.ended = true; v.emit('pause'); v.emit('ended'); await t.advance(1000); };
  return w;
}

// ---------- P1: Play at the edge

test('P1. Play pressed where the download stops keeps the waiting words and the spinner (before: WebKit restarted the ended element at its 0:00, a black silent "playing"), the place is never saved earlier, and it plays on by itself from the spot', async () => {
  const w = await apple({ position: 100, edge: 134 });
  const { t, v } = w;
  await w.ends(34); // the download's edge: 1:40 + 34 s = 2:14
  let classes = stageClasses(t);
  assert.ok(classes.includes('is-loading'), `the edge wait's spinner (${classes})`);
  assert.match(t.note() || '', /^Waiting for/, 'the edge wait\'s words');
  const saved = t.saves.length;
  await press(t);
  await t.advance(2000);
  classes = stageClasses(t);
  assert.equal(w.restarts, 0, 'Play does not send the ended element back to its own 0:00');
  assert.ok(v.paused && v.currentTime > 30, `the element stays at the edge (paused ${v.paused}, ${v.currentTime})`);
  assert.ok(classes.includes('is-loading'), `the spinner stays (${classes})`);
  assert.ok(!classes.includes('is-paused'), `not shown as paused (${classes})`);
  assert.match(t.note() || '', /^Waiting for/, `the waiting words stay (${t.note()})`);
  const after = t.saves.slice(saved).filter((s) => s !== undefined);
  assert.ok(after.every((s) => s >= 130), `the place is never saved earlier than the edge (${after})`);
  assert.equal(t.requests.length, 1, 'nothing new to play yet');
  // The download moves on: once the hold's 20 s are in past the spot, a new session there, by itself.
  w.answer = { ...t.info, downloading: down(160, { speed: 900000, arriving: true }) };
  await t.advance(5000);
  assert.equal(t.requests.length, 2, 'a new session once more has downloaded');
  assert.ok(Math.abs(t.start(t.requests[1]) - 134) < 1.5, `at the spot (${t.start(t.requests[1])})`);
  assert.ok(!/^Waiting for/.test(t.note() || ''), `its words go with the new session (${t.note()})`);
});

// ---------- P5: the system's Play at the edge

const mediaSession = () => {
  const handlers = {};
  return { handlers, metadata: null, playbackState: 'none', setActionHandler(action, fn) { handlers[action] = fn; }, setPositionState() {} };
};

test('P5. Play from the lock screen or a headset where the download stops keeps the wait too (desk r1: Media Session Play restarted the element from 34 to 0 and ended the wait), then plays on from the spot', async () => {
  const session = mediaSession();
  const w = await apple({ position: 100, edge: 134, session });
  const { t, v } = w;
  assert.equal(typeof session.handlers.play, 'function', 'the player answers the system\'s Play');
  await w.ends(34);
  assert.match(t.note() || '', /^Waiting for/, 'the edge wait\'s words');
  session.handlers.play({ action: 'play' });
  await t.flush();
  await t.advance(2000);
  assert.equal(w.restarts, 0, 'the system\'s Play does not send the ended element back to its own 0:00');
  assert.ok(v.paused && v.currentTime > 30, `the element stays at the edge (paused ${v.paused}, ${v.currentTime})`);
  assert.ok(stageClasses(t).includes('is-loading'), 'the spinner stays');
  assert.match(t.note() || '', /^Waiting for/, `the waiting words stay (${t.note()})`);
  assert.equal(t.requests.length, 1, 'nothing new to play yet');
  w.answer = { ...t.info, downloading: down(160, { speed: 900000, arriving: true }) };
  await t.advance(5000);
  assert.equal(t.requests.length, 2, 'a new session once more has downloaded');
  assert.ok(Math.abs(t.start(t.requests[1]) - 134) < 1.5, `at the spot (${t.start(t.requests[1])})`);
});

// ---------- P3: the edge in the film's last seconds

test('P3. an edge within the end\'s last 10 s (8 s left downloading) is not the end: no "Watch again", and Play waits there instead of replaying from 0:00', async () => {
  const w = await apple({ position: 230, edge: 262 });
  const { t, v } = w;
  await w.ends(32); // 3:50 + 32 s = 4:22 of 4:30
  assert.equal(playButton(t).attrs['aria-label'], 'Play', 'the button says Play, not "Watch again"');
  assert.match(t.note() || '', /^Waiting for/, 'the edge wait\'s words');
  await press(t);
  await t.advance(2000);
  assert.equal(w.restarts, 0, 'no replay');
  assert.equal(t.requests.length, 1, 'no new session from the film\'s 0:00');
  assert.match(t.note() || '', /^Waiting for/, `the waiting words stay (${t.note()})`);
  assert.ok(stageClasses(t).includes('is-loading'), 'the spinner stays');
});

// ---------- P2: the family's path

test('P2. Play on a film that really ended (nothing downloading) plays it again, as before', async () => {
  const w = await apple({ position: 100, downloading: false });
  const { t, v } = w;
  await t.toEnd(170);
  await t.advance(1000);
  await press(t);
  await t.advance(1000);
  assert.ok(!v.paused, 'Play plays');
  assert.ok(!/^Waiting for/.test(t.note() || ''), `no waiting words (${t.note()})`);
});

// ---------- P4: Up next at the edge

// Mr Halfway S1 E3 (30 min) with S1 E4 ready next (tests/d15_review_next.cjs's episode), `downloading`: this episode's
// own download, `playable` seconds of it in.
async function episode(playable = null) {
  const opened = [], played = [];
  const t = harness.player({ position: 0, nas: harness.fakeNas({ others: [] }),
    info: { mode: 'remux', duration: 1800, downloading: playable == null ? null : { fraction: playable / 1800, playable_seconds: playable } },
    context: {
      rightsRemembered: () => true,
      nextEpisodeAfter: () => ({ season: 1, episode: 4, title: 'Four', released: '2018-04-01' }), epShort: (s, e) => `S${s} E${e}`,
      sheetFor: () => ({ avail: {} }), refreshAvailability: async () => {}, localFor: () => null, downloadFor: () => ({ phase: 'done' }),
      pressPlay: async (...a) => { played.push(a); },
      cachedApi: async () => ({ items: [{ name: 'Mr Halfway', title: null, files: [
        { media: { id: 1, rel_path: 'Mr Halfway/S01E03.mkv' }, season: 1, episodes: [3] },
        { media: { id: 4, rel_path: 'Mr Halfway/S01E04.mkv' }, season: 1, episodes: [4] }] }] }) } });
  vm.runInContext(harness.between('const UP_NEXT_SECONDS', 'function nextEpisodeAfter('), t.ctx);
  const api = t.ctx.api;
  t.ctx.api = (url, opts) => {
    if (url.endsWith('/credits')) return Promise.resolve({});
    if (!url.endsWith('/display')) return api(url, opts);
    return Promise.resolve({ title: 'Mr Halfway', subtitle: 'S1 · E3 · Three', kind: 'series', title_id: null, season: 1, episode: 3,
      next_status: { season: 1, episode: 4, title: 'Four', state: 'ready', media_id: 4, progress: null, released: '2018-04-01' } });
  };
  const realOpen = t.ctx.openPlayer;
  t.ctx.openPlayer = (...a) => (a[0]?.id === 1 && !opened.length ? realOpen(...a) : void opened.push(a));
  t.opened = opened; t.played = played;
  t.ctx.openPlayer({ id: 1, title: 'Mr Halfway S01E03', kind: 'video', mtime: 1 }, null, null, {}); // a library show (d15's)
  await t.flush(); await t.answer(); await t.plays(0);
  return t;
}

test('P4. the download\'s edge 3 s before an episode\'s end does not start the next episode (before: Up next took it as the end); its true end still does', async () => {
  const edge = await episode(1797);
  await edge.toEnd(1797);
  await edge.advance(1000);
  assert.equal(edge.opened.length + edge.played.length, 0, 'the next episode did not start at the edge');
  assert.equal(playButton(edge).attrs['aria-label'], 'Play', 'no "Watch again"');
  const done = await episode(null);
  await done.toEnd(1797);
  await done.advance(1000);
  assert.deepEqual(done.opened.map((a) => a[0].id), [4], 'the true end goes on to S1 E4');
});
