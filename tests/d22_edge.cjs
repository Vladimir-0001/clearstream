'use strict';
// Day 22, edge truth (docs/STREAMING.md "Day 22: edge truth"). The real openPlayer in the shared harness
// (tests/player_harness.js) on the virtual clock: a 4:30 film still downloading, its qBittorrent frozen (the user team's
// `docker pause` of the sandbox's fake qBittorrent), then thawed. The NAS's playback-info then answers
// `download_unknown` with the download as last known; the session's read at the edge gives up and the encoder ends its
// playlist there (#EXT-X-ENDLIST).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d22_edge.cjs
// E1  U22-1: the iPhone app (WebKit, hls.js) reaches the edge of an ended listing while qBittorrent is frozen: it holds
//     with the spinner and "your NAS is slow to answer right now" (before: it stopped, the Play icon, no word), and
//     plays on in a new session at the spot once the download is further after the thaw
// E2  U22-1: the same for Apple's own player (the real iPhone app: no hls.js, its element ends there)
// E3  U22-3: after the thaw the first estimate is measured after it, not across the freeze (before: "about 2 min" for
//     a play-on 25 s later)
// E4  U22-4: held at the edge while frozen, a seek forward that lands inside the session keeps the spinner (before:
//     `seeked` took it, and the controls slept with the words: a still picture, no word)
// E5  the family's path: a finished film never holds and an edge hold with qBittorrent answering is as before
// E6  error-ends-press (docs/OPENING-ENGINE.md "A full drive ends the press"): the drive fills mid-film; the viewer
//     plays on to what is here, then is told "The drive is full" (no path, no size), and plays on by itself once there
//     is room again and the download moves
// E7  #150 B (docs/STREAMING.md "A stalled download says so"): nobody shares the download: the limit line and the edge
//     say so (before: "Still downloading", then "Waiting for the download"), and it plays on by itself once peers come
// E8  #150 B: the engine restarts mid-film (drill B1): its answers say the start is not readable yet; the refresh
//     carries on, the edge holds with "The download is restarting" (before: the limit line went blank, the refresh
//     stopped for good), and it plays on by itself once the download moves again
// E9  #150 B: a film that finishes says nothing new: its finished answer ends the refresh at once, as before
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const LEVEL = 'hlsLevelLoaded';
const APPLE = { vendor: 'Apple Computer, Inc.', userAgent: 'Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 clearstream-app' };
const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const SLOW = 'Held at what has downloaded · your library is slow to answer right now';
const FULL = 'The drive is full · it plays on once there is room';
const ESTIMATE = /^Waiting for the download · playing on in (?:about (\d+) (s|min)|a moment)$/;
const stageClasses = (t) => t.classesOf(t.elements.filter((e) => t.classesOf(e).includes('player-stage')).find((e) => t.classesOf(e).includes('is-active')));
const bar = (t) => t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
const seekTo = async (t, to) => { const b = bar(t); b.value = to; b.emit('input'); b.emit('change'); await t.flush(); };
const IGNORE = ['audioCheck', 'slowStart', 'hideResumed', 'deferredFallback', 'hideChrome'];

