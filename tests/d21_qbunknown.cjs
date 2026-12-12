'use strict';
// Day 21, "a qBittorrent timeout is not a finished film" (docs/IOS-PLAYBACK.md "Day 21: a qBittorrent timeout"). The
// real openPlayer in the shared harness (tests/player_harness.js) on the virtual clock, with the world of
// tests/d21_player.cjs (a 4:30 film still downloading, played by hls.js on event HLS, or Apple's own player), plus a
// NAS whose qBittorrent doesn't answer (`w.unknown`): playback-info then says `download_unknown` (day 21's server).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d21_qbunknown.cjs
// Q1  held at the end of what has downloaded, qBittorrent freezes: it keeps holding (no stop, no new session), keeps
//     refreshing, says the NAS is slow to answer (no rate from an old answer), and plays on once it answers again
//     (before: the hold went, the refresh stopped for good, "Reconnecting…" and a new session)
// Q2  a stream that ends there while not known: no "This copy ends early … damaged" card (before: the card)
// Q3  Apple's own player at the limit while not known: the same words, no new session
// Q4  the family's path: a finished film's unknown answer changes nothing; an answer that knows the download
//     finished ends it as before; a NAS from before day 21 (no `download_unknown`) is read as before; saves go forward
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const APPLE = { vendor: 'Apple Computer, Inc.', userAgent: 'Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 clearstream-app' };
const LEVEL = 'hlsLevelLoaded';
const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const WAIT = /^Waiting for (?:the download|more of the film to download)/;
const RECONNECT = /Reconnecting/;
const STILL = 'Waiting for the download · it hasn\'t reached further yet';
const ON_ITS_WAY = 'Waiting for the download · the next part is still on its way';
const NOTHING = 'Waiting for the download · nothing is arriving right now';
const stageClasses = (t) => t.classesOf(t.elements.filter((e) => t.classesOf(e).includes('player-stage')).find((e) => t.classesOf(e).includes('is-active')));
const bar = (t) => t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');

