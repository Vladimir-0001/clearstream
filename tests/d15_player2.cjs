'use strict';
// Day 15, player 2 (docs/IOS-PLAYBACK.md "Day 15: player 2"). The real openPlayer in the shared harness, on the shared
// fake NAS (tests/player_harness.js `fakeNas`), with the element firing its own play/pause events (mediaEvents) and
// hls.js's fragment requests on the virtual clock (t.fragment()).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d15_player2.cjs
// E1  (U15-1, the owner's P0) the NAS has written the whole film (#EXT-X-ENDLIST: no playlist heartbeat) and the link
//     drops: words within 2–3 s of the picture stopping, from the fragment request itself. Its bytes stopped (or it
//     failed): "Nothing is arriving…"; no answer yet: "Your NAS is taking a while…" first (a disk hiccup must not
//     claim the connection is gone), "Nothing is arriving…" once hls.js's request timed out; bytes arriving: neither
// S2  (U15-2) a far seek inside the session while the NAS hangs: "Loading…" at the press, "Your NAS is taking a
//     while…" at 4 s, gone when the seek lands; not for a spot already buffered; a slow link keeps "Loading…", and
//     the 15 s "Still loading this part…" still comes
// H3  (U15-3) WebKit: a Pause pressed during that wait holds when WebKit's engine resumes by itself as the seek lands
//     (or before a reconnect's reload); Pause then Play plays; Chrome (no self-resume) as before
// T4  (U15-4) WebKit: a first seek that doesn't land with its data buffered is nudged at 4 s, then started again at 8 s
//     with "Trying again…" (not the 17.6 s of the day-15 user team's w3/w4/wk3)
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const QUIET = 'Nothing is arriving from your NAS. Waiting for the connection…';
const SLOW_ANSWER = 'Your NAS is taking a while to answer. Still loading…';
const LOADING = 'Loading…';
const STILL_LOADING = 'Still loading this part…';

const playButton = (t) => t.elements.find((e) => e.tag === 'button' && /player-touch-hide/.test(e.attrs.class ?? ''));
const press = async (t) => { playButton(t).emit('click', { detail: 1 }); await t.flush(); };
const label = (t) => playButton(t).getAttribute('aria-label');
const bar = (t) => t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
const seekTo = async (t, to) => { const b = bar(t); b.value = to; b.emit('input'); b.emit('change'); await t.flush(); };
const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
// What the note said at each of `n` looks, `ms` apart.
const notes = async (t, n, ms = 1000) => {
  const seen = [];
  for (let i = 0; i < n; i++) { await t.advance(ms, { answer: false }); seen.push(t.note()); }
  return seen;
};

// A converted film (event HLS, desktop hls.js) playing at 10:10 on the fake NAS, with the stall watchdog, 12 s
// buffered; its last playlist answer `live` (still being written) or not (#EXT-X-ENDLIST).
async function playing({ live = false } = {}) {
  const nas = harness.fakeNas({ others: [] });
  const t = harness.player({ position: 600, info: { mode: 'transcode' }, watchdog: true, mediaEvents: true, nas });
  t.Hls.Events.LEVEL_LOADED = 'hlsLevelLoaded'; // hls.js's playlist answers (the real one has it; the fake leaves it out)
  await t.open(); await t.answer();
  const v = t.video();
  Object.assign(v, { readyState: 4, seeking: false, buffered: range(0, 12), seekable: range(0, 1100) });
  t.client().fire('hlsLevelLoaded', { details: { live, edge: live ? 20 : 1100, fragments: [] } });
  await t.fragLoaded(0, 6); await t.fragLoaded(6, 6);
  await t.plays(10);
  return { t, v };
}

// ---------- E1 (U15-1): an ended playlist, the link drops

// The next fragment (12–18) is on its way as the link drops; the picture plays out to 12 and waits. `opts`: how that
// request goes (t.fragment's options). Returns what the note said each second after the stop.
async function dropped(opts, { looks = 4, live = false } = {}) {
  const { t, v } = await playing({ live });
  const frag = t.fragment({ start: 12, duration: 6, ...opts });
  await t.advance(1500, { answer: false }); // the film plays on from its buffer meanwhile
  v.currentTime = 11.5; v.emit('timeupdate');
  await t.advance(500, { answer: false });
  await t.waits(12);
  const seen = await notes(t, looks);
  return { t, v, frag, seen };
}