// hls.js on event HLS, as tests/d21_player2.cjs's world: `edge` film seconds downloaded, growing `rate` per second;
// the listing reaches what has downloaded, reloaded every 250 ms. `w.freeze()`: qBittorrent stops answering (the
// answer is `download_unknown` with the download as last known; nothing arrives). `w.endList()`: this session's
// playlist ends where it is listed. `w.thaw(rate)`: qBittorrent answers again. `webkit`: the element ends itself at
// the end of its buffer. A new session the player asks for is answered and plays from its start. `w.reply()`, when
// set, is the NAS's playback-info answer (an engine restart's); `w.asks` counts the refreshes asked.
async function world({ position = 100, edge = 134, rate = 0.6, motion = {}, webkit = false, downloading = true } = {}) {
  const t = harness.player({ watchdog: true, mediaEvents: true, recordClasses: true, position, limit: 7200, ignore: IGNORE,
    intervals: (fn) => /stuckSince|playback-info/.test(fn.toString()),
    info: { mode: 'remux', duration: 270, audio: [{ codec: 'aac', channels: 2, language: 'eng' }],
      downloading: downloading ? { fraction: edge / 270, playable_seconds: edge, ...motion } : null } });
  t.Hls.Events.LEVEL_LOADED = LEVEL;
  t.saves = [];
  const w = { t, edge, rate, motion, stops: 0, notes: [], said: [], stalled: false, finished: !downloading, ran: 0,
    frozen: null, ended: -1, asks: 0, reply: null };
  w.server = () => (!w.finished ? { fraction: Math.min(1, w.edge / 270), playable_seconds: Math.min(270, w.edge), ...w.motion } : null);
  const api = t.ctx.api;
  let opened = false;
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && /^\/api\/playback\//.test(url)) t.saves.push(opts.json?.position);
    if (opened && url.split('?')[0].endsWith('/playback-info')) {
      w.asks += 1;
      if (w.reply) return Promise.resolve(w.reply());
      return Promise.resolve(w.frozen ? { ...t.info, downloading: w.frozen, download_unknown: true } : { ...t.info, downloading: w.server() });
    }
    return api(url, opts);
  };
  w.freeze = () => { w.frozen = w.server(); w.rate = 0; };
  w.endList = () => { w.ended = t.requests.length; };
  w.thaw = (to, speed = 900000) => { w.frozen = null; w.rate = to; w.motion = { speed, arriving: true }; };
  await t.open(); await t.answer();
  opened = true;
  w.v = () => t.video();
  w.offset = () => t.start(t.requests.at(-1));
  w.list = async () => {
    const v = w.v(), live = !w.finished && w.ended !== t.requests.length;
    const to = w.finished ? 270 - w.offset() : live ? Math.max(0, Math.floor((Math.min(w.edge, 270) - w.offset()) / 2) * 2) : w.shown;
    if (to !== w.shown || v.buffered.length === 0) {
      w.shown = to;
      v.seekable = v.buffered = range(0, to);
      if (v.paused && to > v.currentTime + 0.5) v.emit('canplay');
    }
    t.client()?.fire(LEVEL, { details: { live, edge: to } });
  };
  await w.list();
  w.v().readyState = 4;
  await t.plays(0);
  w.run = async (ms, step = 250) => {
    for (let i = 0; i < ms / step; i++) {
      if (t.pending().length) { // a new session: answered, listed, and it plays from its start
        await t.answer();
        w.shown = undefined;
        w.stalled = false;
        w.v().buffered = { length: 0 };
        await w.list();
        w.v().readyState = 4;
        await t.plays(0);
      }
      const el = w.v();
      if (!w.finished) w.edge += (w.rate * step) / 1000;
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
          if (webkit) { el.paused = true; el.emit('pause'); el.emit('ended'); } else el.emit('waiting');
        }
      }
      await t.advance(step);
      w.ran += step;
      const note = t.note();
      if (w.notes.at(-1) !== note) { w.notes.push(note); w.said.push({ note, ms: w.ran }); }
    }
  };
  w.at = () => w.offset() + w.v().currentTime;
  return w;
}

// ---------- E1: U22-1, the iPhone app (hls.js) at the edge of an ended listing, qBittorrent frozen

test('E1. the iPhone app reaches the edge of an ended listing while qBittorrent is frozen: it holds with the spinner and the true words (before: it stopped, Play icon, no word), and plays on in a new session after the thaw', async () => {
  const w = await world({ webkit: true, position: 100, edge: 134, rate: 0.6 });
  const { t } = w;
  await w.run(3000);
  w.freeze();
  await w.run(10000); // the NAS's read at the edge gives up after qBittorrent's 10 s: the encoder ends its playlist
  w.endList();
  await w.run(40000); // plays to the end of what is listed (2:14) and stays there, frozen
  const held = w.at();
  assert.ok(held > 128 && held < 136, `at the edge (${held})`);
  const classes = stageClasses(t);
  assert.ok(classes.includes('is-loading'), `the spinner (${classes})`);
  assert.ok(!classes.includes('is-paused'), `not shown as paused (${classes})`);
  assert.equal(t.note(), SLOW, JSON.stringify(w.notes));
  assert.equal(t.requests.length, 1, 'nothing more to read while frozen: no new session');
  // Thawed: the download moves faster than the film. Once the hold's goal is in past the spot, a new session there.
  w.thaw(1.2);
  await w.run(60000);
  assert.equal(t.requests.length, 2, 'a new session once more has downloaded');
  assert.ok(Math.abs(t.start(t.requests[1]) - held) < 1.5, `at the spot (${t.start(t.requests[1])} vs ${held})`);
  assert.ok(w.at() > held + 10, `it plays on (${held} → ${w.at()})`);
  assert.ok(!w.notes.some((n) => /Reconnecting|damaged|ends early|stopped early/.test(n || '')), JSON.stringify(w.notes));
});

