'use strict';
// Day 17: player 2 (docs/IOS-PLAYBACK.md "Day 17: player 2"), the owner's standing P0 ("a jump or a skip or a jitter
// that doesn't feel polished"). The real openPlayer in the shared harness (tests/player_harness.js) on the virtual clock.
// The iPhone app's greedy feed is modelled here (`greedyLink`): the feed downloads each fragment over the link (its
// onBytes: headers, bytes as they come, the end), and hls.js gets it from the feed at once (FRAG_LOADING and FRAG_LOADED
// with no time on the wire), as the sandbox showed.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d17_player2.cjs
// G1  U17-2: the iPhone app on a 350 kbit/s link (greedy feed, native VOD): the slow words, the hold ("Building up…"),
//     the spinner (is-loading, never is-paused) and fewer stops; before: a silent 6 s stop every 6 s
// S1  U17-3: a 2.1 Mbit/s film's start at 700 kbit/s (one fragment ~18 s): waited for while its bytes arrive, with the
//     true words (the connection and its speed), never "This file couldn't be converted"; a start with nothing arriving
//     keeps its retries
// A1  U17-4: Auto's step down on a copied film at 700 kbit/s (rates.low 1.17 Mbit/s helps): asked; where the NAS doesn't
//     offer one (no graphics card: playback-info's low_code) the words say so instead of nothing
// D1  a gone session's event playlist (404 every reload) is asked again a few times, then the words say the playback
//     ended on the NAS, and nothing more is asked
// P1  the family's path: through a held stop on the iPhone app the saved point is the frame on screen
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const APPLE = { vendor: 'Apple Computer, Inc.', userAgent: 'Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 clearstream-app' };
const low = (r) => /[?&]quality=low(&|$)/.test(r.path);
const SLOW = /slower than this film needs/;
const HOLD = /Building up (\d+) s so it stops less often: (\d+) s ready\./;
const fmt = (xs) => xs.map((s) => s.toFixed(2)).join(', ');
const stageOf = (t) => t.elements.filter((e) => /(^|\s)player-stage(\s|$)/.test(e.attrs.class ?? '')).at(-1);

// The iPhone app (WebKit, ManagedMediaSource) on its greedy path: hls.js on the whole-film timeline, fed by a feed of
// our own (`t.feed`: its options, the onBytes the player gave it). `info`: playback-info over a converted film's.
async function iphoneApp({ position = 300, info = {}, played = true, intervals = undefined } = {}) {
  const t = harness.player({ watchdog: true, intervals, mediaEvents: true, recordClasses: true, position, limit: 7200,
    info: { mode: 'remux', convertible: true, duration: 600, ...info },
    nas: harness.fakeNas({ others: [], timeline: 'vod' }),
    context: { navigator: APPLE, greedyWanted: () => true,
      greedyFeed: (options) => (t.feed = { name: 'n', stored: 0, options, position() {}, start() {}, destroy() {}, ranges: () => [],
        asking: () => (t.feed.askedAt ? t.now() - t.feed.askedAt : 0) }) } });
  t.ctx.window.ManagedMediaSource = class {};
  await t.open(); await t.answer();
  assert.ok(t.feed, 'the greedy path');
  const api = t.ctx.api;
  t.saves = [];
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && /^\/api\/playback\//.test(url)) t.saves.push({ at: t.now(), ...(opts.json ?? {}) });
    return api(url, opts);
  };
  const v = t.video();
  v.currentTime = position;
  if (played) { v.readyState = 4; v.paused = false; v.emit('play'); v.emit('playing'); await t.flush(); }
  return { t, v };
}

