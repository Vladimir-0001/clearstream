'use strict';
// Day 19: player (docs/IOS-PLAYBACK.md "Day 19: player"). The real openPlayer in the shared harness
// (tests/player_harness.js) on the virtual clock. The iPhone app's greedy feed is modelled as in tests/d17_player2.cjs
// (`iphoneApp`, `greedyLink`, copied here with a WebKit option: the first frame waits for the next part).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d19_player.cjs
// T1  T19-1 (triage): after a server restart, a gone session is asked for a bounded number of times, and Play goes on
//     at the frame with a new session and true words; the family's path: the saved point is the frame, never ahead
// U5  U18-5: the wait's figures count the whole wait and never go down (a WebKit start over two parts, a WebKit seek
//     over three, the hold's "N s ready")
// L3  U18-8's second half: "A lower quality needs about X" is left out where the lower quality wouldn't need less
// P1  #237: back on a paused player, a newer place saved on another screen wins (never re-saved over); a player
//     reopened on its own unsent newer place never goes back to the older NAS place it beat
// A4  a session ask that never answers: given up at 20 s with true words, asked again, then the card; a late answer's
//     session is ended
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const APPLE = { vendor: 'Apple Computer, Inc.', userAgent: 'Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 clearstream-app' };
const low = (r) => /[?&]quality=low(&|$)/.test(r.path);
const HOLD = /Building up (\d+) s so it stops less often: (\d+) s ready\./;
const fireDoc = async (t, name) => { for (const fn of t.docListeners.get(name) || []) fn({}); await t.flush(); };
const hide = async (t) => { t.document.hidden = true; t.document.visibilityState = 'hidden'; await fireDoc(t, 'visibilitychange'); };
const show = async (t) => { t.document.hidden = false; t.document.visibilityState = 'visible'; await fireDoc(t, 'visibilitychange'); };
const shares = (notes, re) => notes.map((n) => re.exec(n.note ?? n)).filter(Boolean).map((m) => +m[1]);
const nonDecreasing = (xs) => xs.every((x, i) => i === 0 || x >= xs[i - 1]);

