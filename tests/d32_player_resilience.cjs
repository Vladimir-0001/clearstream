'use strict';
// Day 32 player team (docs/STREAMING.md "Day 32: player resilience"). The real-person user team, offline mid-play:
// the words said "your NAS" and numbers, and the position was thought lost. The real openPlayer in the shared
// harness on the virtual clock.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d32_player_resilience.cjs
// R1  the library out for a minute with a short buffer: one calm neutral sentence ("Taking a while — it'll keep going
//     in a moment.": 25 s without the info refresh is a Wi-Fi hold too, so no side is blamed), the numbers in Playback stats
//     (before: "Can't reach your NAS right now · waiting for it" in one line)
// R1b the device itself offline: only then "Lost the connection — it'll pick up where you were."
// R2  the same outage: when the link is back the film resumes from where it got to, not from the start
// R3  a slow link: the one calm sentence ("Slow connection — it'll keep going in a moment.", then the visible "Pause to
//     let it load ahead.") (before: numbers in a line)
// R4  a session ask unanswered before the first frame: "Still getting it ready…", never "pick up where you were"
// R5  no string of the player says "your NAS"
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const LEVEL = 'hlsLevelLoaded';
const APPLE = { vendor: 'Apple Computer, Inc.', userAgent: 'Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 clearstream-app' };
const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const IGNORE = ['audioCheck', 'slowStart', 'hideResumed', 'deferredFallback', 'hideChrome'];
const down = () => Promise.reject(Object.assign(new TypeError('Failed to fetch'), { status: 0 }));
const HLS_DEFAULT = { maxTimeToFirstByteMs: 10000, maxLoadTimeMs: 120000, timeoutRetry: { maxNumRetry: 4, retryDelayMs: 0, maxRetryDelayMs: 0 },
  errorRetry: { maxNumRetry: 6, retryDelayMs: 1000, maxRetryDelayMs: 8000 } };
const stage = (t) => t.classesOf(t.elements.filter((e) => t.classesOf(e).includes('player-stage')).find((e) => t.classesOf(e).includes('is-active')));

// A film at 1:40 with `ahead` seconds buffered. `w.off`: the NAS answers nothing. `w.second()` plays a second.
async function world({ apple = false, offline = false, downloading = false, ahead = 120, live = true, policy = false } = {}) {
  const info = { mode: 'remux', duration: 3000, audio: [{ codec: 'aac', channels: 2, language: 'eng' }] };
  if (downloading) info.downloading = { fraction: 0.5, playable_seconds: 1500, speed: 900000, arriving: true };
  const t = harness.player({ watchdog: true, mediaEvents: true, recordClasses: true, position: 100, limit: 7200, ignore: IGNORE,
    intervals: (fn) => !/audioWatch/.test(fn.toString()), info, ...(apple ? { context: { navigator: APPLE } } : offline ? { context: { navigator: { onLine: false } } } : {}) });
  t.Hls.Events.LEVEL_LOADED = LEVEL;
  if (policy) t.Hls.DefaultConfig.fragLoadPolicy = { default: HLS_DEFAULT }; // hls.js 1.6.13's own, as the real one has it
  const w = { t, off: false, seen: new Set(), notes: new Set() };
  const api = t.ctx.api;
  let opened = false;
  t.ctx.api = (url, opts = {}) => (opened && url.split('?')[0].endsWith('/playback-info') ? (w.off ? down() : Promise.resolve({ ...t.info })) : api(url, opts));
  await t.open(); await t.answer();
  opened = true;
  const fetch = t.ctx.fetch;
  t.ctx.fetch = (url, opts) => (w.off ? down() : fetch(url, opts));
  const v = w.v = t.video();
  v.readyState = 4;
  v.seekable = v.buffered = range(0, ahead);
  t.client()?.fire(LEVEL, { details: { live, edge: ahead } });
  await t.plays(0);
  w.second = async () => {
    for (let k = 0; k < 4; k++) {
      if (!v.paused && v.currentTime + 0.25 <= v.buffered.end(0)) { v.currentTime += 0.25; v.emit('timeupdate'); }
      await t.advance(250, { answer: !w.off });
      for (const c of stage(t)) w.seen.add(c);
      if (t.note()) w.notes.add(t.note());
    }
  };
  w.seconds = async (n) => { for (let i = 0; i < n; i++) await w.second(); };
  w.fatal = () => t.client().raise({ type: t.Hls.ErrorTypes.NETWORK_ERROR, details: 'levelLoadError', fatal: true, response: { code: 0 } });
  return w;
}

const outage = async (w, seconds) => {
  await w.seconds(5);
  w.off = true;
  await w.seconds(seconds);
};
const JARGON = /NAS|server|\d+ ?s\b|kbit|Mbit/i;
const parts = (t) => t.noteParts();

test('R1. the library out with a short buffer: one calm neutral sentence (no side blamed: 25 s without the info refresh is a Wi-Fi hold too), the numbers in Playback stats (before: "Can’t reach your library right now · waiting for it" in one line)', async () => {
  const w = await world({ downloading: true, ahead: 40 });
  await outage(w, 40);
  assert.ok(stage(w.t).includes('is-loading'), `held at the end of what it has (${stage(w.t)})`);
  const p = parts(w.t);
  assert.equal(p.sentence, 'Taking a while — it’ll keep going in a moment.', JSON.stringify(p)); // neutral: a Wi-Fi hold stales the info too (round 3)
  assert.equal(p.quiet, false, 'something is wrong: the line shows');
  assert.ok(p.factsHidden && p.more.length > 10, `the facts are kept out of sight for Playback stats (${p.more})`);
  assert.ok(!JARGON.test(p.sentence) && !/connection/i.test(p.sentence), p.sentence);
});

