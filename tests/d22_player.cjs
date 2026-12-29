'use strict';
// Day 22, the player team (docs/STREAMING.md "Day 22: player"). The real openPlayer in the shared harness
// (tests/player_harness.js) on the virtual clock.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d22_player.cjs
// U1  a stream that ends while the NAS can't ask its download client (`download_unknown`, no `downloading` ever known):
//     no "stopped early", no "This copy ends early … damaged" card; it says the NAS is slow to answer, with the
//     spinner, and waits. A later answer that knows the film is downloading starts a new session at the spot (the
//     limit line follows); one that knows it finished runs the old early-end rule (before: the retry, then the card)
// U2  a decode error while not known: no "damaged" words either; known finished, the damage path runs as before
// B1  held at the end of what has downloaded, a seek back plays at once from the same session, leaving the hold
//     (no spinner, no wait words), and holds again at the edge (before: held there until 20 s were in ahead)
// B2  the family's path: a seek back on a finished film, and a seek forward while held, are as before
// N1  Apple's own player's start report splits its wait (`m` playlist read, `d` first picture data, `j` where it
//     joined), so a real iPhone's start shows where its seconds go (before: "f- s-", nothing)
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const LEVEL = 'hlsLevelLoaded';
const APPLE = { vendor: 'Apple Computer, Inc.', userAgent: 'Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 clearstream-app' };
const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const stageClasses = (t) => t.classesOf(t.elements.filter((e) => t.classesOf(e).includes('player-stage')).find((e) => t.classesOf(e).includes('is-active')));
const SLOW = 'Your library is slow to answer right now. Waiting for it…';
const CLAIMS = /damaged|ends early|stopped early|can’t be read/;

// ---------- U: a NAS that doesn't know the download

// A 4:30 film played by hls.js from 0:20. The first answer says `download_unknown` with no `downloading` (qBittorrent
// didn't answer as Play opened, and the NAS never saw the file downloading), as every later one does until `w.answer`
// changes. The session lists 100 s.
async function unknown() {
  const t = harness.player({ watchdog: true, mediaEvents: true, recordClasses: true, position: 20, limit: 7200,
    intervals: (fn) => /stuckSince|playback-info/.test(fn.toString()),
    info: { mode: 'remux', duration: 270, downloading: null, download_unknown: true } });
  t.Hls.Events.LEVEL_LOADED = LEVEL;
  const w = { t, asks: 0, notes: [], answer: () => ({ ...t.info, downloading: null, download_unknown: true }) };
  const api = t.ctx.api;
  let opened = false;
  t.ctx.api = (url, opts = {}) => {
    if (opened && url.split('?')[0].endsWith('/playback-info')) { w.asks += 1; return Promise.resolve(w.answer()); }
    return api(url, opts);
  };
  await t.open(); await t.answer();
  opened = true;
  const v = t.video();
  t.client()?.fire(LEVEL, { details: { live: true, edge: 100 } });
  v.buffered = range(0, 100);
  v.readyState = 4;
  await t.plays(0);
  w.v = () => t.video();
  w.run = async (ms) => {
    for (let i = 0; i < ms / 250; i++) {
      const el = w.v();
      if (!el.paused && el.currentTime + 0.25 <= 100) { el.currentTime += 0.25; el.emit('timeupdate'); }
      await t.advance(250);
      const note = t.note();
      if (w.notes.at(-1) !== note) w.notes.push(note);
    }
  };
  w.at = () => t.start(t.requests.at(-1)) + w.v().currentTime;
  return w;
}

