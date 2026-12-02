// Day 6, player team (docs/IOS-PLAYBACK.md "Day 6"). Two of day 5's open cases (docs/days/DAY-05.md "Remaining" 3):
// a busy device's frozen picture read as damage (sandbox, load 22–25: headless Chrome's frame count stopped for 3 s
// over data it had while the clock ran on, and the player re-encoded a healthy film; a converted one would have
// skipped 15 s and reported the spot to every account), and Apple's own player after the first frame with nothing
// arriving, which reconnected for ever, counted toward nothing. The real openPlayer in the shared harness
// (tests/player_harness.js).
// Run: node --test tests/d6_player.cjs (LANG=en_US.UTF-8 TZ=UTC, as CI).
// B1  a first freeze loads the same spot again (same mode, no report); a picture that then moves on was the device
// B2  a freeze again at the spot is the copy: a converted film skips and reports, a copy re-encodes (day 3's repair)
// B3  the check is per spot: a freeze elsewhere, or after the picture moved on past the spot, is a first freeze again
// B4  the frozen watch's own timer late (the page starved): no look until it settles
// B5  frames the browser presented (requestVideoFrameCallback) count as a moving picture; visibilityState
// N1  Apple's player, nothing arriving after the first frame: counted, then a true card (not before 100 s)
// N2  a deploy's restart (~90 s) still reconnects; a reconnect that plays starts the count afresh; a download never ends
const { test } = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const range = (from, to) => ({ length: 1, start: () => from, end: () => to });
const CHECK = 'The picture stopped. Loading this part again…';

// The real player with the frozen watch (and the stall watchdog) running, and a video element that counts decoded
// frames; diagnostics posted are kept in `t.reports`.
function counted(options = {}) {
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
  // `seconds` of film a second at a time, the buffer 4 s ahead; `fps` new decoded frames a second (0: frozen).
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
  t.damage = () => t.reports.filter((r) => r.event === 'damaged');
  t.frozenTimer = () => t.timers.find((x) => x.fn.name === 'frozenWatchTick');
  return t;
}

// ---------- B1: a first freeze is checked, not repaired

test('B1. a converted film whose picture stops 3 s (a busy device): the same spot again, same mode, no skip, no report', async () => {
  const t = counted({ info: { mode: 'transcode', video: { codec: 'hevc', fps: 24 } }, position: 600 });
  await t.open();
  await t.answer();
  await t.plays(0);
  await t.run(20);
  await t.run(5, { fps: 0 }); // the count stops over data it has (readyState 4), the clock runs on
  assert.equal(t.requests.length, 2, 'one load again');
  const again = t.requests[1];
  assert.doesNotMatch(again.path, /force=true/, 'same mode');
  assert.ok(Math.abs(t.start(again) - 620) <= 1, `at the frozen frame (10:20), got ${t.start(again)}`);
  assert.equal(t.note(), CHECK, 'it says what it does, and not "damaged"');
  await t.answer();
  await t.plays(0);
  assert.equal(t.note(), '', 'playing again clears the words');
  await t.run(40); // the device has caught up: the picture moves on
  assert.equal(t.requests.length, 2, 'no skip');
  assert.doesNotMatch(t.note(), /damaged|Skipp/);
  assert.equal(t.damage().length, 0, 'never reported on a first freeze');
});

// ---------- B2: the freeze again at the spot is the copy

test('B2. converted: frozen again at the spot after the reload: "damaged", skip 15 s, reported once (trigger frozen)', async () => {
  const t = counted({ info: { mode: 'transcode' }, position: 600 });
  await t.open();
  await t.answer();
  await t.plays(0);
  await t.run(20);
  await t.run(4, { fps: 0 });
  assert.equal(t.requests.length, 2);
  const spot = t.start(t.requests[1]);
  await t.answer();
  await t.plays(0);
  await t.run(1, { fps: 12 }); // half a second of picture up to the damage
  await t.run(4, { fps: 0 }); // and the same still frame again
  assert.equal(t.requests.length, 3, 'the repair');
  assert.equal(t.start(t.requests[2]), Math.floor(spot) + 15 + (spot % 1), 'skips 15 s past the spot');
  assert.match(t.note(), /^This copy is damaged at 10:2\d\. Skipping past it…$/);
  await t.answer();
  await t.plays(0);
  await t.run(5);
  await t.flush();
  assert.deepEqual(t.damage().map((r) => [r.damaged_at, r.reason, r.trigger]), [[Math.floor(spot), 'skipped', 'frozen']],
    'reported once the repeat confirmed it (the check\'s reload is no seek target)');
});

