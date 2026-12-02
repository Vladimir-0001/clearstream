'use strict';
// Day 17: player words (docs/IOS-PLAYBACK.md "Day 17: player words"): the words the player shows while it waits are
// true and steady (the owner's standing P0, and the day-17 rule: the UI never claims something that isn't happening).
// The real openPlayer in the shared harness (tests/player_harness.js) on the virtual clock, with hls.js's fragment
// requests (t.fragment()), the shared slow-link model (t.slowLink()) and the recorded classList (recordClasses).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d17_words.cjs
// W1  U17-6: Pause during a hold says the paused words at once, with the hold's count; never "0 s ready", never down
//     (before: blank 2.8 s, then "Loading ahead while paused: 0 s ready" for the whole pause)
// W2  U17-7: the speed shown is steady and true: a fragment from a cache doesn't make it jump, the film's need doesn't
//     wander with each fragment's size, and a figure changes at most every few seconds; a real move still shows
// W3  U17-8: a seek whose part arrives slowly says both speeds and how much of it is in (before: "Loading…" only, or
//     nothing at all), in a seek's reload and inside the session; gone when it plays
// W4  tools 2's cut1: a cut (every fetch failing at once) keeps the last frame on screen through the failed tries, says
//     the connection's words, and loads again at the same point within seconds of the link's return
// P1  the family's path: the point saved through these is the frame on screen, and the reload after the cut starts there
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const HOLD = /Building up (\d+) s so it stops less often: (\d+) s ready\./;
const SLOW = /slower than this film needs/;
const PAUSED = /^Loading ahead while paused(?:…|: (\d+) s ready)$/;
const QUIET = 'Nothing is arriving from your NAS. Waiting for the connection…';
// What the element has buffered past its clock: a second t.slowLink() run starts from it (its model starts afresh).
const inHand = (v) => (v.buffered.length ? Math.max(0, v.buffered.end(v.buffered.length - 1) - v.currentTime) : 0);
const playButton = (t) => t.elements.find((e) => e.tag === 'button' && /player-touch-hide/.test(e.attrs.class ?? ''));
const press = async (t) => { playButton(t).emit('click', { detail: 1 }); await t.flush(); };
const stageOf = (t) => t.elements.filter((e) => /(^|\s)player-stage(\s|$)/.test(e.attrs.class ?? '')).at(-1);
const bar = (t) => t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
const seekTo = async (t, to) => { const b = bar(t); b.value = to; b.emit('input'); b.emit('change'); await t.flush(); };
// The speeds in the words, in bit/s ("(350 kbit/s of 1.1 Mbit/s)", as mbps writes them: a word joiner before the s).
const speeds = (note) => {
  const m = /\((\d+(?:\.\d+)?)[\s ](kbit|Mbit)\/⁠?s of (\d+(?:\.\d+)?)[\s ](kbit|Mbit)\/⁠?s\)/.exec(note);
  const bits = (n, unit) => +n * (unit === 'Mbit' ? 1e6 : 1e3);
  return m ? { have: bits(m[1], m[2]), need: bits(m[3], m[4]) } : null;
};

// A converted film (event HLS, desktop Chrome's hls.js) at 10:00 with the stall watchdog, playing; no lower quality
// (so the hold comes). The saves are kept (`t.saves`); the stage's classes are recorded.
async function slowPlayer({ convertible = false } = {}) {
  const t = harness.player({ watchdog: true, mediaEvents: true, recordClasses: true, position: 600, limit: 7200,
    info: { mode: 'transcode', convertible },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: t.start(r), timeline: 'event' }) });
  await t.open(); await t.answer();
  const api = t.ctx.api;
  t.saves = [];
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && /^\/api\/playback\//.test(url)) t.saves.push({ at: t.now(), ...(opts.json ?? {}) });
    return api(url, opts);
  };
  const v = t.video();
  v.readyState = 4; v.paused = false; v.emit('play'); v.emit('playing'); await t.flush();
  return { t, v };
}