test('E1. ended playlist, the answer\'s bytes stop (a dropped link): "Nothing is arriving…" within 3 s (before: nothing until 15 s)', async () => {
  // Headers at 100 ms, then 100 kB at 800 kbit/s (1 s), then nothing more.
  const { seen } = await dropped({ headersMs: 100, kbps: 800, stallAt: 100_000 });
  assert.ok(seen.slice(0, 3).includes(QUIET), `within 3 s of the stop: ${JSON.stringify(seen)}`);
  assert.ok(!seen.includes(SLOW_ANSWER), 'the NAS had answered: not "taking a while"');
});

// Day 16, player 2 (U16-6): the timeout says nothing of the link either; the NAS's /healthz answering (the fake NAS's)
// keeps the NAS's words (before day 16: "Nothing is arriving…", the frozen-NAS run `b1`'s wrong claim).
test('E1. ended playlist, no answer at all: "taking a while" within 3 s, and still once hls.js\'s request times out (its probe answers)', async () => {
  const { t, seen, frag } = await dropped({ headersMs: 60_000 });
  assert.ok(seen.slice(0, 3).includes(SLOW_ANSWER), `within 3 s, the NAS's words first: ${JSON.stringify(seen)}`);
  assert.ok(!seen.slice(0, 3).includes(QUIET), 'no claim about the link while one request is just slow');
  const later = await notes(t, 6);
  assert.equal(frag.timeouts, 1, 'hls.js 1.6\'s 10 s first-byte timeout (then its retry)');
  assert.ok(later.every((n) => n === SLOW_ANSWER), `after the request timed out: ${JSON.stringify(later)}`);
});

test('E1. guard: ended playlist, a disk hiccup (headers 4 s late): never "Nothing is arriving…"; the words go when it lands', async () => {
  const { t, v, seen, frag } = await dropped({ headersMs: 4_000, kbps: 80_000 });
  assert.ok(!seen.includes(QUIET), `the connection is fine: ${JSON.stringify(seen)}`);
  assert.equal(frag.state, 'loaded');
  v.buffered = range(0, 18); await t.plays(12.1);
  assert.equal(t.note(), '', 'gone once the film moves');
});

test('E1. guard: ended playlist, a slow link (bytes keep arriving): no "nothing arriving" or "taking a while" words', async () => {
  const { seen } = await dropped({ headersMs: 100, kbps: 150, bytes: 1_500_000 }, { looks: 6 });
  assert.ok(!seen.includes(QUIET) && !seen.includes(SLOW_ANSWER), JSON.stringify(seen));
});

test('E1. guard: a live playlist keeps day 14\'s heartbeat rule (words within 3 s; day 16: its probe answers, so the NAS\'s)', async () => {
  const { seen } = await dropped({ headersMs: 60_000 }, { live: true });
  assert.ok(seen.slice(0, 3).includes(SLOW_ANSWER), JSON.stringify(seen));
});

// ---------- S2 (U15-2): a far seek inside the session while the NAS hangs

// From 10:10 (10 s into the load), the bar to 10:10 + `local` s: inside the session's seekable range, not buffered,
// so the element seeks there and hls.js asks for that fragment (`opts`).
async function seekInside({ local = 848, opts = { headersMs: 120_000 } } = {}) {
  const { t, v } = await playing();
  await seekTo(t, 600 + local);
  assert.equal(t.requests.length, 1, 'no new session: the element seeks in this one');
  assert.equal(v.currentTime, local);
  v.seeking = true; v.readyState = 1; v.emit('seeking'); v.emit('waiting'); await t.flush();
  const frag = t.fragment({ start: local - (local % 2), duration: 2, ...opts });
  return { t, v, frag };
}
// The seek lands: its fragment is in, and the element fires `seeked`, then `playing` if it isn't paused (WebKit's
// engine, which was playing toward the seek, fires them together: the sandbox's `b2`).
const lands = async (t, v) => {
  Object.assign(v, { seeking: false, readyState: 4, buffered: range(846, 852) });
  v.emit('seeked');
  if (!v.paused) v.emit('playing');
  await t.flush();
};
// WebKit (pl15b `b2`): 14 ms after a pause made while the element seeks, its own `play` (no play() call), and the
// element plays on toward the seek; a pause() made while it still seeks is undone the same way.
const webkitSeeking = (t, v) => {
  const pause = v.pause.bind(v);
  v.pause = function webkitPause() {
    pause();
    if (v.seeking) setImmediate(() => { if (v.seeking && v.paused) { v.paused = false; v.emit('play'); v.emit('waiting'); } });
  };
  // A new load (the player's pause, then load()) resets the element: no seek left to undo anything.
  const load = v.load.bind(v);
  v.load = function webkitLoad() { Object.assign(v, { seeking: false, paused: true }); load(); };
};