// ---------- E2: U22-1, Apple's own player (the real iPhone app)

test('E2. Apple\'s own player ends its element at an ended listing while qBittorrent is frozen: the spinner and the true words (before: the Play icon, no word), a new session at the spot after the thaw', async () => {
  const t = harness.player({ watchdog: true, mediaEvents: true, recordClasses: true, position: 100, limit: 7200, ignore: IGNORE,
    intervals: (fn) => /stuckSince|playback-info/.test(fn.toString()), context: { navigator: APPLE },
    info: { mode: 'remux', duration: 270, downloading: { fraction: 134 / 270, playable_seconds: 134 } } });
  let answer = { ...t.info, downloading: { fraction: 134 / 270, playable_seconds: 134 } };
  const api = t.ctx.api;
  let opened = false;
  t.ctx.api = (url, opts = {}) => (opened && url.split('?')[0].endsWith('/playback-info') ? Promise.resolve(answer) : api(url, opts));
  await t.open(); await t.answer();
  opened = true;
  assert.equal(t.client(), undefined, 'Apple\'s own player (no hls.js)');
  const v = t.video();
  v.readyState = 4;
  await t.plays(0);
  for (let i = 0; i < 20; i++) { v.currentTime += 0.25; v.emit('timeupdate'); await t.advance(250); }
  answer = { ...t.info, downloading: { fraction: 134 / 270, playable_seconds: 134 }, download_unknown: true }; // frozen
  await t.advance(10000);
  v.currentTime = 34; // its playlist ended at 2:14: Apple's player plays to it and ends its element
  v.paused = true;
  v.emit('pause');
  v.emit('ended');
  await t.advance(1000);
  const classes = stageClasses(t);
  assert.ok(classes.includes('is-loading'), `the spinner (${classes})`);
  assert.ok(!classes.includes('is-paused'), `not shown as paused (${classes})`);
  assert.equal(t.note(), SLOW);
  await t.advance(20000);
  assert.equal(t.note(), SLOW, 'still true while frozen');
  assert.equal(t.requests.length, 1);
  answer = { ...t.info, downloading: { fraction: 150 / 270, playable_seconds: 150, speed: 900000, arriving: true } }; // thawed, 16 s more
  await t.advance(11000);
  assert.equal(t.requests.length, 1, 'not yet: 16 s past the spot is short of the hold\'s 20 s');
  assert.match(t.note(), /^Waiting for/, t.note());
  answer = { ...t.info, downloading: { fraction: 160 / 270, playable_seconds: 160, speed: 900000, arriving: true } };
  await t.advance(11000);
  assert.equal(t.requests.length, 2, 'a new session once 20 s more are in');
  assert.ok(Math.abs(t.start(t.requests[1]) - 134) < 1, `at the spot (${t.start(t.requests[1])})`);
  assert.ok(!/^Waiting for/.test(t.note() || ''), `its words go with the new session (${t.note()})`);
});

// ---------- E3: U22-3, the estimate after the thaw

test('E3. after the thaw the first estimate is measured after it, not across the freeze (before: "about 2 min" for a play-on 25 s later)', async () => {
  const w = await world({ position: 190, edge: 213.5, rate: 0.3, motion: { speed: 150000, arriving: true } });
  const { t } = w;
  await w.run(40000); // held at the edge, the countdown going
  assert.ok(stageClasses(t).includes('is-loading'));
  w.freeze();
  await w.run(60000);
  assert.equal(t.note(), SLOW);
  const thawed = w.ran;
  w.thaw(0.5, 250000);
  await w.run(90000);
  const after = w.said.filter((s) => s.ms > thawed);
  const first = after.find((s) => ESTIMATE.test(s.note));
  const played = after.find((s) => !/^Waiting for/.test(s.note || ''));
  assert.ok(first && played, JSON.stringify(after));
  const [, n, unit] = ESTIMATE.exec(first.note);
  const said = n === undefined ? 0 : unit === 'min' ? 60 * n : +n, real = (played.ms - first.ms) / 1000;
  assert.ok(Math.abs(said - real) <= Math.max(10, real / 2), `"${first.note}" ${(first.ms - thawed) / 1000} s after the thaw; it played on ${real} s later: ${JSON.stringify(after)}`);
});

