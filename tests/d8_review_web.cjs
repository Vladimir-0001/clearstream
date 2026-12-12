// Day 8, client review-fix team (web player; docs/IOS-PLAYBACK.md "Day 8 review fixes (web)"). The real openPlayer in
// the shared harness (tests/player_harness.js, with `t.fragment()`).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d8_review_web.cjs
// R1  loading while paused stops once nothing more comes in (hls.js idle, a gap) or what is in reaches the film's
//     end, says "Loading ahead" only while something comes in, and rewrites its live words only in 5 s steps
// R2  a lower quality Auto stepped down to that won't start (422, a 500 or an encoder stop before its playlist) brings
//     the film's own quality back at the same spot, never a forced re-encode or "This file couldn't be converted"
// R3  a direct file whose Lower the NAS refused plays the file itself again (not a conversion at its own quality)
// R4  Replay of a finished film whose session is gone starts a session at once (hls.js and Apple's own player), with
//     no "Reconnecting…"
const { test } = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const buffered = (from, to) => ({ length: 1, start: () => from, end: () => to });
const LOADING = /^Loading ahead while paused(?:…|: (\d+) s ready)$/; // day 17, player words (U17-6): no number under 5 s; was /^Loading ahead while paused: (\d+) s ready$/;
const LOADED = /^Loaded (\d+) s ahead$/;
const LOW_FAILED = 'Your library couldn’t start the lower quality. Going on at the film’s own quality…';
const STEPPING = 'Your connection is slow. Switching to a lower quality…';
const low = (r) => /[?&]quality=low(&|$)/.test(r.path);
const forced = (r) => /[?&]force=true(&|$)/.test(r.path);
const answering = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`,
  start: +/start=([\d.]+)/.exec(r.path)[1], timeline: 'event', quality: low(r) ? 'low' : 'auto' });

// ---------- R1: loading while paused

// tests/d8_followup.cjs's slowPlayer and link: a converted film from 10:00 over hls.js, stopLoad/startLoad counted.
async function slowPlayer(options = {}) {
  const t = harness.player({ watchdog: true, position: 600, session: answering, info: { mode: 'transcode' }, ...options });
  await t.open(); await t.answer(); await t.plays(0);
  const c = t.client();
  t.loads = { stops: 0, starts: 0, stopped: false, current: null };
  c.stopLoad = () => { t.loads.stops++; t.loads.stopped = true; t.loads.current?.cancel(); };
  c.startLoad = () => { t.loads.starts++; t.loads.stopped = false; };
  return t;
}
async function link(t, from, seconds, { kbps = 400 } = {}) {
  const v = t.video(), end = t.now() + seconds * 1000;
  let to = from;
  while (t.now() < end) {
    if (!t.loads.stopped && (!t.loads.current || t.loads.current.state !== 'loading')) {
      if (t.loads.current?.state === 'loaded') { to += 2; v.buffered = buffered(0, to); }
      t.loads.current = t.fragment({ start: to, duration: 2, bytes: 550_000, headersMs: 200, kbps });
    }
    await t.advance(250);
  }
  if (t.loads.current?.state === 'loaded') { to += 2; v.buffered = buffered(0, to); t.loads.current = null; }
  return to;
}
async function waits(t, at) {
  const v = t.video();
  v.currentTime = at; v.readyState = 2; v.buffered = buffered(0, at);
  v.emit('timeupdate'); v.emit('waiting'); await t.flush();
}
async function pause(t) { const v = t.video(); v.paused = true; v.emit('pause'); await t.flush(); }
// Every write of the status slot (#player-note, aria-live="polite": each one is read out).
function noteWrites(t) {
  const node = t.$('#player-note'), base = node.replaceChildren;
  const seen = { n: 0 };
  node.replaceChildren = function (...kids) { seen.n++; return base.apply(this, kids); };
  return seen;
}

test('R1. paused with hls.js idle (nothing more coming): it stops loading and stops saying "Loading ahead"', async () => {
  const t = await slowPlayer();
  const to = await link(t, 0, 24);
  await waits(t, to);
  await pause(t);
  // The fragment on its way lands (hls.js then has nothing it wants: idle); 10 s are ready past the playhead.
  t.loads.current = null;
  t.video().buffered = buffered(0, t.video().currentTime + 10);
  await t.advance(30_000);
  assert.equal(t.loads.stops, 1, 'stopLoad once nothing more came in (before: none in 10 minutes)');
  assert.match(t.note(), LOADED);
  assert.doesNotMatch(t.note(), LOADING, 'no claim that it is loading');
  await t.advance(10 * 60_000);
  assert.equal(t.loads.stops, 1);
  assert.equal(t.requests.length, 1, 'no new session');
});

test('R1. paused near the film\'s end with the rest of it in: it stops at the first look, though bytes still came', async () => {
  // A 20 s film from its start: two fragments in 24 s put the playhead at 0:04, then the last 16 s are buffered.
  const t = await slowPlayer({ position: 0, info: { mode: 'transcode', duration: 20 } });
  const to = await link(t, 0, 24);
  assert.equal(to, 4);
  await waits(t, to);
  t.video().buffered = buffered(0, to + 16);
  await pause(t);
  await link(t, to + 16, 3); // a fragment still on its way, its bytes moving
  assert.equal(t.loads.stops, 1, 'all of the film is in: stopped at the first look (before: it looked on every 3 s)');
  assert.doesNotMatch(t.note(), LOADING);
});

test('R1. a slow link that keeps delivering: it goes on loading, and its live words change only in whole 5 s steps', async () => {
  const t = await slowPlayer();
  let to = await link(t, 0, 24);
  await waits(t, to);
  await pause(t);
  await t.advance(2500); // the first look
  const writes = noteWrites(t);
  const said = new Set();
  const end = t.now() + 60_000;
  while (t.now() < end) { to = await link(t, to, 3); said.add(t.note()); }
  assert.equal(t.loads.stops, 0, 'still loading: bytes kept coming');
  const counts = [...said].map((w) => (LOADING.test(w) ? LOADING.exec(w)[1] ?? '0' : undefined)); // day 17: "…" is under 5 s
  assert.ok(counts.every((n) => n !== undefined && +n % 5 === 0), [...said].join(' | '));
  assert.ok(writes.n <= 3, `the polite note was written ${writes.n} times in 60 s (before: about 20, once a look)`);
  assert.ok(+counts.at(-1) >= 10, `what is ready: ${counts.at(-1)} s`);
});

// ---------- R2: a lower quality that won't start

// tests/d8_player.cjs's step down: 700 kbit/s (day 12, player 2: U12-2) against a 2.2 Mbit/s film, the second stop steps down at 10:07.
async function steppedPlayer({ session = answering, playlist } = {}) {
  const perf = { now: () => 0 };
  const t = harness.player({ watchdog: true, position: 600, session, info: { mode: 'transcode' }, playlist,
    context: { responses: new Map(), HEALTH_URL: '/api/health', performance: perf } });
  perf.now = () => 100000 + t.elapsed();
  t.perf = perf;
  await t.open(); await t.answer(); await t.plays(0);
  t.quality = () => t.elements.find((e) => e.tag === 'button' && /^Quality/.test(e.attrs?.['aria-label'] ?? ''));
  const delivered = async (from, to) => {
    for (let at = from; at < to; at += 2) {
      const end = perf.now();
      t.client().fire('hlsFragLoaded', { frag: { start: at, duration: 2, stats: { loaded: 550000, loading: { start: end - 6050, first: end - 6000, end } } } });
    }
    await t.flush();
  };
  const stop = async (at, seconds) => {
    const frag = { start: at, duration: 2, stats: { loaded: 1000, loading: { start: perf.now() - 10, first: perf.now() } } };
    t.client().fire('hlsFragLoading', { frag });
    await waits(t, at);
    for (let s = 0; s < seconds; s++) { frag.stats.loaded += 80000; await t.advance(1000, { answer: false }); }
  };
  await delivered(0, 4);
  await stop(4, 12);
  await delivered(4, 6);
  await t.plays(4.1);
  const v = t.video();
  v.readyState = 4; v.buffered = buffered(0, 7);
  v.currentTime = 5; await t.advance(1000, { answer: false });
  await stop(7, 12);
  assert.equal(t.requests.length, 2, 'stepped down');
  assert.ok(low(t.requests[1]));
  assert.equal(t.note(), STEPPING);
  return t;
}
const refused = (r, i) => (low(r) ? Object.assign(new Error('This film couldn’t be converted at a lower quality.'), { status: 422 }) : answering(r, i));

test('R2. Auto\'s lower quality refused (422): the film\'s own quality at the same spot, said honestly, no re-encode', async () => {
  const t = await steppedPlayer({ session: refused });
  const own = t.client();
  await t.answer();
  // Day 13 (warmSwitch): the film's own stream was never thrown away, so it plays on as it is: no ask again.
  assert.equal(t.requests.length, 2, 'no re-encode, and no reload of the same quality either');
  assert.equal(own.destroyed, false, 'the film\'s own quality, as it played');
  assert.equal(t.note(), LOW_FAILED);
  assert.equal(t.quality().attrs['aria-label'], 'Quality: Auto', 'not "playing lower"');
  await t.answer(); await t.plays(7);
  assert.equal(t.note(), LOW_FAILED, 'day 13: in the quality place for 10 s (the film never stopped for it)');
  assert.equal(t.card(), undefined, 'no "This file couldn\'t be converted"');
  assert.equal(t.requests.length, 2);
});

test('R2. its encoder dies before the playlist (500, or the encoder-ended 404): the film\'s own quality at once', async () => {
  for (const dead of [{ ok: false, status: 500 }, { ok: false, status: 404, headers: { 'x-clearstream-ended': 'encoder' } }]) {
    const t = await steppedPlayer({ playlist: (url) => (url.includes('/s1/') ? dead : { ok: true, status: 200 }) });
    const own = t.client();
    await t.answer();
    // Day 13 (warmSwitch): the film's own stream plays on; its quality needs no new ask.
    assert.equal(t.requests.length, 2, `before: the lower quality again, then a re-encode (${JSON.stringify(dead)})`);
    assert.equal(own.destroyed, false);
    assert.equal(t.note(), LOW_FAILED);
    assert.doesNotMatch(t.note(), /Reconnecting|stopped/);
  }
});

test('R2. guards: the film\'s own quality refused still converts as before; Auto steps down no second time', async () => {
  // A converted film's own start refused (422): the re-encode, as before.
  const t = harness.player({ info: { mode: 'transcode' },
    session: (r, i) => (i === 0 ? Object.assign(new Error('no'), { status: 422 }) : answering(r, i)) });
  await t.open(); await t.answer();
  assert.equal(t.requests.length, 2);
  assert.ok(forced(t.requests[1]), t.requests[1].path);
  // After the film's own quality came back, a long slow stretch never asks for the lower quality again.
  const s = await steppedPlayer({ session: refused });
  await s.answer(); await s.plays(0);
  const frag = { start: 4, duration: 2, stats: { loaded: 1000, loading: { start: s.perf.now() - 10, first: s.perf.now() } } };
  s.client().fire('hlsFragLoaded', { frag: { start: 0, duration: 2, stats: { loaded: 550000, loading: { start: s.perf.now() - 6050, first: s.perf.now() - 6000, end: s.perf.now() } } } });
  s.client().fire('hlsFragLoading', { frag });
  await waits(s, 4);
  for (let i = 0; i < 40; i++) { frag.stats.loaded += 80000; await s.advance(1000); }
  assert.equal(s.requests.filter(low).length, 1, 'once a viewing');
});

// ---------- R3: a direct file's Lower refused

test('R3. a direct file, Lower refused by the NAS: the file itself again at the same spot, the session gone, the reason said', async () => {
  const reason = 'A lower quality of this film needs the graphics card, which isn’t available right now. This one keeps the original quality.';
  const t = harness.player({ info: { mode: 'direct' }, session: (r, i) => ({ ...answering(r, i), quality: 'auto', quality_reason: reason }) });
  const deleted = [];
  const base = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { if (opts.method === 'DELETE') deleted.push(url); return base(url, opts); };
  await t.open();
  const v = t.video();
  await t.plays(120);
  const item = (value) => t.elements.find((e) => e.attrs?.role === 'menuitemradio' && e._value === value);
  item('low').emit('click');
  await t.flush();
  assert.equal(t.requests.length, 1);
  await t.answer();
  assert.equal(v.src, '/api/media/1/stream', 'the file itself (before: the conversion at its own quality)');
  assert.deepEqual(deleted, ['/api/media/hls/s0'], 'that conversion is stopped');
  v.duration = 5657.12;
  v.emit('loadedmetadata');
  assert.equal(v.currentTime, 120, 'at the same spot');
  await t.plays(120);
  assert.equal(t.note(), reason, 'the NAS\'s reason, once the file plays');
  item('auto').emit('click');
  await t.flush();
  assert.equal(t.requests.length, 1, 'Auto: already the file itself, nothing to load');
  assert.equal(v.src, '/api/media/1/stream');
});

// ---------- R4: Replay of a finished film whose session is gone

// tests/d8_followup.cjs's endedPlayer: a converted film played to its end, from `position`; the paused keep-alive's
// playlist probe then answers `answer`.
async function endedPlayer(answer, { position = 0, duration = 30, apple = false } = {}) {
  let probe = { ok: true, status: 200 };
  const t = harness.player({ apple, position, session: answering, info: { mode: 'transcode', duration },
    intervals: (fn) => fn.toString().includes('probeSession'), playlist: (url) => (url.includes('/s0/') ? probe : { ok: true, status: 200 }) });
  await t.open(); await t.answer(); await t.plays(0);
  const v = t.video();
  v.currentTime = duration - position;
  v.paused = true;
  v.ended = true;
  v.emit('ended');
  v.emit('pause');
  await t.flush();
  probe = answer;
  await t.advance(31_000);
  return t;
}
// Play pressed on the ended element: it goes back to its own 0:00 first (as browsers do), then `play`.
async function replay(t, { reset = true } = {}) {
  const v = t.video();
  if (reset) { v.ended = false; v.currentTime = 0; v.emit('seeking'); }
  v.paused = false;
  v.emit('play');
  await t.flush();
}
const GONE = { ok: false, status: 404 };
const STOPPED = { ok: false, status: 404, headers: { 'x-clearstream-stopped': 'account' } };

test('R4. hls.js: Replay of a finished film whose session is gone starts a session at once, with no "Reconnecting…"', async () => {
  for (const answer of [GONE, STOPPED]) {
    const t = await endedPlayer(answer);
    assert.equal(t.requests.length, 1, 'nothing at the end (U8-4)');
    const old = t.client();
    await replay(t);
    assert.equal(t.requests.length, 2, `a session for the replay (before: none, then hls.js's 404s): ${JSON.stringify(answer)}`);
    assert.equal(t.start(t.requests[1]), 0, 'from the start');
    old.raise({ type: 'networkError', details: 'fragLoadError', fatal: true, response: { code: 404 } });
    await t.flush();
    assert.doesNotMatch(t.note(), /Reconnecting|connection/i);
    await t.answer(); await t.plays(0);
    assert.equal(t.note(), '');
  }
});