test('S2. a far seek inside the session, the NAS hung: "Loading…" at once, "taking a while" at 4 s (before: nothing until 15 s)', async () => {
  const { t, v } = await seekInside();
  assert.equal(t.note(), LOADING, 'at the press');
  const seen = await notes(t, 6);
  assert.deepEqual(seen.slice(0, 3), [LOADING, LOADING, LOADING]);
  assert.ok(seen.slice(3, 5).includes(SLOW_ANSWER), `at 4–5 s: ${JSON.stringify(seen)}`);
  await lands(t, v);
  assert.equal(t.note(), '', 'gone when the seek lands');
});

test('S2. the request then times out (hls.js 10 s): the NAS\'s words stay (day 16: its probe answers); the 15 s words don\'t replace it', async () => {
  const { t } = await seekInside();
  const seen = await notes(t, 16);
  assert.ok(seen.slice(9, 12).every((n) => n === SLOW_ANSWER), JSON.stringify(seen));
  assert.ok(!seen.includes(STILL_LOADING), JSON.stringify(seen));
});

test('S2. guard: a seek to a buffered spot lands at once: no words', async () => {
  const { t, v } = await playing();
  await seekTo(t, 600 + 11);
  assert.equal(v.currentTime, 11);
  assert.equal(t.note(), '');
});

test('S2. guard: a slow link (bytes arriving) keeps "Loading…", then "Still loading this part…" at 15 s as before', async () => {
  const { t } = await seekInside({ opts: { headersMs: 100, kbps: 40, bytes: 1_500_000 } });
  const seen = await notes(t, 16);
  assert.ok(!seen.includes(SLOW_ANSWER) && !seen.includes(QUIET), JSON.stringify(seen));
  assert.equal(seen[3], LOADING);
  assert.ok(seen.slice(14).includes(STILL_LOADING), JSON.stringify(seen));
});

test('S2. guard: a paused far seek inside the session says "Loading…" too, gone at its frame', async () => {
  const { t, v } = await playing();
  await press(t); await t.flush();
  assert.equal(v.paused, true);
  await seekTo(t, 600 + 500);
  v.seeking = true; v.readyState = 1; v.emit('seeking'); await t.flush();
  assert.equal(t.note(), LOADING);
  await lands(t, v);
  assert.equal(t.note(), '');
  assert.equal(v.paused, true, 'and it stays paused');
});

// ---------- H3 (U15-3): WebKit's own resume after an in-session seek wait

test('H3. WebKit: Pause during the seek\'s wait, which WebKit undoes: the buttons say Play, and it is paused when the seek lands (before: played)', async () => {
  const { t, v } = await seekInside();
  webkitSeeking(t, v);
  await t.advance(5000, { answer: false });
  assert.equal(label(t), 'Pause');
  await press(t); // the viewer's Pause, while the element seeks
  assert.equal(v.paused, false, 'WebKit undid it (its own `play`)');
  assert.equal(label(t), 'Play', 'the viewer paused: the buttons say so (before: "Pause")');
  await t.advance(20_000, { answer: false });
  await lands(t, v);
  await t.advance(3000, { answer: false });
  assert.equal(v.paused, true, 'before: it played on when the NAS came back');
  assert.equal(label(t), 'Play');
  await press(t); // the viewer's Play
  assert.equal(v.paused, false, 'Play plays');
});

test('H3. WebKit: the same Pause, then a reconnect during the wait: the reload stays paused (before: played)', async () => {
  const { t, v } = await seekInside();
  webkitSeeking(t, v);
  await t.advance(5000, { answer: false });
  await press(t);
  assert.equal(v.paused, false, 'WebKit undid it');
  t.client().raise({ type: 'networkError', details: 'levelLoadTimeOut', fatal: true }); // hls.js gives up: a reconnect
  await t.advance(3000);
  assert.equal(t.requests.length, 2, 'the reconnect\'s new session');
  Object.assign(v, { readyState: 4, seeking: false, buffered: range(0, 6) });
  await t.fragLoaded(0, 2); await t.fragLoaded(2, 2);
  await t.advance(11_000);
  assert.equal(v.paused, true, 'before: the refill wait played it');
  assert.equal(label(t), 'Play');
});

