'use strict';
// Bugfinder #252 (docs/STREAMING.md "December 27: the clock decides a start"). An iPhone over the internet,
// on a 4.5 Mbit/s line, an 18 Mbit/s 4K film: `playing` came at 1.5 s, the first part was in fast, and the clock stood
// at 3.62 s (the Phone team's shots: the loading placeholder and a fixed remaining time from +1.8 s to +15 s) with no
// picture for 15-58 s. The start's step down (startStep) only ran before the first frame with nothing buffered, so it
// never ran. Now the clock decides (rule C, the greedy feed only): `playing` said and the clock still for
// START_STILL_MS summed over the start's first START_EARLY_MS steps Auto down once on a link measured slow, and the
// start diagnostic's start_playing_ms is the clock's first move.
// These run app.js's real openPlayer on the greedy iPhone path (tests/player_harness.js greedyApp + greedyLink).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d252_clock_start.cjs
// C1  4.5 Mbit/s, the owner's real part sizes, the first part fast: Auto asks for the lower quality while the first part
//     still plays (plan A: the next parts measured slow), before the clock stands
// C2  40 Mbit/s, the same parts: never a lower quality
// C3  `playing` at 1.5 s and the clock still (the real case): steps down; start_playing_ms is the clock's move
// C4  the viewer pauses early in the start, before the link is measured: never a step down, never starts by itself
// C5  the clock starts at 3.62 s and stays there (`playing` said, no picture): steps down from 3.62 s
// #1105 review round 1:
// C6  a fast line, `playing` said, the picture frozen (the clock still), the person closes the player at 10 s: the start report goes out then (keepalive)
// C7  the same, and the page goes away (pagehide): the start report goes out then (keepalive)
// C8  a line at 1.05x the film's need, the first part fast, the buffer growing: plan A never steps down
// C9  a 40 Mbit/s line, a Wi-Fi hiccup (one part at 8 Mbit/s) with three parts buffered (a guard: it passed before r1 too): plan A never steps down
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const low = (r) => /[?&]quality=low(&|$)/.test(r.path);
const FILM = { duration: 7200, rates: { auto: null, low: 1170000 }, audio: [{ codec: 'aac', channels: 2, default: true }] };
const FIRST = 50; // the resume spot 300 s: part 50
// The owner's film's first eight parts on the wire (MB, 6 s each: 18 Mbit/s on average), then the same again.
const SIZES = [6.8, 15.9, 9.5, 7.3, 8.6, 11.3, 12.2, 14.0].map((mb) => Math.round(mb * 1e6));
const size = (i) => SIZES[(i - FIRST) % SIZES.length];
const LOW_PART = 877_000;
const firstFast = (kbps) => (i) => (i === FIRST ? 40000 : kbps); // the first part from a warm cache, then the line

const startsAt = (t, v, spot) => {
  let seen = t.feed;
  return (u) => { if (u.feed !== seen) { seen = u.feed; if (v.currentTime < 1) v.currentTime = spot; } };
};
function reports(t) {
  const posted = [], api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (url.endsWith('/diagnostic')) posted.push({ at: t.now(), keepalive: !!opts.keepalive, ...opts.json });
    return api(url, opts);
  };
  return posted;
}
const playButton = (t) => t.elements.find((e) => e.tag === 'button' && /player-touch-hide/.test(e.attrs.class ?? '')
  && /^(Play|Pause)$/.test(e.getAttribute('aria-label') ?? ''));

// The start diagnostic is sent by the 6 s sound check (audioCheck), which the harness skips by default: kept here.
const KEEP_AUDIO_CHECK = harness.IGNORED.filter((n) => n !== 'audioCheck');
async function start(before) {
  const { t, v } = await harness.greedyApp({ position: 300, played: false, info: { ...FILM }, ignore: KEEP_AUDIO_CHECK, before });
  return { t, v, asked: t.requests.length, began: t.now(), posted: reports(t) };
}
const lowAt = (s) => {
  let at = null;
  return (u) => { if (at === null && u.requests.slice(s.asked).some(low)) at = (u.now() - s.began) / 1000; return at; };
};