// The feed on a link of `kbps`: it downloads fragment after fragment (`duration` s of film, `bytes` each; init sections
// of 2 kB first), headers `headersMs` after each ask, and hands each to hls.js once it is in (FRAG_LOADING + FRAG_LOADED,
// no time on the wire). The element plays what is buffered, as harness.slowLink's (a stop: `waiting`, readyState 2; its
// end: `playing`; a paused element stays paused). `ahead`: s buffered at the start. Returns harness.slowLink's shape.
async function greedyLink(t, { kbps, bytes, duration = 6, seconds, ahead = 0, step = 250, headersMs = 100, until = () => false,
  dieAt = null, onTick = null, lowBytes = bytes }) {
  const v = t.video(), began = t.now(), end = began + seconds * 1000, perf = () => t.ctx.performance.now();
  let feedNow = t.feed;
  const onBytes = (got) => (feedNow.options.onBytes ?? (() => {}))(got); // HEAD's player gave the feed none
  let at = v.currentTime || 0, to = Math.floor(at / duration) * duration + ahead, current = null, stopped = null, moving = t.now(), held = false;
  if (ahead === 0) to = at;
  const from = at, stops = [], plays = [], notes = [], labels = new Set(), ranges = [[at, to]];
  const show = () => { v.buffered = { length: ranges.length, start: (i) => ranges[i][0], end: (i) => ranges[i][1] }; };
  const button = () => t.elements.find((e) => e.tag === 'button' && /player-touch-hide/.test(e.attrs.class ?? ''));
  const ask = (kind) => {
    // The lower quality's fragments once the last session asked for is one (`lowBytes`).
    const i = Math.round(to / duration), size = kind === 'init' ? 2000 : low(t.requests.at(-1)) ? lowBytes : bytes;
    t.feed.askedAt = t.now();
    return { i, kind, size, asked: t.now(), first: 0, loaded: 0 };
  };
  show();
  while (t.now() < end && !until(t)) {
    const dead = dieAt !== null && t.now() - began >= dieAt * 1000;
    if (Math.abs(v.currentTime - at) > 0.001) { at = v.currentTime; v.emit('seeking'); v.emit('seeked'); } // the player's jump
    if (t.feed !== feedNow) { feedNow = t.feed; current = null; ranges.splice(0, ranges.length, [at, at]); to = at; show(); } // a new load
    if (!current) current = ask('init');
    if (!current.first && t.now() - current.asked >= headersMs && !dead) {
      current.first = perf();
      t.feed.askedAt = 0;
      onBytes({ i: current.i, kind: current.kind, first: current.first, loaded: 0, size: current.size, done: 0, duration: current.kind === 'media' ? duration : 0 });
    } else if (current.first && !dead) {
      current.loaded = Math.min(current.size, current.loaded + Math.floor((kbps * step) / 8));
      const done = current.loaded >= current.size ? perf() : 0;
      onBytes({ i: current.i, kind: current.kind, first: current.first, loaded: current.loaded, size: current.size, done, duration: current.kind === 'media' ? duration : 0 });
      if (done && current.kind === 'init') current = ask('media');
      else if (done) {
        const frag = { start: to, duration, sn: current.i, type: 'main', stats: { loaded: current.size, total: current.size, loading: { start: perf(), first: perf(), end: perf() } } };
        t.client().fire(t.Hls.Events.FRAG_LOADING, { frag });
        t.client().fire(t.Hls.Events.FRAG_LOADED, { frag });
        ranges.at(-1)[1] = to += duration; show(); current = null;
        if (v.paused && v.readyState < 4) { v.readyState = 4; v.emit('canplay'); }
      }
    }
    const reach = ranges.find(([a, b]) => a <= at + 0.001 && at < b + 0.001)?.[1] ?? at;
    if (!v.paused && at + step / 1000 <= reach + 1e-9) {
      if (stopped !== null) {
        stops.push((t.now() - stopped) / 1000);
        stopped = null;
        moving = t.now();
        if (!held) { v.readyState = 4; v.emit('playing'); }
      }
      held = false;
      at += step / 1000; v.currentTime = at; v.emit('timeupdate');
    } else if (stopped === null) {
      plays.push((t.now() - moving) / 1000);
      stopped = t.now();
      held = v.paused;
      if (!v.paused) { v.readyState = 2; v.emit('waiting'); }
    } else if (v.paused) held = true;
    await t.advance(step, { answer: true });
    onTick?.(t);
    labels.add(button()?.getAttribute('aria-label'));
    if (notes.at(-1)?.note !== t.note()) notes.push({ s: (t.now() - began) / 1000, note: t.note() });
  }
  return { stops, plays, notes, labels, played: at - from, seconds: (t.now() - began) / 1000 };
}
const stoppedShare = (run) => run.stops.reduce((n, s) => n + s, 0) / run.seconds;

