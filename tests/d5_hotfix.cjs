// Day 5, hotfix team (docs/IOS-PLAYBACK.md "Day 5: hotfix"). User team U5-1 (HIGH, live on fb5f97f): a healthy
// converted HEVC film on a 300–400 kbit/s link stopped (waiting, readyState 2), then said "This copy is damaged at
// 12:08. Skipping past it… Download file", skipped 60 s and posted {"event":"damaged","trigger":"frozen",
// "damaged_at":728}; at full speed after a seek with the NAS 7.7 s slow to add segments it said "damaged at 6:41" half
// a second after it played again. A buffer underrun counted as damage. U5-3: a repaired spot was named ~30 s early
// (hls.js had buffered ahead to the damage). U5-7: no "Download file" beside a damage note. The real openPlayer in the
// shared harness (tests/player_harness.js), with the stall watchdog and the frozen-picture watch both running.
// Run: node --test tests/d5_hotfix.cjs (LANG=en_US.UTF-8 TZ=UTC, as CI).
// H1  slow link: underruns ended by a slow fragment (delivered, then buffered, then playing) are no damage
// H2  after a seek, the NAS slow to add segments (9 s waiting), then playing again: no damage
// H3  playing again after waiting, the picture a few seconds behind the clock: no damage
// H4  real damage is still found: stuck over buffered data (the element waiting or not), a frozen picture over data
// H5  the spot is the fragment that failed (U5-3), the skip goes from there, the report names it
// H6  the damage note never offers "Download file" (U5-7); the report's guards (inside the film, not at a seek target)
const { test } = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const range = (from, to) => ({ length: 1, start: () => from, end: () => to });

// The real player with both intervals on and a video element that counts decoded frames. Diagnostics posted are kept
// in `t.reports`.
function both(options = {}) {
  const t = harness.player({
    ...options,
    intervals: (fn) => fn.name === 'frozenWatchTick' || fn.toString().includes('stuckSince'),
    context: { responses: new Map(), HEALTH_URL: '/api/health', ...options.context },
  });
  const api = t.ctx.api;
  t.reports = [];
  t.ctx.api = (url, opts = {}) => {
    if (/\/diagnostic$/.test(url)) t.reports.push(opts.json);
    return api(url, opts);
  };
  const open = t.open;
  t.open = async (opts) => {
    await open(opts);
    const v = t.video();
    v.frames = 0;
    v.getVideoPlaybackQuality = () => ({ totalVideoFrames: v.frames, droppedVideoFrames: 0 });
    const reload = v.load.bind(v);
    v.load = () => { reload(); v.frames = 0; }; // a new source counts afresh, as in a browser
  };
  const plays = t.plays;
  t.plays = async (at = 0) => {
    const v = t.video();
    v.readyState = 4;
    v.buffered = range(0, at + 4);
    await plays(at);
  };
  // `seconds` of healthy film, a second at a time: clock, frames and buffer move on.
  t.run = async (seconds, { fps = 24 } = {}) => {
    const v = t.video();
    for (let i = 0; i < seconds; i++) {
      v.currentTime += 1;
      v.frames += fps;
      v.buffered = range(0, v.currentTime + 4);
      v.emit('timeupdate');
      await t.advance(1000);
    }
  };
  // `seconds` of watchdog ticks with the element stuck where it is (hls.js keeps it there: the watchdog's 0.1 s nudges
  // land back on the spot), its frame count unchanged.
  t.stuck = async (seconds) => {
    const v = t.video(), at = v.currentTime;
    for (let i = 0; i < seconds; i++) { await t.advance(1000); v.currentTime = at; }
  };
  // The buffer runs out at the playhead: the element waits (readyState HAVE_CURRENT_DATA), nothing buffered past it.
  t.underrun = () => {
    const v = t.video();
    v.readyState = 2;
    v.buffered = range(0, v.currentTime);
    v.emit('waiting');
  };
  t.frag = (start, duration = 2) => t.client().fire('hlsFragLoaded', { frag: { start, duration, stats: {} } });
  t.resume = () => {
    const v = t.video();
    v.readyState = 4;
    v.emit('playing');
  };
  t.damage = () => t.reports.filter((r) => r.event === 'damaged');
  t.link = () => (t.$('#player-note').shown ?? []).some((n) => n?.tag === 'a' || (n?.kids ?? []).some((k) => k?.tag === 'a'));
  return t;
}

