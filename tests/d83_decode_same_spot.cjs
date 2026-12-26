'use strict';
// #83 (docs/IOS-PLAYBACK.md "#83: one decode error reloads at the same spot"). Production, Dec 24: the iPhone app
// (greedy, a converted film) had one decode error at 0:19 and the player's repair skipped it to 0:34 (a converted
// film's ladder started at "skip 15 s"), then reported the copy damaged at 0:19, though nothing showed that spot was
// bad. One decode error must never cost a viewer story. A decode failure (the element's error 3, two SourceBuffer
// append errors, or a fatal media error after hls.js's own recovery) now first loads the same spot again (a fresh
// stream and decoder, the same mode, calm words), then the same spot as a fresh re-encode, and only then skips, by the
// smallest step first (6 s, about one fragment; then 15, then 60). The damage report (the title page's "may glitch")
// is written only once both fresh tries at the spot failed, and says which source fired. The real openPlayer in the
// shared harness (tests/player_harness.js).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d83_decode_same_spot.cjs
// A   a converted film, one element decode error at 0:19: the same spot again, no re-encode, no "damaged", no report;
//     it plays on from there (before: a load at 0:34 under "This copy is damaged at 0:19. Skipping past it…")
// A2  the same on the iPhone app's greedy path (the production case)
// B   two SourceBuffer append errors: the same, from where the film was playing
// C   a fatal media error after hls.js's own recovery: the same
// D   a truly damaged copy fails at every step: again, re-encode, +6, +15, +60, then the card; one report
//     ("unplayable") naming its source
// E   both fresh tries fail, the 6 s skip plays: reported skipped at the spot, with its source
// F   the same spot fails again after the fresh load played a few seconds: the next step (a re-encode), not another
//     plain reload for ever
const { test } = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const SPOT = 19.26;
const DECODE_SAME_SPOT_S = 8; // app.js DECODE_SAME_SPOT

// A film converted on the server (as #83's: an AV1 source re-encoded), playing at 0:00, with its reports kept.
async function converted(options = {}) {
  const t = harness.player({ info: { mode: 'transcode', ...options.info }, position: 0 });
  t.reports = [];
  await t.open();
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { if (/\/diagnostic$/.test(url)) t.reports.push(opts.json); return api(url, opts); };
  await t.answer();
  await t.plays(0);
  return t;
}
const at = (t, s) => { const v = t.video(); v.currentTime = s; v.emit('timeupdate'); };
const damage = (t) => t.reports.filter((r) => r.event === 'damaged').map((r) => [r.damaged_at, r.reason, r.source]);
// The load at `start` plays on `seconds` (its element timeline starts at 0).
async function playsOn(t, seconds) {
  await t.answer();
  await t.plays(0);
  for (let i = 1; i <= seconds; i++) { at(t, i); await t.advance(1000); }
  await t.flush();
}
const near = (got, want, what) => assert.ok(Math.abs(got - want) <= 1, `${what}: ${got} within 1 s of ${want}`);

test('A. one decode error at 0:19 on a converted film: the same spot again, fresh, in calm words; it plays on, no report (before: skipped to 0:34)', async () => {
  const t = await converted();
  at(t, SPOT);
  await t.decodeError();
  assert.equal(t.requests.length, 2, 'one fresh load');
  near(t.start(t.requests[1]), SPOT, 'the same spot');
  assert.doesNotMatch(t.requests[1].path, /force=true/, 'the same stream kind first: a fresh stream and decoder');
  assert.doesNotMatch(t.note(), /damaged|Skipping/i, `no word of damage for one error: ${t.note()}`);
  await playsOn(t, 6);
  assert.equal(t.requests.length, 2, 'nothing more loaded');
  assert.ok(t.start(t.requests[1]) + t.video().currentTime >= SPOT + 5, 'the film plays on from the spot');
  assert.deepEqual(damage(t), [], 'no damage reported: the spot played');
  assert.doesNotMatch(t.note(), /damaged|Skipped/i);
});