// ---------- G1 (U17-2): the iPhone app's greedy feed on a slow link

test('G1. U17-2: the iPhone app at 350 kbit/s (greedy feed): slow words, a hold that builds up, fewer stops (before: silent 6 s stops every 6 s, 55 % stopped)', async () => {
  // One-Piece HEVC at 300: ~700 kbit/s of film (6 s fragments of 525 kB), 12 s on the wire each.
  const { t } = await iphoneApp();
  const during = []; // the stage's classes and the play button's label at each look of a hold
  const button = () => t.elements.find((e) => e.tag === 'button' && /player-touch-hide/.test(e.attrs.class ?? ''));
  const run = await greedyLink(t, { kbps: 350, bytes: 525_000, seconds: 90,
    onTick: () => { if (HOLD.test(t.note())) during.push({ classes: t.classesOf(stageOf(t)), label: button().getAttribute('aria-label') }); } });
  const said = run.notes.map((n) => n.note);
  assert.ok(said.some((n) => SLOW.test(n)), `the slow words: ${JSON.stringify(said)}`);
  assert.ok(said.some((n) => HOLD.test(n)), `a hold: ${JSON.stringify(said)}`);
  const speeds = said.map((n) => /\((\d+)\s?kbit\/\W?s of (\d+)\s?kbit\/\W?s\)/.exec(n)).filter(Boolean);
  assert.ok(speeds.length && speeds.every((m) => +m[1] >= 300 && +m[1] <= 400 && +m[2] >= 650 && +m[2] <= 750), `true speeds: ${JSON.stringify([...new Set(said)])}`);
  assert.ok(run.stops.length <= 5, `stops: ${run.stops.length} (${fmt(run.stops)}); before: 8 in 90 s`);
  assert.ok(Math.max(...run.plays.slice(2)) >= 10, `a stretch of 10 s or more played between holds: ${fmt(run.plays)}`);
  assert.ok(during.length > 20, `looks during holds: ${during.length}`);
  assert.ok(during.every((d) => d.classes.includes('is-loading') && !d.classes.includes('is-paused')), 'a held stop shows the spinner, never paused');
  assert.ok(during.every((d) => d.label === 'Pause'), `its button offers Pause: ${[...new Set(during.map((d) => d.label))]}`);
});

test('G1. guards: Pause during a hold pauses for good (no spinner, Play offered); a link that keeps up holds nothing', async () => {
  const { t, v } = await iphoneApp();
  let pressed = false;
  const button = () => t.elements.find((e) => e.tag === 'button' && /player-touch-hide/.test(e.attrs.class ?? ''));
  const run = await greedyLink(t, { kbps: 350, bytes: 525_000, seconds: 50,
    onTick: () => { if (!pressed && HOLD.test(t.note())) { pressed = true; button().emit('click', { detail: 1 }); } } });
  assert.ok(pressed, `a hold came: ${JSON.stringify(run.notes)}`);
  assert.ok(v.paused, 'paused');
  assert.equal(button().getAttribute('aria-label'), 'Play');
  assert.ok(!t.classesOf(stageOf(t)).includes('is-loading') && t.classesOf(stageOf(t)).includes('is-paused'), t.classesOf(stageOf(t)).join(' '));
  assert.ok(!HOLD.test(t.note()), t.note());

  const fast = await iphoneApp();
  const ok = await greedyLink(fast.t, { kbps: 4000, bytes: 525_000, seconds: 40, ahead: 6 });
  assert.ok(!ok.notes.some((n) => SLOW.test(n.note) || HOLD.test(n.note)), JSON.stringify(ok.notes));
});