const healthy = (t, loads, why) => {
  assert.equal(t.requests.length, loads, `${why}: no repair load (${t.requests.map((r) => r.path).join(', ')})`);
  assert.doesNotMatch(t.note(), /damaged|Skipp/, why);
  assert.equal(t.damage().length, 0, `${why}: no damaged report`);
};

// ---------- H1: a slow link

test('H1. 300 kbit/s: underruns ended by a slow fragment (delivered, buffered, then playing) are no damage, no skip, no report', async () => {
  const t = both({ info: { mode: 'transcode', video: { codec: 'hevc', fps: 24 } }, position: 685 });
  await t.open();
  await t.answer();
  await t.plays(0);
  await t.run(40);
  const notes = [];
  for (let cycle = 0; cycle < 4; cycle++) {
    t.underrun(); // waiting at the end of what arrived (bw-phone: 43.92 s, readyState 2)
    await t.stuck(7); // the next 2 s fragment takes ~7 s at 300 kbit/s
    const spot = t.video().currentTime;
    t.frag(spot + 0.08); // it lands: delivered 2.08 s past the playhead, not yet appended (fb5f97f: damage 80 ms later)
    await t.stuck(1);
    notes.push(t.note());
    t.video().buffered = range(0, spot + 2.08); // appended
    await t.stuck(1);
    notes.push(t.note());
    t.resume();
    await t.run(2); // plays it out, then waits again
  }
  healthy(t, 1, 'slow link');
  assert.ok(!notes.some((n) => /damaged|Download file/.test(n)), notes.join(' | '));
});

test('H1. a long underrun (nothing for 20 s, no network error) says the neutral words and never reports damage', async () => {
  const t = both({ info: { mode: 'transcode' }, position: 685 });
  await t.open();
  await t.answer();
  await t.plays(0);
  t.frag(0, 4);
  await t.run(40);
  t.underrun();
  const notes = [];
  for (let i = 0; i < 20; i++) { await t.stuck(1); notes.push(t.note()); }
  assert.ok(notes.includes('The film stopped arriving here. Trying again…'), notes.join(' | '));
  assert.ok(!notes.some((n) => /damaged|Download file/.test(n)), notes.join(' | '));
  assert.equal(t.damage().length, 0);
  assert.ok(t.requests.every((r) => !/force=true/.test(r.path)), 'no repair: the same mode, at the same spot');
});

// ---------- H2: after a seek, the NAS slow to add segments

test('H2. a seek, 9 s waiting for the NAS to add segments, then playing again: no damage (fb5f97f: "damaged at 6:41" 0.5 s later)', async () => {
  const t = both({ info: { mode: 'transcode' } });
  await t.open();
  await t.answer();
  await t.plays(0);
  await t.run(5);
  t.dialog().emit('keydown', { key: 'ArrowRight', target: t.dialog() }); // a seek outside the buffer: a new load at 0:15
  await t.flush();
  assert.equal(t.requests.length, 2);
  assert.equal(t.start(t.requests[1]), 15);
  await t.answer();
  await t.plays(0);
  await t.run(1);
  t.video().currentTime = 1.94;
  t.underrun(); // hide-desk: waiting at 1.94 s for 9.5 s
  await t.stuck(9);
  t.frag(2); // the next segment, at last (fedTo 4 > 1.94 + 2), appended at once on a fast link
  t.video().buffered = range(0, 4);
  await t.stuck(1);
  t.resume();
  t.video().currentTime = 2.5; // playing again, still within 0.75 s of the spot
  t.video().emit('timeupdate');
  await t.advance(1000);
  await t.run(10);
  healthy(t, 2, 'after a seek');
});

// ---------- H3: playing again after waiting

test('H3. playing again after waiting, the picture 3.6 s behind the clock while the decoder catches up: no damage', async () => {
  const t = both({ info: { mode: 'transcode' } });
  await t.open();
  await t.answer();
  await t.plays(0);
  await t.run(43);
  t.underrun();
  await t.stuck(6);
  t.video().buffered = range(0, 50);
  t.resume();
  const v = t.video();
  for (let i = 0; i < 3; i++) { // the clock runs on, no new frame yet (fb5f97f: frozen 3.6 s → damage)
    v.currentTime += 1.2;
    v.emit('timeupdate');
    await t.advance(1000);
  }
  await t.run(10);
  healthy(t, 1, 'resume after waiting');
});

// ---------- H4: real damage is still found

