// Day 4, player team (docs/IOS-PLAYBACK.md "Day 4: frozen picture"): a picture that freezes while the clock runs on,
// and the "damaged at" report to library health. The real openPlayer in the shared harness (tests/player_harness.js),
// with the stall watchdog off and the frozen-picture watch's interval on, and a video element that counts its decoded
// frames (getVideoPlaybackQuality, or WebKit's webkitDecodedFrameCount) as the test plays it.
// Run: node --test tests/d4_player_frozen.cjs (LANG=en_US.UTF-8 TZ=UTC, as CI).
// F1  the clock runs 3 s past the last new frame: damaged at that frame (re-encode there), not where the stream ends
// F2  no repair for a hidden tab, a decoder catching up after the tab shows again or after a seek, a pause, the film's
//     end, a file still downloading, an audio-only element, or a browser that counts no frames (Apple's own player)
// F3  a repair step whose picture freezes is the step failing, not a repair (it played on over a still frame)
// F4  a skip, and the "This copy is damaged" card, tell the server where (event "damaged", damaged_at), once a spot
const { test } = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

// `quality`: how the element exposes its count (getVideoPlaybackQuality, webkit, or none). Diagnostics posted are kept
// in `t.reports`; the title page's cached health summary is the `responses` map the player clears after a report.
function frozenPlayer({ quality = 'standard', ...options } = {}) {
  const responses = new Map([['/api/health', { data: { items: [] } }]]);
  const t = harness.player({
    ...options,
    intervals: (fn) => fn.name === 'frozenWatchTick',
    context: { responses, HEALTH_URL: '/api/health', ...options.context },
  });
  const api = t.ctx.api;
  t.reports = [];
  t.responses = responses;
  t.ctx.api = (url, opts = {}) => {
    if (/\/diagnostic$/.test(url)) t.reports.push(opts.json);
    return api(url, opts);
  };
  // The player's element: a <video>, or an <audio> for a music file.
  t.video = () => t.elements.find((e) => ['video', 'audio'].includes(e.tag) && e.attrs.preload === 'auto');
  t.plays = async (at = 0) => { // as the harness's, for either element
    const v = t.video();
    v.paused = false;
    v.currentTime = at;
    v.readyState = 4; // playing over data it has (day 5: the frozen watch looks only then)
    v.emit('playing');
    v.emit('timeupdate');
    await t.flush();
  };
  const open = t.open;
  t.open = async (opts) => {
    await open(opts);
    const v = t.video();
    v.frames = 0;
    if (quality === 'standard') v.getVideoPlaybackQuality = () => ({ totalVideoFrames: v.frames, droppedVideoFrames: 0 });
    else if (quality === 'webkit') Object.defineProperty(v, 'webkitDecodedFrameCount', { get: () => v.frames });
    const reload = v.load.bind(v);
    v.load = () => { reload(); v.frames = 0; }; // a new source starts the element's count afresh, as in a browser
  };
  // Play `seconds` of film, a second at a time: the clock moves on, and the picture gets `fps` new frames a second
  // (0: frozen). Timers falling due run on the way (the frozen watch once a second).
  t.run = async (seconds, { fps = 24 } = {}) => {
    const v = t.video();
    for (let i = 0; i < seconds; i++) {
      if (!v.paused && !v.seeking) {
        v.currentTime += 1;
        v.frames += fps;
        v.emit('timeupdate');
      }
      await t.advance(1000);
    }
  };
  return t;
}

const damagedSince = (t, from) => t.requests.slice(from).filter((r) => /force=true/.test(r.path));
const film = (t, r) => t.start(r); // a load's start, in film time

// ---------- F1: the picture freezes while the clock runs on

test('F1. the clock runs 3 s past the last new frame: the copy is damaged at that frame, and the repair starts there', async () => {
  const t = frozenPlayer();
  await t.open();
  await t.answer();
  await t.plays(100); // the session starts at 0; the film at 1:40 of this load's timeline
  await t.run(10); // a moving picture: nothing happens
  assert.equal(t.requests.length, 1);
  const before = t.requests.length;
  await t.run(2, { fps: 0 }); // frozen for 2 s: not yet
  assert.equal(t.requests.length, before);
  await t.run(3, { fps: 0 });
  assert.equal(t.requests.length, before + 1, 'a new load, not a silent still frame');
  // Day 6: a first freeze loads the same spot again (a busy device plays on); frozen again there, it is the copy.
  assert.doesNotMatch(t.requests.at(-1).path, /force=true/);
  await t.answer();
  await t.plays(0);
  await t.run(4, { fps: 0 });
  assert.equal(t.requests.length, before + 2);
  const repair = t.requests.at(-1);
  assert.match(repair.path, /force=true/, 'day 3\'s first step: re-encode at the spot');
  const at = film(t, repair);
  assert.ok(at >= 110 && at <= 111, `damaged where the picture froze (1:50), got ${at}`);
  assert.match(t.note(), /^This copy is damaged at 1:5[01]\. Re-encoding it to play past the damage…/);
});