// ---------- W1: U17-6, Pause during a hold

test('W1. Pause during a hold at "N s ready": the paused words at once with that count, then only up while it loads, never "0 s ready" (before: blank 2.8 s, then "0 s ready" for the whole pause)', async () => {
  const { t, v } = await slowPlayer();
  await t.slowLink({ kbps: 350, bytes: 275_000, seconds: 120, until: (u) => +(HOLD.exec(u.note())?.[2] ?? 0) >= 1 });
  const ready = +HOLD.exec(t.note())[2];
  assert.ok(ready >= 1, t.note());
  await press(t);
  assert.equal(v.paused, true);
  assert.equal(t.note(), `Loading ahead while paused: ${ready} s ready`, 'at once, the count the hold showed (before: blank)');
  const stage = stageOf(t);
  assert.ok(t.classesOf(stage).includes('is-paused') && !t.classesOf(stage).includes('is-loading'), `paused, no spinner: ${t.classesOf(stage)}`);
  const seen = [];
  await t.slowLink({ kbps: 350, bytes: 275_000, seconds: 30, ahead: inHand(v), onTick: (u) => {
    const ahead = v.buffered.end(v.buffered.length - 1) - v.currentTime;
    seen.push({ note: u.note(), ahead });
  } });
  assert.ok(seen.every((s) => PAUSED.test(s.note)), `only the paused words: ${[...new Set(seen.map((s) => s.note))].join(' | ')}`);
  const counts = seen.map((s) => +(PAUSED.exec(s.note)[1] ?? 0));
  assert.ok(!seen.some((s) => /: 0 s ready/.test(s.note)), 'never "0 s ready"');
  assert.deepEqual(counts, [...counts].sort((a, b) => a - b), `never down: ${[...new Set(counts)].join(' → ')}`);
  assert.ok(seen.every((s, i) => counts[i] <= Math.floor(s.ahead + 1e-9)), 'never more than is in');
  assert.ok(counts.at(-1) >= 5, `it counts while it loads (350 kbit/s for 30 s: ~9 s of a 1.1 Mbit/s film): ${counts.at(-1)}`);
  assert.equal(v.paused, true, 'nothing plays unasked');
  await press(t);
  assert.equal(v.paused, false, 'Play plays');
  assert.doesNotMatch(t.note(), PAUSED, 'and the paused words go');
});

test('W1. guard: a pause on a slow link with under 5 s in says it loads, with no number (before: "0 s ready"); 5 s steps after', async () => {
  const { t, v } = await slowPlayer();
  // Playing between two stops, the link well measured (its first hold behind it), under 5 s in hand.
  await t.slowLink({ kbps: 350, bytes: 275_000, seconds: 120,
    until: (u) => u.elapsed() > 40_000 && SLOW.test(u.note()) && !HOLD.test(u.note()) && !u.video().paused && u.video().readyState === 4 && inHand(u.video()) < 4 });
  assert.ok(inHand(v) < 4 && !v.paused, `playing with ${inHand(v)} s in hand`);
  v.pause(); await t.flush();
  const seen = [];
  await t.slowLink({ kbps: 350, bytes: 275_000, seconds: 40, ahead: inHand(v), onTick: (u) => seen.push(u.note()) });
  const said = [...new Set(seen.filter((n) => PAUSED.test(n)))];
  assert.ok(said.length >= 2, said.join(' | '));
  assert.equal(said[0], 'Loading ahead while paused…');
  assert.ok(!said.some((n) => /: 0 s ready/.test(n)), said.join(' | '));
  assert.ok(said.slice(1).every((n) => +PAUSED.exec(n)[1] % 5 === 0), `whole 5 s steps from 5 s: ${said.join(' | ')}`);
});

// ---------- W2: U17-7, a steady speed

