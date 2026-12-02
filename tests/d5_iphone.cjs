// Day 5, iphone-seek team (docs/IOS-PLAYBACK.md "Day 5: iPhone seek loop"). The owner's iPhone app never played
// "Quiet Lodger" (2026-11-21 23:57): after both Apple engines refused the copy, the page forced a re-encode in Apple's own
// player at the resume point (5:47), and the stall watchdog's seek rule (seeking for 10 s: recover) started a new
// session every 11–20 s for ever. Over the owner's link the resume spot was buffered only ~8–10 s after the metadata,
// with Safari asking for the start's fragment and then the two before it. The real openPlayer in the shared harness
// (tests/player_harness.js), the stall watchdog on. Headless Chrome has no Apple player: `safari()` below plays its part.
// Run: node --test tests/d5_iphone.cjs (LANG=en_US.UTF-8 TZ=UTC, as CI).
// I1  the replay: Apple's player, a forced re-encode resumed at 5:47, the seek landing 9–25 s after the metadata
//     while fragments arrive: one session, it plays; and a seek that never lands ends on a true card
// I2  any other seek: 10 s, longer while data still arrives (hls.js's fragment in flight, the element's progress, the
//     server's count for Apple's player); given up, a lost connection (counted, a card), never a loop
// I3  recover's wait: a seek that landed, or an element that played, drops the reload
// I4  Apple's player is left where its playlist started it (EXT-X-START … PRECISE=YES), and placed otherwise
// I5  both Apple engines refused the copy: copy_refused once, remembered; apple_reencode starts converted
// I6  diagnostics: greedy_failed's buffer and words, native_failed, seek_stuck (bounded)
const { test } = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const RESUME = 347; // 5:47, the owner's resume point
const vodSession = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: 'vod' });
// Day 6 (U6-8): a reconnect after an outage asks the old session's /stats first and resumes one that still runs. The
// reload tests here are about a session that is gone (404), which still gets a new one.
const goneStats = (url) => (/\/stats/.test(url) ? { ok: false, status: 404 } : { ok: true, status: 200 });

// The real player with the watchdog on; diagnostics posted are kept in `t.reports`, and every value the page assigns
// to the element's currentTime in `t.placed`.
function iphone(options = {}) {
  const t = harness.player({ apple: true, position: RESUME, watchdog: true, info: { mode: 'transcode' }, session: vodSession,
    ...options, context: { responses: new Map(), HEALTH_URL: '/api/health', ...options.context } });
  const api = t.ctx.api;
  t.reports = [];
  t.ctx.api = (url, opts = {}) => {
    if (/\/diagnostic$/.test(url)) t.reports.push(opts.json);
    return api(url, opts);
  };
  t.placed = [];
  const open = t.open;
  t.open = async (opts) => {
    await open(opts);
    const v = t.video();
    let time = v.currentTime;
    Object.defineProperty(v, 'currentTime', { configurable: true, get: () => time, set: (x) => { time = x; if (v.inMeta) t.placed.push(x); } });
  };
  t.events = (name) => t.reports.filter((r) => r.event === name);
  return t;
}

// Apple's own player, as the owner's log shows it: its metadata `metaAfter` ms after the playlist is set, at `startsAt`
// (EXT-X-START: already at the resume point, or 0 for a playlist without it), then seeking until `landAfter` ms after
// the metadata (Infinity: never), with `progress` every `progressEvery` ms while it waits (0: nothing arrives). Once
// landed it plays, the clock moving. Runs `ms` of virtual time in 250 ms steps; returns what each load did.
async function safari(t, { ms = 120000, metaAfter = 1500, startsAt = RESUME, landAfter = Infinity, progressEvery = 2000 } = {}) {
  const loads = [];
  let src = '', metaAt = 0, landAt = Infinity, nextProgress = Infinity;
  for (let elapsed = 0; elapsed < ms; elapsed += 250) {
    const v = t.video();
    if (v.src && v.src !== src) {
      src = v.src;
      metaAt = t.elapsed() + metaAfter;
      v.seeking = false;
      loads.push({ at: t.elapsed() / 1000, src });
    }
    if (metaAt && t.elapsed() >= metaAt) {
      metaAt = 0;
      v.duration = 5657;
      v.currentTime = startsAt;
      v.inMeta = true;
      v.emit('loadedmetadata');
      v.inMeta = false;
      v.seeking = true;
      landAt = t.elapsed() + landAfter;
      nextProgress = progressEvery ? t.elapsed() + progressEvery : Infinity;
      loads.at(-1).meta = t.elapsed() / 1000;
    }
    if (v.seeking && t.elapsed() >= nextProgress) { nextProgress += progressEvery; v.emit('progress'); }
    if (v.seeking && t.elapsed() >= landAt) {
      v.seeking = false;
      v.readyState = 4;
      v.emit('seeked');
      v.paused = false;
      v.emit('playing');
      loads.at(-1).played = t.elapsed() / 1000;
    }
    if (!v.seeking && !v.paused && loads.at(-1)?.played) { v.currentTime += 0.25; v.emit('timeupdate'); }
    await t.advance(250);
    if (t.card()) break;
  }
  return loads;
}