test('R4. Replay of a film resumed at 10:00 starts at the film\'s 0:00 (day 10), also when it still reads "ended"', async () => {
  const t = await endedPlayer(GONE, { position: 600, duration: 700 }); // resumed at 10:00, played to the end
  await replay(t, { reset: false });
  assert.equal(t.requests.length, 2);
  assert.equal(t.start(t.requests[1]), 0, 'the film\'s 0:00 (day 10, the owner: before, its own 0:00, 10:00 of the film)');
});

test('R4. Apple\'s own player: Replay with the session gone starts one; its network error says nothing', async () => {
  const t = await endedPlayer(GONE, { apple: true });
  assert.equal(t.clients.length, 0, 'Apple\'s own player');
  await replay(t);
  assert.equal(t.requests.length, 2, 'before: none, then MEDIA_ERR_NETWORK and "Reconnecting…"');
  const v = t.video();
  v.error = { code: 2, message: 'network' };
  v.emit('error');
  await t.flush();
  assert.doesNotMatch(t.note(), /Reconnecting|connection/i);
});

test('R4. guards: a finished film whose session still runs replays as it is; a seek after the end loads as before', async () => {
  const t = await endedPlayer({ ok: true, status: 200 });
  await replay(t);
  assert.equal(t.requests.length, 1, 'the element replays from its own session');
  const s = await endedPlayer(GONE);
  const v = s.video();
  v.ended = false; v.currentTime = 12; v.paused = false;
  v.emit('play');
  await s.flush();
  assert.equal(s.requests.length, 2);
  assert.equal(s.start(s.requests[1]), 12, 'moved back after the end, then played: from there');
});
