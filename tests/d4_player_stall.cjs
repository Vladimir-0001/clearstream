// Day 4, player team, user team U4-1/U4-2/U4-6 (docs/IOS-PLAYBACK.md "Day 4: frozen picture"): a damaged film being
// converted stalls with no decode error. It sat at 1:48 (readyState 2) for 16 s with no word, then said
// "Reconnecting… Download file", and the next session stalled the same way while hls.js fetched seg00001/seg00002 267
// times each (159 requests a second, 258 429s from the server). A damaged MP4's forced re-encode answered 422 three
// times under "Reconnecting…" before the skip. The real openPlayer in the shared harness, the stall watchdog on.
// Run: node --test tests/d4_player_stall.cjs (LANG=en_US.UTF-8 TZ=UTC, as CI).
// S1  a stall over buffered data, or over its fragment delivered again, is damage at that spot: the repair, no reconnect
// S2  a slow network's stall (nothing for the spot yet) and a network error keep the old rules
// S3  hls.js's fragment requests: repeats back off, and at most 6 leave a second
// S4  a repair step's conversion that answers 422 goes straight to the next step
// S5  no "Download file" beside "Reconnecting…"
const { test } = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const buffered = (from, to) => ({ length: 1, start: () => from, end: () => to });

// Stuck: the clock holds while the watchdog runs `seconds` (the element neither moves nor reports anything).
async function stuck(t, seconds) {
  for (let i = 0; i < seconds; i++) await t.advance(1000);
}

test('S1. a converted film stuck over buffered data is damaged there: skip past it (it was converting), never "Reconnecting…"', async () => {
  const t = harness.player({ info: { mode: 'transcode' }, watchdog: true, position: 95 });
  await t.open();
  await t.answer();
  assert.equal(t.start(t.requests[0]), 95);
  await t.plays(13); // 1:48 in the film
  const v = t.video();
  v.readyState = 2;
  v.buffered = buffered(0, 18); // data past the spot, and it doesn't play
  const notes = [];
  const held = async (at) => {
    for (let i = 0; i < 8; i++) {
      await t.advance(1000);
      v.currentTime = at; // the watchdog's 0.1 s nudges don't land (hls.js keeps it there)
      notes.push(t.note());
    }
  };
  await held(13);
  // Day 26 (F4): the first hold gets a silent fresh load at the spot; held there again, it is the copy's.
  assert.equal(t.requests.length, 2, 'a fresh load, within 8 s');
  assert.equal(t.start(t.requests[1]), 108, 'at 1:48');
  assert.ok(!notes.some((n) => /damage/i.test(n)), notes.join(' | '));
  await t.answer();
  await t.plays(0);
  v.readyState = 2;
  v.buffered = buffered(0, 18);
  await held(0);
  assert.equal(t.requests.length, 3, 'a repair, within 8 s of the second hold');
  assert.equal(t.start(t.requests[2]), 123, 'a converted copy skips 15 s past the spot (1:48 → 2:03)');
  assert.ok(!notes.some((n) => /Reconnecting/.test(n)), notes.join(' | '));
  assert.match(t.note(), /^This copy is damaged at 1:48\. Skipping past it…/);
  await t.answer();
  await t.plays(0);
  v.buffered = buffered(0, 30);
  for (let i = 1; i <= 4; i++) { v.currentTime = i; v.emit('timeupdate'); await t.advance(1000); }
  assert.equal(t.note(), 'Skipped a damaged part of this copy (1:48–2:03)', 'the skip says so');
});

test('S1. stuck with nothing buffered while the fragment holding the spot keeps arriving: damage, not the network', async () => {
  const t = harness.player({ info: { mode: 'transcode' }, watchdog: true });
  await t.open();
  await t.answer();
  await t.plays(13.8);
  const v = t.video();
  v.readyState = 2;
  await t.advance(1000); // the stall starts
  for (let i = 0; i < 4; i++) {
    t.client().fire('hlsFragLoaded', { frag: { start: 12, duration: 4, stats: {} } }); // seg holding 13.8, again
    await t.advance(1000);
  }
  await stuck(t, 3);
  assert.equal(t.requests.length, 2);
  assert.equal(t.start(t.requests[1]), 28.8);
  assert.doesNotMatch(t.note(), /Reconnecting/);
});