test('H4. stuck over buffered data (the decoder stuck, whether or not the element says waiting): damage there, no Download file', async () => {
  for (const waiting of [false, true]) {
    const t = both({ info: { mode: 'transcode' }, position: 95 });
    await t.open();
    await t.answer();
    await t.plays(0);
    await t.run(13); // 1:48
    const v = t.video();
    v.readyState = 2;
    v.buffered = range(0, 18); // data well past the spot, and it doesn't play
    if (waiting) v.emit('waiting');
    await t.stuck(8);
    // Day 26 (F4): one held picture first gets a silent fresh load there; held again there, it is the copy's.
    assert.equal(t.requests.length, 2, `a fresh load within 8 s (waiting: ${waiting})`);
    assert.equal(t.start(t.requests[1]), 108, 'at 1:48');
    assert.doesNotMatch(t.note(), /damage/i);
    await t.answer();
    await t.plays(0);
    v.readyState = 2;
    v.buffered = range(0, 18);
    if (waiting) v.emit('waiting');
    await t.stuck(8);
    assert.equal(t.requests.length, 3, `a repair within 8 s of the second hold (waiting: ${waiting})`);
    assert.equal(t.start(t.requests[2]), 123, 'skips 15 s past 1:48');
    assert.equal(t.note(), 'This copy is damaged at 1:48. Skipping past it…');
    assert.equal(t.link(), false, 'no Download file beside the damage note (U5-7)');
  }
});

test('H4. a picture frozen over data it has while the clock runs: damage at the frozen frame, after a resume too', async () => {
  for (const resumed of [false, true]) {
    const t = both({ info: { mode: 'transcode' } });
    await t.open();
    await t.answer();
    await t.plays(0);
    await t.run(30);
    if (resumed) { t.underrun(); await t.stuck(3); t.video().buffered = range(0, 60); t.resume(); }
    const v = t.video();
    for (let i = 0; i < 8; i++) { // the sound runs the clock on, one still frame
      v.currentTime += 1;
      v.buffered = range(0, v.currentTime + 4);
      v.emit('timeupdate');
      await t.advance(1000);
    }
    // Day 6: a first freeze loads the same spot again; frozen again there, it is damage.
    assert.equal(t.requests.length, 2, `the same spot again (after a resume: ${resumed})`);
    assert.doesNotMatch(t.requests[1].path, /force=true/);
    await t.answer();
    await t.plays(0);
    for (let i = 0; i < 5; i++) { // the same still frame
      v.currentTime += 1;
      v.buffered = range(0, v.currentTime + 4);
      v.emit('timeupdate');
      await t.advance(1000);
    }
    assert.equal(t.requests.length, 3, `a repair (after a resume: ${resumed})`);
    assert.match(t.note(), /^This copy is damaged at 0:3\d\. Skipping past it…$/);
  }
});

// ---------- H5: the spot is the fragment that failed (U5-3)

test('H5. hls.js buffered ahead to the damage at 0:58 while the film plays at 0:30: the note, the skip and the report say 0:58', async () => {
  // Two resolved append errors for seg 29 (58–60 s): repaired at once, first by the same stretch again (#83), then a
  // re-encode; both start where the film is. hls.js names a fragment on its load's own timeline (0:58 is 28 on the
  // reload from 0:30).
  let t = both();
  await t.open();
  await t.answer();
  await t.plays(0);
  await t.run(30);
  const appendError = (start = 58) => t.client().raise({ fatal: false, type: 'mediaError', details: 'bufferAppendError',
    errorAction: { resolved: true }, frag: { start, duration: 2 } });
  appendError();
  await t.flush();
  appendError();
  await t.flush();
  assert.equal(t.requests.length, 2);
  assert.doesNotMatch(t.requests[1].path, /force=true/);
  assert.equal(t.start(t.requests[1]), 30, 'loaded again at the playhead: nothing healthy is left out');
  assert.equal(t.note(), 'Loading this part again…');
  await t.answer();
  await t.plays(0);
  appendError(28);
  await t.flush();
  appendError(28);
  await t.flush();
  assert.equal(t.requests.length, 3);
  assert.match(t.requests[2].path, /force=true/, '0:58 failed again: the re-encode');
  assert.equal(t.start(t.requests[2]), 30, 'the re-encode starts at the playhead');
  assert.equal(t.note(), 'This copy is damaged at 0:58. Re-encoding it to play past the damage…');

  // One re-attach left paused (dmg2: the note came 3 s after it): the same spot.
  t = both();
  await t.open();
  await t.answer();
  await t.plays(0);
  await t.run(30);
  t.client().raise({ fatal: false, type: 'mediaError', details: 'bufferAppendError', errorAction: { resolved: true },
    frag: { start: 58, duration: 2 } });
  t.video().paused = true; // hls.js re-attached the element, which sits paused
  await t.advance(4000);
  assert.equal(t.requests.length, 2);
  assert.equal(t.start(t.requests[1]), 30);
  assert.equal(t.note(), 'Loading this part again…');

  // A converted film: again, a fresh re-encode, then the skip from the failed fragment, and the report names it.
  t = both({ info: { mode: 'transcode' } });
  await t.open();
  await t.answer();
  await t.plays(0);
  await t.run(30);
  const fatal = (start) => {
    t.client().raise({ fatal: true, type: 'mediaError', details: 'bufferAppendError', frag: { start, duration: 2 } });
    t.client().raise({ fatal: true, type: 'mediaError', details: 'bufferAppendError', frag: { start, duration: 2 } });
  };
  fatal(58);
  await t.flush();
  assert.equal(t.requests.length, 2);
  assert.equal(t.start(t.requests[1]), 30, 'again from the playhead');
  await t.answer();
  await t.plays(0);
  fatal(28);
  await t.flush();
  assert.match(t.requests[2].path, /force=true/);
  await t.answer();
  await t.plays(0);
  fatal(28);
  await t.flush();
  assert.equal(t.requests.length, 4);
  assert.equal(t.start(t.requests[3]), 64, '6 s past 0:58 (fb5f97f: 0:45, still before the damage)');
  assert.equal(t.note(), 'This copy is damaged at 0:58. Skipping past it…');
  await t.answer();
  await t.plays(0);
  await t.run(5);
  await t.flush();
  assert.deepEqual(t.damage().map((r) => [r.damaged_at, r.reason]), [[58, 'skipped']]);
});