// As tests/d20_player.cjs's world, plus `motion`: what playback-info's `downloading` says of the torrent (day 21:
// `speed`, `arriving`), merged into every answer. `fills`: every `--downloaded` the seek bar was given.
async function world({ position = 100, edge = 134, rate = 0.6, native = false, downloading = true, motion = {} } = {}) {
  const t = harness.player({ watchdog: true, mediaEvents: true, recordClasses: true, position, limit: 7200,
    intervals: (fn) => /stuckSince|playback-info/.test(fn.toString()),
    info: { mode: 'remux', duration: 270, downloading: downloading ? { fraction: edge / 270, playable_seconds: edge, ...motion } : null },
    context: native ? { navigator: APPLE } : {} });
  t.Hls.Events.LEVEL_LOADED = LEVEL;
  t.saves = [];
  const w = { t, edge, rate, motion, asks: 0, unknown: false, old: false, stops: 0, notes: [], stalled: false, finished: false, fills: [] };
  // The NAS's answer to the player's 10 s refresh: a new object each time, as over the network (the harness hands back
  // the player's own `info`, which the d20 world grows in place), so the player sees the download only at a refresh.
  w.server = () => (downloading && !w.finished
    ? { fraction: Math.min(1, w.edge / 270), playable_seconds: Math.min(270, w.edge), ...w.motion } : null);
  const api = t.ctx.api;
  let opened = false;
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && /^\/api\/playback\//.test(url)) t.saves.push(opts.json?.position);
    if (opened && url.split('?')[0].endsWith('/playback-info')) {
      w.asks += 1;
      // Day 21: qBittorrent didn't answer the NAS. `last`: the NAS remembers the file (its last-known `downloading`);
      // otherwise the answer of a NAS that never saw it, or of the bug (no `downloading`, as for a finished film).
      if (w.unknown) return Promise.resolve({ ...t.info, downloading: w.unknown === 'last' ? w.server() : null, ...(w.old ? {} : { download_unknown: true }) });
      return Promise.resolve({ ...t.info, downloading: w.server() });
    }
    return api(url, opts);
  };
  await t.open(); await t.answer();
  opened = true;
  bar(t).style = { setProperty: (name, value) => { if (name === '--downloaded') w.fills.push(value); } };
  w.v = () => t.video();
  w.offset = () => t.start(t.requests.at(-1));
  w.listed = () => Math.max(0, Math.floor((Math.min(w.edge, 270) - w.offset()) / 2) * 2);
  w.list = async () => {
    const v = w.v(), to = downloading && !w.finished ? w.listed() : 270 - w.offset();
    if (to !== w.shown || v.buffered.length === 0) {
      w.shown = to;
      t.client()?.fire(LEVEL, { details: { live: downloading && !w.finished, edge: to } });
      v.buffered = range(0, to);
      if (v.paused && to > v.currentTime + 0.5) v.emit('canplay');
    }
  };
  await w.list();
  w.v().readyState = 4;
  await t.plays(0);
  w.run = async (ms, step = 250) => {
    for (let i = 0; i < ms / step; i++) {
      const el = w.v();
      if (downloading && !w.finished) w.edge += (w.rate * step) / 1000;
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

const UNKNOWN = 'Held at what has downloaded · your library is slow to answer right now';

// ---------- Q1: the hold through a qBittorrent freeze

test('Q1. held at the edge, qBittorrent freezes: the hold and the refresh go on, it says the NAS is slow to answer, and plays on after (before: the hold went, no more refreshes, a new session)', async () => {
  const w = await world({ position: 100, edge: 114, rate: 0, motion: { speed: 0, arriving: false } });
  const { t } = w;
  await w.run(30000); // held at 114 (nothing arriving)
  assert.ok(w.notes.includes(NOTHING), JSON.stringify(w.notes));
  const stops = w.stops, asks = w.asks, at = w.at();
  w.unknown = true; // a host freeze: every refresh's qBittorrent look fails
  await w.run(45000);
  assert.ok(w.asks >= asks + 4, `it keeps refreshing (${asks} -> ${w.asks})`);
  assert.equal(t.note(), UNKNOWN, JSON.stringify(w.notes));
  assert.ok(!w.notes.some((n) => RECONNECT.test(n)), JSON.stringify(w.notes));
  assert.equal(t.requests.length, 1, 'no new session');
  assert.ok(w.stops <= stops + 1, `still holding, no stop-and-start (${stops} -> ${w.stops})`);
  assert.ok(Math.abs(w.at() - at) < 1, `no jump (${at} -> ${w.at()})`);
  assert.ok(stageClasses(t).includes('is-loading'), `the wait shows the spinner (${stageClasses(t)})`);
  assert.equal(t.card(), undefined, "no card");
  w.unknown = false; // qBittorrent answers again, and the film arrives
  w.rate = 1.5;
  w.motion = { speed: 900000, arriving: true };
  await w.run(40000);
  assert.equal(w.v().paused, false, 'it plays on by itself');
  assert.ok(w.at() > at + 5, `past the old edge (${w.at()})`);
  assert.ok(!stageClasses(t).includes('is-loading'), `no spinner once it plays (${stageClasses(t)})`);
  assert.notEqual(t.note(), UNKNOWN);
  assert.equal(t.requests.length, 1, 'the same session');
});

// ---------- Q2: never "damaged" for a file last known downloading

test('Q2. a stream that ends at the edge while the download is not known: no "This copy ends early … damaged" card (before: the card)', async () => {
  const w = await world({ position: 100, edge: 114, rate: 0, motion: { speed: 0, arriving: false } });
  const { t } = w;
  await w.run(25000);
  w.unknown = true;
  await w.run(11000);
  for (let i = 0; i < 3; i++) { w.v().emit('ended'); await w.run(6000); }
  assert.equal(t.card(), undefined, `no card (${JSON.stringify(t.card())})`);
  assert.ok(!w.notes.some((n) => /damaged|ends early/.test(n || '')), JSON.stringify(w.notes));
  // The NAS remembers the file (its last-known `downloading` with `download_unknown`): the same.
  const b = await world({ position: 100, edge: 114, rate: 0, motion: { speed: 0, arriving: false } });
  await b.run(25000);
  b.unknown = 'last';
  await b.run(25000);
  b.v().emit('ended');
  await b.run(6000);
  assert.equal(b.t.card(), undefined);
  assert.equal(b.t.note(), UNKNOWN, JSON.stringify(b.notes));
});

// ---------- Q3: Apple's own player

test('Q3. Apple\'s own player at the limit while the download is not known says the NAS is slow to answer, with no new session', async () => {
  const w = await world({ native: true, position: 100, edge: 114, rate: 0, motion: { speed: 0, arriving: false } });
  const { t } = w;
  await w.run(20000);
  w.unknown = true;
  await w.run(40000);
  assert.ok(w.notes.includes(UNKNOWN), JSON.stringify(w.notes));
  assert.ok(!w.notes.some((n) => RECONNECT.test(n)), JSON.stringify(w.notes));
  assert.equal(t.requests.length, 1, 'no new session');
  assert.equal(t.card(), undefined);
});

// ---------- Q4: the family's path

test('Q4. the family\'s path: a finished film\'s unknown answer changes nothing; a download that finished ends as before; a NAS from before day 21 is read as before; the saved point goes forward', async () => {
  const done = await world({ position: 100, downloading: false });
  done.unknown = true;
  await done.run(30000);
  assert.equal(done.stops, 0);
  assert.ok(!done.notes.some((n) => WAIT.test(n || '')));
  const saved = done.t.saves.filter((s) => Number.isFinite(s));
  assert.ok(saved.length > 0, 'the point is saved for the next screen');
  for (let i = 1; i < saved.length; i++) assert.ok(saved[i] >= saved[i - 1] - 0.3, `saves go forward (${saved})`);
  // Not known for a while, then known finished: the download ends (no fill, plays on to the end).
  const w = await world({ position: 20, edge: 200, rate: 0.6, motion: { speed: 400000, arriving: true } });
  w.unknown = true;
  await w.run(21000);
  assert.notEqual(w.fills.at(-1), '0%', `still downloading as last known (${w.fills})`);
  w.unknown = false;
  w.finished = true;
  await w.run(11000);
  assert.equal(w.fills.at(-1), '0%', `finished: no downloaded part (${w.fills})`);
  assert.equal(w.v().paused, false);
  // A NAS from before day 21 sends no `download_unknown`: its answer without `downloading` is read as finished.
  const old = await world({ position: 20, edge: 200, rate: 0.6, motion: { speed: 400000, arriving: true } });
  old.unknown = true;
  old.old = true;
  await old.run(11000);
  assert.equal(old.fills.at(-1), '0%', `as before (${old.fills})`);
});
