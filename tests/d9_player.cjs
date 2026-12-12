// Day 9, player team (docs/IOS-PLAYBACK.md "Day 9: player"). The real openPlayer in the shared harness
// (tests/player_harness.js).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d9_player.cjs
// U1  Auto steps back up to the film's own quality once a viewing, after 3 minutes of playing at the lower quality
//     with no stop and the link measured at 1.5x the film's own need (1x on each fragment); never on a borderline
//     link, after a stop restarts the count, or for a Lower the viewer chose; at most down, up, down in a viewing
// L2  a Lower the viewer chose that fails (refused, a playlist that fails, its encoder gone before the playlist)
//     plays the film's own quality at the same spot, as Auto's does; a direct file's plays the file itself again
// E3  the lower quality's encoder that stops twice after its first frame (or once, with the NAS's word that the GPU
//     can't go on) plays the film's own quality, never the damage path
// D4  the `quality` diagnostic: stepped_down once the answer confirms it, stepped_up, low_failed
const { test } = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const buffered = (from, to) => ({ length: 1, start: () => from, end: () => to });
const SLOW = /^Your connection is slower than this film needs/;
const STEPPING = 'Your connection is slow. Switching to a lower quality…';
const STEPPED = 'Playing a lower quality because your connection is slow';
const STEP_UP = 'Your connection is better. Going back to full quality…';
const LOW_FAILED = 'Your library couldn’t start the lower quality. Going on at the film’s own quality…';
const LOW_STOPPED = /^Your library stopped preparing the lower quality at (\d+:\d\d)\. Going on at the film’s own quality…$/;
const RESTART = /^Your library stopped preparing the film at (\d+:\d\d)\. Starting it again…/;
const low = (r) => /[?&]quality=low(&|$)/.test(r.path);
const forced = (r) => /[?&]force=true(&|$)/.test(r.path);
const answering = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`,
  start: +/start=([\d.]+)/.exec(r.path)[1], timeline: 'event', quality: low(r) ? 'low' : 'auto' });
const fail = (status, message = 'no') => Object.assign(new Error(message), { status });

// A converted film from 10:00 over hls.js (tests/d8_player.cjs's slowPlayer), its diagnostics kept (`t.reports`).
async function slowPlayer({ info = {}, session = answering, playlist } = {}) {
  const perf = { now: () => 0 };
  const t = harness.player({ watchdog: true, position: 600, session, playlist, info: { mode: 'transcode', ...info },
    context: { responses: new Map(), HEALTH_URL: '/api/health', performance: perf } });
  t.Hls.Events.FRAG_LOADING = 'hlsFragLoading';
  t.Hls.Events.LEVEL_LOADED = 'hlsLevelLoaded';
  perf.now = () => 100000 + t.elapsed();
  t.perf = perf;
  const api = t.ctx.api;
  t.reports = [];
  t.ctx.api = (url, opts = {}) => {
    if (/\/diagnostic$/.test(url)) t.reports.push(opts.json);
    return api(url, opts);
  };
  t.quality = () => t.elements.find((e) => e.tag === 'button' && /^Quality/.test(e.attrs?.['aria-label'] ?? ''));
  t.pick = async (value) => {
    t.elements.find((e) => e.attrs?.role === 'menuitemradio' && e._value === value).emit('click');
    await t.flush();
  };
  t.qualityReports = () => t.reports.filter((r) => r.event === 'quality').map(({ quality, reason, trigger, kbps }) => ({ quality, reason, trigger, kbps }));
  if (info.mode === 'direct') {
    await t.open();
    return t;
  }
  await t.open(); await t.answer(); await t.plays(0);
  return t;
}
// hls.js delivered 2 s fragments from `from` to `to` (`bytes` each, `wireMs` each on the wire).
async function delivered(t, from, to, { bytes = 550000, wireMs = 6000 } = {}) { // day 12, player 2: 730 kbit/s (U12-2)
  for (let at = from; at < to; at += 2) {
    const end = t.perf.now();
    t.client().fire('hlsFragLoaded', { frag: { start: at, duration: 2, stats: { loaded: bytes, loading: { start: end - wireMs - 50, first: end - wireMs, end } } } });
  }
  await t.flush();
}
async function waits(t, at, ahead = 0) {
  const v = t.video();
  v.currentTime = at; v.readyState = 2; v.buffered = buffered(0, at + ahead);
  v.emit('timeupdate'); v.emit('waiting');
  await t.flush();
}
// One stop at `at` for `seconds`: the next fragment arrives at 80 kB a second (day 12, player 2: was 40, U12-2).
async function stop(t, at, seconds) {
  const frag = { start: at, duration: 2, stats: { loaded: 1000, loading: { start: t.perf.now() - 10, first: t.perf.now() } } };
  t.client().fire('hlsFragLoading', { frag });
  await waits(t, at);
  for (let s = 0; s < seconds; s++) { frag.stats.loaded += 80000; await t.advance(1000); }
  return frag; // day 16: U1 lands it
}
// tests/d8_player.cjs Q1: 700 kbit/s against a 2.2 Mbit/s film, the second stop steps down at 10:07; then the lower
// quality plays (this load's 0:00 is 10:07).
async function steppedDown(options, said = STEPPING) { // day 13: `said`, a refusal answered during the stop (warmSwitch)
  const t = await slowPlayer(options);
  await delivered(t, 0, 4);
  await stop(t, 4, 12);
  await delivered(t, 4, 6);
  await t.plays(4.1);
  const v = t.video();
  v.readyState = 4; v.buffered = buffered(0, 7);
  v.currentTime = 5; await t.advance(1000);
  await stop(t, 7, 12);
  assert.equal(t.requests.length, 2, 'stepped down');
  assert.ok(low(t.requests[1]));
  assert.equal(t.note(), said);
  return t;
}
// The film plays `seconds` from `from` on this load, a 2 s fragment of the lower quality (1.1 Mbit/s: 275 kB)
// arriving every 2 s at `mbit` on the wire (`slowAt`: one fragment at that second comes at `slowMbit` instead). It
// ends early when the player asks for a new session (that load's picture is its own); returns the seconds played.
async function healthy(t, from, seconds, { mbit = 5, bytes = 275000, slowAt = -1, slowMbit = 1 } = {}) {
  const v = t.video(), asked = t.requests.length;
  v.readyState = 4;
  for (let s = 0; s < seconds; s++) {
    if (t.requests.length > asked) return s;
    if (s % 2 === 0) {
      const end = t.perf.now(), wire = (bytes * 8 * 1000) / ((s === slowAt ? slowMbit : mbit) * 1e6);
      t.client().fire('hlsFragLoaded', { frag: { start: from + s + 30, duration: 2, stats: { loaded: bytes, loading: { start: end - wire - 50, first: end - wire, end } } } });
    }
    v.currentTime = from + s + 1;
    v.buffered = buffered(0, from + s + 31);
    await t.advance(1000);
  }
  return seconds;
}

// ---------- U1: the step back up

test('U1. 3 minutes of playing at the lower quality on a 5 Mbit/s link (2.3x the film\'s 2.2 Mbit/s): back up once, at the same spot', async () => {
  const t = await steppedDown();
  await t.answer(); await t.plays(0);
  assert.equal(t.note(), STEPPED);
  await healthy(t, 0, 170);
  assert.equal(t.requests.length, 2, 'not before 3 minutes of playing');
  const played = 170 + await healthy(t, 170, 15);
  assert.equal(t.requests.length, 3, 'back up');
  assert.ok(played >= 179 && played <= 181, `after 3 minutes of playing: ${played} s`);
  const up = t.requests[2];
  assert.ok(!low(up) && !forced(up), `the film's own quality: ${up.path}`);
  assert.equal(t.start(up), 607 + played, 'where the picture is (10:07 + 3:00)');
  assert.equal(t.note(), STEP_UP, 'the honest words while it switches');
  assert.equal(t.quality().attrs['aria-label'], 'Quality: Auto');
  await t.answer(); await t.plays(0);
  assert.equal(t.note(), '', 'its words go once the picture plays');
  // Once a viewing: another long healthy stretch (now at the film's own quality) loads nothing more.
  await healthy(t, 0, 400, { bytes: 550000, mbit: 20 });
  assert.equal(t.requests.length, 3);
});