test('S1. stuck where nothing is buffered though hls.js delivered fragments well past the spot: damage (sandbox HEVC)', async () => {
  const t = harness.player({ info: { mode: 'transcode' }, watchdog: true, position: 95 });
  await t.open();
  await t.answer();
  for (let i = 0; i < 6; i++) t.client().fire('hlsFragLoaded', { frag: { start: 4 * i, duration: 4, stats: {} } }); // to 0:24
  await t.plays(14.1);
  const v = t.video();
  v.readyState = 2;
  v.buffered = buffered(0, 14.12); // the converted audio has no samples past here: nothing buffered past the spot
  await stuck(t, 7);
  assert.equal(t.requests.length, 2, 'repaired within 7 s (it took 15 s, from another rule)');
  assert.equal(t.start(t.requests[1]), 124.1);
});

test('S2. a slow network (the spot\'s fragment not here yet) and a network error keep their own rules', async () => {
  let t = harness.player({ watchdog: true });
  await t.open();
  await t.answer();
  await t.plays(40);
  t.client().fire('hlsFragLoaded', { frag: { start: 36, duration: 4, stats: {} } }); // up to the spot, played out
  await stuck(t, 12); // the next fragment is slow to come
  assert.equal(t.requests.length, 1, 'no repair: nothing for the spot arrived yet');
  t = harness.player({ watchdog: true });
  await t.open();
  await t.answer();
  await t.plays(40);
  const v = t.video();
  v.buffered = buffered(0, 50);
  t.client().raise({ fatal: false, type: 'networkError', details: 'fragLoadTimeOut' });
  for (let i = 0; i < 10; i++) { await t.advance(1000); v.currentTime = 40; }
  assert.ok(t.requests.every((r) => !/force=true/.test(r.path)) && t.requests.length <= 2, 'never a repair on a network error');
  assert.doesNotMatch(t.note(), /damaged/);
});

test('S3. hls.js\'s repeated fragment requests back off, and at most 6 leave in any second', async () => {
  const t = harness.player({ info: { mode: 'transcode' } });
  const sent = [];
  let looping = true;
  t.Hls.DefaultConfig.loader = class Base { // hls.js's own loader, under the guard
    constructor() { this.stats = { loading: {} }; }
    load(context) {
      sent.push([context.url, t.now()]);
      // The storm: hls.js asks for the same fragment again as soon as the last one is in (its data never plays).
      if (looping && /seg0000[12]/.test(context.url)) Promise.resolve().then(() => ask(context.url));
    }
    abort() {} destroy() {}
  };
  await t.open();
  await t.answer();
  const Guarded = t.client().config.fLoader;
  const start = t.now();
  const ask = (url) => new Guarded({}).load({ url }, {}, {}); // hls.js makes one loader per request
  ask('/api/media/hls/s0/seg00001.m4s');
  ask('/api/media/hls/s0/seg00002.m4s');
  await t.advance(50000);
  looping = false;
  const seg1 = sent.filter(([u]) => u.endsWith('seg00001.m4s')).map(([, at]) => (at - start) / 1000);
  assert.deepEqual(seg1, [0, 0, 1, 3, 7, 15, 23, 31, 39, 47], 'twice at once, then waits of 1, 2, 4 and 8 s');
  assert.equal(sent.length, 20, 'two fragments, 20 requests in 50 s (it was 534, up to 159 a second)');
  // 20 different fragments at once (a seek's burst): 6 now, the rest spread over the next seconds.
  await t.advance(10000); // the last waits of the loop go out first
  sent.length = 0;
  const burst = t.now();
  for (let i = 10; i < 30; i++) ask(`/api/media/hls/s0/seg000${i}.m4s`);
  await t.advance(5000);
  assert.equal(sent.filter(([, at]) => at === burst).length, 6);
  assert.equal(sent.length, 20, 'all of them within 4 s');
});

