'use strict';
// Day 17: player (docs/IOS-PLAYBACK.md "Day 17: player"), the owner's standing P0 ("a jump or a skip or a jitter that
// doesn't feel polished"). The real openPlayer in the shared harness (tests/player_harness.js) on the virtual clock,
// with hls.js's fragment requests (t.fragment()), an element whose play()/pause() fire their events (mediaEvents) and
// the shared slow-link model (t.slowLink()).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d17_player.cjs
// F1  Chrome's frozen-with-data stop (sandbox b700/a700: every 4th stop sat ~2 s with its fragment in, until the
//     watchdog's nudge): nudged LAND_NUDGE_MS after its data is buffered; a real wait, an element about to play, a
//     pause and a moving clock are left alone
// M1  the lock screen during a slow-link hold says "playing" (its button offers Pause, as the page's does), and its
//     clock is put back at each look; Pause from it pauses and says "paused"
// Q1  a hold with nothing asked for or arriving lets go after HOLD_QUIET_MS (before: the full 30 s with "N s ready"
//     frozen), with the quiet NAS's words when it stops, never the slow link's; a hold fed by a slow link is unchanged
// E1  U16-9: a seek out of the session before thumbnails exist holds the frame on screen over the hidden element (before:
//     0.6–0.8 s of black, the poster only at 1 s) until the new stream shows the spot
// P1  the family's path: the point saved through these (a nudged stop, a hold let go) is the frame on screen
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const low = (r) => /[?&]quality=low(&|$)/.test(r.path);
const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const HOLD = /Building up (\d+) s so it stops less often: (\d+) s ready\./;
const SLOW = /slower than this film needs/;
const QUIET = /Your NAS is taking a while to answer|Nothing has arrived for \d+ s|Nothing is arriving from your NAS|Your NAS isn't answering/;
const playButton = (t) => t.elements.find((e) => e.tag === 'button' && /player-touch-hide/.test(e.attrs.class ?? ''));
const label = (t) => playButton(t).getAttribute('aria-label');
const fmt = (xs) => xs.map((s) => s.toFixed(2)).join(', ');
const mediaSession = () => {
  const handlers = {}, positions = [];
  return { handlers, positions, metadata: null, playbackState: 'none', setActionHandler(action, fn) { handlers[action] = fn; },
    setPositionState(s) { if (s) positions.push(s.position); } };
};

// A recording classList for the player's stage (the harness's records nothing until the tools team's opt-in lands).
function stageClasses(t) {
  const stage = t.elements.filter((e) => /(^|\s)player-stage(\s|$)/.test(e.attrs.class ?? '')).at(-1);
  assert.ok(stage, 'the player\'s stage');
  const set = new Set();
  stage.classList = {
    add: (...c) => c.forEach((x) => set.add(x)), remove: (...c) => c.forEach((x) => set.delete(x)),
    toggle: (c, on = !set.has(c)) => (on ? set.add(c) : set.delete(c), on), contains: (c) => set.has(c),
  };
  return set;
}

// A converted film (event HLS, desktop Chrome's hls.js) at 10:00 with the stall watchdog, playing. `lower`: Auto may
// step down (else no lower quality, so the hold comes). The saves are kept (`t.saves`); `session`: a lock screen.
async function slowPlayer({ lower = false, session = null } = {}) {
  const t = harness.player({ watchdog: true, mediaEvents: true, position: 600, info: { mode: 'transcode', convertible: lower }, limit: 7200,
    context: session ? { navigator: { vendor: 'Google Inc.', userAgent: 'Chrome test', mediaSession: session } } : {},
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: +/start=([\d.]+)/.exec(r.path)[1], timeline: 'event',
      quality: low(r) ? 'low' : 'auto' }) });
  await t.open(); await t.answer();
  const api = t.ctx.api;
  t.saves = [];
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && /^\/api\/playback\//.test(url)) t.saves.push({ at: t.now(), ...(opts.json ?? {}) });
    return api(url, opts);
  };
  const v = t.video();
  v.readyState = 4; v.paused = false; v.emit('play'); v.emit('playing'); await t.flush();
  const classes = stageClasses(t);
  return { t, v, classes };
}
// The player's own jumps (the slow-link model emits `seeking` for each currentTime it didn't set itself).
const jumps = (v) => { const seen = []; v.addEventListener('seeking', () => seen.push(v.currentTime)); return seen; };