test('U1. guards: a borderline link (1.2x), one slow fragment, a stop in the stretch, a pause, a Lower the viewer chose', async () => {
  // 2.64 Mbit/s: faster than the film needs (2.2), not 1.5x. Five minutes change nothing.
  const border = await steppedDown();
  await border.answer(); await border.plays(0);
  await healthy(border, 0, 300, { mbit: 2.64 });
  assert.equal(border.requests.length, 2, 'a borderline link stays lower: no flip-flop');
  // Fast on average (5 Mbit/s) but one fragment of the last ten came at 1.5 Mbit/s, under the film's own need.
  const burst = await steppedDown();
  await burst.answer(); await burst.plays(0);
  await healthy(burst, 0, 182, { slowAt: 176, slowMbit: 1.5 });
  assert.equal(burst.requests.length, 2, 'a slow fragment among the last ten');
  await healthy(burst, 182, 20);
  assert.equal(burst.requests.length, 3, 'once it is out of the last ten');
  // A stop of 3 s after 2.5 minutes starts the count again.
  const stopped = await steppedDown();
  await stopped.answer(); await stopped.plays(0);
  await healthy(stopped, 0, 150);
  await waits(stopped, 150);
  await stopped.advance(3000);
  await healthy(stopped, 150, 150);
  assert.equal(stopped.requests.length, 2, 'the stretch began again at the stop');
  await healthy(stopped, 300, 35);
  assert.equal(stopped.requests.length, 3, '3 minutes after the stop');
  // A pause holds the count (it neither counts nor starts it again).
  const paused = await steppedDown();
  await paused.answer(); await paused.plays(0);
  await healthy(paused, 0, 100);
  const v = paused.video();
  v.paused = true; v.emit('pause');
  await paused.advance(120000);
  assert.equal(paused.requests.length, 2, 'paused: no step');
  v.paused = false; v.emit('play');
  await healthy(paused, 100, 85);
  assert.equal(paused.requests.length, 3, '100 s + 85 s of playing');
  // The viewer's Lower stays lower.
  const chose = await slowPlayer();
  chose.video().currentTime = 30;
  await chose.pick('low');
  await chose.answer(); await chose.plays(0);
  await healthy(chose, 0, 400);
  assert.equal(chose.requests.length, 2, 'the viewer chose it');
});