test('H3. guard: WebKit, Pause then Play during the wait: it plays when the seek lands', async () => {
  const { t, v } = await seekInside();
  webkitSeeking(t, v);
  await t.advance(5000, { answer: false });
  await press(t);
  assert.equal(label(t), 'Play');
  await press(t); // the viewer's Play
  assert.equal(label(t), 'Pause');
  await lands(t, v);
  await t.advance(3000, { answer: false });
  assert.equal(v.paused, false);
});

test('H3. guard: a play long after the seek landed (not WebKit\'s resume) is left alone', async () => {
  const { t, v } = await seekInside();
  webkitSeeking(t, v);
  await t.advance(5000, { answer: false });
  await press(t);
  await lands(t, v);
  await t.advance(10_000, { answer: false });
  assert.equal(v.paused, true);
  v.paused = false; v.emit('play'); await t.flush(); // e.g. iPhone fullscreen controls' own Play
  assert.equal(v.paused, false);
});

test('H3. guard: Chrome (no resume by itself): Pause during the wait holds, as before', async () => {
  const { t, v } = await seekInside();
  await t.advance(5000, { answer: false });
  await press(t);
  assert.equal(v.paused, true);
  await lands(t, v);
  await t.advance(3000, { answer: false });
  assert.equal(v.paused, true);
  await press(t);
  assert.equal(v.paused, false);
});

// ---------- T4 (U15-4): WebKit's first seek that doesn't land with its data buffered

// A watch link opens paused at 8:20.24 (the NAS's session from 8:20.19): hls.js has its first fragments in and has
// seeked the element to 0.051, where it sits seeking (readyState 1) with 0–30 s buffered, as WebKit did in the
// sandbox (pl15b `bs8`). `pressed`: the viewer pressed Play during that seek (bs8), or not yet.
async function stuckStart({ pressed = true, buffered = range(0, 30) } = {}) {
  const nas = harness.fakeNas({ others: [] });
  const t = harness.player({ position: 500.24, info: { mode: 'transcode' }, watchdog: true, mediaEvents: true, nas });
  await t.open({ paused: true }); await t.answer();
  const v = t.video();
  Object.assign(v, { readyState: 1, seeking: true, currentTime: 0.051, buffered });
  v.emit('loadedmetadata'); v.emit('seeking'); await t.flush();
  if (pressed) { await press(t); assert.equal(v.paused, false, 'Play pressed: playing as far as the viewer knows'); }
  return { t, v };
}

test('T4. a first seek stuck with its data buffered: seeked again at 4 s, then started again at 8 s with "Trying again…" (before: 15 s+)', async () => {
  const { t, v } = await stuckStart();
  await t.advance(3500, { answer: false });
  assert.equal(v.currentTime, 0.051, 'nothing before 4 s');
  await t.advance(1500, { answer: false });
  assert.ok(Math.abs(v.currentTime - 0.151) < 1e-9, `the nudge: the same spot again (${v.currentTime})`);
  assert.equal(t.requests.length, 1);
  await t.advance(4000, { answer: false });
  assert.equal(t.requests.length, 2, 'by 9 s, this spot loads again (before: the start\'s 15 s quiet rule)');
  assert.equal(t.start(t.requests[1]), 500.24, 'the same spot');
  assert.equal(t.note(), 'Trying again…');
  await t.answer();
  Object.assign(v, { readyState: 4, seeking: false });
  await t.plays(0.05);
  assert.equal(v.paused, false, 'it plays: the viewer pressed Play');
});

test('T4. the nudge lands: no second session', async () => {
  const { t, v } = await stuckStart();
  await t.advance(5000, { answer: false });
  Object.assign(v, { readyState: 4, seeking: false }); v.emit('seeked'); await t.plays(0.2);
  for (let s = 1; s <= 10; s++) { v.currentTime = 0.2 + s; v.emit('timeupdate'); await t.advance(1000, { answer: false }); }
  assert.equal(t.requests.length, 1);
});

test('T4. guard: a watch link not yet pressed, stuck the same way: its load again stays paused (nothing plays unasked)', async () => {
  const { t, v } = await stuckStart({ pressed: false });
  await t.advance(9000, { answer: false });
  assert.equal(t.requests.length, 2);
  await t.answer();
  Object.assign(v, { readyState: 4, seeking: false, buffered: range(0, 6) }); v.emit('canplay');
  await t.advance(3000);
  assert.equal(v.paused, true);
});

test('T4. guard: a seek with nothing buffered at its target (still loading) is not nudged', async () => {
  const { t, v } = await stuckStart({ buffered: range(0, 0.04) });
  await t.advance(9000, { answer: false });
  assert.equal(v.currentTime, 0.051);
  assert.equal(t.requests.length, 1);
});