test('U1. a stream that ends while the NAS does not know the download: no "ends early" card, it says the NAS is slow to answer and waits; known downloading, a new session at the spot (before: the retry, then the card)', async () => {
  const w = await unknown();
  const { t } = w;
  await w.run(5000);
  w.v().currentTime = 80; // played on to the stream's end
  w.v().paused = true;
  w.v().emit('ended');
  await w.run(1000);
  assert.equal(t.note(), SLOW, JSON.stringify(w.notes));
  assert.ok(stageClasses(t).includes('is-loading'), `the wait shows the spinner (${stageClasses(t)})`);
  assert.equal(t.requests.length, 1, 'no retry while it is not known (before: "The stream stopped early. Trying again…")');
  for (let i = 0; i < 3; i++) { w.v().emit('ended'); await w.run(6000); } // it ends again, and again
  await w.run(30000);
  assert.equal(t.card(), undefined, `no card (before: ${JSON.stringify(t.card())})`);
  assert.ok(!w.notes.some((n) => CLAIMS.test(n || '')), JSON.stringify(w.notes));
  assert.equal(t.note(), SLOW);
  assert.ok(w.asks >= 4, `it keeps asking the NAS (${w.asks})`);
  // qBittorrent answers: the film is downloading, 2:14 of it in. A new session at the spot (the gate now waits for
  // its pieces), and the download's own words.
  w.answer = () => ({ ...t.info, download_unknown: undefined, downloading: { fraction: 134 / 270, playable_seconds: 134, speed: 400000, arriving: true } });
  await w.run(10500);
  assert.equal(t.requests.length, 2, 'a new session');
  assert.ok(Math.abs(t.start(t.requests.at(-1)) - 100) < 1.5, `at the spot (${t.start(t.requests.at(-1))})`);
  assert.notEqual(t.note(), SLOW);
  // #309: 34 s short of what has downloaded, and its rate not yet known: no limit line (the seek bar's fill says it).
  assert.doesNotMatch(t.note() || '', /you can watch up to/);
  assert.equal(t.card(), undefined);
});

test('U1. the family\'s path: known finished, a real early end is caught as before (the retry, then the card); a finished film never waits', async () => {
  const w = await unknown();
  const { t } = w;
  await w.run(5000);
  w.v().currentTime = 80;
  w.v().paused = true;
  w.v().emit('ended');
  await w.run(1000);
  assert.equal(t.note(), SLOW);
  w.answer = () => ({ ...t.info, download_unknown: undefined, downloading: null }); // it knows: not downloading
  await w.run(10500);
  assert.equal(t.requests.length, 2, 'the early-end rule\'s retry (load at the spot)');
  assert.notEqual(t.note(), SLOW);
  t.video().paused = true;
  t.video().emit('ended');
  await w.run(1000);
  assert.equal(t.card()?.title, 'This copy ends early', 'a second early end there is the card, as before');
  // A film the NAS knew finished from the first answer: an early end is the old rule at once.
  const done = harness.player({ watchdog: true, mediaEvents: true, position: 20, limit: 7200, info: { mode: 'remux', duration: 270, downloading: null } });
  await done.open(); await done.answer();
  done.video().readyState = 4;
  await done.plays(0);
  done.video().currentTime = 80;
  done.video().emit('ended');
  await done.advance(500);
  assert.equal(done.requests.length, 2, 'retried at once');
  assert.notEqual(done.note(), SLOW);
});

test('U2. a decode error while the NAS does not know the download says nothing of damage and waits; known finished, the damage path runs as before', async () => {
  const w = await unknown();
  const { t } = w;
  await w.run(5000);
  await t.decodeError();
  await w.run(25000);
  assert.equal(t.card(), undefined);
  assert.ok(!w.notes.some((n) => CLAIMS.test(n || '')), JSON.stringify(w.notes));
  assert.equal(t.note(), SLOW);
  assert.ok(stageClasses(t).includes('is-loading'), `the spinner (${stageClasses(t)})`);
  assert.equal(t.requests.length, 1);
  w.answer = () => ({ ...t.info, download_unknown: undefined, downloading: null });
  await w.run(10500);
  // Known finished: what a finished film does with that decode error (its first: a load again at the spot).
  const done = harness.player({ watchdog: true, mediaEvents: true, position: 20, limit: 7200, info: { mode: 'remux', duration: 270, downloading: null } });
  await done.open(); await done.answer();
  done.video().readyState = 4;
  await done.plays(0);
  await done.advance(5000);
  await done.decodeError();
  await done.advance(1000);
  assert.equal(done.requests.length, 2, 'a finished film: the damage path\'s load');
  assert.equal(t.requests.length, 2, 'the same, once it is known');
  assert.notEqual(t.note(), SLOW);
});

// ---------- B: a seek back while held at the end of what has downloaded

const bar = (t) => t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
const seekTo = async (t, to) => { const b = bar(t); b.value = to; b.emit('input'); b.emit('change'); await t.flush(); };