// ---------- S1 (U17-3): a heavy film's start on a slow link

const CONVERTED = /couldn.t be converted/;
// The Heavy Film (a 2.1 Mbit/s copy, 6 s fragments of 1.575 MB) started on the iPhone app at 700 kbit/s.
async function heavyStart(info = {}) {
  const { t, v } = await iphoneApp({ position: 0, played: false, info: { duration: 270, rates: { auto: null, low: 1170000 }, ...info } });
  return { t, v };
}

test('S1. U17-3: a 2.1 Mbit/s film\'s start at 700 kbit/s (~18 s for its first part) is waited for with the true words, and plays (before: two restarts, a re-encode, "couldn\'t be converted" at 66 s)', async () => {
  const { t } = await heavyStart();
  const asked = t.requests.length;
  const run = await greedyLink(t, { kbps: 700, bytes: 1_575_000, lowBytes: 877_000, seconds: 90 });
  const said = [...new Set(run.notes.map((n) => n.note))];
  assert.ok(!t.card(), `no card: ${JSON.stringify(t.card())}`);
  // Day 24 (docs/STREAMING.md "Day 24: adaptive quality, first step"): Auto now steps down from the first part's bytes,
  // a copy's ask-first at the start spot, and nothing else is asked (before day 24: once it played, at the spot reached).
  const [step, ...again] = t.requests.slice(asked);
  assert.ok(step && low(step) && /only_low=true/.test(step.path) && t.start(step) < 1, `the start's step down: ${step?.path}`);
  assert.deepEqual(again.map((r) => r.path), [], 'no other session while its first part arrives');
  assert.ok(!t.requests.some((r) => /force=true/.test(r.path)), 'no re-encode');
  assert.ok(!said.some((n) => /Trying again|Re-encoding|Reconnecting/.test(n)), JSON.stringify(said));
  const start = said.find((n) => /Starting takes longer/.test(n));
  assert.ok(start, `the start says why: ${JSON.stringify(said)}`);
  // The lower quality's first part, 877 kB, is still slower than its own 1.2 Mbit/s here: the same true words for it.
  assert.match(start, /^Your connection is slower than this film needs \((\d+)\s?kbit\/\W?s of 1\.2\s?Mbit\/\W?s\)\. Starting takes longer: \d+ % of the start is in\./);
  assert.ok(+/\((\d+)/.exec(start)[1] >= 600 && +/\((\d+)/.exec(start)[1] <= 750, start);
  assert.ok(!said.some((n) => /Lower, under Quality/.test(n)), 'Auto took the lower quality itself: not offered');
  const first = run.stops[0];
  assert.ok(first >= 12 && first <= 17, `the first frame when the lower quality's first part is in (before day 24: 17-20 s): ${first} s`);
  assert.ok(run.played >= 12, `then it plays: ${run.played} s of film`);
  assert.ok(!run.notes.some((n) => n.s > first + 0.5 && /Starting takes longer/.test(n.note)), 'the start\'s words go with the first frame');
});

test('S1. guards: a lower quality the NAS doesn\'t offer isn\'t named; a start with nothing arriving keeps its retries', async () => {
  const none = await heavyStart({ low_code: 'no_gpu', low_reason: 'A lower quality of this film needs a graphics card, and this NAS has none it can use. This one keeps the original quality.' });
  const quiet = await greedyLink(none.t, { kbps: 700, bytes: 1_575_000, seconds: 20 });
  const start = quiet.notes.map((n) => n.note).find((n) => /Starting takes longer/.test(n));
  assert.ok(start && !/lower quality/i.test(start), start);

  const dead = await heavyStart();
  const asked = dead.t.requests.length;
  const run = await greedyLink(dead.t, { kbps: 700, bytes: 1_575_000, seconds: 40, dieAt: 0 });
  assert.ok(dead.t.requests.length > asked, 'nothing arriving: a new session, as before');
  assert.ok(!run.notes.some((n) => /Starting takes longer|slower than this film/.test(n.note)), JSON.stringify(run.notes));
});

// ---------- A1 (U17-4): Auto's step down on a copied film

const NO_GPU = 'A lower quality of this film needs a graphics card, and this NAS has none it can use. This one keeps the original quality.';
// The Heavy Film on desktop Chrome (event HLS, 2 s fragments of 525 kB: 2.1 Mbit/s), a copy, from 1:00. `info`: more
// playback-info (the NAS's up-front refusal).
async function heavyChrome(info = {}) {
  const t = harness.player({ watchdog: true, mediaEvents: true, position: 60, limit: 7200,
    info: { mode: 'remux', convertible: true, duration: 270, rates: { auto: null, low: 1170000 }, ...info },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: t.start(r), timeline: 'event', quality: low(r) ? 'low' : 'auto' }) });
  await t.open(); await t.answer();
  const v = t.video();
  v.readyState = 4; v.paused = false; v.emit('play'); v.emit('playing'); await t.flush();
  return { t, v };
}

