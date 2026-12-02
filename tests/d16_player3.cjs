'use strict';
// Day 16, player 3 (docs/IOS-PLAYBACK.md "Day 16: player 3"). The real openPlayer in the shared harness (tests/
// player_harness.js), on the virtual clock, with hls.js's fragment requests (t.fragment()), an element whose
// play()/pause() fire their events as a browser's do (mediaEvents), and a link model whose paused element stands still
// (t.slowLink()).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d16_player3.cjs
// B1  (streaming team's finding B, P0) the held stop after a seek: the seek's refill wait left its fragment look behind,
//     and every fragment that landed during a later held stop let it go (the load's fragment count was already 2):
//     sandbox r1 at 350 kbit/s, 13 stops in 101 s, the words stuck at "0 s ready". Now the hold waits for its own goal;
//     the refill wait still plays at its second fragment; the hand-off point during the hold is the frame on screen
// A2  (finding A) stops of ~1.5 s at every fragment (700 kbit/s against a 1.1 Mbit/s film) count from their `waiting`:
//     Auto steps down, also with Chrome's holes and frozen stops (every 4th stop ended by the watchdog's nudge); with no
//     lower quality they arm the hold; a decoder's hiccup with data buffered counts nothing
// R1  (item 3) playback-info `rates`: the reason names this film's lower quality's figure, a small one steps down where
//     the fixed 1.17 Mbit/s said it wouldn't help, one as heavy as the film's own never steps down; an older NAS: as before
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const low = (r) => /[?&]quality=low(&|$)/.test(r.path);
const HOLD = /Building up (\d+) s so it stops less often: (\d+) s ready\./;
const playButton = (t) => t.elements.find((e) => e.tag === 'button' && /player-touch-hide/.test(e.attrs.class ?? ''));
const label = (t) => playButton(t).getAttribute('aria-label');
const fmt = (xs) => xs.map((s) => s.toFixed(1)).join(', ');