test('U1. never a flip-flop: down, up once, down once more on a slow link again, and then it stays', async () => {
  const t = await steppedDown();
  await t.answer(); await t.plays(0);
  await healthy(t, 0, 185);
  assert.equal(t.requests.length, 3, 'up');
  await t.answer(); await t.plays(0);
  // The link is slow again at the film's own quality: the day-8 rule steps down once more (15 s of measured waiting).
  await delivered(t, 0, 4);
  await stop(t, 4, 12);
  await delivered(t, 4, 6);
  await t.plays(4.1);
  const v = t.video();
  v.readyState = 4; v.buffered = buffered(0, 7);
  v.currentTime = 5; await t.advance(1000);
  await stop(t, 7, 12);
  assert.equal(t.requests.length, 4, 'down once more');
  assert.ok(low(t.requests[3]));
  assert.equal(t.note(), STEPPING);
  await t.answer(); await t.plays(0);
  assert.equal(t.note(), STEPPED, 'said again: it is true again');
  // Healthy for ten minutes: it stays lower (up was once a viewing).
  await healthy(t, 0, 600);
  assert.equal(t.requests.length, 4, 'never up a second time');
  assert.match(t.quality().attrs['aria-label'], /^Quality: Auto, playing lower/);
  // Slow again: the day-7 words, never a third step.
  await delivered(t, 640, 644, { bytes: 282000, wireMs: 6400 }); // past what the healthy stretch was given
  const slowFrag = await stop(t, 644, 40);
  assert.match(t.note(), SLOW);
  assert.equal(t.requests.length, 4);
  // Day 16 (docs/IOS-PLAYBACK.md "Day 16: player", item 1c): Auto picked while the link is still measured too slow keeps
  // the lower quality (tests/d16_player.cjs A1). The link keeps up again first here: that fragment lands, then three fast.
  slowFrag.stats.loading.end = t.perf.now();
  t.client().fire('hlsFragLoaded', { frag: slowFrag });
  await delivered(t, 646, 652, { wireMs: 500 });
  // Picking Auto in the menu starts the rules afresh (the viewer's own choice).
  await t.pick('low');
  await t.pick('auto');
  assert.equal(t.requests.length, 5);
  assert.ok(!low(t.requests[4]));
});