test('C1 4.5 Mbit/s with the real part sizes and a fast first part: Auto steps down before the clock stands, once', async () => {
  const s = await start(), place = startsAt(s.t, s.v, 300), seen = lowAt(s);
  let clock = null, still = null; // when the clock last moved before the step
  const run = await harness.greedyLink(s.t, { kbps: firstFast(4500), bytes: size, lowBytes: LOW_PART, seconds: 60, step: 50,
    onTick: (u) => {
      place(u);
      if (seen(u) !== null) return;
      if (s.v.currentTime !== clock) { clock = s.v.currentTime; still = (u.now() - s.began) / 1000; }
    } });
  const at = seen(s.t), asks = s.t.requests.slice(s.asked).filter(low);
  assert.ok(at !== null, `asked for the lower quality: ${s.t.requests.slice(s.asked).map((r) => r.path)}`);
  // Plan A: the fast first part plays out at ~7.5 s; the next parts are measured slow while it plays, so the step comes
  // first, with the clock still running (rule C alone asked ~5 s after it stood, ~12 s; the base never asked).
  assert.ok(at <= 7.5 && still >= at - 0.1, `while the clock still ran: it last moved at ${still} s, asked at ${at} s`);
  assert.equal(new Set(asks.map((r) => r.path.split('?')[0])).size, 1, `one step down a start: ${asks.map((r) => r.path)}`);
  assert.ok(run.played >= 40, `it plays on after the step: ${run.played} s of film in 60 s`);
});

test('C2 40 Mbit/s, the same parts: the film\'s own quality throughout', async () => {
  const s = await start(), place = startsAt(s.t, s.v, 300);
  const run = await harness.greedyLink(s.t, { kbps: 40000, bytes: size, lowBytes: LOW_PART, seconds: 60, step: 50, onTick: place });
  assert.ok(!s.t.requests.slice(s.asked).some(low), `no lower quality: ${s.t.requests.slice(s.asked).map((r) => r.path)}`);
  assert.ok(run.played >= 50, `plays: ${run.played} s`);
});

test('C3 `playing` at 1.5 s and the clock still (the real case): steps down; the start time is the clock\'s move', async () => {
  const s = await start(), place = startsAt(s.t, s.v, 300), seen = lowAt(s);
  let said = false;
  // WebKit's first frame waits for the second part (holdFirst 2), but the element says `playing` at 1.5 s.
  const run = await harness.greedyLink(s.t, { kbps: firstFast(4500), bytes: size, lowBytes: LOW_PART, seconds: 60, step: 50,
    holdFirst: 2, onTick: (u) => {
      place(u); seen(u);
      if (!said && u.now() - s.began >= 1500) { said = true; s.v.readyState = 4; s.v.emit('playing'); }
    } });
  const at = seen(s.t);
  assert.ok(at !== null && at <= 7, `stepped down from the still clock: ${at} s`);
  assert.ok(run.played >= 40, `plays: ${run.played} s`);
  const starts = s.posted.filter((r) => r.event === 'start');
  assert.ok(starts.length >= 1, `a start report: ${JSON.stringify(s.posted.map((r) => r.event))}`);
  const last = starts.at(-1);
  assert.match(last.reason, / e\d/, `the event's own time kept apart: ${last.reason}`);
  assert.ok(last.start_playing_ms > 1500, `start_playing_ms is the clock's move, not the 1.5 s \`playing\`: ${last.start_playing_ms}`);
});

test('C4 the viewer pauses early in the start: never a step down, never starts by itself', async () => {
  const s = await start(), place = startsAt(s.t, s.v, 300);
  let pressed = null;
  const run = await harness.greedyLink(s.t, { kbps: firstFast(4500), bytes: size, lowBytes: LOW_PART, seconds: 60, step: 50,
    onTick: (u) => {
      place(u);
      // The viewer's Pause 3 s in, while the first part plays and before plan A has measured the next parts (~5 s).
      if (pressed === null && u.now() - s.began >= 3000 && !s.v.paused) { pressed = u.now(); playButton(u).emit('click', { detail: 1 }); }
    } });
  assert.ok(pressed !== null, 'the viewer paused');
  assert.ok(!s.t.requests.slice(s.asked).some(low), `no step down for a viewer's pause: ${s.t.requests.slice(s.asked).map((r) => r.path)}`);
  assert.equal(s.v.paused, true, 'it never starts by itself');
  assert.ok(run.played < 10, `nothing played after the pause: ${run.played} s`);
});

