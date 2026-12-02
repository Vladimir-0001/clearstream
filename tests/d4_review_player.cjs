// Day 4, review-fix team (docs/IOS-PLAYBACK.md "Day 4: review fixes"): the frozen-picture watch only where its frame
// count can be trusted, neutral words for a film that stopped arriving, no damage while seeking, and the note for a
// copy whose sound couldn't be read. The real openPlayer in the shared harness (tests/player_harness.js).
// Run: node --test tests/d4_review_player.cjs (LANG=en_US.UTF-8 TZ=UTC, as CI).
// V1  Apple's own HLS player: no frozen-picture repair, whatever its count does (a count that drops to 0 included)
// V2  hls.js: a count that drops within a load must move again before a still picture counts
// V3  a still-image video or a very low frame rate (counted, or probed under 5 fps) is not frozen
// V4  a stall while seeking is no damaged stretch
// V5  a silent conversion says so: "This copy’s sound couldn’t be read" (the /hls answer or the playlist's header)
const { test } = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

// The real player with the frozen watch's interval on (and the stall watchdog when asked) and a video element that
// counts its decoded frames as the test plays it (as tests/d4_player_frozen.cjs).
function counted({ watchdog = false, ...options } = {}) {
  const t = harness.player({
    ...options,
    intervals: (fn) => fn.name === 'frozenWatchTick' || (watchdog && fn.toString().includes('stuckSince')),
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
    v.readyState = 4; // playing over data it has (day 5: the frozen watch looks only then)
    v.getVideoPlaybackQuality = () => ({ totalVideoFrames: v.frames, droppedVideoFrames: 0 });
  };
  // `seconds` of film a second at a time, `fps` new frames a second (or `every`: one frame each `every` seconds).
  t.run = async (seconds, { fps = 24, every = 0 } = {}) => {
    const v = t.video();
    for (let i = 0; i < seconds; i++) {
      if (!v.paused && !v.seeking) {
        v.currentTime += 1;
        v.frames += every ? (Math.round(v.currentTime) % every === 0 ? 1 : 0) : fps;
        v.emit('timeupdate');
      }
      await t.advance(1000);
    }
  };
  return t;
}

const noDamage = (t, why) => {
  assert.equal(t.requests.length, 1, `${why}: no new load`);
  assert.doesNotMatch(t.note(), /damaged/, why);
  assert.equal(t.reports.filter((r) => r.event === 'damaged').length, 0, `${why}: no damaged report`);
};

test('V1. Apple\'s own HLS player: a count that drops to 0 mid-load (fullscreen, PiP) is no frozen picture', async () => {
  const t = counted({ apple: true });
  await t.open();
  await t.answer();
  await t.plays(600);
  await t.run(10);
  t.video().frames = 0; // the count starts again mid-load and stays there
  await t.run(20, { fps: 0 });
  noDamage(t, 'native, count reset');
  // Nor a count that just stops (offscreen): Apple's player is not watched at all.
  await t.run(5);
  await t.run(20, { fps: 0 });
  noDamage(t, 'native, count stopped');
});

test('V2. hls.js: a count that drops within the load must move again first; a freeze after that still counts', async () => {
  const t = counted();
  await t.open();
  await t.answer();
  await t.plays(100);
  await t.run(10);
  t.video().frames = 0; // a decoder made afresh (fullscreen) within the same load
  await t.run(6, { fps: 0 });
  noDamage(t, 'count dropped, not moving yet');
  await t.run(3);
  await t.run(4, { fps: 0 });
  assert.equal(t.requests.length, 2, 'it moved again, then froze: a freeze');
  // Day 6: a first freeze loads the same spot again (frozenSeen); only a freeze there again is damage.
  assert.equal(t.note(), 'The picture stopped. Loading this part again…');
});

test('V3. a still-image video, or one frame every few seconds, is not frozen; nor a film probed under 5 fps', async () => {
  let t = counted();
  await t.open();
  await t.answer();
  await t.plays(30);
  t.video().frames = 1; // one picture for the whole film (a music video's cover)
  await t.run(30, { fps: 0 });
  noDamage(t, 'still image');

  t = counted();
  await t.open();
  await t.answer();
  await t.plays(30);
  await t.run(40, { every: 4 }); // a slide show: one frame each 4 s
  noDamage(t, 'slide show');

  t = counted({ info: { video: { codec: 'h264', fps: 2 } } });
  await t.open();
  await t.answer();
  await t.plays(30);
  await t.run(5, { fps: 12 }); // a counter that bursts at the start (a decoder catching up), then the 2 fps film
  await t.run(10, { fps: 0 });
  noDamage(t, 'probed 2 fps');
});

test('V4. a stall while the element seeks is no damaged stretch', async () => {
  const t = harness.player({ info: { mode: 'transcode' }, watchdog: true });
  await t.open();
  await t.answer();
  await t.plays(13);
  const v = t.video();
  v.readyState = 2;
  v.buffered = { length: 1, start: () => 0, end: () => 18 };
  v.seeking = true; // waiting at its target (the watchdog's own 10 s seek rule applies)
  for (let i = 0; i < 8; i++) { await t.advance(1000); v.currentTime = 13; }
  assert.equal(t.requests.length, 1, 'no repair while seeking');
  assert.doesNotMatch(t.note(), /damaged/);
});

test('V5. a conversion that plays a silent track says so, once: from the /hls answer or the playlist\'s header', async () => {
  let t = harness.player({
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: t.start(r), timeline: 'event', audio: 'silent' }),
  });
  await t.open();
  await t.answer();
  await t.plays(5); // shown once the start's "Preparing playback…" gives way
  assert.match(t.note(), /This copy’s sound couldn’t be read/);

  t = harness.player({ playlist: (url) => ({ ok: true, status: 200, headers: /index\.m3u8$/.test(url) ? { 'x-clearstream-audio': 'silent' } : {} }) });
  await t.open();
  await t.answer();
  await t.plays(5);
  assert.match(t.note(), /This copy’s sound couldn’t be read/);
  await t.advance(11000);
  assert.doesNotMatch(t.note(), /sound/, 'a short note');

  t = harness.player({ playlist: () => ({ ok: true, status: 200, headers: { 'x-clearstream-audio': 'other' } }) });
  await t.open();
  await t.answer();
  await t.plays(5);
  assert.match(t.note(), /This soundtrack couldn’t be read\. Playing another one/);

  t = harness.player();
  await t.open();
  await t.answer();
  await t.plays(5);
  assert.doesNotMatch(t.note(), /sound/, 'a copy with its sound says nothing');
});