// ---------- E4: U22-4, a seek while held and frozen keeps the spinner

test('E4. held at the edge with qBittorrent frozen, a seek forward that lands inside the session keeps the spinner and the hold\'s words come back (before: `seeked` took the spinner and the controls slept with the words)', async () => {
  const w = await world({ position: 190, edge: 213.5, rate: 0, motion: { speed: 0, arriving: false } });
  const { t } = w;
  await w.run(30000);
  const held = w.at();
  assert.ok(held > 209 && held < 213.5, `held at the edge (${held})`);
  w.edge = 225.5; // 12 s more came in (short of the hold's 20 s), then qBittorrent froze
  await w.run(11000);
  w.freeze();
  await w.run(11000);
  assert.equal(t.note(), SLOW);
  await seekTo(t, 400); // lands 10 s short of the limit (3:35), inside what this session lists
  w.v().emit('seeking'); // the browser lands it there
  w.v().emit('seeked');
  await w.run(1000);
  assert.ok(w.at() > 214 && w.at() < 216.5, `landed short of the limit (${w.at()})`);
  for (let i = 0; i < 4; i++) {
    await w.run(2000);
    const classes = stageClasses(t);
    assert.ok(classes.includes('is-loading'), `the spinner stays while held (${classes}, ${(i + 1) * 2} s after the seek)`);
  }
  assert.ok(w.v().paused, 'still held');
  assert.equal(t.note(), SLOW, 'the hold\'s words again after the limit line\'s why');
  assert.equal(t.requests.length, 1);
});

// ---------- E5: the family's path

test('E5. the family\'s path: a finished film never holds; with qBittorrent answering, the edge hold plays on as before and a seek back while held plays at once', async () => {
  const done = await world({ downloading: false, position: 100 });
  await done.run(20000);
  assert.equal(done.stops, 0);
  assert.ok(!done.notes.some((n) => /^Waiting for/.test(n || '')), JSON.stringify(done.notes));
  assert.ok(done.at() > 119, `it plays on (${done.at()})`);
  const w = await world({ position: 190, edge: 213.5, rate: 0, motion: { speed: 0, arriving: false } });
  await w.run(30000);
  assert.ok(stageClasses(w.t).includes('is-loading'), 'held at the edge');
  const held = w.at();
  await seekTo(w.t, held - 8);
  await w.run(1000);
  assert.ok(!w.v().paused && !stageClasses(w.t).includes('is-loading'), `a seek back plays at once (${stageClasses(w.t)})`);
  await w.run(15000);
  assert.ok(stageClasses(w.t).includes('is-loading'), 'and holds again at the edge');
  w.rate = 1.5;
  w.motion = { speed: 900000, arriving: true };
  await w.run(40000);
  assert.ok(w.at() > held + 15, `it plays on by itself (${w.at()})`);
  assert.equal(w.t.requests.length, 1, 'the same session');
});

// ---------- E6: error-ends-press, a full drive mid-film

test('E6. the drive fills mid-film: it plays on to what is here, then says the drive is full (no path or size), and plays on by itself once there is room (before: "nothing is arriving right now" for 30 min)', async () => {
  const w = await world({ position: 190, edge: 213.5, rate: 0, motion: { speed: 0, arriving: false, stopped: 'disk_full' } });
  await w.run(30000);
  const held = w.at();
  assert.ok(held > 209 && held < 213.5, `played on to the edge (${held})`);
  assert.ok(stageClasses(w.t).includes('is-loading'), 'held at the edge');
  assert.equal(w.t.note(), FULL);
  const first = w.said.find((s) => s.note === FULL);
  assert.ok(first && first.ms > 15000, `the words come at the edge, not while it plays (${JSON.stringify(w.said)})`);
  assert.ok(!w.notes.some((n) => /\/|GiB|MiB|bytes/.test(n || '')), JSON.stringify(w.notes));
  await w.run(20000);
  assert.equal(w.t.note(), FULL, 'still said while held');
  w.rate = 1.5; // room again: the engine heals, the download moves, the flag is gone
  w.motion = { speed: 900000, arriving: true };
  await w.run(40000);
  assert.ok(w.at() > held + 15, `it plays on by itself (${w.at()})`);
  assert.notEqual(w.t.note(), FULL);
  assert.equal(w.t.requests.length, 1, 'the same session');
  assert.ok(!w.t.logs.some((l) => l.level === 'error'), JSON.stringify(w.t.logs));
});

