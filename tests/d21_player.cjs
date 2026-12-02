'use strict';
// Day 21, "the download, shown honestly" (docs/IOS-PLAYBACK.md "Day 21: the download, shown honestly"). The real
// openPlayer in the shared harness (tests/player_harness.js) on the virtual clock, with the world of
// tests/d20_player.cjs: a 4:30 film still downloading, played by hls.js on event HLS (or Apple's own player).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d21_player.cjs
// D1  the seek bar shows the downloaded part (`--downloaded`, from playable_seconds), grows with each refresh, and
//     goes once the download has finished (before: no downloaded range on the bar)
// D2  a start held by one slow piece (playback-info's `speed` > 0, nothing more of the start in): "the next part is
//     still on its way", never "nothing is arriving", no "Reconnecting…" (before: "it hasn't reached further yet")
// D3  nothing arriving (speed 0, no piece landed): it says so; qBittorrent's speed 0 while pieces did land is not
//     nothing arriving (before: "it hasn't reached further yet" for both)
// D4  Apple's own player at the limit with nothing arriving says so, and no new session (the native words)
// D5  the family's path: a finished film never gets a downloaded fill or a wait; a NAS that sends no speed keeps the
//     day-20 words; the played point saved for the hand-off goes forward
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
  const w = { t, edge, rate, motion, stops: 0, notes: [], stalled: false, finished: false, fills: [] };
  // The NAS's answer to the player's 10 s refresh: a new object each time, as over the network (the harness hands back
  // the player's own `info`, which the d20 world grows in place), so the player sees the download only at a refresh.
  w.server = () => (downloading && !w.finished
    ? { fraction: Math.min(1, w.edge / 270), playable_seconds: Math.min(270, w.edge), ...w.motion } : null);
  const api = t.ctx.api;
  let opened = false;
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && /^\/api\/playback\//.test(url)) t.saves.push(opts.json?.position);
    if (opened && url.split('?')[0].endsWith('/playback-info')) return Promise.resolve({ ...t.info, downloading: w.server() });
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

// ---------- D1: the downloaded part on the seek bar

test('D1. the seek bar shows the downloaded part from playable_seconds, grows with each refresh, and goes once the download has finished (before: nothing on the bar)', async () => {
  const w = await world({ position: 20, edge: 135, rate: 0.6, motion: { speed: 400000, arriving: true } });
  const { t } = w;
  await w.run(10500); // the first refresh: 135 + 6.3 s of 270
  assert.ok(w.fills.length >= 1, 'the bar got its downloaded part');
  const first = parseFloat(w.fills.at(-1));
  assert.ok(Math.abs(first - (100 * 141.3) / 270) < 0.5, `about ${(100 * 141.3 / 270).toFixed(1)}% (${w.fills})`);
  assert.match(w.fills.at(-1), /^\d+\.\d\d%$/);
  await w.run(10000);
  const second = parseFloat(w.fills.at(-1));
  assert.ok(second > first + 1, `it grows as the download does (${w.fills})`);
  w.finished = true; // the download finishes: the next playback-info no longer says `downloading`
  await w.run(11000);
  assert.equal(w.fills.at(-1), '0%', `no downloaded part once it is all in (${w.fills})`);
  assert.equal(w.v().paused, false, 'and it plays on');
});

// ---------- D2: a slow piece holds the start

test('D2. a start held by one slow piece (speed > 0, nothing more of the start): "the next part is still on its way", never "nothing is arriving", no "Reconnecting…" (before: "it hasn\'t reached further yet")', async () => {
  const w = await world({ position: 100, edge: 114, rate: 0, motion: { speed: 850000, arriving: true } });
  const { t } = w;
  await w.run(60000);
  assert.ok(w.notes.includes(ON_ITS_WAY), JSON.stringify(w.notes));
  assert.ok(!w.notes.some((n) => /nothing is arriving/.test(n)), JSON.stringify(w.notes));
  assert.ok(!w.notes.includes(STILL), 'the speed is known: more than "it hasn\'t reached further yet"');
  assert.ok(!w.notes.some((n) => RECONNECT.test(n)), JSON.stringify(w.notes));
  assert.ok(stageClasses(t).includes('is-loading'), `the wait shows the spinner (${stageClasses(t)})`);
  assert.equal(t.requests.length, 1, 'no new session while it waits');
  w.rate = 1.5; // the slow piece lands: the start races ahead
  await w.run(25000);
  assert.equal(w.v().paused, false, 'it plays on by itself');
  assert.ok(!stageClasses(t).includes('is-loading'), `no spinner once it plays (${stageClasses(t)})`);
  assert.ok(!WAIT.test(t.note()), t.note());
});

// ---------- D3: nothing arriving

test('D3. nothing arriving (speed 0, no piece landed) is said as such; speed 0 while pieces did land is not (before: "it hasn\'t reached further yet" for both)', async () => {
  const w = await world({ position: 100, edge: 114, rate: 0, motion: { speed: 0, arriving: false } });
  await w.run(60000);
  assert.ok(w.notes.includes(NOTHING), JSON.stringify(w.notes));
  assert.ok(!w.notes.includes(ON_ITS_WAY), JSON.stringify(w.notes));
  assert.ok(!w.notes.some((n) => RECONNECT.test(n)), JSON.stringify(w.notes));
  // qBittorrent's speed reads 0 between bursts while pieces landed since the last look: data does arrive.
  const b = await world({ position: 100, edge: 114, rate: 0, motion: { speed: 0, arriving: true } });
  await b.run(60000);
  assert.ok(b.notes.includes(ON_ITS_WAY), JSON.stringify(b.notes));
  assert.ok(!b.notes.includes(NOTHING), JSON.stringify(b.notes));
});

// ---------- D4: Apple's own player

test('D4. Apple\'s own player stopped at the limit with nothing arriving says so, with no new session at 15 s', async () => {
  const w = await world({ native: true, position: 100, edge: 114, rate: 0, motion: { speed: 0, arriving: false } });
  const { t } = w;
  assert.equal(t.client(), undefined, 'Apple\'s own player, no hls.js');
  await w.run(60000);
  assert.ok(w.stops >= 1, 'it stopped at the limit');
  assert.ok(w.notes.includes(NOTHING), JSON.stringify(w.notes));
  assert.ok(!w.notes.some((n) => RECONNECT.test(n)), JSON.stringify(w.notes));
  assert.equal(t.requests.length, 1, 'no new session');
});

// ---------- D5: the family's path

test('D5. the family\'s path: a finished film gets no downloaded fill and no wait; a NAS without `speed` keeps the day-20 words; the saved point goes forward (the hand-off)', async () => {
  const done = await world({ position: 100, downloading: false });
  await done.run(30000);
  assert.deepEqual(done.fills, [], 'a finished film: no downloaded part on the bar');
  assert.equal(done.stops, 0);
  assert.ok(!done.notes.some((n) => WAIT.test(n)));
  const saved = done.t.saves.filter((s) => Number.isFinite(s));
  assert.ok(saved.length > 0, 'the point is saved for the next screen');
  for (let i = 1; i < saved.length; i++) assert.ok(saved[i] >= saved[i - 1] - 0.3, `saves go forward (${saved})`);
  assert.ok(saved.at(-1) <= done.at() + 0.3, 'never ahead of the frame');
  const old = await world({ position: 100, edge: 114, rate: 0 }); // a NAS from before day 21: no speed, no arriving
  await old.run(60000);
  assert.ok(old.notes.includes(STILL), JSON.stringify(old.notes));
  assert.ok(!old.notes.some((n) => n === NOTHING || n === ON_ITS_WAY), JSON.stringify(old.notes));
});