// The iPhone app (WebKit, ManagedMediaSource) on its greedy path: hls.js on the whole-film timeline, fed by a feed of
// our own (`t.feed`). As tests/d17_player2.cjs's, with t.saves (the PUTs of the watch point).
async function iphoneApp({ position = 300, info = {}, played = true, intervals = undefined, watchdog = true, saved = null } = {}) {
  const t = harness.player({ watchdog, intervals, mediaEvents: true, recordClasses: true, position, saved, limit: 7200,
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
  t.deletes = [];
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && /^\/api\/playback\//.test(url)) t.saves.push({ at: t.now(), ...(opts.json ?? {}) });
    if (opts.method === 'DELETE') t.deletes.push(url);
    return api(url, opts);
  };
  const v = t.video();
  v.currentTime = position;
  if (played) { v.readyState = 4; v.paused = false; v.emit('play'); v.emit('playing'); await t.flush(); }
  return { t, v };
}

// tests/d17_player2.cjs's greedyLink, plus `holdFirst`: before the first frame the element plays only once that many
// parts are in (WebKit's decoder holds its first frame for the next part: "Day 18: player 2", item 1).
async function greedyLink(t, { kbps, bytes, duration = 6, seconds, ahead = 0, step = 250, headersMs = 100, until = () => false,
  onTick = null, holdFirst = 1 }) {
  const v = t.video(), began = t.now(), end = began + seconds * 1000, perf = () => t.ctx.performance.now();
  let feedNow = t.feed, landed = 0, framed = !!t.ctx.state.player && v.readyState >= 4 && !v.paused;
  const onBytes = (got) => (feedNow.options.onBytes ?? (() => {}))(got);
  let at = v.currentTime || 0, to = Math.floor(at / duration) * duration + ahead, current = null, stopped = null, moving = t.now(), held = false;
  if (ahead === 0) to = at;
  const from = at, stops = [], plays = [], notes = [], ranges = [[at, to]];
  const showRanges = () => { v.buffered = { length: ranges.length, start: (i) => ranges[i][0], end: (i) => ranges[i][1] }; };
  const ask = (kind) => {
    const i = Math.round(to / duration), size = kind === 'init' ? 2000 : bytes;
    t.feed.askedAt = t.now();
    return { i, kind, size, asked: t.now(), first: 0, loaded: 0 };
  };
  showRanges();
  while (t.now() < end && !until(t)) {
    if (Math.abs(v.currentTime - at) > 0.001) { at = v.currentTime; v.emit('seeking'); v.emit('seeked'); }
    if (t.feed !== feedNow) { feedNow = t.feed; current = null; ranges.splice(0, ranges.length, [at, at]); to = at; showRanges(); }
    if (!current) current = ask('init');
    if (!current.first && t.now() - current.asked >= headersMs) {
      current.first = perf();
      t.feed.askedAt = 0;
      onBytes({ i: current.i, kind: current.kind, first: current.first, loaded: 0, size: current.size, done: 0, duration: current.kind === 'media' ? duration : 0 });
    } else if (current.first) {
      current.loaded = Math.min(current.size, current.loaded + Math.floor((kbps * step) / 8));
      const done = current.loaded >= current.size ? perf() : 0;
      onBytes({ i: current.i, kind: current.kind, first: current.first, loaded: current.loaded, size: current.size, done, duration: current.kind === 'media' ? duration : 0 });
      if (done && current.kind === 'init') current = ask('media');
      else if (done) {
        const frag = { start: to, duration, sn: current.i, type: 'main', stats: { loaded: current.size, total: current.size, loading: { start: perf(), first: perf(), end: perf() } } };
        t.client().fire(t.Hls.Events.FRAG_LOADING, { frag });
        t.client().fire(t.Hls.Events.FRAG_LOADED, { frag });
        ranges.at(-1)[1] = to += duration; showRanges(); current = null; landed++;
        if (v.paused && v.readyState < 4 && (framed || landed >= holdFirst)) { v.readyState = 4; v.emit('canplay'); }
      }
    }
    const reach = ranges.find(([a, b]) => a <= at + 0.001 && at < b + 0.001)?.[1] ?? at;
    const may = framed || landed >= holdFirst;
    if (!v.paused && may && at + step / 1000 <= reach + 1e-9) {
      if (stopped !== null) {
        stops.push((t.now() - stopped) / 1000);
        stopped = null;
        moving = t.now();
        if (!held) { v.readyState = 4; v.emit('playing'); }
      } else if (!framed) { v.readyState = 4; v.emit('playing'); }
      framed = true;
      held = false;
      at += step / 1000; v.currentTime = at; v.emit('timeupdate');
    } else if (stopped === null) {
      plays.push((t.now() - moving) / 1000);
      stopped = t.now();
      held = v.paused;
      if (!v.paused && framed) { v.readyState = 2; v.emit('waiting'); }
    } else if (v.paused) held = true;
    await t.advance(step, { answer: true });
    onTick?.(t);
    if (notes.at(-1)?.note !== t.note()) notes.push({ s: (t.now() - began) / 1000, note: t.note() });
  }
  return { stops, plays, notes, played: at - from, seconds: (t.now() - began) / 1000, framed };
}

// ---------- T1: T19-1, a server restart under a paused or hidden player

const keepalives = (fn, ms) => ms === 30000 || fn.toString().includes('stuckSince') || fn.toString().includes('playing=1');
const statsAsks = (t, s = 's0') => t.calls.filter((c) => new RegExp(`/hls/${s}/stats`).test(c.url)).length;
const playlistAsks = (t, s = 's0') => t.calls.filter((c) => new RegExp(`/hls/${s}/index\\.m3u8$`).test(c.url)).length;

test('T1. the iPhone app back after a restart while it was away (parked, then gone): Play starts a new session at once at the frame, with no "Reconnecting…", and every save is the frame (before: played on a dead session)', async () => {
  const { t, v } = await iphoneApp({ intervals: keepalives, watchdog: false });
  v.currentTime = 312; v.emit('timeupdate');
  v.paused = true; v.emit('pause'); await t.flush();
  await hide(t); // parked (native VOD): the leave's POST …/park
  assert.ok(t.nas.parked().includes('s0'), `parked: ${t.nas.log}`);
  t.nas.end('s0', 'delete'); // the NAS restarted: every session gone
  await t.advance(120_000); // away (a frozen page asks nothing; this one's probes skip a parked session)
  const asked = t.requests.length;
  await show(t); // the return's probe: 404
  assert.equal(playlistAsks(t), 2, 'the load\'s ask and the return\'s probe');
  const saved = t.saves.length;
  v.paused = false; v.emit('play'); await t.flush();
  assert.equal(t.requests.length, asked + 1, `Play asks for a new session at once: ${t.requests.slice(asked).map((r) => r.path)}`);
  assert.ok(Math.abs(t.start(t.requests.at(-1)) - 312) < 0.01, `at the frame: ${t.requests.at(-1).path}`);
  await t.answer();
  assert.doesNotMatch(t.note(), /Reconnecting|ended on your NAS/, t.note());
  // The family's path: every point saved from the return on is the frame on screen (the next screen resumes there).
  const after = t.saves.slice(saved).map((s) => s.position);
  assert.ok(after.length && after.every((x) => Math.abs(x - 312) < 0.01), `saves: ${after}`);
});

test('T1. playing the stored film from the device on a gone session: its /stats asked 3 times, then nothing for 10 minutes, and the film plays on (before: every 10 s for the rest of it)', async () => {
  const { t, v } = await iphoneApp({ intervals: keepalives, watchdog: false });
  t.nas.end('s0', 'delete');
  const asked = t.requests.length;
  for (let s = 0; s < 600; s += 1) { v.currentTime += 1; v.emit('timeupdate'); await t.advance(1000); }
  assert.equal(statsAsks(t), 3, `asks of the gone session in 10 minutes: ${statsAsks(t)}`);
  assert.equal(t.requests.length, asked, 'nothing started under a film that plays');
  assert.ok(!v.paused, 'plays on');
  assert.equal(t.note(), '', 'no words over a film that plays');
  v.paused = true; v.emit('pause'); await t.flush();
  v.paused = false; v.emit('play'); await t.flush();
  assert.equal(t.requests.length, asked + 1, 'its next Play starts a new session');
  assert.ok(Math.abs(t.start(t.requests.at(-1)) - v.currentTime) < 0.01, t.requests.at(-1).path);
});

test('T1. paused, gone: the words say Play goes on from the frame, with its time, and Play starts there (before: "Press Play to start again")', async () => {
  const { t, v } = await iphoneApp({ position: 454, intervals: keepalives, watchdog: false });
  v.paused = true; v.emit('pause'); await t.flush();
  t.nas.end('s0', 'delete');
  await t.advance(5 * 60_000);
  assert.equal(t.note(), 'Playback stopped. Press Play to go on from 7:34.');
  assert.equal(playlistAsks(t) - 1, 3, 'asked 3 times, then nothing');
  const asked = t.requests.length;
  v.paused = false; v.emit('play'); await t.flush();
  assert.equal(t.requests.length, asked + 1);
  assert.ok(Math.abs(t.start(t.requests.at(-1)) - 454) < 0.01, t.requests.at(-1).path);
});

test('T1. guards: a 404 then a 200 (a NAS that answered once while starting) keeps the session for Play; desktop Chrome keeps its one-404 rule (a new session at once, "Reconnecting…")', async () => {
  const { t, v } = await iphoneApp({ intervals: keepalives, watchdog: false });
  v.paused = true; v.emit('pause'); await t.flush();
  const status = t.nas.status.bind(t.nas);
  let answers = [404, 200];
  t.nas.status = (id) => (answers.length ? { status: answers.shift() } : status(id));
  await t.advance(60_000);
  const asked = t.requests.length;
  v.paused = false; v.emit('play'); await t.flush();
  assert.equal(t.requests.length, asked, 'the session answered since: Play plays it');

  const c = harness.player({ intervals: keepalives, watchdog: false, mediaEvents: true, position: 600, nas: harness.fakeNas({ others: [] }) });
  await c.open(); await c.answer();
  const cv = c.video();
  cv.readyState = 4; cv.paused = false; cv.emit('play'); cv.emit('playing'); await c.flush();
  cv.paused = true; cv.emit('pause'); await c.flush();
  c.nas.end('s0', 'delete');
  const before = c.requests.length;
  await c.advance(31_000);
  assert.equal(c.requests.length, before + 1, 'a new session at once (sandbox c1: one 404, then the new session held paused)');
  assert.equal(c.note(), 'Reconnecting…');
  answers = [];
});

// ---------- U5: U18-5, counts that only go up

const START_SHARE = /Starting takes longer: (\d+) % of the start is in\./; // day 19 review fix 4 (was "of its first part")
const PART_SHARE = /Loading this part takes longer: (\d+) % of it is in\./;

test('U5. a WebKit start that needs two parts before its first frame (600 kbit/s against 700, 7 s each): one share for both, never down (before: 0 → 99 %, then held there while the second came)', async () => {
  // (Parts of 7 s: the greedy feed's own START_STALL_MS, 8 s with data and no picture, would give the feed up first on
  // a longer second part; unchanged, see the doc's limits.)
  const { t } = await iphoneApp({ position: 0, played: false, info: { duration: 270, rates: { auto: null, low: 1170000 } } });
  const run = await greedyLink(t, { kbps: 600, bytes: 525_000, seconds: 20, holdFirst: 2 });
  assert.ok(run.framed, 'the first frame once both parts are in');
  assert.equal(t.requests.length, 1, 'one session: no restart');
  const said = shares(run.notes, START_SHARE);
  assert.ok(said.length >= 4, `the start's share: ${JSON.stringify(run.notes)}`);
  assert.ok(nonDecreasing(said), `never down: ${said}`);
  const firstPartEnd = run.notes.findIndex((n) => n.s > 7.4);
  const early = shares(run.notes.slice(0, firstPartEnd), START_SHARE);
  assert.ok(Math.max(...early) <= 50, `the first of two parts is about half of it: ${early}`);
  assert.ok(Math.max(...said) >= 90, `and near the end of the second, near the whole: ${said}`);
  // Day 19 review fix 4: the share is of both parts, so the words never call it the first part's (before: "50 % of its
  // first part is in" with that part wholly in).
  assert.ok(!run.notes.some((n) => /of its first part is in/.test(n.note)), JSON.stringify(run.notes.map((n) => n.note)));
});

test('U5. a WebKit seek that needs three parts at 350 kbit/s (12 s each): one share for the wait, never down (before: 73 → 96 → 2 → 95 → 0 → 97 %, s350a)', async () => {
  const { t, v } = await iphoneApp({ position: 300 });
  await greedyLink(t, { kbps: 350, bytes: 525_000, seconds: 20, ahead: 12 }); // a history: the link measured
  const perf = () => t.ctx.performance.now(), onBytes = (got) => t.feed.options.onBytes(got);
  v.paused = false; v.seeking = true; v.currentTime = 120; v.readyState = 1; v.emit('seeking'); await t.flush();
  const notes = [];
  for (let part = 0; part < 3; part++) {
    const i = 20 + part, size = 525_000, first = perf();
    let loaded = 0;
    // hls.js asks the feed's loader for the part (WebKit lands only once the next is in: never FRAG_LOADED here).
    t.client().fire(t.Hls.Events.FRAG_LOADING, { frag: { start: 120 + 6 * part, duration: 6, sn: i, type: 'main', stats: { loaded: 0, total: size, loading: { start: first, first: 0 } } } });
    onBytes({ i, kind: 'media', first, loaded, size, done: 0, duration: 6 });
    while (loaded < size) {
      loaded = Math.min(size, loaded + Math.floor((350 * 250) / 8));
      onBytes({ i, kind: 'media', first, loaded, size, done: loaded >= size ? perf() : 0, duration: 6 });
      await t.advance(250);
      if (notes.at(-1) !== t.note()) notes.push(t.note());
    }
    await t.advance(250); // the next part's ask
  }
  const said = shares(notes, PART_SHARE);
  assert.ok(said.length >= 6, `the seek's share: ${JSON.stringify([...new Set(notes)])}`);
  assert.ok(nonDecreasing(said), `never down: ${said}`);
  assert.ok(said[0] <= 10 && Math.max(...said) >= 90, `from the start of the wait to near its end: ${said}`);
  v.seeking = false; v.readyState = 4; v.emit('seeked'); v.emit('playing'); await t.flush();
  assert.doesNotMatch(t.note(), PART_SHARE, 'gone when it lands');
});

test('U5. the hold\'s "N s ready" never steps back for a sub-second dip (before: "6 s ready", then "5 s ready", s350d)', async () => {
  const { t, v } = await iphoneApp();
  let dipped = false, after = [];
  await greedyLink(t, { kbps: 350, bytes: 525_000, seconds: 90, onTick: () => {
    const m = HOLD.exec(t.note());
    if (dipped && m) after.push(+m[2]);
    if (!dipped && m && +m[2] >= 1 && v.buffered.length) {
      dipped = true; // the paused clock or the buffer's edge moves 0.4 s (WebKit's MMS)
      const b = v.buffered;
      v.buffered = { length: b.length, start: b.start, end: (i) => b.end(i) - 0.4 };
      after.push(+m[2]);
    }
  } });
  assert.ok(dipped, 'a hold came');
  const first = after[0];
  const sameHold = after.slice(0, after.findIndex((x, i) => i > 0 && x === 0) >>> 0 || after.length);
  assert.ok(sameHold.every((x) => x >= first), `never below ${first} s in that hold: ${sameHold}`);
});

// ---------- L3: the lower quality's need, named only where it is less

// A copy whose own need is about 1.1 Mbit/s (2 s fragments of 275 kB), its lower quality 1.17 Mbit/s (rates.low), on
// desktop Chrome (event HLS) from 1:00.
async function copyChrome(info = {}, kbits = 1100) {
  const t = harness.player({ watchdog: true, mediaEvents: true, position: 60, limit: 7200,
    info: { mode: 'remux', convertible: true, duration: 600, rates: { auto: null, low: 1170000 }, ...info },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: t.start(r), timeline: 'event', quality: low(r) ? 'low' : 'auto' }) });
  await t.open(); await t.answer();
  const v = t.video();
  v.readyState = 4; v.paused = false; v.emit('play'); v.emit('playing'); await t.flush();
  return { t, v, bytes: (kbits * 1000 * 2) / 8 };
}
const NO_HELP = /A lower quality needs about/;