// ---------- E7-E9: #150 B, a stalled download says so

const PEERS = 'Waiting for the download · nobody sharing it is connected';
const RESTARTING = 'The download is restarting · it plays on by itself';

test('E7. nobody shares the download: the limit line and the edge say so (before: "Still downloading", "Waiting for the download"), and it plays on by itself once peers come', async () => {
  const w = await world({ position: 190, edge: 213.5, rate: 0, motion: { speed: 0, arriving: false, stall: 'peers' } });
  await w.run(2000);
  assert.match(w.t.note(), /^Nobody sharing it is connected · you can watch up to 3:33$/, 'the limit line says why');
  await w.run(30000);
  const held = w.at();
  assert.ok(held > 209 && held < 213.5, `played on to the edge (${held})`);
  assert.ok(stageClasses(w.t).includes('is-loading'), 'held at the edge');
  assert.equal(w.t.note(), PEERS);
  assert.equal(w.stops, 0, 'held before the buffer ran out: no stop, no jump back');
  w.rate = 1.5; // peers again: the download moves, the stall is gone
  w.motion = { speed: 900000, arriving: true };
  await w.run(40000);
  assert.ok(w.at() > held + 15, `it plays on by itself (${w.at()})`);
  assert.notEqual(w.t.note(), PEERS);
  assert.equal(w.t.requests.length, 1, 'the same session');
});

test('E8. the engine restarts mid-film: the refresh carries on through its answers, the edge holds with "The download is restarting" (before: the limit line went blank and the refresh stopped for good), and it plays on by itself once the download moves', async () => {
  const w = await world({ position: 190, edge: 213.5, rate: 0, motion: { speed: 900000, arriving: true } });
  w.reply = () => ({ mode: 'unreadable', still_downloading: true }); // the engine's copy: its start not readable yet
  await w.run(11000);
  assert.match(w.t.note(), /^The download is restarting · you can watch up to 3:33$/, 'the limit line stays, and says why');
  const asked = w.asks;
  await w.run(20000);
  const held = w.at();
  assert.ok(held > 209 && held < 213.5, `held at what is here, not played past it (${held})`);
  assert.ok(stageClasses(w.t).includes('is-loading'), 'held at the edge');
  assert.equal(w.t.note(), RESTARTING);
  assert.ok(w.asks >= asked + 2, `the refresh carries on (${asked} → ${w.asks})`);
  w.reply = null; // the download moves again
  w.rate = 1.5;
  w.motion = { speed: 900000, arriving: true };
  await w.run(40000);
  assert.ok(w.at() > held + 15, `it plays on by itself (${w.at()})`);
  assert.notEqual(w.t.note(), RESTARTING);
  assert.equal(w.t.requests.length, 1, 'the same session');
  assert.ok(!w.t.logs.some((l) => l.level === 'error'), JSON.stringify(w.t.logs));
});

test('E9. a film that finishes says nothing new: its finished answer ends the refresh at once, as before', async () => {
  const w = await world({ position: 100, edge: 260, rate: 0, motion: { speed: 900000, arriving: true } });
  await w.run(10500);
  const before = w.asks;
  w.finished = true;
  await w.run(10000);
  assert.equal(w.asks, before + 1, 'the finished answer');
  await w.run(40000);
  assert.equal(w.asks, before + 1, 'it ends the refresh');
  assert.ok(!w.notes.some((n) => /restarting|nobody is sharing|Nobody is sharing/.test(n || '')), JSON.stringify(w.notes));
  assert.ok(!/you can watch up to/.test(w.t.note() || ''), `no limit line once finished (${w.t.note()})`);
  assert.equal(w.stops, 0);
});
