'use strict';
// Day 18: player 2 (docs/IOS-PLAYBACK.md "Day 18: player 2"), the owner's standing P0 ("a jump or a skip or a jitter
// that doesn't feel polished"). The real openPlayer in the shared harness (tests/player_harness.js) on the virtual clock,
// as the iPhone app plays: WebKit, hls.js on the whole-film timeline, fed by the greedy feed (its downloads told through
// its onBytes, as day 17's d17_player2.cjs models them).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d18_player2.cjs
// U1  U18-2: resumed at 5:00 on a 350 kbit/s link, WebKit holds its first frame with 6 s buffered until the next part
//     comes: no damage verdict (before: "This copy is damaged at 5:00. Re-encoding it…" at 6 s), the slow words; and
//     the damage rule still fires on real evidence (the bytes stop, or more came in and it still holds, a fast link;
//     day 26: its first answer is a silent fresh load at the spot)
// S2  U18-4: the feed's seek says "Loading…" from the press (before: 12.6 s of nothing at 700 kbit/s), its part's slow
//     words at 350 kbit/s, and a seek during a hold ends the hold and takes over its words
// P3  U18-3: Pause during a hold on the feed counts what loads meanwhile (before: blank for the whole pause)
// H4  U18-6: a WebKit seek that lands past its target 53 s after the press is sent back, so no save is ahead of the
//     frame on screen, and the next screen resumes there (the hand-off); the family's path
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const APPLE = { vendor: 'Apple Computer, Inc.', userAgent: 'Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 clearstream-app' };
const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const SLOW = /slower than this film needs/;
const HOLD = /Building up (\d+) s so it stops less often: (\d+) s ready\./;
const DAMAGED = /damaged/i;
const PART = /Loading this part takes longer: \d+ % of it is in\./;
const PAUSED = /^Loading ahead while paused(?:…|: (\d+)\s+s ready)$|^Loaded \d+\s+s ahead$/;
const stageOf = (t) => t.elements.filter((e) => /(^|\s)player-stage(\s|$)/.test(e.attrs.class ?? '')).at(-1);
const playButton = (t) => t.elements.find((e) => e.tag === 'button' && /player-touch-hide/.test(e.attrs.class ?? ''));
const bar = (t) => t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
const seekTo = async (t, to) => { const b = bar(t); b.value = to; b.emit('input'); b.emit('change'); await t.flush(); };
const forced = (t) => t.requests.filter((r) => /force=true/.test(r.path));