test('L3. U18-8: a copy needing 1.1 Mbit/s at 350 kbit/s: the slow words leave out "A lower quality needs about 1.2 Mbit/s, so it would keep stopping too" (before: said beside "(350 kbit/s of 1.1 Mbit/s)")', async () => {
  const { t, bytes } = await copyChrome();
  const run = await t.slowLink({ kbps: 350, bytes, seconds: 80 });
  const said = [...new Set(run.notes.map((n) => n.note))];
  assert.ok(said.some((n) => /slower than this film needs \(\d+\s?kbit\/\W?s of 1\.1\s?Mbit\/\W?s\)/.test(n)), JSON.stringify(said));
  assert.ok(!said.some((n) => NO_HELP.test(n)), `no lower quality named: ${JSON.stringify(said.filter((n) => NO_HELP.test(n)))}`);
  assert.ok(said.some((n) => n.includes('A lower quality wouldn’t need less, so it would keep stopping too.')), 'the reason, without a figure');
});

test('L3. guards: a 2.1 Mbit/s copy at 350 kbit/s still names it (it would need less, and still too much); the start\'s "Lower, under Quality" is left out where it wouldn\'t need less', async () => {
  const heavy = await copyChrome({}, 2100);
  const run = await heavy.t.slowLink({ kbps: 350, bytes: heavy.bytes, seconds: 60 });
  assert.ok(run.notes.some((n) => /A lower quality needs about 1\.2\s?Mbit\/\W?s, so it would keep stopping too\./.test(n.note)), 'as day 12');

  // The iPhone app's start at 700 kbit/s: a 1.1 Mbit/s copy (6 s parts of 825 kB): the lower quality's 1.17 isn't less.
  const { t } = await iphoneApp({ position: 0, played: false, info: { duration: 270, rates: { auto: null, low: 1170000 } } });
  const start = await greedyLink(t, { kbps: 700, bytes: 825_000, seconds: 12 });
  const words = start.notes.map((n) => n.note).filter((n) => /Starting takes longer/.test(n));
  assert.ok(words.length, JSON.stringify(start.notes));
  assert.ok(words.every((n) => !/Lower, under Quality/.test(n)), JSON.stringify(words));
  // ...and a 2.1 Mbit/s one there, where it would need less: day 24, Auto asks for it itself from the first part's bytes
  // (docs/STREAMING.md "Day 24: adaptive quality, first step"; before: offered, "Lower, under Quality").
  const h2 = await iphoneApp({ position: 0, played: false, info: { duration: 270, rates: { auto: null, low: 1170000 } } });
  const s2 = await greedyLink(h2.t, { kbps: 700, bytes: 1_575_000, seconds: 12 });
  assert.ok(h2.t.requests.some((r) => /[?&]quality=low(&|$)/.test(r.path) && /[?&]only_low=true(&|$)/.test(r.path)), JSON.stringify(h2.t.requests.map((r) => r.path)));
  assert.ok(!s2.notes.some((n) => /Lower, under Quality/.test(n.note)), JSON.stringify(s2.notes));
});