test('I1. the replay: the resume spot buffered 9–25 s after the metadata, fragments arriving: one session, it plays', async () => {
  for (const landAfter of [9000, 12000, 14000, 20000, 25000]) {
    const t = iphone();
    await t.open();
    const loads = await safari(t, { ms: 60000, landAfter });
    assert.equal(t.requests.length, 1, `landing ${landAfter / 1000} s in: no second session (loads ${JSON.stringify(loads)})`);
    assert.equal(t.start(t.requests[0]), RESUME);
    assert.ok(loads[0].played, `landing ${landAfter / 1000} s in: it plays`);
    assert.equal(t.note(), '', 'and says nothing once it plays');
    assert.equal(t.card(), undefined);
    assert.equal(t.events('seek_stuck').length, 0);
  }
});

test('I1. the replay, Apple\'s player slow to the metadata too (4 s), landing 15 s after it: one session', async () => {
  const t = iphone();
  await t.open();
  const loads = await safari(t, { ms: 60000, metaAfter: 4000, landAfter: 15000, progressEvery: 3000 });
  assert.equal(t.requests.length, 1, JSON.stringify(loads));
  assert.ok(loads[0].played);
});

test('I1. a start whose seek never lands and gets nothing: a failed start, counted, ending on a true card (no loop)', async () => {
  const t = iphone();
  await t.open();
  const loads = await safari(t, { ms: 180000, progressEvery: 0 });
  const card = t.card();
  assert.equal(card?.title, 'Couldn’t start playing', `loads ${JSON.stringify(loads)}`);
  assert.equal(t.requests.length, 3, 'START_TRIES starts, then the card');
  assert.ok(t.requests.every((r) => t.start(r) === RESUME), 'every try at the resume point');
  assert.ok(t.elapsed() < 90000, `the card within 90 s (${t.elapsed() / 1000} s)`);
  const stuck = t.events('seek_stuck');
  assert.equal(stuck.length, 3, 'one report a try (DIAG_MAX)');
  assert.deepEqual([stuck[0].reason, stuck[0].trigger, stuck[0].position], ['start', 'quiet', RESUME]);
  assert.ok(stuck[0].waited_ms >= 15000 && stuck[0].waited_ms < 17000, String(stuck[0].waited_ms));
});

test('I1. a start whose seek never lands while data trickles on: given up at SEEK_MAX_MS, still a card', async () => {
  const t = iphone();
  await t.open();
  await safari(t, { ms: 400000, progressEvery: 2000 });
  assert.equal(t.card()?.title, 'Couldn’t start playing');
  assert.equal(t.requests.length, 3);
  assert.equal(t.events('seek_stuck')[0].trigger, 'cap');
});

// A film playing at 1:00 in hls.js (an event session), then the viewer's seek that reloads to `to`.
async function seekAfterPlaying(options = {}) {
  const t = iphone({ apple: false, position: 60, info: { mode: 'transcode' }, session: undefined, ...options });
  await t.open();
  await t.answer();
  await t.plays(0);
  const v = t.video();
  v.readyState = 4;
  v.seeking = true; // the viewer's seek within this load, waiting for its data
  v.emit('seeking');
  return { t, v };
}