// Fragments as hls.js loads them over a 350 kbit/s link, every `cachedEvery`th from a cache (40 ms on the wire), sizes
// varying ±25 % around 275 kB (a 1.1 Mbit/s film).
function varied(t, { cachedEvery = 4, kbps = 350 } = {}) {
  const fragment = t.fragment, sizes = [275_000, 340_000, 210_000, 300_000, 250_000];
  let n = 0;
  t.fragment = (opts) => {
    n += 1;
    const bytes = sizes[n % sizes.length];
    return fragment({ ...opts, bytes, kbps: cachedEvery && n % cachedEvery === 0 ? bytes * 8 / 40 : kbps, headersMs: 200 });
  };
}
const shown = (notes) => notes.map((n) => ({ s: n.s, ...speeds(n.note) })).filter((x) => x.have > 0);

test('W2. 350 kbit/s with a fragment from a cache now and then: the speed shown stays within 15 % of the link, and the film\'s need doesn\'t wander (before: 520 kbit/s and more after each)', async () => {
  const { t } = await slowPlayer();
  varied(t);
  const run = await t.slowLink({ kbps: 350, bytes: 275_000, seconds: 150 });
  const xs = shown(run.notes);
  assert.ok(xs.length >= 5, `the speeds showed: ${xs.length}`);
  const haves = [...new Set(xs.map((x) => x.have))], needs = [...new Set(xs.map((x) => x.need))];
  assert.ok(haves.every((b) => b >= 350e3 * 0.85 && b <= 350e3 * 1.15), `the link's speed, within 15 %: ${haves.map((b) => b / 1e3)} kbit/s`);
  assert.ok(needs.length <= 2, `the film's need, steady: ${needs.map((b) => b / 1e6)} Mbit/s`);
});

test('W2. a figure changes at most every few seconds, and a real move (350 → 150 kbit/s) still shows', async () => {
  const { t } = await slowPlayer();
  let kbps = 350;
  const fragment = t.fragment;
  t.fragment = (opts) => fragment({ ...opts, kbps });
  const first = await t.slowLink({ kbps, bytes: 275_000, seconds: 90 });
  kbps = 150;
  const then = await t.slowLink({ kbps, bytes: 275_000, seconds: 120, ahead: inHand(t.video()) });
  const xs = shown([...first.notes, ...then.notes.map((n) => ({ ...n, s: n.s + 90 }))]);
  const changes = xs.filter((x, i) => i > 0 && x.have !== xs[i - 1].have);
  const gaps = changes.slice(1).map((x, i) => x.s - changes[i].s);
  assert.ok(gaps.every((g) => g >= 4.9), `at most one change per 5 s: ${changes.map((x) => `${x.s}s ${x.have / 1e3}`).join(', ')}`);
  assert.ok(xs.some((x) => x.s > 90 && Math.abs(x.have - 150e3) <= 25e3), `the drop shows: ${[...new Set(xs.map((x) => x.have / 1e3))]}`);
});

// ---------- W3: U17-8, a seek whose part arrives slowly

test('W3. a seek\'s reload on a slow link: both speeds and how much of the part is in, rising (before: "Loading…" for its whole wait)', async () => {
  const { t, v } = await slowPlayer();
  await t.plays(5);
  await seekTo(t, 660); await t.answer();
  Object.assign(v, { readyState: 1, seeking: false, currentTime: 0, buffered: { length: 0 } });
  assert.equal(v.paused, true, 'the seek\'s refill wait');
  assert.equal(t.note(), 'Loading…');
  const f = t.fragment({ start: 0, duration: 2, bytes: 275_000, kbps: 350, headersMs: 200 });
  const seen = await whileLoading(t, f, 250);
  const said = [...new Set(seen.filter((n) => SLOW.test(n)))];
  assert.ok(said.length >= 2, `the part's words: ${[...new Set(seen)].join(' | ')}`);
  const parts = said.map((n) => +/takes longer: (\d+) % of it is in\./.exec(n)?.[1]);
  assert.ok(parts.every(Number.isFinite), said.join(' | '));
  assert.deepEqual(parts, [...parts].sort((a, b) => a - b), `rising: ${parts}`);
  assert.ok(said.every((n) => { const s = speeds(n); return s && Math.abs(s.have - 350e3) <= 50e3 && Math.abs(s.need - 1.1e6) <= 0.1e6; }), said.join(' | '));
  const at = seen.findIndex((n) => SLOW.test(n));
  assert.ok(at >= 0 && at <= 16, `from about 2–4 s (its film's 2 s arrived for longer): look ${at}`);
  // Its second fragment comes fast; the wait plays and the words go.
  v.buffered = range(0, 2);
  const g = t.fragment({ start: 2, duration: 2, bytes: 275_000, kbps: 8000, headersMs: 50 });
  await whileLoading(t, g, 100);
  await t.advance(300, { answer: false });
  assert.equal(v.paused, false, 'the refill wait played');
  v.readyState = 4; v.emit('playing'); await t.flush();
  assert.doesNotMatch(t.note(), SLOW, 'gone when it plays');
});