// ---------- A4: a session ask that never answers

// Day 23, U23-5: no claim of whose it is when the page can't tell (before: "Your NAS didn't answer within 20 s…").
// Day 23 review (N2): here the NAS's /healthz answers, so the page can tell: the NAS's work, as whose() says.
const LATE = 'Your library is slow to answer. Still loading…';

test('A4. a start whose session ask never answers: at 20 s the words say so and it asks again, then the card "took too long" (before: "Preparing playback…" and the spinner for good); a late answer\'s session is ended', async () => {
  const t = harness.player({ watchdog: true, mediaEvents: true, position: 0, limit: 7200 });
  const deletes = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { if (opts.method === 'DELETE') deletes.push(url); return api(url, opts); };
  await t.open();
  assert.equal(t.requests.length, 1);
  await t.advance(19_000, { answer: false });
  assert.equal(t.requests.length, 1, 'waited for 19 s');
  await t.advance(1_500, { answer: false });
  assert.equal(t.note(), LATE);
  await t.advance(2_000, { answer: false });
  assert.equal(t.requests.length, 2, 'asked again');
  // The first ask answers now, late: its session is ended at once.
  t.requests[0].resolve({ session: 'late0', playlist: '/api/media/hls/late0/index.m3u8', start: 0, timeline: 'event' });
  await t.flush();
  assert.deepEqual(deletes, ['/api/media/hls/late0'], 'the late session is ended');
  await t.advance(120_000, { answer: false });
  const card = t.card();
  assert.ok(card, `a card in the end: ${t.note()} (${t.requests.length} asks)`);
  assert.equal(card.title, 'Couldn’t start playing');
  assert.match(card.text, /took too long/);
  assert.ok(t.requests.length <= 4, `bounded asks: ${t.requests.length}`);
});