test('A1. U17-4: a copied 2.1 Mbit/s film at 700 kbit/s (its lower quality, 1.17 Mbit/s, helps): Auto asks the NAS for it', async () => {
  const { t } = await heavyChrome();
  const asked = t.requests.length;
  const run = await t.slowLink({ kbps: 700, bytes: 525_000, seconds: 100, until: (u) => u.requests.slice(asked).some(low) });
  const ask = t.requests.slice(asked).find(low);
  assert.ok(ask && /only_low=true/.test(ask.path), `asked first (a copy): ${t.requests.slice(asked).map((r) => r.path)}`);
  assert.ok(run.seconds <= 45, `within 45 s: ${run.seconds} s`);
});

test('A1. U17-4: where the NAS offers none (no graphics card, playback-info\'s low_code), the hold and the slow words say so (before: 100 s of holds, never a word why)', async () => {
  const { t } = await heavyChrome({ low_code: 'no_gpu', low_reason: NO_GPU });
  const asked = t.requests.length;
  const run = await t.slowLink({ kbps: 700, bytes: 525_000, seconds: 100 });
  assert.ok(!t.requests.slice(asked).some(low), 'nothing asked: refused for the whole viewing');
  const said = [...new Set(run.notes.map((n) => n.note))];
  const held = said.filter((n) => HOLD.test(n) && n.endsWith(NO_GPU));
  assert.ok(held.length, `the hold says why: ${JSON.stringify(said)}`);
  assert.ok(said.some((n) => SLOW.test(n) && !HOLD.test(n) && n.includes(NO_GPU)), 'and the slow words between holds');
  const first = run.notes.find((n) => n.note.includes(NO_GPU));
  assert.ok(first.s >= 15, `only once the step would have come (15 s of stops): ${first.s} s`);
});

test('A1. guard: at 350 kbit/s the lower quality wouldn\'t help: its words, as day 12, and no refusal named', async () => {
  const { t } = await heavyChrome();
  const run = await t.slowLink({ kbps: 350, bytes: 525_000, seconds: 60 });
  const said = run.notes.map((n) => n.note);
  assert.ok(said.some((n) => /A lower quality needs about 1\.2\s?Mbit\/\W?s, so it would keep stopping too\./.test(n)), JSON.stringify([...new Set(said)]));
  assert.ok(!said.some((n) => n.includes('graphics card')), 'no refusal words where nothing was refused');
});

// ---------- D1: a gone session's playlist, asked for by a paused tab

const GONE = 'This playback ended on your NAS. Press Play to go on from 5:00.'; // day 19: Play goes on from the frame (paused at 5:00)
const keepalives = (fn, ms) => ms === 30000 || fn.toString().includes('stuckSince'); // the paused keep-alive and the watchdog
const playlistAsks = (t) => t.calls.filter((c) => /\/hls\/s0\/index\.m3u8$/.test(c.url)).length;