// ---------- L2: a Lower the viewer chose that fails

test('L2. the viewer\'s Lower refused (422): the film\'s own quality at the same spot, said honestly, no re-encode, no card', async () => {
  const t = await slowPlayer({ session: (r, i) => (low(r) ? fail(422, 'This film couldn’t be converted at a lower quality.') : answering(r, i)) });
  t.video().currentTime = 30;
  const own = t.client();
  await t.pick('low');
  assert.equal(t.requests.length, 2);
  await t.answer();
  // Day 13 (warmSwitch): the film's own stream was never thrown away: it plays on, with no ask again.
  assert.equal(t.requests.length, 2, 'before: force=true&quality=low; day 9–12: the film\'s own quality asked for again');
  assert.equal(own.destroyed, false);
  assert.equal(t.note(), LOW_FAILED);
  assert.equal(t.quality().attrs['aria-label'], 'Quality: Auto', 'the menu says what plays');
  await t.answer(); await t.plays(30);
  assert.equal(t.card(), undefined, 'no "This file couldn\'t be converted"');
  // Auto then tries the lower quality no more in this viewing.
  await delivered(t, 0, 4);
  await stop(t, 4, 40);
  assert.equal(t.requests.filter(low).length, 1);
  assert.match(t.note(), SLOW);
});

test('L2. the viewer\'s Lower whose playlist fails (500) or whose encoder ends before it (404): the film\'s own quality at once', async () => {
  for (const dead of [{ ok: false, status: 500 }, { ok: false, status: 404, headers: { 'x-clearstream-ended': 'encoder' } }]) {
    const t = await slowPlayer({ playlist: (url) => (url.includes('/s1/') ? dead : { ok: true, status: 200 }) });
    t.video().currentTime = 30;
    const own = t.client();
    await t.pick('low');
    await t.answer();
    // Day 13 (warmSwitch): the film's own stream plays on (before: retries, then a re-encode at the lower quality).
    assert.equal(t.requests.length, 2, JSON.stringify(dead));
    assert.equal(own.destroyed, false);
    assert.equal(t.note(), LOW_FAILED);
  }
});

test('L2. a direct file\'s Lower that fails (422): the file itself again at the same spot, never a conversion', async () => {
  const t = await slowPlayer({ info: { mode: 'direct' }, session: (r, i) => (low(r) ? fail(422) : answering(r, i)) });
  const v = t.video();
  await t.plays(120);
  await t.pick('low');
  assert.equal(t.requests.length, 1);
  await t.answer();
  assert.equal(t.requests.length, 1, 'no second ask (before: a forced re-encode)');
  assert.equal(v.src, '/api/media/1/stream', 'the file itself');
  assert.equal(v.currentTime, 120, 'at the same spot (day 13: never left; warmSwitch)');
  assert.equal(t.note(), LOW_FAILED);
  assert.equal(t.quality().attrs['aria-label'], 'Quality: Auto');
  assert.equal(t.card(), undefined);
});

// ---------- E3: the lower quality's encoder stops after its first frame

