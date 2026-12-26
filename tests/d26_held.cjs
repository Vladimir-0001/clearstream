'use strict';
// Day 26, the player team (docs/STREAMING.md "Day 26: one held picture is no damage"). The real openPlayer in the
// shared harness (tests/player_harness.js), on the virtual clock.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d26_held.cjs
// The user team's F4 (user-d26/r03-race-pause-seek-iphone-webkit): Linux WebKit, hls.js on ManagedMediaSource, the
// long film paused, sought back to 2:00 and played. The picture held at 2:00 with 22-32 s buffered (ready 4), hls.js
// nudged it 0.1 s three times, and 6 s on stallDamage said "This copy is damaged at 2:00. Re-encoding it…". The seek
// to 10:00 that followed asked force=true too. The file isn't damaged.
// H1  one held picture over data: a silent fresh load at the spot; no damage word, no report, no re-encode, and the
//     next seek is in the film's own mode
// H2  real damage still found: held again at the same spot after that fresh load, it is the copy's (re-encoded there)
// H3  a re-encode is for its stretch: a seek away while its step is under way, or a load more than 60 s before or
//     after a repaired spot, is in the film's own mode; a load near it stays re-encoded
// H4  holds at distinct spots each get their own fresh load, 3 in a viewing; past that the rule is as before
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const DAMAGE = /damage|Re-encoding/i;
const forced = (t) => t.requests.filter((r) => /force=true/.test(r.path));
const bar = (t) => t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
const seekTo = async (t, to) => { const b = bar(t); b.value = to; b.emit('input'); b.emit('change'); await t.flush(); };

// The sandbox's phone-class WebKit: no native HLS, so hls.js (on ManagedMediaSource); the long film, a convertible
// remux, opened at `at` (its saved point). Every note and every damage report is kept.
async function webkit(at = 120) {
  const t = harness.player({ position: at, info: { mode: 'remux', duration: 1200.43 }, watchdog: true, mediaEvents: true,
    context: { navigator: { vendor: 'Apple Computer, Inc.', userAgent: 'WebKit test' } } });
  t.Element.prototype.canPlayType = () => '';
  t.notes = [];
  t.reports = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { if (/\/diagnostic$/.test(url)) t.reports.push(opts.json); return api(url, opts); };
  t.damaged = () => t.reports.filter((r) => r?.event === 'damaged');
  await t.open(); await t.answer();
  assert.ok(t.client(), 'hls.js');
  return t;
}
// This load plays from its start for `seconds`, a timeupdate every 250 ms (a moving picture).
async function plays(t, seconds = 2) {
  const v = t.video();
  Object.assign(v, { readyState: 4, buffered: range(0, 30) });
  v.emit('loadedmetadata'); await t.flush();
  await t.plays(0);
  for (let s = 0; s < seconds * 4; s++) {
    await t.advance(250, { answer: false });
    v.currentTime += 0.25; v.buffered = range(0, v.currentTime + 30); v.emit('timeupdate'); await t.flush();
    t.notes.push(t.note());
  }
}
// The picture holds where it is, `ahead` s buffered past it (ready 4, not paused), hls.js nudging it 0.1 s every
// 2.2 s as it did (bufferNudgeOnStall), for up to `ms` or until a new session is asked. Returns that ask, or null.
async function holds(t, { ahead = 22, ms = 10000 } = {}) {
  const v = t.video(), asked = t.requests.length;
  Object.assign(v, { readyState: 4, paused: false, buffered: range(Math.max(0, v.currentTime - 2), v.currentTime + ahead) });
  for (let s = 0; s < ms && t.requests.length === asked; s += 250) {
    await t.advance(250, { answer: false });
    if (s % 2250 === 2000) { // the nudge: a seek of 0.1 s that lands at once, and the picture holds on
      v.currentTime += 0.1; v.seeking = true; v.emit('seeking'); v.seeking = false; v.emit('seeked'); await t.flush();
    }
    t.notes.push(t.note());
  }
  return t.requests.length > asked ? t.requests.at(-1) : null;
}