test('W3. guard: a seek\'s reload on a link that keeps up says "Loading…" only', async () => {
  const { t, v } = await slowPlayer();
  await t.plays(5);
  await seekTo(t, 660); await t.answer();
  Object.assign(v, { readyState: 1, seeking: false, currentTime: 0, buffered: { length: 0 } });
  const f = t.fragment({ start: 0, duration: 2, bytes: 275_000, kbps: 4000, headersMs: 200 });
  const seen = await whileLoading(t, f, 250);
  assert.ok(seen.every((n) => n === 'Loading…'), [...new Set(seen)].join(' | '));
});

// Event HLS playing at 10:10 with a slow history (two 2 s fragments at 350 kbit/s), its session's listing far ahead.
async function slowInside() {
  const { t, v } = await slowPlayer();
  t.Hls.Events.LEVEL_LOADED = 'hlsLevelLoaded';
  Object.assign(v, { seekable: range(0, 1100), buffered: range(0, 10) });
  t.client().fire('hlsLevelLoaded', { details: { live: true, edge: 1100, fragments: [] } });
  // Three 2 s fragments of 275 kB that took 6.3 s each on the wire (350 kbit/s), as hls.js reports them.
  for (const start of [8, 10, 12]) {
    const at = t.ctx.performance.now() - 6500;
    t.client().fire(t.Hls.Events.FRAG_LOADED, { frag: { start, duration: 2, stats: { loaded: 275_000, total: 275_000, loading: { start: at, first: at + 200, end: at + 6486 } } } });
  }
  await t.flush();
  v.buffered = range(0, 14);
  await t.plays(10);
  return { t, v };
}
// Advance in `ms` steps while the fragment loads (at most `most` ms), the status line after each.
async function whileLoading(t, f, ms = 500, most = 60_000) {
  const seen = [], end = t.now() + most;
  while (f.state === 'loading' && t.now() < end) { await t.advance(ms, { answer: false }); seen.push(t.note()); }
  return seen;
}

test('W3. a seek inside the session whose fragment comes slowly: the same words from the watchdog\'s look (before: "Loading…", then "Still loading this part…")', async () => {
  const { t, v } = await slowInside();
  const asked = t.requests.length;
  await seekTo(t, 600 + 500);
  assert.equal(t.requests.length, asked, 'no new session: the element seeks in this one');
  v.seeking = true; v.readyState = 1; v.emit('seeking'); v.emit('waiting'); await t.flush();
  const f = t.fragment({ start: 500, duration: 2, bytes: 275_000, kbps: 350, headersMs: 200 });
  const seen = await whileLoading(t, f);
  assert.equal(f.state, 'loaded', 'its fragment came');
  const said = seen.filter((n) => SLOW.test(n));
  assert.ok(said.length >= 4, `the part's words while it arrives: ${[...new Set(seen)].join(' | ')}`);
  assert.ok(said.every((n) => /Loading this part takes longer: \d+ % of it is in\.$/.test(n)), said.at(-1));
  assert.ok(!seen.includes('Still loading this part…'));
  Object.assign(v, { seeking: false, readyState: 4, buffered: range(500, 502) }); v.emit('seeked'); await t.flush();
  assert.doesNotMatch(t.note(), SLOW, 'gone when it lands');
});