test('I2. a seek after the first frame that gets nothing: 10 s, then a counted reconnect, and the card after LOST_TRIES', async () => {
  const { t, v } = await seekAfterPlaying();
  await t.advance(10000);
  assert.equal(t.requests.length, 1, 'not before 10 s');
  await t.advance(3000);
  assert.equal(t.requests.length, 2, 'started again at the target');
  assert.equal(t.events('seek_stuck')[0].reason, 'seek');
  // Every new load's seek waits for good too: the count ends it on a card, never a loop.
  for (let i = 0; i < 40 && !t.card(); i++) { v.seeking = true; await t.advance(5000); }
  assert.equal(t.card()?.title, 'Lost the connection to your NAS');
  assert.ok(t.requests.length <= 8, `bounded (${t.requests.length} sessions)`);
  assert.equal(t.events('seek_stuck').length, 3, 'reported at most DIAG_MAX times');
});

test('I2. a slow link: the fragment the seek waits for is in flight for 25 s, then lands: no reload', async () => {
  const t = iphone({ apple: false, position: 60, session: undefined });
  t.Hls.Events.FRAG_LOADING = 'hlsFragLoading'; // hls.js's name; the shared fake has none
  await t.open();
  await t.answer();
  await t.plays(0);
  const v = t.video();
  v.seeking = true;
  v.emit('seeking');
  const frag = { start: 6, duration: 6, stats: {} };
  t.client().fire('hlsFragLoading', { frag });
  await t.advance(25000);
  assert.equal(t.requests.length, 1, 'still loading the fragment it waits for: no reload');
  t.client().fire(t.Hls.Events.FRAG_LOADED, { frag });
  v.seeking = false;
  v.emit('seeked');
  await t.advance(5000);
  assert.equal(t.requests.length, 1);
  assert.equal(t.card(), undefined);
  // In flight for good: SEEK_MAX_MS still ends the wait.
  v.seeking = true;
  v.emit('seeking');
  t.client().fire('hlsFragLoading', { frag: { ...frag } });
  await t.advance(58000);
  assert.equal(t.requests.length, 1, 'still in flight');
  await t.advance(6000);
  assert.equal(t.requests.length, 2, 'given up at SEEK_MAX_MS');
  assert.equal(t.events('seek_stuck')[0].trigger, 'cap');
});

test('I2. data still arriving (the element\'s progress) keeps the seek waiting; once it stops, 6 s more', async () => {
  const { t, v } = await seekAfterPlaying();
  for (let i = 0; i < 10; i++) { v.emit('progress'); await t.advance(2000); } // 20 s, data every 2 s
  assert.equal(t.requests.length, 1, 'arriving: no reload at 10 s');
  await t.advance(5000);
  assert.equal(t.requests.length, 1, 'not yet 6 s quiet');
  await t.advance(2000);
  assert.equal(t.requests.length, 2, 'quiet: started again');
});

test('I2. Apple\'s player: the server\'s count of fragments served moving keeps the seek waiting', async () => {
  let served = 10;
  const t = iphone({ position: 60, info: { mode: 'transcode' },
    playlist: (url) => (/\/stats$/.test(url) ? { ok: true, status: 200, json: async () => ({ timeline: 'vod', served, requested: served }) } : { ok: true, status: 200 }) });
  await t.open();
  const loads = await safari(t, { ms: 8000, startsAt: 60, landAfter: 2000 }); // it played at 1:00
  assert.ok(loads[0].played);
  const v = t.video();
  v.seeking = true; // the viewer seeks within the load, Safari fetching
  v.emit('seeking');
  for (let i = 0; i < 8; i++) { served += 1; await t.advance(3000); } // 24 s, a fragment served every 3 s
  assert.equal(t.requests.length, 1, 'the server is still serving this session: no reload');
  assert.ok(t.fetched.filter((u) => /\/stats$/.test(u)).length >= 6, 'asked while the seek waited');
  await t.advance(12000); // nothing served any more
  assert.equal(t.requests.length, 2, 'quiet: started again');
});