const ENDED = { status: 404, getResponseHeader: (k) => (k.toLowerCase() === 'x-clearstream-ended' ? 'encoder' : null) };
const GPU_ENDED = { status: 404, getResponseHeader: (k) => ({ 'x-clearstream-ended': 'encoder', 'x-clearstream-quality': 'auto' })[k.toLowerCase()] ?? null };
const playlistEnded = (details = ENDED) => ({ type: 'networkError', details: 'levelLoadError', fatal: true, response: { code: 404 }, networkDetails: details });
const listed = (t, edge) => t.client().fire('hlsLevelLoaded', { details: { live: true, edge, fragments: [{ start: edge - 2, duration: 2 }] } });
// This load's encoder stops with `held` seconds held from `at` (listed to `edge`); the picture then runs out.
async function encoderStops(t, at, { held = 4, edge = at + 20, details = ENDED } = {}) {
  const v = t.video();
  v.readyState = 4; v.currentTime = at; v.buffered = buffered(0, at + held);
  listed(t, edge);
  t.client().raise(playlistEnded(details));
  await t.flush();
  for (let s = 1; s <= held; s++) { v.currentTime = at + s; v.emit('timeupdate'); await t.advance(1000); }
  v.currentTime = at + held - 0.1;
  await t.advance(1000);
}

test('E3. the lower quality\'s encoder stops twice after its first frame: the film\'s own quality there, never damage', async () => {
  const t = await steppedDown();
  await t.answer(); await t.plays(0);
  await encoderStops(t, 10);
  assert.equal(t.requests.length, 3, 'a first stop starts it again (day 5)');
  assert.ok(low(t.requests[2]), 'at the lower quality');
  assert.equal(t.start(t.requests[2]), 621, 'where the picture ran out (10:07 + 14 s)');
  assert.equal(RESTART.exec(t.note())?.[1], '10:21', t.note());
  await t.answer(); await t.plays(0);
  await encoderStops(t, 5);
  assert.equal(t.requests.length, 4, 'the second stop near that spot');
  const own = t.requests[3];
  assert.ok(!low(own) && !forced(own), `the film's own quality (before: "This copy is damaged at …", a skip): ${own.path}`);
  assert.equal(t.start(own), 630, 'where the picture ran out again (10:21 + 9 s)');
  assert.equal(LOW_STOPPED.exec(t.note())?.[1], '10:30', t.note());
  assert.doesNotMatch(t.note(), /damaged|Skipping/);
  assert.equal(t.quality().attrs['aria-label'], 'Quality: Auto');
  assert.equal(t.reports.filter((r) => r.event === 'damaged').length, 0, 'nothing reported as damage');
  // The film's own encoder there has its own count: a first stop starts it again, not damage.
  await t.answer(); await t.plays(0);
  await encoderStops(t, 3);
  assert.equal(t.requests.length, 5);
  assert.ok(!low(t.requests[4]));
  assert.match(t.note(), RESTART);
});

test('E3. the NAS says the GPU can\'t go on with it (X-Clearstream-Quality: auto): the film\'s own quality at the first stop', async () => {
  const t = await steppedDown();
  await t.answer(); await t.plays(0);
  await encoderStops(t, 10, { details: GPU_ENDED });
  assert.equal(t.requests.length, 3);
  assert.ok(!low(t.requests[2]), `no second try of the lower quality: ${t.requests[2].path}`);
  assert.match(t.note(), LOW_STOPPED);
  assert.deepEqual(t.qualityReports().at(-1), { quality: 'low_failed', reason: 'gpu_ended', trigger: 'auto', kbps: undefined });
  // Event HLS answers its playlist and fragments 422 with the header (docs/STREAMING.md "Day 9: server"): at once,
  // where the picture is, with no "Reconnecting…" (before: hls.js's network error path).
  const GPU_422 = { status: 422, getResponseHeader: (k) => (k.toLowerCase() === 'x-clearstream-quality' ? 'auto' : null) };
  for (const fatal of [false, true]) {
    const s = await steppedDown();
    await s.answer(); await s.plays(0);
    s.video().currentTime = 12;
    s.client().raise({ type: 'networkError', details: 'fragLoadError', fatal, response: { code: 422 }, networkDetails: GPU_422, frag: { start: 14, duration: 2 } });
    await s.flush();
    assert.equal(s.requests.length, 3, `fatal ${fatal}`);
    assert.ok(!low(s.requests[2]) && !forced(s.requests[2]), s.requests[2].path);
    assert.equal(s.start(s.requests[2]), 619);
    assert.equal(LOW_STOPPED.exec(s.note())?.[1], '10:19');
    assert.doesNotMatch(s.note(), /Reconnecting/);
  }
});