test('F1. WebKit\'s decoded-frame count works the same', async () => {
  const t = frozenPlayer({ quality: 'webkit' });
  await t.open();
  await t.answer();
  await t.plays(30);
  await t.run(5);
  await t.run(5, { fps: 0 });
  assert.equal(t.requests.length, 2);
  assert.ok(Math.abs(film(t, t.requests[1]) - 35) <= 1, film(t, t.requests[1]));
});

// ---------- F2: no repair where a still picture is not damage

test('F2. a hidden tab decodes no video: no repair while hidden, nor while the decoder catches up once it shows', async () => {
  const t = frozenPlayer();
  await t.open();
  await t.answer();
  await t.plays(200);
  await t.run(5);
  t.document.hidden = true; // Chrome stops decoding a hidden tab's video; the sound plays on
  await t.run(30, { fps: 0 });
  assert.equal(t.requests.length, 1, 'nothing frozen to see in a hidden tab');
  t.document.hidden = false;
  await t.run(4, { fps: 0 }); // shown again, the picture not back yet
  assert.equal(t.requests.length, 1, 'a decoder catching up is not a frozen picture');
  await t.run(10);
  assert.equal(t.requests.length, 1);
  await t.run(4, { fps: 0 }); // and a real freeze after that still counts
  assert.equal(t.requests.length, 2);
});

test('F2. after a seek the count must move first; then a freeze counts again', async () => {
  const t = frozenPlayer();
  await t.open();
  await t.answer();
  await t.plays(50);
  await t.run(5);
  const v = t.video();
  v.seeking = true;
  v.emit('seeking');
  v.seeking = false;
  v.emit('seeked');
  await t.run(5, { fps: 0 });
  assert.equal(t.requests.length, 1, 'frames not back yet after a seek: no repair');
  await t.run(3);
  await t.run(4, { fps: 0 });
  assert.equal(t.requests.length, 2);
});

test('F2. a pause, the film\'s last 2 %, a file still downloading, an audio element, no frame count: no repair', async () => {
  // Paused: the clock doesn't move.
  let t = frozenPlayer();
  await t.open();
  await t.answer();
  await t.plays(60);
  await t.run(5);
  t.video().pause();
  await t.run(20, { fps: 0 });
  assert.equal(t.requests.length, 1, 'paused');

  // The end credits fading on one still frame: not damage (as endedEarly's rule).
  t = frozenPlayer({ info: { duration: 1000 } });
  await t.open();
  await t.answer();
  await t.plays(985);
  await t.run(2);
  await t.run(10, { fps: 0 });
  assert.equal(t.requests.length, 1, 'the end');

  t = frozenPlayer({ info: { downloading: { playable_seconds: 4000 } } });
  await t.open();
  await t.answer();
  await t.plays(60);
  await t.run(3);
  await t.run(10, { fps: 0 });
  assert.equal(t.requests.length, 1, 'still downloading');

  t = frozenPlayer({ item: { id: 1, title: 'Album', kind: 'audio', mtime: 1 } });
  await t.open();
  await t.answer();
  await t.plays(60);
  await t.run(10, { fps: 0 });
  assert.equal(t.requests.length, 1, 'audio');

  t = frozenPlayer();
  await t.open();
  await t.answer();
  await t.plays(60);
  t.video().videoWidth = 0; // a stream with no picture (an audio-only stretch in a video element)
  await t.run(3);
  await t.run(10, { fps: 0 });
  assert.equal(t.requests.length, 1, 'no picture');

  for (const quality of ['none', 'zero']) {
    t = frozenPlayer({ quality: quality === 'zero' ? 'standard' : 'none' });
    await t.open();
    await t.answer();
    await t.plays(60);
    await t.run(15, { fps: 0 }); // 'zero': a count that never moves from 0 (Apple's own player can report that)
    assert.equal(t.requests.length, 1, quality);
  }
});

// ---------- F3: a repair step over a frozen frame

