// Day 8, player team (docs/IOS-PLAYBACK.md "Day 8: player"). The real openPlayer in the shared harness
// (tests/player_harness.js).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d8_player.cjs
// Q1  U6-5: Auto steps down once to the NAS's lower quality (`quality=low`) when the link has been measured slow for
//     15 s of waiting within a minute, at the same spot, and says so; the Quality menu (Auto / Lower); never for a
//     short slow patch, a dead link, a stall with data buffered, a busy page, or a NAS that couldn't (its reason)
// N2  Apple's own player: the slow-link words from /stats `served` growth, and its 15 s rule waits for them
// G3  the greedy feed's fetches that get no answer (a dropped link): "Reconnecting…" while the picture waits, gone at
//     the next answer, and the 15 s rule reconnects instead of "The film stopped arriving here"
// D4  no "Download file" beside the other temporary notes after the first frame; kept beside a format change
// S5  "The sound is damaged around …" again after a repair step is loaded again for the device
// F1  fail()'s `action`: the 409 card's "Play here instead" is the card's own first button
const { test } = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const buffered = (from, to) => ({ length: 1, start: () => from, end: () => to });
const SLOW = /^Your connection is slower than this film needs/;
const STEPPING = 'Your connection is slow. Switching to a lower quality…';
const STEPPED = 'Playing a lower quality because your connection is slow';
const low = (r) => /[?&]quality=low(&|$)/.test(r.path);
// The NAS's answer: what was asked, as the day-8 server answers (docs/STREAMING.md "Day 8: server").
const answering = (timeline = 'event') => (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`,
  start: timeline === 'vod' ? 0 : +/start=([\d.]+)/.exec(r.path)[1], timeline, quality: low(r) ? 'low' : 'auto' });

// ---------- Q1: the step down

// A converted film from 10:00 over hls.js (tests/d7_followup.cjs's slowPlayer, with the day-8 server's answer).
async function slowPlayer({ info = {}, session = answering(), context = {} } = {}) {
  const perf = { now: () => 0 };
  const t = harness.player({ watchdog: true, position: 600, session, info: { mode: 'transcode', ...info },
    context: { responses: new Map(), HEALTH_URL: '/api/health', performance: perf, ...context } });
  t.Hls.Events.FRAG_LOADING = 'hlsFragLoading';
  perf.now = () => 100000 + t.elapsed();
  t.perf = perf;
  await t.open();
  await t.answer();
  await t.plays(0);
  t.quality = () => t.elements.find((e) => e.tag === 'button' && /^Quality/.test(e.attrs?.['aria-label'] ?? ''));
  t.label = () => { const span = t.quality().kids.at(-1); return span.textContent ?? harness.text(span); };
  t.pick = async (value) => {
    t.elements.find((e) => e.attrs?.role === 'menuitemradio' && e._value === value).emit('click');
    await t.flush();
  };
  return t;
}
// hls.js delivered 2 s fragments from `from` to `to` (2.2 Mbit/s of film, `wireMs` each on the wire; 6 s: 730 kbit/s,
// day 12, player 2: under ~585 kbit/s Auto no longer steps down, U12-2).
async function delivered(t, from, to, { bytes = 550000, wireMs = 6000 } = {}) {
  for (let at = from; at < to; at += 2) {
    const end = t.perf.now();
    t.client().fire('hlsFragLoaded', { frag: { start: at, duration: 2, stats: { loaded: bytes, loading: { start: end - wireMs - 50, first: end - wireMs, end } } } });
  }
  await t.flush();
}
// The picture waits at `at` (this load's timeline) with `ahead` seconds buffered.
async function waits(t, at, ahead = 0) {
  const v = t.video();
  v.currentTime = at;
  v.readyState = 2;
  v.buffered = buffered(0, at + ahead);
  v.emit('timeupdate');
  v.emit('waiting');
  await t.flush();
}
// One stop at `at` for `seconds`: the next fragment arrives at `rate` bytes a second (0: a link that died mid-body).
async function stop(t, at, seconds, { rate = 80000 } = {}) { // day 12, player 2: 640 kbit/s
  const frag = { start: at, duration: 2, stats: { loaded: 1000, loading: { start: t.perf.now() - 10, first: t.perf.now() } } };
  t.client().fire('hlsFragLoading', { frag });
  await waits(t, at);
  for (let s = 0; s < seconds; s++) { frag.stats.loaded += rate; await t.advance(1000); }
  return frag;
}
// The film plays for `seconds` from `from` (the clock moving each second, data buffered ahead).
async function moving(t, from, seconds) {
  const v = t.video();
  v.readyState = 4;
  v.buffered = buffered(0, from + seconds + 30);
  for (let s = 0; s < seconds; s++) { v.currentTime = from + s + 1; await t.advance(1000); }
}
// The fragment lands and the film plays on for `seconds` (the clock moving each second).
async function playsOn(t, from, seconds) {
  await delivered(t, from, from + 2);
  await t.plays(from + 0.1);
  const v = t.video();
  v.readyState = 4;
  v.buffered = buffered(0, from + 2 + seconds);
  for (let s = 0; s < seconds; s++) { v.currentTime += 1; await t.advance(1000); }
}

test('Q1. 700 kbit/s, a 2.2 Mbit/s film: the second stop steps down once, at the same spot, and says so', async () => {
  const t = await slowPlayer();
  assert.equal(t.quality()?.hidden, false, 'Quality is offered for a film the NAS converts');
  assert.equal(t.quality().attrs['aria-label'], 'Quality: Auto');
  await delivered(t, 0, 4);
  await stop(t, 4, 12); // day 7's stops: 8–14 s
  assert.match(t.note(), SLOW);
  assert.equal(t.requests.length, 1, 'one stop is not enough');
  await playsOn(t, 4, 1);
  await stop(t, 7, 12);
  assert.equal(t.requests.length, 2, 'the second stop: a new session');
  assert.ok(low(t.requests[1]), t.requests[1].path);
  assert.equal(t.start(t.requests[1]), 607, 'where the picture waits (10:00 + 7 s)');
  assert.equal(t.note(), STEPPING);
  assert.doesNotMatch(t.note(), /damaged|Reconnecting/);
  await t.answer();
  await t.plays(0);
  assert.equal(t.note(), STEPPED, 'once the lower quality plays');
  assert.match(t.quality().attrs['aria-label'], /^Quality: Auto, playing lower/);
  assert.equal(t.label(), 'Quality: Lower');
  await moving(t, 0, 11);
  assert.equal(t.note(), '', 'for 10 s');
  // Still slow at the lower quality: the day-7 words, never a second step.
  await delivered(t, 0, 4, { bytes: 282000, wireMs: 6400 });
  await stop(t, 4, 40);
  assert.match(t.note(), SLOW);
  assert.equal(t.requests.filter(low).length, 1, 'once in a viewing');
  // A new session later (the NAS pruned that part: 410) stays at the lower quality, and says nothing more.
  await t.plays(4.1);
  t.client().raise({ type: 'networkError', details: 'fragLoadError', fatal: false, response: { code: 410 } });
  await t.flush();
  assert.equal(t.requests.length, 3);
  assert.ok(low(t.requests[2]), 'still lower');
  await t.answer(); await t.plays(0);
  assert.notEqual(t.note(), STEPPED, 'said once');
});

test('Q1. guards: a short slow patch, a dead link, a stall with data buffered, a busy page: no step down', async () => {
  // A short patch: one 8 s stop, then a minute of playing, then another 8 s stop (outside the minute's window).
  const short = await slowPlayer();
  await delivered(short, 0, 4);
  await stop(short, 4, 8);
  await playsOn(short, 4, 61);
  await stop(short, 67, 8);
  assert.equal(short.requests.filter(low).length, 0, 'never 15 s of slow waiting within a minute');
  // A link that died mid-body: not a slow link (day-7 review), so never a lower quality.
  const dead = await slowPlayer();
  await delivered(dead, 0, 4);
  await stop(dead, 4, 40, { rate: 0 });
  assert.equal(dead.requests.filter(low).length, 0, 'a dead link');
  // Data buffered past the playhead (hls.js's bufferStalledError on a busy page): no slow words, no step.
  const full = await slowPlayer();
  await delivered(full, 0, 34);
  await waits(full, 4, 30);
  await full.advance(40000);
  assert.equal(full.requests.filter(low).length, 0, 'a stall with data');
  // The page's own timers ran late (a busy page): what it measured meanwhile doesn't count for a minute.
  const busy = await slowPlayer();
  await delivered(busy, 0, 4);
  await busy.advance(2000); // the watchdog's first looks
  const watchdog = busy.timers.find((x) => x.every && x.fn.toString().includes('stuckSince'));
  watchdog.due += 3000;
  await stop(busy, 4, 30);
  assert.match(busy.note(), SLOW, 'the words still say what is measured');
  assert.equal(busy.requests.filter(low).length, 0, 'no step within a minute of a late tick');
});

test('Q1. guards: a film the NAS can\'t convert, a file still downloading, an audio file: no Quality, no step down', async () => {
  for (const info of [{ convertible: false }, { downloading: { playable_seconds: 3000 } }]) {
    const t = await slowPlayer({ info });
    assert.equal(t.quality().hidden, true, JSON.stringify(info));
  }
  const audio = harness.player({ item: { id: 1, title: 'A Song', kind: 'audio', mtime: 1 }, session: answering() });
  await audio.open(); await audio.answer();
  const btn = audio.elements.find((e) => e.tag === 'button' && /^Quality/.test(e.attrs?.['aria-label'] ?? ''));
  assert.equal(btn.hidden, true);
  const t = await slowPlayer({ info: { convertible: false } });
  await delivered(t, 0, 4);
  await stop(t, 4, 30);
  assert.equal(t.requests.filter(low).length, 0);
});

test('Q1. the NAS couldn\'t give the lower quality: its reason, the film plays on as it was, no second try', async () => {
  const reason = 'Your NAS has no converter free for a lower quality just now, so this film plays as it is.';
  const t = await slowPlayer({ session: (r, i) => ({ ...answering()(r, i), quality: 'auto', ...(low(r) ? { quality_reason: reason } : {}) }) });
  await delivered(t, 0, 4);
  await stop(t, 4, 20);
  assert.equal(t.requests.filter(low).length, 1);
  await t.answer();
  await t.plays(0);
  assert.equal(t.note(), reason, 'the NAS\'s words, never "Playing a lower quality"');
  assert.equal(t.label(), 'Quality: Auto');
  assert.equal(t.quality().attrs['aria-label'], 'Quality: Auto');
  await moving(t, 0, 11);
  await delivered(t, 0, 4);
  await stop(t, 4, 40);
  assert.equal(t.requests.filter(low).length, 1, 'Auto tries once a viewing');
  assert.match(t.note(), SLOW);
});

test('Q1. the Quality menu: Lower loads the lower quality at the same spot; Auto brings the film\'s own back', async () => {
  const t = await slowPlayer();
  t.video().currentTime = 30;
  await t.pick('low');
  assert.equal(t.requests.length, 2);
  assert.ok(low(t.requests[1]));
  assert.equal(t.start(t.requests[1]), 630);
  await t.answer(); await t.plays(0);
  assert.equal(t.note(), '', 'the viewer chose it: no note');
  assert.equal(t.quality().attrs['aria-label'], 'Quality: Lower');
  assert.equal(t.label(), 'Quality: Lower');
  // Lower throughout: a slow link changes nothing more.
  await delivered(t, 0, 4);
  const slowFrag = await stop(t, 4, 30);
  assert.equal(t.requests.length, 2);
  // Day 16 (docs/IOS-PLAYBACK.md "Day 16: player", item 1c): Auto picked while the link is still measured too slow keeps
  // the lower quality (tests/d16_player.cjs A1). The link keeps up again first here: that fragment lands, then three fast.
  slowFrag.stats.loading.end = t.perf.now();
  t.client().fire('hlsFragLoaded', { frag: slowFrag });
  await delivered(t, 6, 12, { wireMs: 500 });
  await t.pick('auto');
  assert.equal(t.requests.length, 3);
  assert.ok(!low(t.requests[2]), t.requests[2].path);
  assert.equal(t.quality().attrs['aria-label'], 'Quality: Auto');
  await t.pick('auto');
  assert.equal(t.requests.length, 3, 'the same choice again: nothing');
});

test('Q1. a file that plays directly: Lower converts it; Auto plays the file itself again', async () => {
  const t = harness.player({ info: { mode: 'direct' }, session: answering() });
  await t.open();
  assert.equal(t.requests.length, 0, 'direct: no session');
  const v = t.video();
  await t.plays(120);
  t.elements.find((e) => e.attrs?.role === 'menuitemradio' && e._value === 'low').emit('click');
  await t.flush();
  assert.equal(t.requests.length, 1);
  assert.ok(low(t.requests[0]));
  assert.equal(t.start(t.requests[0]), 120);
  await t.answer(); await t.plays(0);
  v.currentTime = 30; // 2:00 + 30 s
  t.elements.find((e) => e.attrs?.role === 'menuitemradio' && e._value === 'auto').emit('click');
  await t.flush();
  assert.equal(t.requests.length, 1, 'no session: the file itself');
  assert.equal(v.src, '/api/media/1/stream');
});

// ---------- N2: Apple's own player

// Apple's own player on native VOD (6 s fragments). `stats()` is what /stats answers now.
async function applePlayer(stats, info = {}) {
  const t = harness.player({ apple: true, position: 600, session: answering('vod'), info,
    intervals: (fn) => fn.toString().includes('stuckSince') || fn.toString().includes('stoppedAsked'),
    playlist: (url) => (/\/stats/.test(url) ? stats() : { ok: true, status: 200 }),
    context: { responses: new Map(), HEALTH_URL: '/api/health' } });
  await t.open(); await t.answer();
  assert.equal(t.clients.length, 0, 'Apple\'s own player');
  await t.plays(600);
  return t;
}
const vodStats = (served, ahead = 20) => ({ ok: true, status: 200, json: async () => ({ timeline: 'vod', served, ahead, segment_seconds: 6, audio: null }) });
async function nativeWait(t, at) {
  const v = t.video();
  v.currentTime = at;
  v.readyState = 2;
  v.buffered = buffered(0, at);
  v.emit('waiting');
  await t.flush();
}

test('N2. Apple\'s player at 350 kbit/s: the NAS served one 6 s fragment in 38 s, its encoder ahead: the words, no speeds', async () => {
  let served = 3;
  const t = await applePlayer(() => vodStats(served), { convertible: false }); // the words and the wait alone (no step down)
  await nativeWait(t, 612);
  // The watchdog sees the wait at its next look, and times it from the one after (its stuck count runs 2 s behind).
  for (let s = 0; s < 16; s++) await t.advance(1000);
  assert.equal(t.note(), 'Your connection is slower than this film needs. Waiting for more…', 'before the 15 s rule');
  // At 15 s: the fragment is still on its way (the NAS served one within 45 s), so no reconnect.
  for (let s = 0; s < 20; s++) { if (s === 10) served = 4; await t.advance(1000); }
  assert.equal(t.requests.length, 1, 'the same session');
  assert.match(t.note(), SLOW);
  t.video().currentTime = 613;
  await t.advance(1000);
  // Day 10 follow-up (U10-3): the line stays while it plays between stops, and goes after 10 s without one.
  assert.equal(t.note(), 'Your connection is slower than this film needs.', 'moving again: not waiting');
  for (let s = 0; s < 10; s++) { t.video().currentTime += 1; await t.advance(1000); }
  assert.equal(t.note(), '', 'gone after 10 s of playing');
});

test('N2. guards: the NAS keeping up (served growing), the NAS itself behind (ahead 0), /stats not answering', async () => {
  let served = 3;
  const fast = await applePlayer(() => vodStats(served));
  await nativeWait(fast, 612);
  for (let s = 0; s < 16; s++) { served += 1; await fast.advance(1000); }
  assert.doesNotMatch(fast.note(), SLOW, 'fragments served faster than the film: not the connection');
  const behind = await applePlayer(() => vodStats(3, 0));
  await nativeWait(behind, 612);
  for (let s = 0; s < 16; s++) await behind.advance(1000);
  assert.doesNotMatch(behind.note(), SLOW, 'the NAS hasn\'t made it yet: not the connection');
  let up = true;
  const dead = await applePlayer(() => (up ? vodStats(3) : { ok: false, status: 0 }));
  await dead.advance(11000); // one /stats answer while it plays
  up = false;
  await nativeWait(dead, 623);
  for (let s = 0; s < 19; s++) await dead.advance(1000);
  assert.doesNotMatch(dead.note(), SLOW, 'no answer: no claim');
  assert.match(dead.note(), /^Reconnecting…/, 'the day-6 rule as before');
});

test('N2. Auto steps down on Apple\'s player too, by the same 15 s of measured waiting', async () => {
  const t = await applePlayer(() => vodStats(3));
  await nativeWait(t, 612);
  for (let s = 0; s < 36; s++) await t.advance(1000);
  assert.equal(t.requests.filter(low).length, 1);
  assert.equal(t.start(t.requests[1]), 612);
});

// ---------- G3: the greedy feed's dropped link

// The Home Screen app's greedy path (hls.js over a feed). The feed is faked; its `fetcher` is the player's own.
async function greedyPlayer() {
  const made = [];
  const greedyFeed = (options) => {
    const feed = { name: 'n', stored: 0, position() {}, start() {}, destroy() {}, ranges: () => [], options };
    made.push(feed);
    return feed;
  };
  let down = false;
  const perf = { now: () => 0 };
  const t = harness.player({ watchdog: true, position: 600, session: answering('vod'),
    playlist: (url) => { if (down && /seg\d+/.test(url)) throw new TypeError('Load failed'); return { ok: true, status: 200 }; },
    context: { greedyWanted: () => true, greedyFeed, responses: new Map(), HEALTH_URL: '/api/health', performance: perf } });
  t.Hls.Events.FRAG_LOADING = 'hlsFragLoading';
  perf.now = () => 100000 + t.elapsed();
  t.perf = perf;
  await t.open(); await t.answer();
  assert.equal(made.length, 1, 'the greedy feed');
  t.feed = () => made.at(-1);
  t.down = (value) => { down = value; };
  t.fragment = (i) => t.feed().options.fetcher(`/api/media/hls/s0/seg${String(i).padStart(5, '0')}.m4s`, { signal: { aborted: false } });
  await t.plays(600);
  await delivered(t, 600, 610, { wireMs: 300 });
  return t;
}

test('G3. the feed\'s fetches get no answer while the picture waits: "Reconnecting…", gone at the next answer', async () => {
  const t = await greedyPlayer();
  t.down(true);
  await t.fragment(102).catch(() => {});
  await waits(t, 610);
  await t.advance(2000);
  assert.equal(t.note(), '', 'not at once');
  await t.advance(2000);
  // Day 15 (tests/d15_player.cjs G4): the words for a dropped feed are event HLS's quiet-link words, not "Reconnecting…".
  assert.equal(t.note(), 'Nothing is arriving. Waiting for the connection…');
  assert.doesNotMatch(t.note(), SLOW, 'a dropped link is no slow link');
  t.down(false);
  await t.fragment(102);
  assert.equal(t.note(), '', 'the NAS answered: the words go');
});

test('G3. at 15 s a dropped feed reconnects, never "The film stopped arriving here"', async () => {
  const t = await greedyPlayer();
  t.down(true);
  await waits(t, 610);
  for (let s = 0; s < 22; s++) { await t.fragment(102).catch(() => {}); await t.advance(1000); }
  assert.equal(t.requests.length, 2, 'a new start');
  // 12-28 (q4c, docs/IOS-PLAYBACK.md "12-28: a jump while the line is gone"): one message for the whole wait, so the
  // reconnect keeps the dropped feed's words (before: "Reconnecting…").
  assert.equal(t.note(), 'Nothing is arriving. Waiting for the connection…');
  // Before day 8 the feed's retries were silent and this said "The film stopped arriving here. Trying again…".
});

test('G3. guards: an aborted fetch (a seek) is no drop; a feed that answers says nothing', async () => {
  const t = await greedyPlayer();
  t.down(true);
  await t.feed().options.fetcher('/api/media/hls/s0/seg00102.m4s', { signal: { aborted: true } }).catch(() => {});
  await waits(t, 610);
  await t.advance(4000);
  assert.notEqual(t.note(), 'Reconnecting…');
});

// ---------- D4: "Download file" beside the temporary notes

const linked = (t) => (t.$('#player-note').shown ?? []).some((n) => n?.tag === 'a');

test('D4. after the first frame, "Your library is busy with other films…" and "The stream stopped early…" offer no download', async () => {
  const busy = harness.player({ session: (r, i) => (i === 1 ? Object.assign(new Error('busy'), { status: 503 }) : answering()(r, i)) });
  await busy.open(); await busy.answer(); await busy.plays(30);
  busy.client().raise({ type: 'networkError', details: 'fragLoadError', fatal: false, response: { code: 410 } }); // a new session here
  await busy.flush();
  await busy.answer();
  assert.equal(busy.note(), 'Your library is busy with other films. Starting in a moment…');
  assert.equal(linked(busy), false);
  const early = harness.player({ session: answering() });
  await early.open(); await early.answer(); await early.plays(30);
  early.video().emit('ended');
  await early.flush();
  assert.equal(early.note(), 'The stream stopped early. Trying again…');
  assert.equal(linked(early), false);
});

test('D4. guard: a format change after the first frame keeps "Download file" (another app may play the file)', async () => {
  const t = harness.player({ session: answering() });
  await t.open(); await t.answer(); await t.plays(30);
  t.client().raise({ type: 'otherError', details: 'internalException', fatal: true });
  await t.flush();
  assert.match(t.note(), /^Re-encoding this file for your browser…/);
  assert.equal(linked(t), true);
});

// ---------- S5: the sound note after a reloaded repair step

const SPOT = 554.8; // 9:14, as in tests/d6_hidden_damage.cjs
const fireDoc = async (t, name) => { for (const fn of t.docListeners.get(name) || []) fn({}); await t.flush(); };
const hide = async (t) => { t.document.hidden = true; t.document.visibilityState = 'hidden'; await fireDoc(t, 'visibilitychange'); };
const show = async (t) => { t.document.hidden = false; t.document.visibilityState = 'visible'; await fireDoc(t, 'visibilitychange'); };
async function soundError(t) {
  const v = t.video();
  v.error = { code: 3, message: 'PIPELINE_ERROR_DECODE: Failed to send audio packet for decoding' };
  v.paused = true;
  v.emit('error');
  await t.flush();
}

test('S5. a damaged-sound repair loaded again for the device says "The sound is damaged around …" again', async () => {
  const feed = { name: 'n', stored: 0, position() {}, start() {}, destroy() {}, ranges: () => [] };
  const t = harness.player({ apple: true, position: SPOT, session: answering('vod'), info: { mode: 'remux', audio: [{ codec: 'aac', channels: 6, default: true }] },
    context: { greedyWanted: () => true, greedyFeed: () => feed } });
  t.ctx.window.ManagedMediaSource = class {};
  await t.open(); await t.answer(); await t.plays(SPOT);
  await soundError(t); // visible: #83, the same spot again first
  assert.doesNotMatch(t.requests[1].path, /force=true/);
  await t.answer(); await t.plays(SPOT);
  await soundError(t); // it fails there again: the sound's damage, the repair's re-encode
  assert.match(t.requests[2].path, /force=true/);
  assert.equal(t.note(), 'The sound is damaged around 9:14. Playing on…');
  await t.answer();
  await hide(t);
  await soundError(t); // the step's own load fails out of sight: the device's
  assert.equal(t.requests.length, 4);
  assert.equal(t.note(), 'Loading this part again…');
  await t.answer();
  await show(t);
  await t.plays(SPOT);
  assert.equal(t.note(), 'The sound is damaged around 9:14', 'said for this load too');
});

// ---------- F1: fail()'s action

test('F1. the 409 card: "Play here instead" is the card\'s own first button, focused; its words stay words', async () => {
  const TAKEN = 'Your other screen took this screen’s place.';
  const t = harness.player({ session: (r, i) => (i === 0 ? Object.assign(new Error('Your account is already playing on 2 other screens.'), { status: 409 }) : answering()(r, i)) });
  const base = t.ctx.api;
  t.ctx.api = (url, opts = {}) => (url === '/api/media/screens/taken' ? Promise.resolve({ text: TAKEN, holds: true })
    : url === '/api/media/screens/take-back' ? Promise.resolve(null) : base(url, opts));
  await t.open(); await t.answer();
  const card = t.card();
  assert.equal(card.text, TAKEN);
  assert.deepEqual(card.buttons, ['Play here instead', 'Close']);
  const rows = t.elements.filter((e) => e.attrs?.class === 'player-error-actions');
  assert.equal(rows.length, 1, 'one row of buttons (it used to be a second row inside the words)');
  const here = rows[0].kids[0];
  assert.equal(harness.text(here), 'Play here instead');
  assert.equal(t.document.activeElement, here);
  assert.ok(t.alert().kids.find((k) => k.tag === 'p').kids.some((k) => k?.attrs?.class === 'player-error-said'), 'the status line stays under the words');
  here.attrs.onclick();
  await t.flush();
  assert.equal(t.requests.length, 2, 'it still takes the place back and starts here');
});