test('A2. the iPhone app (greedy, hls.js on ManagedMediaSource): one decode error at 0:19 reloads 0:19', async () => {
  const { t, v } = await harness.greedyApp({ position: 0, info: { mode: 'transcode' } });
  v.currentTime = SPOT;
  v.emit('timeupdate');
  const before = t.requests.length;
  await t.decodeError();
  const asked = t.requests.slice(before).filter((r) => /\/api\/media\/\d+\/hls\?/.test(r.path));
  assert.equal(asked.length, 1, `one fresh load: ${asked.map((r) => r.path)}`);
  near(t.start(asked[0]), SPOT, 'the same spot');
  assert.doesNotMatch(asked[0].path, /force=true/);
  assert.doesNotMatch(t.note(), /damaged|Skipping/i);
});

test('B. two SourceBuffer append errors: the same spot again, where the film was playing', async () => {
  const t = await converted();
  at(t, SPOT);
  const append = () => t.client().raise({ fatal: false, type: 'mediaError', details: 'bufferAppendError', frag: { start: 18, duration: 6 } });
  append();
  append();
  await t.flush();
  assert.equal(t.requests.length, 2);
  near(t.start(t.requests[1]), SPOT, 'the same spot');
  assert.doesNotMatch(t.requests[1].path, /force=true/);
  assert.doesNotMatch(t.note(), /damaged|Skipping/i);
});

test('C. a fatal media error after hls.js\'s own recovery: the same spot again', async () => {
  const t = await converted();
  at(t, SPOT);
  const fatal = () => t.client().raise({ fatal: true, type: 'mediaError', details: 'bufferAppendError', frag: { start: 18, duration: 6 } });
  fatal(); // hls.js's own recoverMediaError first
  await t.flush();
  fatal();
  await t.flush();
  assert.equal(t.requests.length, 2);
  near(t.start(t.requests[1]), SPOT, 'the same spot');
  assert.doesNotMatch(t.requests[1].path, /force=true/);
});

test('D. a truly damaged copy: again, re-encode, +6, +15, +60, then the card; one "unplayable" report naming the element', async () => {
  const t = harness.player({ choose: () => {}, position: 0 }); // a copied (remux) film
  t.reports = [];
  await t.open();
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { if (/\/diagnostic$/.test(url)) t.reports.push(opts.json); return api(url, opts); };
  await t.answer();
  await t.plays(SPOT);
  await t.decodeError();
  const starts = [], forced = [];
  for (let i = 1; i < 10 && !t.card(); i++) {
    starts.push(t.start(t.requests.at(-1)));
    forced.push(/force=true/.test(t.requests.at(-1).path));
    await t.answer();
    await t.decodeError();
  }
  assert.deepEqual(starts.map((s) => +(s - SPOT).toFixed(2)), [0, 0, 6, 15, 60]);
  assert.deepEqual(forced, [false, true, false, false, false], 'the re-encode is the second try at the spot');
  assert.equal(t.card().title, 'This copy is damaged');
  assert.deepEqual(damage(t), [[19, 'unplayable', 'element']]);
});

test('E. both fresh tries fail and the 6 s skip plays: reported skipped at the spot, with its source', async () => {
  const t = await converted();
  at(t, SPOT);
  await t.decodeError(); // again
  assert.doesNotMatch(t.note(), /damaged/i);
  await t.answer();
  await t.decodeError(); // the re-encode
  assert.match(t.requests.at(-1).path, /force=true/);
  near(t.start(t.requests.at(-1)), SPOT, 'the re-encode at the spot');
  assert.match(t.note(), /^This copy is damaged at 0:19\. Re-encoding it/);
  await t.answer();
  await t.decodeError(); // the re-encode fails there too
  assert.equal(+(t.start(t.requests.at(-1)) - SPOT).toFixed(2), 6, 'the smallest skip first');
  assert.equal(t.note(), 'This copy is damaged at 0:19. Skipping past it…');
  await playsOn(t, 5);
  assert.deepEqual(damage(t), [[19, 'skipped', 'element']]);  assert.deepEqual(t.reports.filter((r) => r.event === 'damaged').map((r) => r.trigger), ['decode'],
    'a decode failure reports trigger "decode" whatever its source (round 1: a re-attach that would not play said "frozen")');
});