// The iPhone app on its greedy path (d17_player2.cjs's): `t.feed` is the feed the player made, `t.saves` its PUTs.
async function iphoneApp({ position = 300, info = {}, played = true } = {}) {
  const t = harness.player({ watchdog: true, mediaEvents: true, recordClasses: true, position, limit: 7200,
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

// The feed's downloads by hand (its onBytes): `done` a finished one that took `wire` s, `go` one on its way at `kbps`
// (each `tick` moves its bytes; `stopped` holds them), `land` hands it to hls.js (FRAG_LOADING + FRAG_LOADED) and
// returns its film time.
function feedWire(t) {
  const perf = () => t.ctx.performance.now(), on = (got) => (t.feed.options.onBytes ?? (() => {}))(got);
  const w = {
    flight: null,
    done(i, wire, bytes = 525_000, duration = 6) {
      const end = perf();
      on({ i, kind: 'media', first: end - wire * 1000, loaded: bytes, size: bytes, done: end, duration });
    },
    go(i, size, kbps, duration = 6, start = i * duration) {
      const frag = { start, duration, sn: i, type: 'main', stats: { loaded: 0, total: size, loading: { start: perf(), first: 0, end: 0 } } };
      w.flight = { i, size, kbps, duration, first: perf(), loaded: 0, stopped: false, frag };
      t.client().fire(t.Hls.Events.FRAG_LOADING, { frag }); // hls.js asked the feed for it, and waits on its download
      on({ i, kind: 'media', first: w.flight.first, loaded: 0, size, done: 0, duration });
    },
    tick(ms) {
      const f = w.flight;
      if (!f || f.stopped) return false;
      f.loaded = Math.min(f.size, f.loaded + Math.floor((f.kbps * ms) / 8));
      const done = f.loaded >= f.size ? perf() : 0;
      on({ i: f.i, kind: 'media', first: f.first, loaded: f.loaded, size: f.size, done, duration: f.duration });
      return !!done;
    },
    land(start) {
      const f = w.flight, frag = f.frag;
      w.flight = null;
      Object.assign(frag, { start });
      Object.assign(frag.stats, { loaded: f.size, loading: { start: frag.stats.loading.start, first: perf(), end: perf() } });
      t.client().fire(t.Hls.Events.FRAG_LOADED, { frag }); // the feed handed it over at once
    },
  };
  return w;
}

// ---------- U1 (U18-2): WebKit's held first frame on a slow resume is no damage

// Resumed at 5:00 (One-Piece HEVC: 6 s fragments of 525 kB, ~700 kbit/s of film); fragments 49 and 50 came at 350 kbit/s
// (12 s each), the element shows 300.00 with 294.1–306.02 buffered and doesn't move. The next (51) arrives at `kbps`;
// WebKit plays on once it is in unless `holds`. `stopAt`: its bytes stop there (s). Returns what was said, when.
async function heldResume({ kbps = 350, wire = 12, holds = false, stopAt = null, seconds = 30, flight = true, size = 525_000 } = {}) {
  const { t, v } = await iphoneApp({ position: 300 });
  Object.assign(v, { currentTime: 300, buffered: range(294.1, 306.02), readyState: 4, paused: false });
  const w = feedWire(t);
  w.done(49, wire); w.done(50, wire);
  if (flight) w.go(51, size, kbps);
  const began = t.now(), notes = [];
  // damaged: when the re-encode was asked (its words go with that load); acted: when the rule's first new session was
  // asked (day 26: a silent fresh load at the spot)
  const asked = t.requests.length;
  let landed = null, end = 306.02, damaged = null, acted = null;
  while (t.now() - began < seconds * 1000) {
    const s = (t.now() - began) / 1000;
    if (w.flight && stopAt !== null && s >= stopAt) w.flight.stopped = true;
    if (w.tick(250)) {
      w.land(end);
      end += 6; v.buffered = range(294.1, end);
      landed ??= s;
      w.go(52 + Math.round((end - 312.02) / 6), 525_000, kbps); // the feed fetches on
    }
    if (landed !== null && !holds && !v.paused && v.currentTime + 0.25 <= end) { v.currentTime += 0.25; v.emit('timeupdate'); }
    await t.advance(250, { answer: true });
    if (notes.at(-1)?.note !== t.note()) notes.push({ s, note: t.note() });
    if (damaged === null && forced(t).length) damaged = s;
    if (acted === null && t.requests.length > asked) acted = s;
  }
  return { t, v, notes, landed, damaged, acted };
}

test('U1. U18-2: WebKit resumed at 5:00 on 350 kbit/s holds its first frame with 6 s buffered while the next part arrives: no damage verdict, no re-encode, the slow words; then it plays on (before: "This copy is damaged at 5:00. Re-encoding it…" at 6 s)', async () => {
  const run = await heldResume();
  const said = run.notes.map((n) => n.note);
  assert.ok(!said.some((n) => DAMAGED.test(n)), `no damage verdict: ${JSON.stringify(run.notes)}`);
  assert.deepEqual(forced(run.t).map((r) => r.path), [], 'no re-encode (its words: "This copy is damaged at 5:00. Re-encoding it…")');
  assert.ok(run.landed >= 11 && run.landed <= 13, `the next part landed at ${run.landed} s`);
  const slow = run.notes.find((n) => SLOW.test(n.note));
  assert.ok(slow && slow.s <= 4, `the slow words while it waits: ${JSON.stringify(run.notes)}`);
  assert.match(slow.note, /\(3\d0\s?kbit\/\W?s of 700\s?kbit\/\W?s\)\. Waiting for more…/);
  assert.ok(run.v.currentTime > 310, `it played on once the part was in: at ${run.v.currentTime}`);
  assert.ok(!run.notes.some((n) => n.s > run.landed + 1.5 && n.s < run.landed + 6 && /Waiting for more/.test(n.note)), 'no "Waiting for more…" while it plays');
});

test('U1. the same after a seek on a 700 kbit/s link (keeps up; sandbox a700: "damaged at 5:00" 6 s after landing): no damage, it plays on once the next part is in', async () => {
  // Its fragments came in 5.6 s each (the link keeps up); the next is a larger one (650 kB: 7.4 s on the wire).
  const run = await heldResume({ kbps: 700, wire: 5.6, seconds: 20, size: 650_000 });
  assert.deepEqual(forced(run.t).map((r) => r.path), [], `no re-encode: ${JSON.stringify(run.notes)}`);
  assert.ok(run.landed >= 7 && run.landed <= 8, `the next part in at ${run.landed} s (past the rule's 6 s)`);
  assert.ok(run.v.currentTime > 310, `then it plays: ${run.v.currentTime}`);
  // Day 7's measure: slow only once this part has been on the wire longer than its film (6 s).
  assert.ok(!run.notes.some((n) => SLOW.test(n.note) && n.s < 6), `no slow words while the link keeps up: ${JSON.stringify(run.notes)}`);
});

test('U1. guards: the damage rule still fires on real evidence: the bytes stop arriving, more came in and it still holds, or a fast link', async () => {
  // The next part's bytes stop at 3 s: arriving no longer (6 s later), then the rule's 6 s.
  // Day 26 (F4): the rule's first answer to a held picture is a silent fresh load at the spot (d26_held.cjs: the
  // copy's verdict once it holds there again), so its time is when that load is asked.
  const silent = (run, label) => {
    assert.deepEqual(forced(run.t).map((r) => r.path), [], `${label}: no re-encode yet`);
    assert.equal(run.t.start(run.t.requests.at(-1)), 300, `${label}: a fresh load at 5:00`);
    assert.ok(!run.notes.some((n) => DAMAGED.test(n.note)), `${label}: no damage words: ${JSON.stringify(run.notes)}`);
  };
  const stopped = await heldResume({ stopAt: 3, seconds: 22 });
  assert.ok(stopped.acted >= 13 && stopped.acted <= 17, `the rule fires once the bytes stopped: ${stopped.acted} s, ${JSON.stringify(stopped.notes)}`);
  silent(stopped, 'stopped');
  // Review: on the feed too, a hold again at 5:00 after the fresh load is the copy's verdict (d26_held.cjs H2, hls.js)
  const st = stopped.t, sv = st.video(), asked = st.requests.length;
  await st.answer();
  Object.assign(sv, { currentTime: 300, readyState: 4, paused: false, buffered: range(298, 306.02) });
  sv.emit('loadedmetadata'); await st.flush();
  await st.plays(300);
  for (let s = 0; s < 12000 && !forced(st).length; s += 250) await st.advance(250, { answer: false });
  assert.equal(forced(st).length, 1, `the second hold: one re-encode (${st.requests.length - asked} asks)`);
  assert.ok(Math.abs(st.start(forced(st)[0]) - 300) < 1 && DAMAGED.test(st.note()), `damaged at 5:00: ${st.note()}`);

  // The next part landed (6 s more buffered) and the picture still holds: the rule 6 s after it came.
  const holds = await heldResume({ holds: true, seconds: 26 });
  assert.ok(holds.acted >= holds.landed + 5.5 && holds.acted <= holds.landed + 8, `the rule ${holds.acted} s, after it came (${holds.landed} s): ${JSON.stringify(holds.notes)}`);
  silent(holds, 'holds');

  // A link that keeps up (its fragments 1 s each), nothing on its way: as before, the rule at 6 s.
  const fast = await heldResume({ wire: 1, flight: false, seconds: 12 });
  assert.ok(fast.acted !== null && fast.acted <= 8, `the rule at once, as before: ${fast.acted} s`);
  silent(fast, 'fast');
});

// ---------- S2 (U18-4): the feed's seek words

// Playing at 1:40 with 94.1–112 buffered on a link of `kbps` (the last 3 fragments `wire` s each), then a seek by the
// bar to `to`: the element seeks (readyState 1), its part arrives at `kbps` (`parts` fragments), and it lands.
async function feedSeek(t, v, w, { to, kbps, parts = 2, size = 510_000, from = 100 }) {
  const asked = t.requests.length, began = t.now(), notes = [];
  await seekTo(t, to);
  assert.equal(t.requests.length, asked, 'a seek inside the feed\'s timeline: no new session');
  assert.ok(Math.abs(v.currentTime - to) < 0.01, `the element seeks: ${v.currentTime}`);
  Object.assign(v, { seeking: true, readyState: 1 });
  v.emit('seeking'); v.emit('waiting'); await t.flush();
  notes.push({ s: 0, note: t.note() });
  for (let n = 0; n < parts; n++) {
    w.go(Math.round(to / 6) + n, size, kbps);
    while (!w.tick(250)) {
      await t.advance(250, { answer: true });
      if (notes.at(-1)?.note !== t.note()) notes.push({ s: (t.now() - began) / 1000, note: t.note() });
    }
    w.land(to + 6 * n);
  }
  Object.assign(v, { seeking: false, readyState: 4, buffered: range(to - 0.02, to + 6 * parts) });
  v.emit('seeked'); if (!v.paused) v.emit('playing'); await t.flush();
  notes.push({ s: (t.now() - began) / 1000, note: t.note(), landed: true });
  void from;
  return notes;
}

test('S2. U18-4: the feed\'s seek at 700 kbit/s (the link just keeps up) says "Loading…" from the press to the landing (before: 12.6 s with no words)', async () => {
  const { t, v } = await iphoneApp({ position: 100 });
  Object.assign(v, { currentTime: 106, buffered: range(94.1, 112) });
  const w = feedWire(t);
  for (const i of [16, 17, 18]) w.done(i, 5.6, 490_000);
  const notes = await feedSeek(t, v, w, { to: 300, kbps: 700 });
  const waits = notes.filter((n) => !n.landed);
  const landedAt = notes.at(-1).s;
  assert.ok(landedAt >= 11 && landedAt <= 13, `a 12 s wait: ${landedAt}`);
  assert.ok(waits.every((n) => n.note === 'Loading…' || n.note === 'Still loading this part…'), `words all through the wait: ${JSON.stringify(notes)}`);
  assert.equal(waits[0].note, 'Loading…', 'at the press');
  assert.ok(!notes.some((n) => SLOW.test(n.note)), 'a link that keeps up is no slow link');
  assert.equal(notes.at(-1).note, '', 'gone where it lands');
});

test('S2. U18-4: a seek during a hold at 350 kbit/s ends the hold: the seek\'s words ("N % of it is in"), not the hold\'s, and it plays where it lands', async () => {
  const { t, v } = await iphoneApp({ position: 300 });
  await feedLink(t, { kbps: 350, seconds: 90, until: (u) => HOLD.test(u.note()) && u.now() > 0 });
  const w = feedWire(t);
  assert.match(t.note(), HOLD, 'a hold');
  assert.ok(v.paused, 'the hold pauses the element');
  const notes = await feedSeek(t, v, w, { to: 400, kbps: 350, parts: 1, size: 525_000 });
  assert.ok(!notes.some((n) => HOLD.test(n.note)), `the hold's words gone with the seek: ${JSON.stringify(notes)}`);
  assert.ok(notes.filter((n) => !n.landed && n.s >= 2.5).every((n) => PART.test(n.note)), `the seek's part words: ${JSON.stringify(notes)}`);
  assert.ok(notes.some((n) => PART.test(n.note)), 'said');
  assert.equal(v.paused, false, 'it plays where it lands (the viewer\'s film was playing)');
  assert.equal(playButton(t).getAttribute('aria-label'), 'Pause');
});

// ---------- P3 (U18-3): Pause during a hold on the feed

// d17_player2.cjs's greedyLink, cut down: the feed downloads fragment after fragment at `kbps` and hls.js buffers each
// as it lands, paused or not; the element plays what is buffered. `onTick` after each step.
async function feedLink(t, { kbps, bytes = 525_000, duration = 6, seconds, onTick = null, until = () => false }) {
  const v = t.video(), w = feedWire(t), began = t.now(), notes = [];
  let at = v.currentTime, to = at, stopped = null, i = Math.round(at / duration);
  v.buffered = range(at, to);
  while (t.now() - began < seconds * 1000 && !until(t)) {
    if (!w.flight) w.go(i++, bytes, kbps, duration);
    if (w.tick(250)) { w.land(to); to += duration; v.buffered = range(at - 0.01, to); }
    if (!v.paused && at + 0.25 <= to) {
      if (stopped !== null) { stopped = null; v.readyState = 4; if (!v.paused) v.emit('playing'); }
      at += 0.25; v.currentTime = at; v.emit('timeupdate');
    } else if (!v.paused && stopped === null) { stopped = t.now(); v.readyState = 2; v.emit('waiting'); }
    await t.advance(250, { answer: true });
    onTick?.(t, (t.now() - began) / 1000);
    if (notes.at(-1)?.note !== t.note()) notes.push({ s: (t.now() - began) / 1000, note: t.note() });
  }
  return { notes, ahead: to - at };
}

test('P3. U18-3: Pause during a hold on the iPhone app counts what loads meanwhile, never down, never more than is in (before: no words for the whole pause)', async () => {
  const { t, v } = await iphoneApp({ position: 300 });
  let pressed = null;
  const looks = [];
  const run = await feedLink(t, { kbps: 350, seconds: 75, onTick: (u, s) => {
    if (pressed === null && HOLD.test(u.note())) { pressed = s; playButton(u).emit('click', { detail: 1 }); }
    if (pressed !== null) {
      const ahead = v.buffered.end(0) - v.currentTime;
      looks.push({ s, note: u.note(), ahead, classes: u.classesOf(stageOf(u)) });
    }
  } });
  assert.ok(pressed !== null, `a hold came: ${JSON.stringify(run.notes)}`);
  assert.ok(v.paused, 'paused for good');
  assert.ok(looks.length > 100, `looks after the press: ${looks.length}`);
  assert.ok(looks.every((l) => PAUSED.test(l.note)), `the paused words all through the pause: ${JSON.stringify(looks.filter((l) => !PAUSED.test(l.note)).slice(0, 3))} ${JSON.stringify([...new Set(looks.map((l) => l.note))])}`);
  const counts = looks.map((l) => +(/(\d+)\s+s ready/.exec(l.note)?.[1] ?? 0));
  assert.ok(counts.every((n, k) => k === 0 || n >= counts[k - 1]), `never down: ${[...new Set(counts)]}`);
  assert.ok(looks.every((l, k) => counts[k] <= l.ahead + 0.01), 'never more than is in');
  assert.ok(Math.max(...counts) >= 10, `it counts on: ${[...new Set(counts)]}`);
  assert.ok(looks.every((l) => l.classes.includes('is-paused') && !l.classes.includes('is-loading')), 'paused, no spinner');
  playButton(t).emit('click', { detail: 1 }); await t.flush();
  assert.ok(!PAUSED.test(t.note()), `gone with Play: ${t.note()}`);
});

test('P3. guard: a Pause on the feed over a link that keeps up says nothing', async () => {
  const { t, v } = await iphoneApp({ position: 300 });
  let pressed = null;
  const run = await feedLink(t, { kbps: 4000, seconds: 30, onTick: (u, s) => {
    if (pressed === null && s >= 10) { pressed = s; playButton(u).emit('click', { detail: 1 }); }
  } });
  assert.ok(v.paused);
  assert.ok(!run.notes.some((n) => PAUSED.test(n.note) || SLOW.test(n.note)), JSON.stringify(run.notes));
});

// ---------- H4 (U18-6): never a save ahead of the frame on screen; the hand-off

// s350a: a seek to 2:00 at 350 kbit/s, paused during its wait; 53 s after the press WebKit ends it at 126.09 with
// 119.98–132 buffered (the picture at 2:00; Play then played from 120.00).
async function landsPast({ land = 126.09, buffered = range(119.98, 132), after = 53 }) {
  const { t, v } = await iphoneApp({ position: 300 });
  Object.assign(v, { currentTime: 306, buffered: range(294.1, 312) });
  await seekTo(t, 120);
  Object.assign(v, { seeking: true, readyState: 1 });
  v.emit('seeking'); v.emit('waiting'); await t.flush();
  // Its part arrives at 350 kbit/s all the while (fragments 20, 21, … of 525 kB, 12 s each), as in s350a.
  const w = feedWire(t), began = t.now();
  let i = 20;
  while (t.now() - began < after * 1000) {
    if (!w.flight) w.go(i++, 525_000, 350);
    if (w.tick(250)) w.land((i - 1) * 6);
    await t.advance(250, { answer: true });
    if (!v.paused && t.now() - began >= 45_000) { playButton(t).emit('click', { detail: 1 }); await t.flush(); } // the viewer's Pause
  }
  assert.ok(v.paused, 'paused');
  const before = t.saves.length;
  Object.assign(v, { seeking: false, readyState: 2, currentTime: land, buffered });
  v.emit('seeked'); v.emit('timeupdate'); await t.flush();
  return { t, v, saved: t.saves.slice(before) };
}

test('H4. U18-6: WebKit ends the seek to 2:00 at 2:06 53 s after the press: sent back to 2:00, so every save is 2:00 and the next screen resumes there (before: 126.09 saved twice)', async () => {
  const { t, v, saved } = await landsPast({});
  assert.ok(Math.abs(v.currentTime - 120) < 0.01, `sent back to the target: ${v.currentTime}`);
  assert.ok(saved.length >= 1, 'the landing\'s save');
  for (const s of t.saves) assert.ok(s.position <= 306.3, `no save ahead of the frame: ${s.position}`);
  assert.ok(saved.every((s) => Math.abs(s.position - 120) < 0.3), `saved at the target: ${saved.map((s) => s.position)}`);

  // The hand-off: the laptop opens with the NAS's last point and starts there.
  const laptop = harness.player({ position: t.saves.at(-1).position, nas: harness.fakeNas({ others: [] }) });
  await laptop.open();
  const ask = laptop.requests.find((r) => /\/hls\?/.test(r.path));
  assert.ok(ask && Math.abs(laptop.start(ask) - 120) < 0.5, `the laptop starts at 2:00: ${ask?.path}`);
});

test('H4. guards: a landing within a second of the target, or past it with the target not buffered, is left as it is', async () => {
  const near = await landsPast({ land: 120.4 });
  assert.ok(Math.abs(near.v.currentTime - 120.4) < 0.01, `near: ${near.v.currentTime}`);
  const gone = await landsPast({ buffered: range(125.98, 132) });
  assert.ok(Math.abs(gone.v.currentTime - 126.09) < 0.01, `the target not in hand: ${gone.v.currentTime}`);
});