// ---------- F1: the frozen-with-data stop

test('F1. 700 kbit/s, Chrome frozen with its data in every 4th stop: each such stop is nudged ~0.5 s after its data (before: ~3.5 s, the watchdog\'s nudge ~2 s later)', async () => {
  const { t, v } = await slowPlayer({ lower: true });
  const asked = t.requests.length, seen = jumps(v);
  const run = await t.slowLink({ kbps: 700, bytes: 300_000, seconds: 60, stickEvery: 4, until: (u) => u.requests.slice(asked).some(low) });
  const stops = run.stops.slice(1); // the first stop is the buffer's end
  assert.ok(seen.length >= 2, `frozen stops nudged: ${seen.length} (stops ${fmt(run.stops)})`);
  assert.ok(stops.every((s) => s <= 2.5), `no stop over 2.5 s (the stuck ones were 3.5): ${fmt(stops)}`);
  assert.ok(t.requests.slice(asked).some(low), 'those stops still count: Auto steps down');
});

test('F1. guard: on the same link with no frozen stops nothing is nudged (the element plays its fragment as it lands)', async () => {
  const { t, v } = await slowPlayer({ lower: true });
  const asked = t.requests.length, seen = jumps(v);
  await t.slowLink({ kbps: 700, bytes: 300_000, seconds: 60, until: (u) => u.requests.slice(asked).some(low) });
  assert.deepEqual(seen, [], 'no jump of the player\'s');
});

// A stop by hand: `waiting` at 30 s with nothing past it, then a fragment lands, then the buffer and readyState given.
async function handStop(t, v, { ahead, ready, paused = false }) {
  await t.plays(30);
  v.buffered = range(0, 30); v.readyState = 2; v.emit('waiting'); await t.flush();
  if (paused) { playButton(t).emit('click', { detail: 1 }); await t.flush(); }
  const f = t.fragment({ start: 30, duration: 2, bytes: 200_000, kbps: 8000, headersMs: 50 });
  while (f.state === 'loading') await t.advance(100, { answer: false });
  v.buffered = range(0, 30 + ahead); v.readyState = ready;
  await t.advance(1200, { answer: false });
}

test('F1. guards: a real wait (under 1 s buffered past the clock), an element at HAVE_FUTURE_DATA, and a paused one are not nudged within the 1.2 s', async () => {
  for (const [what, opts] of [['a real wait', { ahead: 0.5, ready: 2 }], ['about to play', { ahead: 2, ready: 3 }], ['paused', { ahead: 2, ready: 2, paused: true }]]) {
    const { t, v } = await slowPlayer({ lower: true });
    await handStop(t, v, opts);
    assert.equal(v.currentTime, 30, `${what}: the clock left where it stopped`);
  }
});

test('F1. the frozen stop by hand: 2 s buffered, readyState 2, the clock still: nudged 0.1 s on within 0.6 s of the data, once', async () => {
  const { t, v } = await slowPlayer({ lower: true });
  await t.plays(30);
  v.buffered = range(0, 30); v.readyState = 2; v.emit('waiting'); await t.flush();
  const f = t.fragment({ start: 30, duration: 2, bytes: 200_000, kbps: 8000, headersMs: 50 });
  while (f.state === 'loading') await t.advance(100, { answer: false });
  v.buffered = range(0, 32);
  const from = t.now();
  while (v.currentTime === 30 && t.now() - from < 2000) await t.advance(50, { answer: false });
  assert.ok(Math.abs(v.currentTime - 30.1) < 1e-9, `nudged to 30.1: ${v.currentTime}`);
  assert.ok(t.now() - from <= 600, `within 0.6 s: ${t.now() - from} ms`);
  // Still frozen after the nudge (a decoder that won't go): no second early nudge; the watchdog's own rules go on.
  const at = v.currentTime;
  await t.advance(700, { answer: false });
  assert.equal(v.currentTime, at, 'once per stop');
});

// ---------- M1: the lock screen during a hold