test('C5 the clock starts at 3.62 s and stays there (`playing` said, no picture): steps down from 3.62 s, once', async () => {
  const { t, v } = await harness.greedyApp({ position: 3.62, played: false, info: { ...FILM }, ignore: KEEP_AUDIO_CHECK });
  const s = { t, v, asked: t.requests.length, began: t.now(), posted: reports(t) };
  const place = startsAt(t, v, 3.62), seen = lowAt(s);
  let said = false, clockAtStep = null;
  // The owner's spot: part 0 in fast, WebKit's first frame waits for more parts (holdFirst 3), `playing` at 1.5 s.
  const run = await harness.greedyLink(t, { kbps: (i) => (i === 0 ? 40000 : 4500), bytes: (i) => SIZES[i % SIZES.length],
    lowBytes: LOW_PART, seconds: 60, step: 50, holdFirst: 3, onTick: (u) => {
      place(u);
      if (!said && u.now() - s.began >= 1500) { said = true; v.readyState = 4; v.emit('playing'); }
      if (clockAtStep === null && seen(u) !== null) clockAtStep = v.currentTime;
    } });
  const at = seen(t), asks = t.requests.slice(s.asked).filter(low);
  assert.ok(at !== null && at <= 7.5, `stepped down from the clock standing at 3.62 s: ${at} s (the phone: no picture for 15-58 s)`);
  assert.ok(Math.abs(clockAtStep - 3.62) < 0.01, `the clock had not moved: ${clockAtStep}`);
  assert.equal(new Set(asks.map((r) => r.path.split('?')[0])).size, 1, `one step down a start: ${asks.map((r) => r.path)}`);
  assert.ok(run.played >= 30, `it plays at the lower quality: ${run.played} s of film in 60 s`);
  const starts = s.posted.filter((r) => r.event === 'start');
  assert.ok(starts.every((r) => r.start_playing_ms > 1500), `no start report says the 1.5 s \`playing\`: ${starts.map((r) => r.start_playing_ms)}`);
});

// C6/C7: a fast line (rule C has nothing to step down from), WebKit says `playing` at 1.5 s, the picture never comes
// (holdFirst 99), and the person gives up 10 s in. The start report waited for the clock (60 s) and nothing sent it.
async function givesUp(leave) {
  const win = new Map();
  const s = await start((u) => { u.ctx.window.addEventListener = (name, fn) => win.set(name, [...(win.get(name) || []), fn]); });
  const place = startsAt(s.t, s.v, 300);
  let said = false, left = null;
  await harness.greedyLink(s.t, { kbps: 40000, bytes: size, lowBytes: LOW_PART, seconds: 14, step: 50, holdFirst: 99,
    onTick: (u) => {
      place(u);
      if (!said && u.now() - s.began >= 1500) { said = true; s.v.readyState = 4; s.v.emit('playing'); }
      if (left === null && u.now() - s.began >= 10000) { left = u.now(); leave(s, win); }
    } });
  return { s, left };
}
for (const [name, leave] of [
  ['C6 the person closes the player', (s) => s.t.ctx.state.player.destroy()],
  ['C7 the page goes away (pagehide)', (s, win) => { for (const fn of win.get('pagehide') || []) fn({ persisted: false }); }],
]) {
  test(`${name} before the clock moved: the start report goes out then`, async () => {
    const { s, left } = await givesUp(leave);
    assert.ok(left !== null, 'the person left');
    const starts = s.posted.filter((r) => r.event === 'start');
    assert.equal(starts.length, 1, `one start report: ${JSON.stringify(s.posted.map((r) => r.event))}`);
    assert.ok(starts[0].at >= left && starts[0].at - left < 1000, `sent as the person left: ${starts[0].at - left} ms after`);
    assert.equal(starts[0].keepalive, true, 'it outlives the page');
    assert.equal(starts[0].start_playing_ms ?? null, null, `the clock never moved: ${starts[0].start_playing_ms}`);
  });
}

test('C8 a line at 1.05x the film\'s need, the buffer growing: plan A keeps the film\'s own quality', async () => {
  const s = await start(), place = startsAt(s.t, s.v, 300);
  // 10 MB parts (13.3 Mbit/s over 6 s) on a 14 Mbit/s line; the first part small and quick (under RATE_MIN_WIRE_MS, so
  // unmeasured): the link reads 1.05x from part 2 while the buffer grows. Before r1 plan A stepped down at ~302.5 s.
  const PART = 10_000_000;
  const run = await harness.greedyLink(s.t, { kbps: firstFast(14000), bytes: (i) => (i === FIRST ? 1_000_000 : PART), lowBytes: LOW_PART, seconds: 45, step: 50,
    onTick: place });
  assert.ok(!s.t.requests.slice(s.asked).some(low), `no lower quality: ${s.t.requests.slice(s.asked).map((r) => r.path)}`);
  assert.ok(run.played >= 38, `plays: ${run.played} s`);
});

test('C9 a 40 Mbit/s line, a hiccup (one part at 8 Mbit/s) with three parts buffered: plan A keeps the film\'s own quality', async () => {
  const s = await start(), place = startsAt(s.t, s.v, 300);
  const run = await harness.greedyLink(s.t, { kbps: (i) => (i === FIRST + 3 ? 8000 : 40000), bytes: size, lowBytes: LOW_PART,
    seconds: 45, step: 50, onTick: place });
  assert.ok(!s.t.requests.slice(s.asked).some(low), `no lower quality: ${s.t.requests.slice(s.asked).map((r) => r.path)}`);
  assert.ok(run.played >= 35, `plays: ${run.played} s`);
});