// A converted film (event HLS, desktop hls.js) at 10:00 with the stall watchdog, playing (tests/d16_player.cjs's).
// `convertible: false`: no lower quality, so nothing ends the stops but the hold. The saves are kept (`t.saves`).
async function slowPlayer(info = {}) {
  const t = harness.player({ watchdog: true, mediaEvents: true, position: 600, info: { mode: 'transcode', ...info }, limit: 7200,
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
  return t;
}

// The sandbox's event order (r1: `seek:60`, then the cap): a far seek while playing reloads with the refill wait
// (refillThenPlay: paused until two fragments of this load are in), and the new stream then comes over the slow link.
async function seekedSlow(info = {}, to = 660) {
  const t = await slowPlayer(info);
  await t.plays(5);
  const bar = t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
  bar.value = to; bar.emit('input'); bar.emit('change'); await t.flush();
  await t.answer();
  const v = t.video();
  Object.assign(v, { readyState: 1, seeking: false, currentTime: 0, buffered: { length: 0 } });
  assert.equal(v.paused, true, 'the seek\'s refill wait (refillThenPlay)');
  return t;
}

// ---------- B1 (finding B): the held stop after a seek

test('B1. after a seek, 350 kbit/s against a 1.1 Mbit/s film: the held stops build their stretch (before: let go at each fragment, "0 s ready", a stop every ~2 s)', async () => {
  const t = await seekedSlow({ convertible: false });
  const seen = [];
  const run = await t.slowLink({ kbps: 350, bytes: 275_000, seconds: 150, onTick: (u) => { if (HOLD.test(u.note())) seen.push(+HOLD.exec(u.note())[2]); } });
  const ready = [...new Set(seen)];
  assert.ok(ready.some((n) => n >= 4), `the count of what is ready rises while held: ${ready.join(' → ')}`);
  const held = run.stops.filter((s) => s >= 10);
  assert.ok(held.length >= 2, `long held stops: ${fmt(run.stops)}`);
  assert.ok(run.stops.length <= 8, `few stops in 150 s (before: ~20): ${fmt(run.stops)}`);
  const stretches = run.plays.filter((s) => s >= 8);
  assert.ok(stretches.length >= 2, `it plays on for 8 s or more after each hold: ${fmt(run.plays)}`);
});

test('B1. the held stop after a seek says what is ready as it rises, with the buttons on "Pause", and lets go only at its goal or its 30 s', async () => {
  const t = await seekedSlow({ convertible: false });
  const seen = [];
  await t.slowLink({ kbps: 350, bytes: 275_000, seconds: 70, onTick: (u) => {
    const m = HOLD.exec(u.note());
    if (m) seen.push({ goal: +m[1], ready: +m[2], label: label(u), paused: u.video().paused, at: u.now(), ahead: u.video().buffered.end(0) - u.video().currentTime });
  } });
  assert.ok(seen.length > 0, 'held');
  assert.ok(seen.every((s) => s.label === 'Pause' && s.paused), 'held paused, the buttons on "Pause"');
  const first = seen.filter((s) => s.at - seen[0].at <= 30_500);
  assert.ok(first.at(-1).at - first[0].at >= 15_000, `the first hold lasted ${(first.at(-1).at - first[0].at) / 1000} s (before: ~5 s, to the next fragment)`);
  assert.ok(first.every((s) => s.ahead < s.goal + 0.01), 'never let go before its goal unless 30 s passed');
  assert.ok(first.at(-1).ready > first[0].ready, `the count rose: ${[...new Set(first.map((s) => s.ready))].join(' → ')}`);
});

test('B1. guard: the seek\'s own refill wait still plays at its second fragment (day 13), and a later fragment answers for nothing', async () => {
  const t = await seekedSlow({ convertible: false });
  const v = t.video();
  const f1 = t.fragment({ start: 0, duration: 2, bytes: 100_000, kbps: 4000, headersMs: 100 });
  await t.advance(500, { answer: false });
  assert.equal(f1.state, 'loaded');
  v.buffered = { length: 1, start: () => 0, end: () => 2 };
  assert.equal(v.paused, true, 'one fragment is not enough');
  t.fragment({ start: 2, duration: 2, bytes: 100_000, kbps: 4000, headersMs: 100 });
  await t.advance(500, { answer: false });
  assert.equal(v.paused, false, 'the refill wait played at its second fragment');
  // The viewer's Pause, then more fragments: nothing plays unasked (the spent look answers for nothing).
  playButton(t).emit('click', { detail: 1 }); await t.flush();
  assert.equal(v.paused, true);
  t.fragment({ start: 4, duration: 2, bytes: 100_000, kbps: 4000, headersMs: 100 });
  await t.advance(3000, { answer: false });
  assert.equal(v.paused, true, 'still paused');
});

test('B1. hand-off: after a seek, the point saved during a held stop is the frame on screen (the next screen resumes there)', async () => {
  const t = await seekedSlow({ convertible: false });
  await t.slowLink({ kbps: 350, bytes: 275_000, seconds: 90, until: (u) => HOLD.test(u.note()) });
  assert.match(t.note(), HOLD);
  const v = t.video(), shown = 660 + v.currentTime;
  await t.advance(5000, { answer: false });
  const held = t.saves.filter((s) => s.position >= 650);
  assert.ok(held.length, 'saved since the seek');
  assert.ok(Math.abs(held.at(-1).position - shown) < 0.3, `saved ${held.at(-1).position}, on screen ${shown}`);
  assert.ok(held.every((s) => s.position <= shown + 0.3), 'nothing saved past the frame');
});

// ---------- A2 (finding A): short stops on a link measured slow count

test('A2. 700 kbit/s against a 1.1 Mbit/s film: stops of ~1.5 s at every fragment count, and Auto steps down within a minute (before: never, stopped ~43 % of the time)', async () => {
  const t = await slowPlayer();
  const asked = t.requests.length;
  const run = await t.slowLink({ kbps: 700, bytes: 275_000, seconds: 150, until: (u) => u.requests.slice(asked).some(low) });
  assert.ok(t.requests.slice(asked).some(low), `a step down (stops: ${fmt(run.stops)})`);
  assert.ok(run.stops.slice(1).every((s) => s < 2), `short stops only: ${fmt(run.stops)}`);
  assert.ok(run.seconds <= 60, `within a minute: ${run.seconds} s`);
});

test('A2. Chrome\'s holes (sandbox a700: every 4th fragment lands 0.04 s past the last, and the watchdog jumps it): those stops count to their fragment, and Auto steps down', async () => {
  const t = await slowPlayer();
  const asked = t.requests.length;
  const run = await t.slowLink({ kbps: 700, bytes: 300_000, seconds: 150, holeEvery: 4, until: (u) => u.requests.slice(asked).some(low) });
  assert.ok(t.requests.slice(asked).some(low), `a step down (stops: ${fmt(run.stops)})`);
  assert.ok(run.stops.some((s) => s > 3), `the hole stops are in the run: ${fmt(run.stops)}`);
  assert.ok(run.seconds <= 75, `within 75 s: ${run.seconds} s`);
});

test('A2. Chrome frozen with the data in (sandbox a700: every 4th stop, until the watchdog\'s nudge ~2 s later): those stops count to their fragment, and Auto steps down', async () => {
  const t = await slowPlayer();
  const asked = t.requests.length;
  const run = await t.slowLink({ kbps: 700, bytes: 300_000, seconds: 150, stickEvery: 4, until: (u) => u.requests.slice(asked).some(low) });
  assert.ok(t.requests.slice(asked).some(low), `a step down (stops: ${fmt(run.stops)})`);
  assert.ok(run.stops.some((s) => s > 3), `the frozen stops are in the run: ${fmt(run.stops)}`);
  assert.ok(run.seconds <= 75, `within 75 s: ${run.seconds} s`);
});

test('A2. 700 kbit/s with no lower quality to step to: the short stops arm the held stop (before: 40 stops of 1.5 s in 150 s, never held)', async () => {
  const t = await seekedSlow({ convertible: false });
  const run = await t.slowLink({ kbps: 700, bytes: 275_000, seconds: 150 });
  assert.ok(run.notes.some((n) => HOLD.test(n.note)), 'held');
  assert.ok(run.stops.length <= 14, `fewer stops: ${fmt(run.stops)}`);
  assert.ok(run.plays.filter((s) => s >= 8).length >= 3, `stretches of 8 s or more: ${fmt(run.plays)}`);
});

test('A2. guard: a short stop with data buffered at the playhead counts nothing, and one on a link that keeps up neither', async () => {
  const t = await slowPlayer();
  const asked = t.requests.length;
  const v = t.video();
  // A decoder's hiccup: `waiting` with 6 s buffered, a stop of 1.25 s, 40 times, over a link that keeps up.
  let at = 0;
  for (let i = 0; i < 40; i++) {
    t.fragment({ start: at + 6, duration: 2, bytes: 275_000, kbps: 4000, headersMs: 100 });
    v.buffered = { length: 1, start: () => 0, end: () => at + 6 };
    v.readyState = 2; v.emit('waiting'); await t.advance(1250, { answer: false });
    v.readyState = 4; v.emit('playing');
    for (let s = 0; s < 8; s++) { at += 0.25; v.currentTime = at; v.emit('timeupdate'); await t.advance(250, { answer: false }); }
  }
  assert.ok(!t.requests.slice(asked).some(low), 'no step down');
  assert.doesNotMatch(t.note(), HOLD);
});

// ---------- R1 (item 3): the lower quality's figure from playback-info `rates`

const NBSP = String.fromCharCode(0xa0), WJ = String.fromCharCode(0x2060);
const noHelp = (figure) => `A lower quality needs about ${figure}${NBSP}Mbit/${WJ}s, so it would keep stopping too.`;

test('R1. the NAS says this film\'s lower quality carries 1.13 Mbit/s: the reason says "about 1.1 Mbit/s" (before: the fixed 1.2)', async () => {
  const t = await slowPlayer({ rates: { auto: 1_197_162, low: 1_130_602 } });
  const said = [];
  const asked = t.requests.length;
  const run = await t.slowLink({ kbps: 350, bytes: 550_000, seconds: 90, onTick: (u) => said.push(u.note()) });
  assert.ok(!t.requests.slice(asked).some(low), `no step down at 350 kbit/s (stops: ${fmt(run.stops)})`);
  assert.ok(said.some((s) => s.includes(noHelp('1.1'))), `the film's own figure: ${[...new Set(said)].filter(Boolean).join(' | ')}`);
  assert.ok(!said.some((s) => s.includes(noHelp('1.2'))), 'never the fixed figure');
});

test('R1. a film whose lower quality is small (rates.low 600 kbit/s): Auto steps down on a 350 kbit/s link, where the fixed figure said it wouldn\'t help', async () => {
  const t = await slowPlayer({ rates: { auto: 1_200_000, low: 600_000 } });
  const run = await t.stepDown({ kbps: 350, within: 180_000, bytes: 550_000 });
  assert.ok(run.request, `a step down (before: none; the fixed 1.17 Mbit/s needs 585 kbit/s): after ${run.seconds} s`);
});

test('R1. guard: an older NAS (no `rates`, or a null `low`): the fixed figure, as before', async () => {
  for (const info of [{}, { rates: { auto: null, low: null } }]) {
    const t = await slowPlayer(info);
    const said = [];
    const run = await t.slowLink({ kbps: 350, bytes: 550_000, seconds: 90, onTick: (u) => said.push(u.note()) });
    assert.ok(said.some((s) => s.includes(noHelp('1.2'))), `${JSON.stringify(info)}: ${fmt(run.stops)} | ${[...new Set(said)].filter(Boolean).join(' | ')}`);
  }
});

test('R1. a film whose lower quality carries about as much as its own (1.13 against 1.2 Mbit/s): no step down at 700 kbit/s, the held stops instead, and the reason says why (before: a switch to the same rate, then the same stops)', async () => {
  const t = await slowPlayer({ rates: { auto: 1_197_162, low: 1_130_602 } });
  const asked = t.requests.length;
  const said = [];
  const run = await t.slowLink({ kbps: 700, bytes: 300_000, seconds: 120, onTick: (u) => said.push(u.note()) });
  assert.ok(!t.requests.slice(asked).some(low), `no step down to a quality that isn't lower (stops: ${fmt(run.stops)})`);
  assert.ok(said.some((s) => HOLD.test(s)), 'held instead');
  // Day 19 (U18-8): the 1.1 Mbit/s figure beside a 1.2 Mbit/s film's own need read as no difference; the reason, without it.
  assert.ok(said.some((s) => s.includes('A lower quality wouldn’t need less, so it would keep stopping too.') && !s.includes(noHelp('1.1'))), `why: ${[...new Set(said)].filter(Boolean).slice(0, 4).join(' | ')}`);
});

test('R1. guard: a film whose lower quality is clearly lower (1.13 against 2.4 Mbit/s) still steps down at 700 kbit/s', async () => {
  const t = await slowPlayer({ rates: { auto: 2_400_000, low: 1_130_602 } });
  const asked = t.requests.length;
  const run = await t.slowLink({ kbps: 700, bytes: 600_000, seconds: 150, until: (u) => u.requests.slice(asked).some(low) });
  assert.ok(t.requests.slice(asked).some(low), `a step down (stops: ${fmt(run.stops)})`);
});