test('H5. with no fragment known (the element\'s decode error), the spot is the playhead, as before', async () => {
  const t = both({ info: { mode: 'transcode' } });
  await t.open();
  await t.answer();
  await t.plays(0);
  await t.run(30);
  await t.decodeError();
  assert.equal(t.start(t.requests[1]), 30, 'again at the playhead (#83)');
  await t.answer();
  await t.decodeError();
  assert.equal(t.start(t.requests[2]), 30, 'the re-encode at the playhead');
  await t.answer();
  await t.decodeError();
  assert.equal(t.start(t.requests[3]), 36);
  assert.equal(t.note(), 'This copy is damaged at 0:30. Skipping past it…');
});

// ---------- H6: the report's guards

test('H6. no damage report within 5 s of where the viewer asked the film to start, nor past the film\'s end', async () => {
  // A resume at 1:40 meets a frozen picture at 1:42: skipped and said, not reported.
  let t = both({ info: { mode: 'transcode' }, position: 100 });
  await t.open();
  await t.answer();
  await t.plays(0);
  await t.run(2);
  const v = t.video();
  for (let i = 0; i < 6; i++) { v.currentTime += 1; v.emit('timeupdate'); await t.advance(1000); }
  assert.equal(t.requests.length, 2, 'the same spot again (day 6)');
  await t.answer();
  await t.plays(0);
  for (let i = 0; i < 6; i++) { v.currentTime += 1; v.emit('timeupdate'); await t.advance(1000); } // frozen again
  assert.equal(t.requests.length, 3, 'repaired');
  await t.answer();
  await t.plays(0);
  await t.run(5);
  await t.flush();
  assert.match(t.note(), /^Skipped a damaged part of this copy \(1:42–1:57\)$/);
  assert.equal(t.damage().length, 0, 'not reported: at the start of a seek target');

  // A failed fragment past the film's end names no spot there: the playhead instead, which is reported.
  t = both({ info: { mode: 'transcode', duration: 600 } });
  await t.open();
  await t.answer();
  await t.plays(0);
  await t.run(30);
  for (let step = 0; step < 3; step++) { // again, the re-encode, then the skip (#83)
    if (step) { await t.answer(); await t.plays(0); }
    t.client().raise({ fatal: true, type: 'mediaError', details: 'bufferAppendError', frag: { start: 900, duration: 2 } });
    t.client().raise({ fatal: true, type: 'mediaError', details: 'bufferAppendError', frag: { start: 900, duration: 2 } });
    await t.flush();
  }
  assert.equal(t.note(), 'This copy is damaged at 0:30. Skipping past it…');
  await t.answer();
  await t.plays(0);
  await t.run(5);
  await t.flush();
  assert.deepEqual(t.damage().map((r) => r.damaged_at), [30]);
});