test('H1. F4: one held picture over 22 s buffered gets a silent fresh load at 2:00; no damage word, no re-encode, the next seek in the film\'s own mode', async () => {
  const t = await webkit();
  await plays(t, 0.5);
  const again = await holds(t);
  assert.ok(again, 'the rule acted within 10 s');
  assert.ok(Math.abs(t.start(again) - 120.5) < 0.05, `a fresh load where the picture held, 2:00.5 (${t.start(again)})`);
  assert.deepEqual(forced(t).map((r) => r.path), [], 'no re-encode');
  assert.ok(!t.notes.some((n) => DAMAGE.test(n)), `no damage word: ${[...new Set(t.notes)].join(' | ')}`);
  assert.deepEqual(t.damaged(), [], 'no damage report');
  await t.answer();
  await plays(t, 4);
  await seekTo(t, 600);
  await t.answer();
  assert.ok(Math.abs(t.start(t.requests.at(-1)) - 600) < 0.5, 'the seek to 10:00');
  assert.deepEqual(forced(t).map((r) => r.path), [], 'the seek is in the film\'s own mode (before: force=true)');
  assert.ok(!DAMAGE.test(t.note()), t.note());
});

test('H2. real damage: held again at 2:00 after the fresh load, the copy is damaged there and re-encoded', async () => {
  const t = await webkit();
  await plays(t, 0.5);
  assert.ok(await holds(t), 'the fresh load');
  await t.answer();
  await plays(t, 0.25); // the fresh load's first frame, then the same hold at the same spot
  const repair = await holds(t);
  assert.ok(repair, 'the repair within 10 s of the second hold');
  assert.match(repair.path, /force=true/, 'a re-encode');
  assert.ok(Math.abs(t.start(repair) - 120) < 1, `from the spot (${t.start(repair)})`);
  assert.match(t.note(), /^This copy is damaged at 2:00\. Re-encoding it/);
});

// A copy damaged at 2:00, found by the element's decode error (the same on the base, so H3 checks only the stretch):
// the re-encode's step asked and answered.
async function repairing() {
  const t = await webkit();
  await plays(t, 0.5);
  await t.decodeError(); // #83: the same spot again first
  assert.doesNotMatch(t.requests.at(-1).path, /force=true/);
  await t.answer();
  await t.decodeError(); // it fails there again: the re-encode
  assert.match(t.requests.at(-1).path, /force=true/);
  assert.match(t.note(), /^This copy is damaged at 2:00\. Re-encoding it/);
  await t.answer();
  return t;
}

test('H3. F4: a seek to 10:00 while the re-encode\'s step is under way is in the film\'s own mode (before: force=true)', async () => {
  const t = await repairing();
  await plays(t, 1);
  await seekTo(t, 600);
  await t.answer();
  assert.ok(Math.abs(t.start(t.requests.at(-1)) - 600) < 0.5, 'the seek to 10:00');
  assert.doesNotMatch(t.requests.at(-1).path, /force=true/);
});

test('H3. a repaired spot: a load near it stays re-encoded; 60 s or more before or after it, the film\'s own mode (before: re-encoded before it for the whole viewing)', async () => {
  const t = await repairing();
  await plays(t, 5); // played on past the spot: repaired
  await seekTo(t, 140);
  await t.answer();
  assert.match(t.requests.at(-1).path, /force=true/, 'a seek to 2:20, 20 s past the spot: still re-encoded');
  await plays(t, 1);
  await seekTo(t, 30);
  await t.answer();
  assert.ok(Math.abs(t.start(t.requests.at(-1)) - 30) < 0.5, 'the seek back to 0:30');
  assert.doesNotMatch(t.requests.at(-1).path, /force=true/, '90 s before the spot: the film\'s own mode');
});

test('H4. holds at distinct spots each get a silent fresh load, 3 in a viewing; the 4th is the rule as before', async () => {
  const t = await webkit();
  for (const [i, to] of [[0, null], [1, 400], [2, 700]]) {
    if (to !== null) { await seekTo(t, to); await t.answer(); }
    await plays(t, 0.5);
    const again = await holds(t);
    assert.ok(again && !/force=true/.test(again.path), `hold ${i + 1}: a fresh load in the film's own mode`);
    await t.answer();
  }
  assert.ok(!t.notes.some((n) => DAMAGE.test(n)), `no damage word in 3 holds: ${[...new Set(t.notes)].join(' | ')}`);
  await seekTo(t, 1000); await t.answer();
  await plays(t, 0.5);
  const fourth = await holds(t);
  assert.match(fourth.path, /force=true/, 'the 4th: the verdict, as before');
});