test('R1b. the device itself offline: only then "Lost the connection" (the viewer’s own link is the proven cause)', async () => {
  const w = await world({ downloading: true, ahead: 40, offline: true });
  await outage(w, 40);
  const p = parts(w.t);
  assert.equal(p.sentence, 'Lost the connection — it’ll pick up where you were.', JSON.stringify(p));
  assert.ok(!JARGON.test(p.sentence), p.sentence);
});

test('R2. the same outage and the link back: the new session starts at the film position where it got to, never the start (the user team feared the position was lost)', async () => {
  const w = await world({ ahead: 20 });
  const { t, v } = w;
  await w.seconds(5);
  const before = t.requests.length;
  w.off = true;
  await w.seconds(60);
  w.off = false;
  await w.seconds(40);
  assert.ok(t.requests.length > before, 'it asked for a new session once the link was back');
  const start = t.start(t.requests.at(-1));
  assert.ok(start >= 100 && start <= 135, `the new session starts where the film got to (it began at 100 with 20 s buffered), not 0 (${start}; element ${v.currentTime})`);
});

// A converted film on a 350 kbit/s link: the player says so with the calm sentence, the numbers in Playback stats (docs/CALM.md).
test('R3. a slow link: the calm sentence on top, the measured numbers in Playback stats (before: "Your connection is slower than this film needs (350 kbit/s of 1.1 Mbit/s)…" as the line)', async () => {
  const low = (r) => /[?&]quality=low(&|$)/.test(r.path);
  // recordClasses: the stage's classes are kept, so `quiet` reads the note's is-quiet (without it, quiet can't fail).
  const t = harness.player({ watchdog: true, mediaEvents: true, recordClasses: true, position: 600, info: { mode: 'transcode', convertible: false }, limit: 7200,
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: +/start=([\d.]+)/.exec(r.path)[1], timeline: 'event', quality: low(r) ? 'low' : 'auto' }) });
  await t.open(); await t.answer();
  const v = t.video();
  v.readyState = 4; v.paused = false; v.emit('play'); v.emit('playing'); await t.flush();
  let seen = null;
  await t.slowLink({ kbps: 350, bytes: 275_000, seconds: 60, onTick: (u) => { if (!seen && /slower than this film needs/.test(u.note())) seen = u.noteParts(); } });
  assert.ok(seen, 'the slow-link words showed');
  assert.equal(seen.sentence, 'Slow connection — it’ll keep going in a moment. Pause to let it load ahead.', 'the actionable line stays visible');
  assert.equal(seen.quiet, false);
  assert.ok(seen.factsHidden, 'the numbers go to Playback stats, not the line');
  assert.match(seen.more, /^Your connection is slower than this film needs \(\d+.kbit\/.s of 1\.1.Mbit\/.s\)/);
  assert.ok(!JARGON.test(seen.sentence), seen.sentence);
});

// R4 (review round 2): "it'll pick up where you were" claims a place; before the first frame there is none.
test('R4. a session ask that goes unanswered before the first frame says "Still getting it ready…", never "pick up where you were" (the library is the slow side: no "connection" either)', async () => {
  const t = harness.player({ watchdog: true, mediaEvents: true, position: 0, limit: 7200, ignore: IGNORE, info: { mode: 'remux', duration: 3000 } });
  await t.open();
  const seen = new Set();
  for (let i = 0; i < 90; i++) { await t.advance(500, { answer: false }); const n = t.noteParts().sentence; if (n) seen.add(n); }
  const all = [...seen].join(' | ');
  assert.ok(/Still getting it ready/.test(all), `the pre-first-frame words were said (${all})`);
  assert.ok(!/pick up where you were/.test(all), all);
});

// R5: the player never says "your NAS" (the word is "library"); the TV app and Android are separate follow-ups.
test('R5. no player string says "your NAS" (status cards, fail cards, reach words)', () => {
  const fs = require('node:fs');
  const lines = fs.readFileSync(require('node:path').join(__dirname, '../app/static/app.js'), 'utf8').split('\n');
  const from = lines.findIndex((l) => /^async function openPlayer|^function openPlayer/.test(l));
  assert.ok(from > 0, 'found openPlayer');
  const strings = lines.slice(from).map((l, i) => [i + from + 1, l.replace(/(^|\s)\/\/.*$/, '')])
    .filter(([n, l]) => n < 16600 && /your NAS|Your NAS/.test(l) && /["'`]/.test(l));
  // The settings and title-sheet words are not the player's (listed as follow-ups in docs/STREAMING.md).
  const inPlayer = strings.filter(([n]) => n < 15700 || n > 16545);
  assert.deepEqual(inPlayer.map(([n, l]) => `${n}: ${l.trim().slice(0, 100)}`).filter((x) => !/Next|TAKEN_QUIET/.test(x)), []);
});