test('A4. after the first frame: a restart\'s reload whose ask hangs says the slow answer\'s words, then at 20 s that it asks again at the same point, and holds the frame once one answers; an answer in time is untouched', async () => {
  // Desktop Chrome paused at 10:10, its session gone (the keep-alive's 404: a new session at once, sandbox c1), and the
  // NAS then hangs on that ask.
  const t = harness.player({ intervals: keepalives, watchdog: true, mediaEvents: true, position: 600, limit: 7200, nas: harness.fakeNas({ others: [] }) });
  await t.open(); await t.answer();
  const v = t.video();
  v.currentTime = 10; v.readyState = 4; v.paused = false; v.emit('play'); v.emit('playing'); await t.flush();
  v.paused = true; v.emit('pause'); await t.flush();
  t.nas.end('s0', 'delete');
  const asked = t.requests.length;
  await t.advance(31_000, { answer: false });
  assert.equal(t.requests.length, asked + 1, `the reload asked: ${t.requests.map((r) => r.path)}`);
  const since = t.now();
  await t.advance(6_000, { answer: false });
  assert.equal(t.note(), 'Reconnecting…', 'the restart\'s own words while it waits (the slow answer\'s never cover them)');
  await t.advance(20_000 - (t.now() - since) + 500, { answer: false });
  assert.equal(t.note(), LATE);
  await t.advance(3_000, { answer: false });
  assert.equal(t.requests.length, asked + 2, 'asked again');
  assert.ok(Math.abs(t.start(t.requests.at(-1)) - 610) < 0.01, `at the same point: ${t.requests.at(-1).path}`);
  await t.answer();
  assert.ok(!t.card(), JSON.stringify(t.card()));
  assert.ok(v.paused, 'still paused, as the viewer left it');

  const quick = harness.player({ mediaEvents: true, position: 600, limit: 7200 }); // no watchdog: the limit's timer alone
  await quick.open();
  await quick.advance(5_000, { answer: false });
  await quick.answer(); await quick.plays(5);
  await quick.advance(30_000, { answer: false });
  assert.equal(quick.requests.length, 1, 'a 5 s answer: nothing asked again');
  assert.doesNotMatch(quick.note(), /didn’t answer/);
});