const toHold = async (t, opts = {}) => {
  await t.slowLink({ kbps: 350, bytes: 275_000, seconds: 60, until: (u) => HOLD.test(u.note()), ...opts });
  assert.match(t.note(), HOLD, 'held');
};

test('M1. during a slow-link hold the lock screen says "playing" (its button offers Pause, as the page does; before: "paused", offering Play)', async () => {
  const session = mediaSession();
  const { t, classes } = await slowPlayer({ session });
  const states = [];
  await t.slowLink({ kbps: 350, bytes: 275_000, seconds: 90, onTick: (u) => { if (HOLD.test(u.note())) states.push([session.playbackState, label(u)]); } });
  assert.ok(states.length > 20, `held for a while: ${states.length} looks`);
  assert.ok(states.every(([s, l]) => s === 'playing' && l === 'Pause'), `lock screen and page agree: ${[...new Set(states.map((x) => x.join('/')))]}`);
  assert.ok(classes.has('is-loading') || !HOLD.test(t.note()), 'the page shows the wait as a wait');
});

test('M1. the lock screen\'s clock is put back at each look of a hold (it runs on while "playing"): within 0.3 s of the frame on screen', async () => {
  const session = mediaSession();
  const { t, v } = await slowPlayer({ session });
  await toHold(t);
  const at = session.positions.length;
  await t.advance(3000, { answer: false });
  const during = session.positions.slice(at);
  const shown = 600 + v.currentTime;
  assert.ok(during.length >= 8, `told at the looks: ${during.length}`);
  assert.ok(during.every((x) => Math.abs(x - shown) < 0.3), `the frame on screen ${shown}: ${during.slice(0, 4).join(', ')}…`);
});

test('M1. Pause from the lock screen during a hold: paused there and on the page; Play from it plays and says "playing"', async () => {
  const session = mediaSession();
  const { t, v, classes } = await slowPlayer({ session });
  await toHold(t);
  session.handlers.pause(); await t.flush();
  await t.advance(1000, { answer: false });
  assert.equal(v.paused, true);
  assert.equal(session.playbackState, 'paused');
  assert.equal(label(t), 'Play');
  assert.ok(classes.has('is-paused') && !classes.has('is-loading'), `${[...classes]}`);
  session.handlers.play(); await t.flush();
  assert.equal(v.paused, false);
  assert.equal(session.playbackState, 'playing');
});

test('M1. guard: the viewer\'s own Pause while playing says "paused"; playing says "playing"', async () => {
  const session = mediaSession();
  const { t, v } = await slowPlayer({ session });
  await t.plays(5);
  assert.equal(session.playbackState, 'playing');
  playButton(t).emit('click', { detail: 1 }); await t.flush();
  assert.equal(v.paused, true);
  assert.equal(session.playbackState, 'paused');
});

// ---------- Q1: a hold with nothing arriving

// After the hold, the fragment on its way lands and nothing more is asked for (the playlist lists nothing new: the
// NAS's encoder stopped). The element plays what is buffered while it isn't paused, and waits when it runs out.
async function quietAfterHold(t, v, seconds) {
  const client = t.client();
  for (let i = 0; i < 80 && client.fragments.some((f) => f.state === 'loading'); i++) await t.advance(250, { answer: false });
  let to = 0;
  for (let i = 0; i < v.buffered.length; i++) to = Math.max(to, v.buffered.end(i));
  to += 2; // that fragment's 2 s
  v.buffered = range(0, to);
  const landed = t.now(), notes = [];
  let released = null, stopped = null;
  while (t.now() - landed < seconds * 1000) {
    if (!v.paused && v.currentTime + 0.25 <= to) {
      released ??= t.now();
      v.readyState = 4; v.currentTime += 0.25; v.emit('timeupdate');
    } else if (!v.paused && stopped === null) {
      stopped = t.now(); v.readyState = 2; v.emit('waiting');
    }
    await t.advance(250, { answer: false });
    if (notes.at(-1)?.note !== t.note()) notes.push({ s: (t.now() - landed) / 1000, note: t.note(), stopped: stopped !== null });
  }
  return { landed, released, stopped, notes };
}