test('W3. guard: a seek inside the session whose fragment\'s bytes stop says no speeds (its own words, as before)', async () => {
  const { t, v } = await slowInside();
  await seekTo(t, 600 + 500);
  v.seeking = true; v.readyState = 1; v.emit('seeking'); v.emit('waiting'); await t.flush();
  t.fragment({ start: 500, duration: 2, bytes: 275_000, kbps: 350, headersMs: 200, stallAt: 20_000 });
  const seen = [];
  for (let i = 0; i < 14; i++) { await t.advance(1000, { answer: false }); seen.push(t.note()); }
  assert.ok(!seen.slice(8).some((n) => SLOW.test(n)), `no bytes for 6 s: no slow-link claim: ${[...new Set(seen)].join(' | ')}`);
});

// ---------- W4: tools 2's cut1, a cut while playing

// A converted film playing at 10:25 (25 s into its load), a frame the page can draw, no thumbnails. `down()`: every
// fetch fails at once and the session ask fails on the network (status 0); `up()`: the link is back.
async function cutFilm() {
  let cut = false;
  const t = harness.player({ watchdog: true, mediaEvents: true, position: 600, limit: 7200, info: { mode: 'transcode' },
    item: { id: 1, title: 'Sandbox Long MKV', kind: 'video', mtime: 7, has_poster: true },
    session: (r, i) => (cut ? Object.assign(new TypeError('Failed to fetch'), { status: 0 })
      : { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: t.start(r), timeline: 'event' }) });
  await t.open(); await t.answer();
  const fetch = t.ctx.fetch;
  t.ctx.fetch = (url, opts) => (cut ? Promise.reject(new TypeError('Failed to fetch')) : fetch(url, opts));
  const v = t.video();
  Object.assign(v, { videoWidth: 1280, videoHeight: 720, readyState: 4, seeking: false, buffered: range(0, 30) });
  t.Element.prototype.getContext = function getContext() { return { drawImage() {}, getImageData: () => ({ data: [1, 2, 3, 255] }) }; };
  const stage = t.elements.find((e) => e.kids?.includes?.(v));
  Object.assign(stage, { clientWidth: 1280, clientHeight: 720 });
  await t.fragLoaded(0, 6);
  await t.plays(25);
  // A browser's load() empties the element (HAVE_NOTHING, no picture).
  const load = v.load.bind(v);
  v.load = () => { load(); Object.assign(v, { readyState: 0, currentTime: 0, buffered: { length: 0 } }); };
  return { t, v, down: () => { cut = true; }, up: () => { cut = false; } };
}
const still = (t) => t.elements.find((e) => e.tag === 'canvas' && /player-still/.test(e.attrs.class ?? ''));

test('W4. a 30 s cut while playing: the last frame stays on screen through every failed try, the connection\'s words, and it loads at the same point within seconds of the link\'s return (before: the frame dropped at the second try; up to 15 s late)', async () => {
  const { t, v, down, up } = await cutFilm();
  down();
  t.client().raise({ type: 'networkError', details: 'levelLoadError', fatal: true }); // hls.js gives up: a reconnect
  await t.flush();
  const stills = [], words = new Set();
  const asks = () => t.requests.length;
  const before = asks();
  for (let s = 0; s < 30; s++) {
    await t.advance(1000);
    stills.push(still(t)?.hidden === false);
    words.add(t.note());
  }
  assert.ok(asks() - before >= 3, `it kept trying: ${asks() - before} asks`);
  assert.ok(stills.slice(1).every(Boolean), `the frame held on screen through the cut: ${stills.map((x) => (x ? 'F' : '.')).join('')}`);
  assert.ok(words.has(QUIET), `the connection's words while it waits: ${[...words].join(' | ')}`);
  assert.ok(!t.card(), 'no card within the cut');
  const lastAsk = asks();
  up();
  const back = t.now();
  while (asks() === lastAsk && t.now() - back < 20_000) await t.advance(250, { answer: false });
  const waited = (t.now() - back) / 1000;
  assert.ok(waited <= 4.5, `asked again ${waited} s after the link came back (the backoff alone: up to 15 s)`);
  const start = t.start(t.requests.at(-1));
  assert.ok(Math.abs(start - 625) <= 1.5, `at the point it stopped: ${start}`);
  await t.answer();
  assert.equal(still(t).hidden, false, 'the frame still held until the new stream shows');
  Object.assign(v, { readyState: 4, currentTime: 0.1 }); v.emit('loadeddata'); v.emit('playing'); await t.flush();
  assert.equal(still(t).hidden, true, 'gone when it plays');
  assert.notEqual(t.note(), QUIET, 'and the words go');
});