test('F. the fresh load plays a few seconds, then the same spot fails again: the re-encode next, not another plain reload', async () => {
  const t = await converted();
  at(t, SPOT - 4); // the film at 0:15; append errors name the fragment ahead (0:19)
  // hls.js names a fragment on its own (the load's) timeline: 0:19 is 19.26 on the first load, 4 on the reload at 0:15
  const append = (start) => t.client().raise({ fatal: false, type: 'mediaError', details: 'bufferAppendError', frag: { start, duration: 6 } });
  append(SPOT);
  append(SPOT);
  await t.flush();
  assert.equal(t.requests.length, 2);
  near(t.start(t.requests[1]), SPOT - 4, 'again where the film was');
  await playsOn(t, 4); // plays 0:15-0:19: the step counts as played
  append(4);
  append(4);
  await t.flush();
  assert.equal(t.requests.length, 3);
  assert.match(t.requests[2].path, /force=true/, 'the same spot failed twice: a fresh re-encode');
  assert.deepEqual(damage(t), [], 'no report yet: a re-encode may still play it');
});

// #83 review round 1: the viewer's own seek is a new aim. The ladder's memo (where a step played) was never cleared,
// so a rewind and one decode error at the same spot picked the ladder up where it had stopped: after a played 60 s
// skip the card at once (nothing loaded), after a played 6 s skip a 15 s skip (#83's own 0:19 -> 0:34).
const key = (t, k) => t.dialog().emit('keydown', { key: k, target: t.dialog() });
for (const [label, fails, skip] of [['the 6 s skip', 2, 6], ['the 60 s skip', 4, 60]]) {
  test(`G. ${label} played; the viewer rewinds to the start and plays the spot again: one decode error there reloads the spot, fresh (before: ${skip === 6 ? 'a 15 s skip' : 'the card'})`, async () => {
    const t = await converted();
    at(t, SPOT);
    await t.decodeError();
    for (let i = 0; i < fails; i++) { await t.answer(); await t.plays(0); await t.decodeError(); }
    assert.equal(+(t.start(t.requests.at(-1)) - SPOT).toFixed(2), skip, `the ladder reached ${label}`);
    await playsOn(t, 6); // that skip plays
    for (let i = 0; i < 12; i++) { key(t, 'ArrowLeft'); await t.flush(); await t.advance(150); }
    await t.advance(2000);
    await t.answer();
    await t.plays(0);
    const back = t.start(t.requests.at(-1));
    assert.ok(back < SPOT - DECODE_SAME_SPOT_S, `rewound well before the spot: ${back}`);
    await playsOn(t, Math.max(1, Math.round(SPOT - back)));
    const before = t.requests.length;
    await t.decodeError();
    await t.flush();
    const got = t.requests.slice(before);
    assert.equal(got.length, 1, 'one fresh load');
    near(t.start(got[0]), SPOT, 'the same spot again');
    assert.doesNotMatch(got[0].path, /force=true/, 'the ladder starts afresh: the same stream kind first');
    assert.ok(!t.card(), 'no card');
    assert.doesNotMatch(t.note(), /damaged|Skipping/i, `no word of damage: ${t.note()}`);
  });
}

test('G2. the iPhone app: a native rewind (Apple\'s own controls, no seek()) past the spot also starts the ladder afresh', async () => {
  const { t, v } = await harness.greedyApp({ position: 0, info: { mode: 'transcode' } });
  const hls = () => t.requests.filter((r) => /\/api\/media\/\d+\/hls\?/.test(r.path));
  v.currentTime = SPOT;
  v.emit('timeupdate');
  await t.decodeError(); // the same spot again, fresh
  assert.equal(hls().length, 2);
  await t.answer();
  for (let i = 1; i <= 6; i++) { v.currentTime = SPOT + i; v.emit('timeupdate'); await t.advance(1000); }
  await t.flush(); // it played: the ladder's memo holds the spot
  v.currentTime = 2; // the viewer drags Apple's own bar back to 0:02
  v.emit('seeking');
  v.emit('seeked');
  for (let s = 3; s <= SPOT; s++) { v.currentTime = s; v.emit('timeupdate'); await t.advance(1000); }
  v.currentTime = SPOT;
  v.emit('timeupdate');
  await t.decodeError();
  await t.flush();
  const got = hls().slice(2);
  assert.equal(got.length, 1, `one fresh load: ${got.map((r) => r.path)}`);
  near(t.start(got[0]), SPOT, 'the same spot');
  assert.doesNotMatch(got[0].path, /force=true/, 'the ladder starts afresh, not at its re-encode');
});