test('B2. a copy (remux): frozen again after the reload: the re-encode at the spot, as day 3; nothing reported', async () => {
  const t = counted({ position: 300 });
  await t.open();
  await t.answer();
  await t.plays(0);
  await t.run(10);
  await t.run(4, { fps: 0 });
  assert.equal(t.requests.length, 2);
  assert.doesNotMatch(t.requests[1].path, /force=true/, 'the check first: no conversion for a busy device');
  await t.answer();
  await t.plays(0);
  await t.run(4, { fps: 0 }); // no picture at all in the reload
  assert.equal(t.requests.length, 3);
  assert.match(t.requests[2].path, /force=true/);
  assert.ok(Math.abs(t.start(t.requests[2]) - 310) <= 1, t.start(t.requests[2]));
  assert.match(t.note(), /^This copy is damaged at 5:1\d\. Re-encoding it to play past the damage…$/);
  await t.answer();
  await t.plays(0);
  await t.run(10);
  await t.flush();
  assert.equal(t.damage().length, 0);
});

// ---------- B3: the check is for its spot

test('B3. a freeze after the picture moved on 10 s past the checked spot, or one far from it, is checked again', async () => {
  const t = counted({ info: { mode: 'transcode' }, position: 600 });
  await t.open();
  await t.answer();
  await t.plays(0);
  await t.run(20);
  await t.run(4, { fps: 0 });
  assert.equal(t.requests.length, 2);
  await t.answer();
  await t.plays(0);
  await t.run(12); // past the spot: the check is over
  await t.run(4, { fps: 0 }); // busy again, 12 s on
  assert.equal(t.requests.length, 3);
  assert.doesNotMatch(t.requests[2].path, /force=true/);
  assert.equal(t.note(), CHECK, 'a check again, not a skip');
  await t.answer();
  await t.plays(0);
  await t.run(30);
  assert.equal(t.requests.length, 3);
  assert.equal(t.damage().length, 0);
});

// ---------- B4: the page's own timers late

test('B4. the frozen watch comes 5 s late (the page starved): no look until it settles, and no reload', async () => {
  const t = counted({ info: { mode: 'transcode' }, position: 600 });
  await t.open();
  await t.answer();
  await t.plays(0);
  await t.run(20);
  const v = t.video();
  // The device stalls: the frame count stops, the clock runs on, and the page's timers fire 5 s late.
  t.frozenTimer().due += 5000;
  v.currentTime += 5;
  v.emit('timeupdate');
  await t.advance(6000);
  await t.run(1, { fps: 0 });
  await t.run(10); // it caught up
  assert.equal(t.requests.length, 1, `no reload (${t.requests.map((r) => r.path).join(', ')})`);
  // Settled, a real freeze still counts.
  await t.run(5, { fps: 0 });
  assert.equal(t.requests.length, 2);
  assert.equal(t.note(), CHECK);
});

// ---------- B5: what the browser presented

test('B5. requestVideoFrameCallback says new frames were shown: no freeze; the same frame shown again is still one', async () => {
  const t = counted({ info: { mode: 'transcode' }, position: 600 });
  await t.open();
  const v = t.video();
  const asked = [];
  v.requestVideoFrameCallback = (cb) => { asked.push(cb); return asked.length; };
  v.cancelVideoFrameCallback = () => {};
  const present = (mediaTime) => { const cb = asked.at(-1); cb(0, { mediaTime, presentedFrames: 0 }); };
  await t.answer();
  await t.plays(0);
  assert.ok(asked.length >= 1, 'asked on playing');
  await t.run(20);
  for (let i = 0; i < 8; i++) { // the decoded count lags, but frames reach the screen
    present(620 + i);
    await t.run(1, { fps: 0 });
  }
  assert.equal(t.requests.length, 1, 'frames on screen: no frozen picture');
  for (let i = 0; i < 5; i++) { present(627); await t.run(1, { fps: 0 }); } // the same frame, presented again
  assert.equal(t.requests.length, 2, 'one still frame: frozen');
});