test('D1. the iPhone app paused, its session gone on the NAS (every keep-alive 404): asked 3 times, then the words, and nothing more (before: every 30 s, all night)', async () => {
  const { t, v } = await iphoneApp({ intervals: keepalives });
  v.paused = true; v.emit('pause'); await t.flush();
  const base = playlistAsks(t); // the load's own
  await t.advance(30_000);
  assert.equal(playlistAsks(t) - base, 1, 'the keep-alive while the session lives');
  t.nas.end('s0', 'delete'); // a NAS restart, the idle reaper: gone
  const asked = t.requests.length;
  await t.advance(10 * 60_000);
  assert.equal(playlistAsks(t) - base, 1 + 3, `3 asks of the gone session in 10 minutes: ${playlistAsks(t) - base - 1}`);
  assert.equal(t.note(), GONE);
  assert.equal(t.requests.length, asked, 'nothing started by itself');
  assert.ok(v.paused, 'still paused');
  v.currentTime = 312;
  v.paused = false; v.emit('play'); await t.flush(); await t.answer();
  assert.equal(t.requests.length, asked + 1, 'Play starts a new session');
  assert.ok(Math.abs(t.start(t.requests.at(-1)) - 312) < 7, `where the film stands: ${t.requests.at(-1).path}`);
  assert.notEqual(t.note(), GONE, 'the words go with the new start');
});

test('D1. guards: a 200 between two 404s starts the count again; desktop Chrome\'s event session keeps its rule (one 404: Reconnecting, as before)', async () => {
  const { t, v } = await iphoneApp({ intervals: keepalives });
  v.paused = true; v.emit('pause'); await t.flush();
  const status = t.nas.status.bind(t.nas);
  let answers = [404, 404, 200, 404, 404];
  t.nas.status = (id) => (answers.length ? { status: answers.shift() } : status(id));
  await t.advance(5 * 30_000);
  assert.notEqual(t.note(), GONE, 'two 404s, a 200, two 404s: not gone');
  answers = [404];
  await t.advance(30_000);
  assert.equal(t.note(), GONE, 'the third in a row');

  const c = harness.player({ intervals: keepalives, watchdog: true, mediaEvents: true, position: 600, nas: harness.fakeNas({ others: [] }) });
  await c.open(); await c.answer();
  const cv = c.video();
  cv.readyState = 4; cv.paused = false; cv.emit('play'); cv.emit('playing'); await c.flush();
  cv.paused = true; cv.emit('pause'); await c.flush();
  c.nas.end('s0', 'delete');
  const asked = c.requests.length;
  await c.advance(31_000);
  assert.ok(c.requests.length > asked || /Reconnecting/.test(c.note()), `the event path's own rule: ${c.note()} ${c.requests.slice(asked).map((r) => r.path)}`);
  assert.notEqual(c.note(), GONE);
});

// ---------- P1: the family's path (search -> Get & play -> the hand-off between screens)

test('P1. hand-off: on the iPhone app at 350 kbit/s, every point saved through holds is the frame on screen, never ahead (the next screen resumes where this one stood)', async () => {
  const { t, v } = await iphoneApp();
  const shown = [];
  const run = await greedyLink(t, { kbps: 350, bytes: 525_000, seconds: 90, onTick: () => shown.push([t.now(), v.currentTime]) });
  assert.ok(run.notes.some((n) => HOLD.test(n.note)), 'held');
  const on = (s) => { const before = shown.filter(([at]) => at <= s.at); return before.length ? before.at(-1)[1] : 300; };
  assert.ok(t.saves.length >= 4, `saved: ${t.saves.length}`);
  for (const s of t.saves) assert.ok(s.position <= on(s) + 0.3, `saved ${s.position}, on screen ${on(s)}`);
  assert.ok(Math.abs(t.saves.at(-1).position - v.currentTime) < 10.5, `the last save ${t.saves.at(-1).position} near the frame ${v.currentTime}`);
});