test('S4. a repair step whose forced conversion answers 422 goes straight to the skip, never "Reconnecting…"', async () => {
  const t = harness.player({ info: { mode: 'direct' }, playlist: (url) => (/\/s0\//.test(url) ? { ok: false, status: 422 } : { ok: true, status: 200 }) });
  await t.open();
  const v = t.video();
  v.emit('loadedmetadata');
  await t.plays(107);
  await t.decodeError(); // the damaged MP4: first the same spot again, the file as it is (#83)
  assert.equal(t.note(), 'Loading this part again…');
  assert.equal(t.requests.length, 0, 'no conversion for one error');
  v.emit('loadedmetadata');
  await t.flush();
  await t.decodeError(); // the same spot fails again: re-encode from 1:47
  assert.match(t.requests[0].path, /force=true/);
  await t.answer(); // its playlist: 422 "This file couldn't be converted for playback"
  await t.flush();
  assert.match(t.note(), /^This copy is damaged at 1:47\. Skipping past it…/, 'the next step at once');
  assert.equal(t.video().src, '/api/media/1/stream', 'the skip plays the file as it is (direct)');
  v.duration = 270;
  v.emit('loadedmetadata');
  assert.equal(v.currentTime, 113, 'the smallest skip: 6 s past the spot (#83)');
  await t.advance(20000);
  assert.equal(t.requests.length, 1, 'one forced conversion, not three');
  assert.doesNotMatch(t.note(), /Reconnecting/);
});

test('S5. no "Download file" beside "Reconnecting…" (d3_player_errors.cjs: a damaged copy\'s notes keep it)', async () => {
  const t = harness.player();
  await t.open();
  await t.answer();
  await t.plays(30);
  t.client().raise({ fatal: true, type: 'networkError', details: 'fragLoadError', response: { code: 0 } });
  assert.equal(t.note(), 'Reconnecting…');
});

// ---------- tools team: 429s and hls.js's own re-attaches

const SLOW = 'Your library asked this screen to slow down. Going on in a moment…';
const limited = () => Object.assign(new Error('Too many requests, slow down.'), { status: 429, retryAfter: 3, body: { retry_after: 3 } });

test('S6. a 429 on a session ask (a repair step\'s too) waits its Retry-After and goes on: never "couldn\'t be converted"', async () => {
  const t = harness.player({ info: { mode: 'transcode' }, session: (r, i) => (i === 1 ? limited() : { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: t.start(r), timeline: 'event' }) });
  await t.open();
  await t.answer();
  await t.plays(30);
  await t.decodeError(); // a decode error: the repair's first step (#83: the same spot again)
  await t.answer(); // ...answered 429 by the rate limit
  assert.equal(t.note(), SLOW, 'says what happened, no Download file');
  assert.equal(t.card(), undefined);
  await t.advance(2900, { answer: false });
  assert.equal(t.requests.length, 2, 'waits the 3 s it was asked to');
  await t.advance(200);
  assert.equal(t.requests.length, 3);
  assert.equal(t.start(t.requests[2]), 30, 'the same step, again');
  await t.plays(0);
  assert.equal(t.card(), undefined);
});

test('S6. a playlist answering 429, and hls.js\'s fatal 429, wait too: no "Reconnecting…", nothing counted', async () => {
  let asked = 0;
  const t = harness.player({ playlist: (url) => (/\/s0\//.test(url) && asked++ === 0 ? { ok: false, status: 429, headers: { 'retry-after': '2' } } : { ok: true, status: 200 }) });
  await t.open();
  await t.answer();
  assert.equal(t.note(), SLOW);
  await t.advance(2100);
  assert.equal(t.requests.length, 2);
  await t.plays(40);
  for (let i = 0; i < 6; i++) { // more than LOST_TRIES fatal 429s would have ended on "Lost the connection"
    t.client().raise({ fatal: true, type: 'networkError', details: 'fragLoadError', response: { code: 429 },
      networkDetails: { getResponseHeader: (k) => (k === 'retry-after' ? '1' : null) } });
    assert.equal(t.note(), SLOW);
    await t.advance(1100);
    await t.plays(0);
  }
  assert.equal(t.card(), undefined);
  assert.ok(t.requests.every((r) => !/force=true/.test(r.path)));
});

test('S6. a fragment answered 429 holds the next fragment asks for its Retry-After', async () => {
  const t = harness.player();
  const sent = [];
  t.Hls.DefaultConfig.loader = class Base {
    constructor() { this.stats = { loading: {} }; }
    load(context, _config, callbacks) {
      sent.push([context.url, t.now()]);
      if (sent.length === 1) callbacks.onError({ code: 429 }, context, { getResponseHeader: () => '4' }, this.stats);
    }
    abort() {} destroy() {}
  };
  await t.open();
  await t.answer();
  const Guarded = t.client().config.fLoader;
  const start = t.now();
  new Guarded({}).load({ url: '/seg00016.m4s' }, {}, { onError() {} });
  new Guarded({}).load({ url: '/seg00017.m4s' }, {}, { onError() {} });
  await t.advance(5000);
  assert.deepEqual(sent.map(([u, at]) => [u, (at - start) / 1000]), [['/seg00016.m4s', 0], ['/seg00017.m4s', 4]]);
});

test('S7. hls.js re-attaching the film over and over (each resolved) is damage after two, not four silent reloads', async () => {
  const t = harness.player();
  await t.open();
  await t.answer();
  await t.plays(28);
  t.client().raise({ fatal: false, type: 'mediaError', details: 'bufferAppendError', errorAction: { resolved: true } });
  await t.flush();
  assert.equal(t.requests.length, 1, 'one hls.js resolved is nothing (day-3 review)');
  t.client().raise({ fatal: false, type: 'mediaError', details: 'bufferAppendError', errorAction: { resolved: true } });
  await t.flush();
  assert.equal(t.requests.length, 2);
  assert.equal(t.start(t.requests[1]), 28);
  assert.equal(t.note(), 'Loading this part again…', 'the repair\'s first step (#83): the same spot again');
});

test('S7. one append error hls.js resolved by re-attaching, left paused at the spot: damage after 3 s, not silence', async () => {
  const t = harness.player({ watchdog: true });
  await t.open();
  await t.answer();
  await t.plays(28.09);
  const v = t.video();
  v.currentTime = 0; // hls.js reports it after re-attaching: the element reads 0:00 (sandbox: "damaged at 0:08")
  t.client().raise({ fatal: false, type: 'mediaError', details: 'bufferAppendError', errorAction: { resolved: true } });
  v.paused = true; // the re-attach (sandbox: emptied, loadedmetadata, seeked to 28.09, a still, paused, for 73 s)
  v.emit('pause');
  await t.advance(2000);
  assert.equal(t.requests.length, 1);
  await t.advance(2000);
  assert.equal(t.requests.length, 2, 'repaired at the spot');
  assert.equal(t.start(t.requests[1]), 28.09);
  // But a re-attach that plays on is nothing.
  const u = harness.player({ watchdog: true });
  await u.open();
  await u.answer();
  await u.plays(28);
  u.client().raise({ fatal: false, type: 'mediaError', details: 'bufferAppendError', errorAction: { resolved: true } });
  await u.plays(28);
  for (let i = 1; i <= 8; i++) { u.video().currentTime = 28 + i; await u.advance(1000); }
  assert.equal(u.requests.length, 1);
});

test('S7. hls.js\'s fatal media error, recovered once by re-attaching: it plays on, and if it stays paused, damage', async () => {
  const t = harness.player({ watchdog: true });
  await t.open();
  await t.answer();
  await t.plays(28.09);
  const v = t.video();
  t.client().raise({ fatal: true, type: 'mediaError', details: 'bufferAppendError' });
  assert.equal(t.client().recovered, 1);
  assert.equal(v.paused, false, 'asked to play on after the re-attach');
  v.paused = true; // ...and it doesn't (sandbox, day 4: a still at 0:28 for 46 s, no word)
  v.currentTime = 0;
  await t.advance(4000);
  assert.equal(t.requests.length, 2);
  assert.equal(t.start(t.requests[1]), 28.09);
  assert.equal(t.note(), 'Loading this part again…', 'the repair\'s first step (#83): the same spot again');
});

test('S8. after the first frame, nothing more arriving with no network error says the NAS stopped sending, not "Reconnecting…"', async () => {
  const t = harness.player({ watchdog: true });
  await t.open();
  await t.answer();
  t.client().fire('hlsFragLoaded', { frag: { start: 52, duration: 4, stats: {} } });
  await t.plays(55.95);
  const notes = [];
  for (let i = 0; i < 20; i++) { await t.advance(1000, { answer: false }); notes.push(t.note()); }
  // Day-4 review: neutral words (a slow link reads the same), and no "Download file" beside them.
  assert.ok(notes.includes('The film stopped arriving here. Trying again…'), notes.join(' | '));
  assert.ok(!notes.some((n) => /Reconnecting|Download file|Your NAS stopped/.test(n)), notes.join(' | '));
});