// Day 19 review fixes (docs/IOS-PLAYBACK.md "Day 19: review fixes", item 1). The harness's session asks now honour
// their `signal` as app.js's api() does: an aborted ask rejects with an AbortError and its answer is never handed over.
test('R1. a NAS hung for 25 s: the abandoned ask\'s late answer is heard and its session ended (before: the ask was aborted at 20 s, so its DELETE could never run); an answer after 60 s is the reaper\'s; the session in use is never ended', async () => {
  const t = harness.player({ watchdog: true, mediaEvents: true, position: 0, limit: 7200 });
  const deletes = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { if (opts.method === 'DELETE') deletes.push(url); return api(url, opts); };
  await t.open();
  await t.advance(22_000, { answer: false });
  assert.equal(t.requests.length, 2, 'given up at 20 s and asked again');
  // The NAS comes back at 25 s and answers both asks: the first one's session is ended, the second plays.
  await t.advance(3_000, { answer: false });
  t.requests[0].resolve({ session: 'late0', playlist: '/api/media/hls/late0/index.m3u8', start: 0, timeline: 'event' });
  await t.flush();
  assert.deepEqual(deletes, ['/api/media/hls/late0'], 'the late session is ended');
  t.requests[1].resolve({ session: 'live1', playlist: '/api/media/hls/live1/index.m3u8', start: 0, timeline: 'event' });
  await t.flush(); await t.plays(5);
  assert.doesNotMatch(t.note(), /didn’t answer/, 'the words go once it plays');
  assert.deepEqual(deletes, ['/api/media/hls/late0'], 'the playing session is not ended');

  // Never answered for 60 s: the ask is aborted then (its connection freed), and nothing is ended for it.
  const u = harness.player({ watchdog: true, mediaEvents: true, position: 0, limit: 7200 });
  const ends = [], outcome = [];
  const uApi = u.ctx.api;
  u.ctx.api = (url, opts = {}) => {
    if (opts.method === 'DELETE') ends.push(url);
    const asked = uApi(url, opts);
    if (url.includes('/hls?')) asked.then(() => outcome.push('answered'), (ex) => outcome.push(ex.name));
    return asked;
  };
  await u.open();
  await u.advance(59_000, { answer: false });
  await u.flush();
  assert.equal(outcome[0], undefined, 'still heard at 59 s (no abort at the 20 s limit)');
  await u.advance(1_500, { answer: false });
  await u.flush();
  assert.equal(outcome[0], 'AbortError', 'aborted at 60 s');
  u.requests[0].resolve({ session: 'gone0', playlist: '/api/media/hls/gone0/index.m3u8', start: 0, timeline: 'event' });
  await u.flush();
  assert.deepEqual(ends, [], 'an answer after the abort never reaches the player');

  // The NAS hands the late ask the session the newer ask already plays (a reused copy): never ended.
  const w = harness.player({ watchdog: true, mediaEvents: true, position: 0, limit: 7200 });
  const wEnds = [];
  const wApi = w.ctx.api;
  w.ctx.api = (url, opts = {}) => { if (opts.method === 'DELETE') wEnds.push(url); return wApi(url, opts); };
  await w.open();
  await w.advance(22_000, { answer: false });
  const same = { session: 'same', playlist: '/api/media/hls/same/index.m3u8', start: 0, timeline: 'event' };
  w.requests[1].resolve(same); await w.flush();
  w.requests[0].resolve(same); await w.flush();
  assert.deepEqual(wEnds, [], 'the session in use stays');
});