test('Q1. a hold with nothing asked for or arriving lets go ~4 s after the last fragment (before: the full 30 s, "N s ready" frozen), and says the NAS\'s words when it stops, never the slow link\'s', async () => {
  const { t, v } = await slowPlayer();
  await toHold(t);
  const since = t.now();
  const run = await quietAfterHold(t, v, 25);
  assert.ok(run.released !== null, `let go (${run.notes.map((n) => `${n.s}: ${n.note}`).join(' | ')})`);
  assert.ok(run.released - run.landed <= 4600, `within ~4 s of the last fragment: ${run.released - run.landed} ms`);
  assert.ok(run.released - since < 20000, 'well before HOLD_MAX_MS');
  const after = run.notes.filter((n) => n.s * 1000 >= run.released - run.landed);
  assert.ok(after.every((n) => !HOLD.test(n.note)), 'the hold\'s words went');
  assert.ok(after.every((n) => !SLOW.test(n.note)), `never the slow link's words: ${after.map((n) => n.note).join(' | ')}`);
  const stoppedNotes = after.filter((n) => n.stopped);
  assert.ok(stoppedNotes.some((n) => QUIET.test(n.note)), `the quiet NAS's words once it stopped: ${stoppedNotes.map((n) => n.note).join(' | ')}`);
  assert.doesNotMatch(t.note(), HOLD);
});

test('Q1. guard: a hold fed by a slow link (fragments on their way all along) still builds its stretch: a held stop of 20 s or more, its count rising', async () => {
  const { t } = await slowPlayer();
  const run = await t.slowLink({ kbps: 350, bytes: 275_000, seconds: 150 });
  assert.ok(run.stops.some((s) => s >= 20), `a long held stop: ${fmt(run.stops)}`);
  const counts = run.notes.map((n) => HOLD.exec(n.note)?.[2]).filter(Boolean).map(Number);
  assert.ok(Math.max(...counts) >= 5, `"N s ready" rose: ${[...new Set(counts)]}`);
});

test('Q1. guard: the viewer\'s Pause during a quiet hold is a pause: it stays paused past the quiet rule', async () => {
  const { t, v } = await slowPlayer();
  await toHold(t);
  playButton(t).emit('click', { detail: 1 }); await t.flush();
  await quietAfterHold(t, v, 8);
  assert.equal(v.paused, true, 'nothing plays unasked');
  assert.equal(label(t), 'Play');
});

// ---------- E1 (U16-9): an early seek before thumbnails

const bar = (t) => t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
const seekTo = async (t, to) => { const b = bar(t); b.value = to; b.emit('input'); b.emit('change'); await t.flush(); };
const still = (t) => t.elements.find((e) => e.tag === 'canvas' && /player-still/.test(e.attrs.class ?? ''));
const seekFrame = (t) => t.elements.find((e) => /player-seekframe/.test(e.attrs?.class ?? ''));
// A converted film opened at 0:00 and playing at 0:05, a picture the page can draw, no thumbnails yet (202), the
// element's classes kept (`is-landing` hides it). tests/d16_player.cjs's `drawable`, from the film's start.
async function earlyFilm({ poster = true } = {}) {
  const nas = harness.fakeNas({ others: [] });
  const item = { id: 1, title: 'Sandbox Long MKV', kind: 'video', mtime: 7, has_poster: poster };
  const t = harness.player({ position: 0, info: { mode: 'transcode' }, watchdog: true, mediaEvents: true, nas, item });
  await t.open(); await t.answer();
  const v = t.video();
  Object.assign(v, { videoWidth: 1280, videoHeight: 720, readyState: 4, seeking: false, buffered: range(0, 12), seekable: range(0, 30) });
  t.Element.prototype.getContext = function getContext() { return { drawImage() {}, getImageData: () => ({ data: [1, 2, 3, 255] }) }; };
  const stage = t.elements.find((e) => e.kids?.includes?.(v));
  Object.assign(stage, { clientWidth: 1280, clientHeight: 720 });
  const classes = new Set();
  v.classList = { add: (c) => classes.add(c), remove: (c) => classes.delete(c), toggle() {}, contains: (c) => classes.has(c) };
  t.landing = () => classes.has('is-landing');
  await t.fragLoaded(0, 6); await t.fragLoaded(6, 6);
  await t.plays(5);
  // A browser's load() empties the element (HAVE_NOTHING); the fake's keeps its readyState, which would read the old
  // frame as the new stream's at the spot.
  const load = v.load.bind(v);
  v.load = () => { load(); v.readyState = 0; };
  return { t, v };
}