test('E3. the restart after a lower-quality stop whose playlist the NAS can\'t convert (422): the film\'s own, not damage; guard: the film\'s own stopping twice is damage', async () => {
  // Its session is given, and its playlist answers 422 (day 5's "couldn't convert that spot": damage, before).
  for (const ask of [(r, i) => (i === 2 ? fail(422) : answering(r, i)), answering]) {
    const t = await steppedDown({ session: ask, playlist: (url) => (url.includes('/s2/') ? { ok: false, status: 422 } : { ok: true, status: 200 }) });
    await t.answer(); await t.plays(0);
    await encoderStops(t, 10);
    await t.answer();
    assert.equal(t.requests.length, 4);
    assert.ok(!low(t.requests[3]) && !forced(t.requests[3]), t.requests[3].path);
    assert.equal(t.note(), LOW_FAILED);
    assert.doesNotMatch(t.note(), /damaged/);
  }
  // A film never stepped down: its own encoder stopping twice at a spot is the day-5 rule (damage), as before.
  const own = await slowPlayer();
  await encoderStops(own, 10);
  await own.answer(); await own.plays(0);
  await encoderStops(own, 5);
  assert.match(own.note(), /damaged/);
});

// ---------- D4: the quality diagnostic

test('D4. the quality diagnostic: stepped_down once confirmed (with the link speed), stepped_up, low_failed (refused, picked)', async () => {
  const t = await steppedDown();
  await t.answer(); await t.plays(0);
  const [down] = t.qualityReports();
  assert.deepEqual({ ...down, kbps: undefined }, { quality: 'stepped_down', reason: 'slow_link', trigger: 'auto', kbps: undefined });
  assert.ok(down.kbps > 500 && down.kbps < 900, `the measured link, kbit/s: ${down.kbps}`);
  await healthy(t, 0, 185);
  const up = t.qualityReports()[1];
  assert.deepEqual({ ...up, kbps: undefined }, { quality: 'stepped_up', reason: 'healthy_link', trigger: 'auto', kbps: undefined });
  assert.equal(up.kbps, 5000);
  assert.equal(t.qualityReports().length, 2, 'one each');
  // The NAS refused Auto's lower quality: low_failed, refused.
  // Day 13 review (web, V3): the refusal as the NAS answers it (only_low: no session). One with a session now plays.
  const refused = await steppedDown({ session: (r, i) => (low(r) ? { quality: 'auto', quality_reason: 'No GPU free.' } : { ...answering(r, i), quality: 'auto' }) }, 'No GPU free.');
  await refused.answer();
  assert.deepEqual(refused.qualityReports(), [{ quality: 'low_failed', reason: 'refused', trigger: 'auto', kbps: undefined }]);
  // The viewer's Lower: stepped_down "picked"; its failure: low_failed, start_failed, picked.
  const chose = await slowPlayer();
  await chose.pick('low');
  assert.deepEqual(chose.qualityReports(), [], 'not before the answer says it plays the lower quality');
  await chose.answer();
  assert.deepEqual(chose.qualityReports(), [{ quality: 'stepped_down', reason: 'picked', trigger: 'picked', kbps: undefined }]);
  const failing = await slowPlayer({ session: (r, i) => (low(r) ? fail(422) : answering(r, i)) });
  await failing.pick('low');
  await failing.answer();
  assert.deepEqual(failing.qualityReports(), [{ quality: 'low_failed', reason: 'start_failed', trigger: 'picked', kbps: undefined }]);
  // Every report has the shape the server's PlaybackDiagnostic takes (docs/STREAMING.md "Day 9: server").
  for (const r of [...t.reports, ...chose.reports].filter((x) => x.event === 'quality')) {
    assert.ok(['stepped_down', 'stepped_up', 'low_failed'].includes(r.quality));
    assert.ok(r.reason.length <= 40 && r.trigger.length <= 16);
    assert.ok(r.kbps === undefined || (Number.isInteger(r.kbps) && r.kbps >= 0));
  }
});