test('B5. visibilityState other than "visible" is a hidden tab: no look', async () => {
  const t = counted({ info: { mode: 'transcode' }, position: 600 });
  await t.open();
  await t.answer();
  await t.plays(0);
  await t.run(10);
  t.document.visibilityState = 'hidden';
  await t.run(20, { fps: 0 });
  assert.equal(t.requests.length, 1);
});

// ---------- N1/N2: Apple's own player, nothing arriving after the first frame

function safari(options = {}) {
  return harness.player({ apple: true, watchdog: true, info: { mode: 'remux' }, position: 1200, ...options,
    context: { responses: new Map(), HEALTH_URL: '/api/health', ...options.context } });
}
// Apple's player plays, then nothing more arrives: stuck at the end of what it had, nothing buffered ahead.
async function starve(t) {
  await t.open();
  await t.answer();
  t.video().emit('loadedmetadata');
  await t.plays(30);
  const v = t.video();
  v.buffered = range(0, 30);
  const reload = v.load.bind(v);
  v.load = () => { reload(); v.buffered = { length: 0 }; }; // a new source holds nothing yet
}

test('N1. Apple\'s player, nothing arriving after the first frame: "Reconnecting…" for at least 100 s, then a true card', async () => {
  const t = safari();
  await starve(t);
  const seen = [];
  let cardAt = null;
  for (let s = 0; s < 400 && cardAt === null; s++) {
    await t.advance(1000);
    if (t.card()) cardAt = t.elapsed() / 1000;
    else seen.push(t.note());
  }
  assert.ok(seen.includes('Reconnecting…'), 'it reconnects first');
  assert.ok(cardAt !== null, `ends on a card (fb5f97f..27205bd: reconnected for ever; ${t.requests.length} loads)`);
  assert.ok(cardAt >= 100, `not before LOST_MIN_MS (deploy floor), got ${cardAt} s`);
  assert.ok(t.requests.length >= 5, `LOST_TRIES reconnects first, got ${t.requests.length - 1}`);
  assert.equal(t.card().title, 'Lost the connection to your NAS');
  assert.match(t.card().text, /^Your NAS stopped sending the film in time\. The film stopped at 20:\d\d\. Check your connection, then try again\.$/);
  assert.ok(t.requests.every((r) => !/force=true/.test(r.path)), 'never a conversion');
});

test('N2. a deploy\'s restart: reconnects fail for ~90 s, then one plays: no card, and the next stall counts afresh', async () => {
  let down = true;
  const t = safari({ session: (r, i) => (down ? Object.assign(new Error('Failed to fetch'), { status: 0 })
    : { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: t.start(r), timeline: 'event' }) });
  down = false;
  await starve(t);
  down = true; // the app restarts: the player's buffer ran out and every new ask fails
  for (let s = 0; s < 90; s++) await t.advance(1000);
  assert.equal(t.card(), undefined, 'no card within the restart');
  down = false;
  let played = false;
  for (let s = 0; s < 30 && !played; s++) {
    await t.advance(1000);
    const v = t.video();
    if (v.src && /s\d+\/index/.test(v.src) && !t.card()) { v.emit('loadedmetadata'); await t.plays(0); played = true; }
  }
  assert.ok(played, 'a reconnect after the restart played');
  assert.equal(t.card(), undefined, 'no card: the deploy floor holds');
  t.video().buffered = range(0, 0);
  for (let s = 0; s < 60; s++) await t.advance(1000);
  assert.equal(t.card(), undefined, 'a new stall starts its own count (60 s is not enough for a card)');
});

test('N2. a file still downloading: Apple\'s player keeps reconnecting, never a lost-connection card', async () => {
  const t = safari({ info: { mode: 'remux', downloading: { playable_seconds: 4000 } } });
  await starve(t);
  for (let s = 0; s < 300; s++) await t.advance(1000);
  assert.equal(t.card(), undefined);
  assert.ok(t.requests.length > 3, 'it keeps trying');
});