test('F3. a re-encode with half a second of picture is the step failing: skip on, then the skip that plays is the repair', async () => {
  const t = frozenPlayer();
  await t.open();
  await t.answer();
  await t.plays(100);
  await t.run(3);
  await t.decodeError(); // day 3: the decoder refused it at 1:43; step 1 loads that spot again (#83)
  await t.answer();
  await t.plays(0);
  await t.decodeError(); // again there: step 2 re-encodes from there
  await t.answer();
  assert.equal(damagedSince(t, 1).length, 1);
  const at = film(t, t.requests[2]);
  await t.plays(0);
  await t.run(1, { fps: 12 }); // half a second of picture
  await t.run(4, { fps: 0 }); // then one still frame while the broken audio runs the clock on (sandbox, day 3)
  assert.doesNotMatch(t.note(), /^Skipped/);
  assert.equal(t.requests.length, 4, 'the frozen re-encode failed: the next step');
  assert.equal(film(t, t.requests[3]), at + 6, 'skip 6 s past the spot, in the original mode');
  assert.doesNotMatch(t.requests[3].path, /force=true/);
  await t.answer();
  await t.plays(0);
  await t.run(5);
  assert.equal(t.note(), `Skipped a damaged part of this copy (${t.ctx.fmtClock(at)}–${t.ctx.fmtClock(at + 6)})`);
  assert.equal(t.requests.length, 4);
});

test('F3. without a frame count (Apple\'s own player) a repair still ends on the clock, as on day 3', async () => {
  const t = frozenPlayer({ quality: 'none' });
  await t.open();
  await t.answer();
  await t.plays(100);
  await t.decodeError(); // the same spot again (#83)
  await t.answer();
  await t.decodeError(); // the re-encode
  await t.answer();
  await t.decodeError(); // the re-encode fails too: skip to 1:46
  await t.answer();
  await t.plays(0);
  await t.run(4, { fps: 0 });
  assert.equal(t.note(), 'Skipped a damaged part of this copy (1:40–1:46)');
});

// ---------- F4: "damaged at" reports

test('F4. a skip tells the server where the copy is damaged, once, and the title page asks for health afresh', async () => {
  const t = frozenPlayer();
  await t.open();
  await t.answer();
  await t.plays(2829);
  await t.run(3);
  await t.run(4, { fps: 0 }); // froze at 47:12 or so: the same spot again (day 6)
  await t.answer();
  await t.plays(0);
  await t.run(4, { fps: 0 }); // frozen again there: re-encode
  await t.answer();
  await t.plays(0);
  await t.run(5, { fps: 0 }); // the re-encode freezes too: skip
  await t.answer();
  await t.plays(0);
  await t.run(5);
  await t.flush();
  const damaged = t.reports.filter((r) => r.event === 'damaged');
  assert.equal(damaged.length, 1);
  const [r] = damaged;
  assert.ok(r.damaged_at >= 2832 && r.damaged_at <= 2833 && Number.isInteger(r.damaged_at), r.damaged_at);
  assert.equal(r.reason, 'skipped');
  assert.equal(r.trigger, 'frozen');
  assert.equal(t.responses.has('/api/health'), false, 'the cached summary is dropped: the sheet warns at once');
  await t.run(60);
  assert.equal(t.reports.filter((x) => x.event === 'damaged').length, 1, 'once a spot');
});

test('F4. the "This copy is damaged" card reports the spot as unplayable; a repair that plays reports nothing', async () => {
  let t = frozenPlayer({ choose: () => {} });
  await t.open();
  await t.answer();
  await t.plays(30);
  for (let i = 0; i < 6; i++) { await t.decodeError(); await t.answer(); } // again, re-encode, +6, +15, +60 (#83)
  assert.equal(t.card()?.title, 'This copy is damaged');
  await t.flush();
  assert.deepEqual(t.reports.filter((r) => r.event === 'damaged').map((r) => [r.damaged_at, r.reason, r.trigger]),
    [[30, 'unplayable', 'decode']]);

  t = frozenPlayer();
  await t.open();
  await t.answer();
  await t.plays(30);
  await t.decodeError();
  await t.answer();
  await t.plays(0);
  await t.run(5); // the re-encode plays through: repaired, nothing skipped
  await t.flush();
  assert.equal(t.reports.filter((r) => r.event === 'damaged').length, 0);
});

test('F3. a repair step played in a hidden tab is judged by the clock (no frames are decoded there), not skipped', async () => {
  const t = frozenPlayer();
  await t.open();
  await t.answer();
  await t.plays(100);
  await t.run(3);
  await t.decodeError();
  await t.answer();
  t.document.hidden = true;
  await t.plays(0);
  await t.run(60, { fps: 0 }); // past the 45 s step timer
  assert.equal(t.requests.length, 2, 'repaired on the clock, as on day 3: no skip past good parts');
  t.document.hidden = false;
  await t.run(10);
  assert.equal(t.requests.length, 2);
});