// tests/d21_qbunknown.cjs's world (a 4:30 film still downloading, hls.js on event HLS, a refresh every 10 s that
// answers what the NAS knows), with the session's listing seekable as well as buffered, as hls.js's live window is.
async function edgeWorld({ position = 100, edge = 114, rate = 0, downloading = true, motion = { speed: 0, arriving: false } } = {}) {
  const t = harness.player({ watchdog: true, mediaEvents: true, recordClasses: true, position, limit: 7200,
    intervals: (fn) => /stuckSince|playback-info/.test(fn.toString()),
    info: { mode: 'remux', duration: 270, downloading: downloading ? { fraction: edge / 270, playable_seconds: edge, ...motion } : null } });
  t.Hls.Events.LEVEL_LOADED = LEVEL;
  t.saves = [];
  const w = { t, edge, rate, motion, stops: 0, notes: [], stalled: false };
  w.server = () => (downloading ? { fraction: Math.min(1, w.edge / 270), playable_seconds: Math.min(270, w.edge), ...w.motion } : null);
  const api = t.ctx.api;
  let opened = false;
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && /^\/api\/playback\//.test(url)) t.saves.push(opts.json?.position);
    if (opened && url.split('?')[0].endsWith('/playback-info')) return Promise.resolve({ ...t.info, downloading: w.server() });
    return api(url, opts);
  };
  await t.open(); await t.answer();
  opened = true;
  w.v = () => t.video();
  w.offset = () => t.start(t.requests.at(-1));
  w.list = async () => {
    const v = w.v(), to = downloading ? Math.max(0, Math.floor((Math.min(w.edge, 270) - w.offset()) / 2) * 2) : 270 - w.offset();
    if (to !== w.shown || v.buffered.length === 0) {
      w.shown = to;
      t.client()?.fire(LEVEL, { details: { live: downloading, edge: to } });
      v.buffered = v.seekable = range(0, to);
      if (v.paused && to > v.currentTime + 0.5) v.emit('canplay');
    }
  };
  await w.list();
  w.v().readyState = 4;
  await t.plays(0);
  w.run = async (ms, step = 250) => {
    for (let i = 0; i < ms / step; i++) {
      const el = w.v();
      if (downloading) w.edge += (w.rate * step) / 1000;
      await w.list();
      if (!el.paused) {
        const end = el.buffered.length ? el.buffered.end(0) : 0;
        if (el.currentTime + step / 1000 <= end) {
          if (w.stalled) { w.stalled = false; el.emit('playing'); }
          el.currentTime += step / 1000;
          el.emit('timeupdate');
        } else if (!w.stalled) {
          w.stalled = true;
          w.stops += 1;
          el.currentTime = end;
          el.emit('waiting');
        }
      }
      await t.advance(step);
      const note = t.note();
      if (w.notes.at(-1) !== note) w.notes.push(note);
    }
  };
  w.at = () => w.offset() + w.v().currentTime;
  return w;
}
const WAIT = /^Waiting for (?:the download|more of the film to download)/;

test('B1. held at the edge, a seek back plays at once from the same session, leaving the hold cleanly, and holds again at the edge (before: held at the new spot for 20 s ahead)', async () => {
  const w = await edgeWorld();
  const { t } = w;
  await w.run(25000); // played to 1:54 and held there (nothing arriving)
  assert.ok(w.v().paused, 'held');
  assert.ok(WAIT.test(t.note()), t.note());
  assert.ok(stageClasses(t).includes('is-loading'), 'the hold\'s spinner');
  const held = w.at();
  await seekTo(t, held - 10); // back 10 s
  await w.run(500);
  assert.equal(w.v().paused, false, 'it plays at once (before: still held, wanting 20 s ahead)');
  assert.ok(Math.abs(w.at() - (held - 10)) < 1, `from where it was asked (${held} → ${w.at()})`);
  assert.ok(!WAIT.test(t.note()), `the wait's words are gone (${t.note()})`);
  assert.ok(!stageClasses(t).includes('is-loading'), `no spinner (${stageClasses(t)})`);
  assert.equal(t.requests.length, 1, 'the same session');
  await w.run(4000);
  assert.ok(w.at() > held - 7, `it plays on (${w.at()})`);
  await w.run(10000); // back at the edge: held again
  assert.ok(w.v().paused, 'held again at the edge');
  assert.ok(Math.abs(w.at() - held) < 1.5, `at the edge (${w.at()} vs ${held})`);
  assert.ok(WAIT.test(t.note()), t.note());
  assert.ok(stageClasses(t).includes('is-loading'));
  assert.ok(!w.notes.some((n) => /Reconnecting/.test(n || '')), JSON.stringify(w.notes));
  assert.equal(t.requests.length, 1);
  // A seek back of 3 s, inside the last 10 s before the limit: the same (it plays the 3 s there are). Before, it
  // stayed put under "Not downloaded that far yet" (the day-21 rule for a seek forward), for a spot just played.
  const edge = w.at();
  await seekTo(t, edge - 3);
  await w.run(500);
  assert.equal(w.v().paused, false);
  assert.ok(Math.abs(w.at() - (edge - 3)) < 1, `${edge} → ${w.at()}`);
  assert.ok(!/Not downloaded that far yet/.test(t.note()), t.note());
  assert.ok(!stageClasses(t).includes('is-loading'));
  await w.run(5000);
  assert.ok(w.v().paused && Math.abs(w.at() - edge) < 1.5, `held again (${w.at()})`);
});