test('E1. a seek 5 s into a converted film, past what the NAS has written, before thumbnails: the frame on screen is held over the hidden element, never black (before: 0.6–0.8 s of black)', async () => {
  const { t, v } = await earlyFilm();
  await seekTo(t, 1200);
  assert.ok(t.requests.length >= 2 || t.pending().length >= 1, 'a reload at the target');
  assert.equal(t.landing(), true, 'the element hidden until it shows the spot (its first keyframe may be before it)');
  assert.equal(still(t).hidden, false, 'the frame on screen, held at once (before: hidden: black)');
  await t.advance(1200, { answer: false });
  assert.equal(still(t).hidden, false, 'still held past 1 s');
  assert.equal(seekFrame(t).hidden, true, 'no poster over a held frame');
  await t.answer();
  // The new stream places itself (hls.js's start seek): not yet.
  Object.assign(v, { readyState: 1, seeking: true }); v.emit('loadedmetadata'); v.emit('seeking'); await t.flush();
  assert.equal(still(t).hidden, false, 'kept while the new stream places itself');
  assert.equal(t.landing(), true);
  // At the spot: the element shows, and the held frame goes with the landing.
  Object.assign(v, { readyState: 4, seeking: false, currentTime: 0.05 }); v.emit('seeked'); v.emit('loadeddata'); await t.flush();
  assert.equal(t.landing(), false, 'the element shows');
  assert.equal(still(t).hidden, true, 'the held frame gone once the element shows');
});

test('E1. the held frame never outlives the landing: a first frame before the spot shows within the 1.5 s cap, and the held frame goes with it', async () => {
  const { t, v } = await earlyFilm();
  await seekTo(t, 1200);
  await t.answer();
  // Its first frame, a keyframe 0.6 s before the spot (the clock still short of it, not seeking).
  Object.assign(v, { readyState: 2, seeking: false, currentTime: -0.6 }); v.emit('loadeddata'); await t.flush();
  assert.equal(still(t).hidden, false, 'kept: the element is still hidden');
  await t.advance(1600, { answer: false });
  assert.equal(t.landing(), false);
  assert.equal(still(t).hidden, true);
});

test('E1. guard: no frame to draw (the element emptied): the poster after 1 s, as day 16 made it', async () => {
  const { t, v } = await earlyFilm({ poster: true });
  v.readyState = 1;
  await seekTo(t, 1200);
  assert.equal(still(t).hidden, true);
  await t.advance(1200, { answer: false });
  assert.equal(seekFrame(t).hidden, false, 'the poster');
});

// ---------- P1: the family's path (search → Get & play → hand-off): the saved point is the frame on screen

test('P1. hand-off: the points saved through nudged stops and a hold let go for nothing arriving are the frame on screen, never ahead of it', async () => {
  const { t, v } = await slowPlayer({ lower: true });
  const asked = t.requests.length;
  const shown = [];
  await t.slowLink({ kbps: 700, bytes: 300_000, seconds: 40, stickEvery: 4, until: (u) => u.requests.slice(asked).some(low), onTick: () => shown.push([t.now(), 600 + v.currentTime]) });
  const late = (s) => { const before = shown.filter(([at]) => at <= s.at); return before.length ? before.at(-1)[1] : 600; };
  assert.ok(t.saves.length >= 3, `saved while playing: ${t.saves.length}`);
  for (const s of t.saves) assert.ok(s.position <= late(s) + 0.3, `saved ${s.position}, on screen ${late(s)}`);

  const q = await slowPlayer();
  await toHold(q.t);
  await quietAfterHold(q.t, q.v, 12);
  const last = q.t.saves.at(-1);
  assert.ok(last && Math.abs(last.position - (600 + q.v.currentTime)) < 5.3, `the last save ${last?.position} near the frame ${600 + q.v.currentTime}`);
  assert.ok(q.t.saves.every((s) => s.position <= 600 + q.v.currentTime + 0.3), 'nothing saved past the frame');
});