// #237 (bugfinder, lost progress): a film paused on the phone, watched further on another screen, then the phone back.
// The return saved the phone's older place with a fresh stamp (save(true)), over the newer one, so it was lost
// everywhere. Now a paused player back asks the server first and goes to a newer place saved elsewhere meanwhile.
async function pausedAway(there) {
  const { t, v } = await iphoneApp({ position: 300, info: { duration: 3600 } });
  const api = t.ctx.api, saves = t.saves;
  let elsewhere = null;
  t.ctx.api = (url, opts = {}) => {
    if (!opts.method && url === '/api/playback/1' && elsewhere) return Promise.resolve(elsewhere);
    return api(url, opts);
  };
  await t.advance(5000); v.currentTime = 305;
  v.pause(); await t.flush();
  await hide(t);
  await t.advance(60_000);
  elsewhere = there(t);
  const before = saves.length;
  await show(t); await t.advance(3000);
  return { t, v, back: saves.slice(before) };
}

test('#237: back on a paused player, a newer place saved on another screen wins; nothing older is saved over it', async () => {
  const { v, back } = await pausedAway((t) => ({ position: 1500, duration: 3600, updated_at: t.now() / 1000, server_time: t.now() / 1000 }));
  assert.ok(Math.abs(v.currentTime - 1500) < 1, `shows the newer place (at ${v.currentTime})`);
  assert.deepEqual(back.filter((s) => Math.abs(s.position - 305) < 2), [], 'the older place is never saved over it');
});

// #237 follow-up (lead, from Solid tests' d32 reading): catchUp moved to any NAS place newer than this player's last
// stamp, and a player that hasn't saved yet has none. The phone watched on offline (its place stayed unsent, on the
// phone), was reopened on that newer place, and went away before the film was placed: its away-save had no place yet.
// Placed while away, back paused: it went to the older NAS place it had beaten and saved that over its own.
async function reopenedAway(elsewhere) {
  const START = 1_700_000_000;
  const t = harness.player({ apple: true, watchdog: true, info: { mode: 'transcode', duration: 3600 },
    session: (r, i) => ({ session: 's' + i, playlist: '/api/media/hls/s' + i + '/index.m3u8', start: 0, timeline: 'vod' }) });
  // The phone's unsent place (900, 30 s ago) beats the NAS's (300, 10 min ago). The NAS keeps the newest save.
  t.storage.set('clearstream:resume:viewer:1', JSON.stringify({ position: 900, duration: 3600, updated_at: START - 30 }));
  let nas = { position: 300, duration: 3600, updated_at: START - 600 };
  const saves = [], api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (url !== '/api/playback/1') return api(url, opts);
    if (opts.method === 'PUT') {
      const j = opts.json ?? {};
      saves.push(j.position);
      if (!(nas.updated_at > j.observed_at)) nas = { position: j.position, duration: 3600, updated_at: j.observed_at };
      return Promise.resolve(null);
    }
    return Promise.resolve({ ...nas, server_time: t.now() / 1000 });
  };
  await t.open(); await t.answer();
  const v = t.video();
  assert.equal(t.start(t.requests.at(-1)), 900, 'opened on the phone\'s own newer place');
  await hide(t);
  assert.deepEqual(saves, [], 'away before it was placed: nothing to save yet');
  v.duration = 3600; v.readyState = 1; v.emit('loadedmetadata'); await t.flush();
  v.paused = true;
  if (elsewhere) nas = { position: elsewhere, duration: 3600, updated_at: t.now() / 1000 };
  await show(t); await t.advance(3000);
  return { saves, nas };
}

test('#237 follow-up: reopened on its own unsent newer place, placed while away, back paused: it stays and keeps it', async () => {
  const { saves, nas } = await reopenedAway(null);
  assert.deepEqual(saves.filter((x) => Math.abs(x - 300) < 2), [], 'the older NAS place is never saved over it');
  assert.ok(Math.abs(nas.position - 900) < 2, `the NAS keeps the newer place (has ${nas.position})`);
});