test('B2. the family\'s path: a seek forward while held stays put (day 21); a seek back on a finished film plays as before; saved points go forward', async () => {
  const w = await edgeWorld();
  const { t } = w;
  await w.run(25000);
  const held = w.at();
  await seekTo(t, 250);
  await w.run(1000);
  assert.ok(w.v().paused, 'still held (forward past the edge: day 21)');
  assert.ok(Math.abs(w.at() - held) < 1);
  assert.match(t.note(), /Not downloaded that far yet/);
  const done = await edgeWorld({ downloading: false });
  await done.run(10000);
  await seekTo(done.t, done.at() - 5);
  await done.run(2000);
  assert.equal(done.v().paused, false);
  assert.equal(done.stops, 0);
  assert.equal(done.t.requests.length, 1);
  const saved = done.t.saves.filter((s) => Number.isFinite(s));
  assert.ok(saved.length > 0);
});

// ---------- N1: Apple's own player's start, split

test('N1. Apple\'s own player\'s start report splits its wait: playlist read (m), first picture data (d), where it began (j); hls.js\'s is as before', async () => {
  const ignore = harness.IGNORED.filter((n) => n !== 'audioCheck');
  const t = harness.player({ position: 0, ignore, context: { navigator: APPLE },
    info: { mode: 'remux', duration: 270, downloading: { fraction: 0.5, playable_seconds: 135 } } });
  const posted = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts) => { if (url.endsWith('/diagnostic')) posted.push(opts.json); return api(url, opts); };
  await t.open();
  await t.advance(300, { answer: false });
  await t.answer();
  assert.equal(t.client(), undefined, 'Apple\'s own player (no hls.js)');
  await t.advance(400);
  t.video().emit('loadedmetadata');
  await t.advance(1500);
  t.video().emit('loadeddata');
  await t.advance(3000);
  await t.plays(0);
  t.video().currentTime = 0.3; // #252: the start time is the clock's first move (CLOCK_MOVED), here at once
  t.video().emit('timeupdate');
  await t.advance(6100);
  const start = posted.find((d) => d.event === 'start');
  assert.ok(start, `a start report (${posted.map((d) => d.event).join(', ')})`);
  assert.equal(start.start_answer_ms, 300);
  assert.equal(start.start_first_ms, null, 'no fragments seen: the fields keep their meaning');
  assert.equal(start.start_playing_ms, 5200);
  assert.equal(start.reason, 'a300 p5200 m400 d1900 j0', 'before: "a300 f- s- p5200 c-/-"');
  assert.ok(start.reason.length <= 40);
  // Began at the live edge (the day-20 bug's shape): 54 s past the ask.
  const late = harness.player({ position: 0, ignore, context: { navigator: APPLE },
    info: { mode: 'remux', duration: 270, downloading: { fraction: 0.5, playable_seconds: 135 } } });
  const got = [];
  const api2 = late.ctx.api;
  late.ctx.api = (url, opts) => { if (url.endsWith('/diagnostic')) got.push(opts.json); return api2(url, opts); };
  await late.open(); await late.answer();
  await late.advance(500);
  await late.plays(54);
  late.video().currentTime = 54.3;
  late.video().emit('timeupdate');
  await late.advance(6100);
  assert.match(got.find((d) => d.event === 'start')?.reason ?? '', / j54$/);
});