test('I3. recover\'s wait: an element that played (or whose seek landed) during it isn\'t reloaded', async () => {
  // The stall watchdog's "nothing arriving" rule after the first frame, Apple's player: recover("Reconnecting…"),
  // whose first wait is 1 s. The element plays on by itself within it.
  let t = iphone();
  await t.open();
  const loads = await safari(t, { ms: 5000, landAfter: 1000 });
  assert.ok(loads[0].played);
  let v = t.video();
  for (let i = 0; i < 80 && !/Reconnecting/.test(t.note()); i++) await t.advance(250); // the clock stuck, nothing buffered
  assert.match(t.note(), /Reconnecting/);
  v.emit('playing');
  v.currentTime += 1;
  v.emit('timeupdate');
  await t.advance(3000);
  assert.equal(t.requests.length, 1, 'played during the wait: no reload');
  assert.equal(t.note(), '');

  // A seek after the first frame: given up at 10 s (connectionLost, wait 1 s); it lands within the wait while paused.
  ({ t, v } = await seekAfterPlaying({ playlist: goneStats }));
  v.paused = true;
  let landedAt = 0;
  for (let i = 0; i < 60 && !landedAt; i++) {
    await t.advance(250);
    if (/Reconnecting/.test(t.note())) { v.seeking = false; v.emit('seeked'); landedAt = t.elapsed(); }
  }
  assert.ok(landedAt, 'the rule gave up');
  await t.advance(20000);
  assert.equal(t.requests.length, 1, 'landed during the wait: no reload');
  assert.doesNotMatch(t.note(), /Reconnecting/, 'and the words go');
  // That load is well again: a later network failure of it still reconnects (not taken for the one already counted).
  t.client().raise({ type: 'networkError', details: 'fragLoadError', fatal: true, response: { code: 0 } });
  await t.flush();
  await t.advance(5000);
  assert.equal(t.requests.length, 2, 'a later failure of the same load counts afresh');
});

test('I3. after a fatal hls.js error the reload still goes, even if the buffer plays on meanwhile', async () => {
  const t = iphone({ apple: false, position: 60, session: undefined, playlist: goneStats });
  await t.open();
  await t.answer();
  await t.plays(0);
  t.client().raise({ type: 'networkError', details: 'fragLoadError', fatal: true, response: { code: 0 } });
  await t.flush();
  t.video().emit('playing');
  await t.advance(3000);
  assert.equal(t.requests.length, 2, 'hls.js has stopped: the reload goes');
});

test('I4. Apple\'s player at the resume point already (EXT-X-START): the page doesn\'t seek it again', async () => {
  let t = iphone();
  await t.open();
  await safari(t, { ms: 5000, startsAt: RESUME, landAfter: 1000 });
  assert.deepEqual(t.placed, [], 'no second seek to 5:47');
  t = iphone();
  await t.open();
  await safari(t, { ms: 5000, startsAt: RESUME - 0.4, landAfter: 1000 });
  assert.deepEqual(t.placed, [], 'within PLACED_NEAR');
  t = iphone();
  await t.open();
  await safari(t, { ms: 5000, startsAt: 0, landAfter: 1000 });
  assert.deepEqual(t.placed, [RESUME], 'a playlist that starts at 0: placed as before');
});