test('#237 follow-up guard: the same reopened phone, and another screen saves while it is away: that newer place wins', async () => {
  const { saves, nas } = await reopenedAway(1500);
  assert.ok(Math.abs(saves.at(-1) - 1500) < 2, `it goes to the other screen's place (saves ${saves})`);
  assert.ok(Math.abs(nas.position - 1500) < 2, `the NAS keeps the other screen's place (has ${nas.position})`);
});

// Solid's lost places (12-28; tests/exit_save_browser.js restoreRaces). The rule for both: a place that didn't change
// keeps the time it was really watched, and only times on the server's clock are compared. `nas` keeps the newest
// stamp, as the NAS does (a save stamped before the place there changes nothing); `skew` s: the phone's clock is that
// far ahead of the server's, and the open's answer had no server_time (the player never calibrated).
async function lostPlace({ skew = 0, failPause = false } = {}) {
  const server = (t) => t.now() / 1000 - skew;
  const { t, v } = await iphoneApp({ position: 300, info: { duration: 3600 },
    saved: skew ? { position: 300, duration: 3600, updated_at: 0 } : null });
  let nas = { position: 300, duration: 3600, updated_at: 0 }, failing = false;
  const sent = [], api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (url !== '/api/playback/1') return api(url, opts);
    if (opts.method !== 'PUT') return Promise.resolve({ ...nas, server_time: server(t) });
    const j = opts.json ?? {};
    sent.push({ position: j.position, observed_at: j.observed_at });
    if (failing) return Promise.reject(new TypeError('Failed to fetch'));
    const stamp = Math.min(j.observed_at, server(t));
    if (stamp >= nas.updated_at) nas = { position: j.position, duration: 3600, updated_at: stamp };
    return Promise.resolve(null);
  };
  await t.advance(5000); v.currentTime = 305;
  failing = failPause;
  v.pause(); await t.flush();
  failing = false;
  const paused = sent.at(-1);
  await t.advance(30_000);
  nas = { position: 1500, duration: 3600, updated_at: server(t) }; // another screen, during the pause
  return { t, v, sent, paused, nas: () => nas };
}

test('Solid case 2: a paused place hidden again keeps the time it was watched; a place saved elsewhere since stays', async () => {
  const { t, sent, paused, nas } = await lostPlace({ failPause: true });
  assert.equal(paused.position, 305, 'the pause saved its place (and the save failed on the way)');
  await hide(t); await t.advance(1000);
  const again = sent.filter((s) => s !== paused && s.position === 305);
  assert.ok(again.length, 'the place is sent again');
  assert.ok(again.every((s) => s.observed_at === paused.observed_at), `stamped when it was watched, not now (${again.map((s) => s.observed_at - paused.observed_at)} s later)`);
  assert.equal(nas().position, 1500, 'before: the unchanged place wrote over the newer one');
});

test('Solid case 2 guard: a place that moved is stamped anew', async () => {
  const { t, v, sent, paused } = await lostPlace();
  v.currentTime = 400; v.emit('seeked'); await t.flush();
  const moved = sent.filter((s) => s.position === 400);
  assert.ok(moved.length && moved.every((s) => s.observed_at > paused.observed_at + 20), 'a new place, a new time');
});

test('Solid case 1: opened without the server\'s clock on a phone 5 min fast, back paused: a place saved elsewhere since wins', async () => {
  const { t, v, sent, nas } = await lostPlace({ skew: 300 });
  await hide(t); await t.advance(30_000);
  nas().updated_at; // the other screen's place stands
  await show(t); await t.advance(3000);
  assert.ok(Math.abs(v.currentTime - 1500) < 1, `before: it stayed on its own place (at ${v.currentTime})`);
  assert.deepEqual(sent.filter((s) => s.position === 305 && s.observed_at - 300 > nas().updated_at), [], 'nothing older saved over it');
  assert.equal(nas().position, 1500);
});

test('Solid case 1 guard: the same fast phone, and the place there is older than its pause: it stays', async () => {
  const { t, v, nas } = await lostPlace({ skew: 300 });
  nas().updated_at -= 3600; // saved elsewhere an hour before this phone's pause
  await hide(t); await t.advance(30_000);
  await show(t); await t.advance(3000);
  assert.ok(Math.abs(v.currentTime - 305) < 1, `stays on its own newer place (at ${v.currentTime})`);
});

test('#237 guards: the server still has this screen\'s own place: saved as before', async () => {
  const { v, back } = await pausedAway(() => ({ position: 305, duration: 3600, updated_at: 0, server_time: 0 }));
  assert.ok(Math.abs(v.currentTime - 305) < 1);
  assert.ok(back.some((s) => Math.abs(s.position - 305) < 2), 'the return saves this place, as before');
});