test('G3. the iPhone app: playing on well past the spot (beyond DECODE_SAME_SPOT) ends the ladder\'s memo, with no seek at all', async () => {
  const { t, v } = await harness.greedyApp({ position: 0, info: { mode: 'transcode' } });
  const hls = () => t.requests.filter((r) => /\/api\/media\/\d+\/hls\?/.test(r.path));
  v.currentTime = SPOT;
  v.emit('timeupdate');
  await t.decodeError(); // the same spot again, fresh
  await t.answer();
  for (let i = 1; i <= DECODE_SAME_SPOT_S + 4; i++) { v.currentTime = SPOT + i; v.emit('timeupdate'); await t.advance(1000); }
  await t.flush(); // it played on to 0:31: the spot is behind it
  v.currentTime = SPOT - 1; // back at the spot by no seek of the viewer's (no seeking event)
  v.emit('timeupdate');
  await t.decodeError();
  await t.flush();
  const got = hls().slice(2);
  assert.equal(got.length, 1, `one fresh load: ${got.map((r) => r.path)}`);
  assert.doesNotMatch(got[0].path, /force=true/, 'played past: the ladder starts afresh, not at its re-encode');
});

// The bound for a truly damaged spot: every step fails 2 s after its load answers (the decoder chokes at the spot). The
// whole ladder (again, re-encode, +6, +15, +60, card) takes about 5 loads; it never waits a step timer. A step that
// never plays at all waits its timer instead: d3 U2 (12 s fresh try, 3 x 46 s, about 151 s to the card).
test('H. a truly damaged spot, each try failing 2 s in: the card within 15 s of the first error, every step at most once', async () => {
  const t = harness.player({ choose: () => {}, position: 0 });
  await t.open();
  await t.answer();
  await t.plays(SPOT);
  const from = t.elapsed(), loads = t.requests.length;
  await t.decodeError();
  for (let i = 1; i < 10 && !t.card(); i++) { await t.answer(); await t.advance(2000); await t.decodeError(); }
  const took = t.elapsed() - from;
  assert.equal(t.card()?.title, 'This copy is damaged');
  assert.equal(t.requests.length - loads, 5, 'again, re-encode, +6, +15, +60');
  assert.ok(took < 15000, `${took} ms from the first error to the card`);
  console.log(`H truly damaged: ${took} ms from the first error to the card`);
});

// #83 review round 2: append errors name the fragment being buffered, which can be well ahead of the picture. The fresh
// try reloads where the picture was (more than DECODE_SAME_SPOT before the spot); playing up to the spot must not end
// the memo, or the spot would reload plainly for ever. Only playing on PAST the spot (or a seek) ends it.
test('G4. append errors for a fragment 14 s ahead: the fresh try plays up to the spot and it fails again: the re-encode, not another plain reload', async () => {
  const t = await converted();
  at(t, SPOT - 14); // the picture at 0:05, hls.js appending the 0:19 fragment
  const append = (start) => t.client().raise({ fatal: false, type: 'mediaError', details: 'bufferAppendError', frag: { start, duration: 6 } });
  append(SPOT);
  append(SPOT);
  await t.flush();
  assert.equal(t.requests.length, 2);
  near(t.start(t.requests[1]), SPOT - 14, 'again where the picture was');
  await playsOn(t, 6); // plays 0:05-0:11: the step counts as played, the spot still ahead
  append(14);
  append(14);
  await t.flush();
  assert.equal(t.requests.length, 3);
  assert.match(t.requests[2].path, /force=true/, 'the same spot failed twice: a fresh re-encode');
});