test('W4. the link back just as a failed try starts a new wait (sandbox `cut2`: released 0.1 s after one): asked again within seconds, not after that wait\'s 8–15 s', async () => {
  const { t, down, up } = await cutFilm();
  down();
  t.client().raise({ type: 'networkError', details: 'levelLoadError', fatal: true });
  await t.flush();
  let n = t.requests.length;
  const tries = [];
  while (tries.length < 4 && t.now() < 60_000 + harnessStart(t)) { await t.advance(250); if (t.requests.length !== n) { n = t.requests.length; tries.push(t.now()); } }
  assert.ok(tries.length >= 4, `tries: ${tries.length}`);
  up(); // right after the 4th failed (its wait: 4–8 s)
  const back = t.now(), was = t.requests.length;
  while (t.requests.length === was && t.now() - back < 20_000) await t.advance(250, { answer: false });
  const waited = (t.now() - back) / 1000;
  assert.ok(waited <= 4.5, `asked again ${waited} s after the link came back (before: the wait begun just before, ${((t.now() - tries.at(-1)) / 1000).toFixed(1)} s)`);
});
const harnessStart = (t) => t.now() - t.elapsed();

test('W4. guard: a reconnect whose ask fails but whose NAS answers the probe keeps the backoff, as before', async () => {
  const { t, down } = await cutFilm();
  down();
  t.ctx.fetch = async (url) => ({ ok: true, status: 200, headers: { get: () => null }, text: async () => '' }); // the probe answers
  t.client().raise({ type: 'networkError', details: 'levelLoadError', fatal: true });
  await t.flush();
  const at = [];
  let n = t.requests.length;
  for (let s = 0; s < 40; s++) { await t.advance(500); if (t.requests.length !== n) { n = t.requests.length; at.push(t.now()); } }
  const gaps = at.slice(1).map((x, i) => (x - at[i]) / 1000);
  assert.ok(gaps.length >= 2 && gaps.at(-1) >= 4, `the backoff grows: ${gaps}`);
});

// ---------- P1: the family's path

test('P1. hand-off: the point saved through a held stop and a Pause during it is the frame on screen, never ahead (the next screen resumes where this one stood)', async () => {
  const { t, v } = await slowPlayer();
  await t.slowLink({ kbps: 350, bytes: 275_000, seconds: 120, until: (u) => +(HOLD.exec(u.note())?.[2] ?? 0) >= 1 });
  await press(t);
  await t.slowLink({ kbps: 350, bytes: 275_000, seconds: 20, ahead: inHand(v) });
  const shownAt = 600 + v.currentTime;
  await t.advance(6000, { answer: false });
  const last = t.saves.filter((s) => Number.isFinite(s.position)).at(-1);
  assert.ok(last, 'saved');
  assert.ok(t.saves.every((s) => !Number.isFinite(s.position) || s.position <= 600 + v.currentTime + 0.3), 'never ahead of the frame');
  assert.ok(Math.abs(last.position - shownAt) <= 0.3, `the last save is the frame on screen: ${last.position} vs ${shownAt}`);
});