// The greedy path (hls.js on ManagedMediaSource) refuses the copy, then Apple's own player does.
function greedyIphone(options = {}) {
  const feed = { name: 'clearstream-frag:1', stored: 1, position() {}, start() {}, destroy() {}, ranges: () => [] };
  return iphone({ info: { mode: 'remux' }, ...options,
    context: { greedyWanted: () => true, greedyFeed: () => feed, ...options.context } });
}
async function bothRefuse(t, { code = 3 } = {}) {
  await t.open();
  await t.answer(); // the greedy session (VOD)
  t.client().raise({ type: 'mediaError', details: 'bufferAppendError', fatal: true, sourceBufferName: 'video',
    error: { name: 'InvalidStateError', message: 'The object is in an invalid state.' } });
  await t.flush();
  await t.answer(); // Apple's own player on the copy
  const v = t.video();
  assert.match(v.src, /\/api\/media\/hls\/s1\//);
  v.error = { code, message: 'Decoder failed' };
  v.emit('error');
  await t.flush();
}

test('I5. both Apple engines refused the copy: copy_refused once, then the re-encode; the next open starts converted', async () => {
  const t = greedyIphone();
  await bothRefuse(t);
  const refused = t.events('copy_refused');
  assert.equal(refused.length, 1);
  assert.deepEqual([refused[0].mode, refused[0].native, refused[0].engine, refused[0].position], ['remux', true, 'native', RESUME]);
  assert.match(refused[0].error, /Decoder failed/);
  assert.equal(t.requests.length, 3);
  assert.match(t.requests[2].path, /force=true/, 'the forced re-encode');
  // The re-encode failing too says nothing more about the copy.
  await t.answer();
  t.video().error = { code: 3, message: 'again' };
  t.video().emit('error');
  await t.flush();
  assert.equal(t.events('copy_refused').length, 1, 'once');
  // A later open on this device (same storage), with a server that didn't mark the file: converted from the start.
  t.requests.length = 0;
  await t.open();
  await t.answer();
  assert.match(t.requests[0].path, /force=true/, 'no copy tried first');
});

test('I5. not a refusal: a greedy stall, a native failure alone, another browser, a film that played', async () => {
  // The greedy path only stalled (a slow phone): the native failure alone is no refusal of both engines.
  let t = iphone({ info: { mode: 'remux' } });
  await t.open();
  await t.answer();
  t.video().error = { code: 3, message: 'Decoder failed' };
  t.video().src = t.video().src || '/x';
  t.video().emit('error');
  await t.flush();
  assert.equal(t.events('copy_refused').length, 0, 'Apple\'s player alone');
  assert.equal(t.events('native_failed').length, 1);
  // Not an Apple device: hls.js, no Apple player.
  t = greedyIphone({ apple: false, session: undefined });
  await t.open();
  await t.answer();
  t.client().raise({ type: 'mediaError', details: 'bufferAppendError', fatal: true });
  await t.flush();
  assert.equal(t.events('copy_refused').length, 0);
  // A network failure of Apple's player (code 2) is not the copy.
  t = greedyIphone();
  await bothRefuse(t, { code: 2 });
  assert.equal(t.events('copy_refused').length, 0, 'MEDIA_ERR_NETWORK');
});

test('I5. the server converts for this device (apple_reencode): no copy is tried, nothing is reported as refused', async () => {
  const t = greedyIphone({ info: { mode: 'transcode', apple_reencode: 'hevc_mp4', reason: 'Converted to H.264 on the fly: Apple devices don’t play HEVC copied from this MP4.' } });
  await t.open();
  await t.answer();
  assert.doesNotMatch(t.requests[0].path, /force=true/, 'the server re-encodes already');
  t.client().raise({ type: 'mediaError', details: 'bufferAppendError', fatal: true });
  await t.flush();
  await t.answer();
  t.video().error = { code: 3, message: 'Decoder failed' };
  t.video().emit('error');
  await t.flush();
  assert.equal(t.events('copy_refused').length, 0, 'nothing copied, nothing refused');
  assert.equal(t.note(), 'Re-encoding this file for your browser…', 'the existing format chain, one status');
});

test('I6. greedy_failed carries hls.js\'s source buffer and the error\'s words; native_failed the element\'s code', async () => {
  const t = greedyIphone();
  await bothRefuse(t, { code: 4 });
  const greedy = t.events('greedy_failed');
  assert.equal(greedy.length, 1);
  assert.deepEqual([greedy[0].reason, greedy[0].trigger, greedy[0].source_buffer, greedy[0].error],
    ['bufferAppendError', 'hls', 'video', 'InvalidStateError: The object is in an invalid state.']);
  const native = t.events('native_failed');
  assert.equal(native.length, 1);
  assert.deepEqual([native[0].code, native[0].reason, native[0].error, native[0].trigger, native[0].engine],
    [4, 'media error 4', 'Decoder failed', 'start', 'native']);
  assert.equal(t.events('copy_refused').length, 1, 'MEDIA_ERR_SRC_NOT_SUPPORTED is a refusal too');
});

test('I6. native_failed: once a load, at most three a viewing', async () => {
  const t = iphone({ info: { mode: 'remux', convertible: false } });
  await t.open();
  for (let i = 0; i < 6; i++) {
    await t.answer();
    const v = t.video();
    v.error = { code: 2, message: 'net' };
    v.emit('error');
    v.emit('error');
    await t.advance(20000);
  }
  assert.equal(t.events('native_failed').length, 3);
});
