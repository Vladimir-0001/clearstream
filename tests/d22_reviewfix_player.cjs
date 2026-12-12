'use strict';
// Day 22 review fixes, web player (docs/STREAMING.md "Day 22: edge truth", "Review fixes"). The real openPlayer in the
// shared harness (tests/player_harness.js) on the virtual clock: a 4:30 film still downloading, at the edge of a session
// whose listing ended (#EXT-X-ENDLIST).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d22_reviewfix_player.cjs
// R1  W1: an ended listing far behind the download (an encoder that died there) is no edge: no "Waiting for the
//     download" and no new session after new session (before: it stood still 6 s, so it counted as the limit)
// R2  W1: an encoder that dies at the same spot within the room: one new session there, then the damage card (before:
//     a new session every few seconds, "playing on in a moment" each time)
// R3  W1, the family's path: two qBittorrent freezes 20 s apart each hold and play on, no card
// R4  W2: Apple's own player waiting at its ended element: a seek back plays at once, its words go, no jump forward later
//     (before: paused, "Waiting for the download…" over a downloaded spot, then a new session at the old spot)
// R5  W3: Apple's own player waiting at its ended element when the NAS stops answering: the wait's words go and it
//     reconnects (before: "Waiting for the download…" for good)
// R6  W3: the iPhone app (hls.js) held at an ended listing when the NAS stops answering: the same
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const LEVEL = 'hlsLevelLoaded';
const APPLE = { vendor: 'Apple Computer, Inc.', userAgent: 'Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 clearstream-app' };
const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const SLOW = 'Held at what has downloaded · your library is slow to answer right now';
const stageClasses = (t) => t.classesOf(t.elements.filter((e) => t.classesOf(e).includes('player-stage')).find((e) => t.classesOf(e).includes('is-active')));
const bar = (t) => t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
const seekTo = async (t, to) => { const b = bar(t); b.value = to; b.emit('input'); b.emit('change'); await t.flush(); };
const IGNORE = ['audioCheck', 'slowStart', 'hideResumed', 'deferredFallback', 'hideChrome'];
const offline = () => Promise.reject(Object.assign(new Error('Failed to fetch'), { name: 'TypeError' }));

// tests/d22_edge.cjs's world (hls.js on event HLS, WebKit ending its element at the end of its buffer), plus `dies`: the
// film second where every session's encoder ends its listing, and `w.offline`: playback-info goes unanswered.
async function world({ position = 100, edge = 134, rate = 0.6, motion = {}, dies = Infinity } = {}) {
  const t = harness.player({ watchdog: true, mediaEvents: true, recordClasses: true, position, limit: 7200, ignore: IGNORE,
    intervals: (fn) => /stuckSince|playback-info/.test(fn.toString()),
    info: { mode: 'remux', duration: 270, audio: [{ codec: 'aac', channels: 2, language: 'eng' }],
      downloading: { fraction: edge / 270, playable_seconds: edge, ...motion } } });
  t.Hls.Events.LEVEL_LOADED = LEVEL;
  const w = { t, edge, rate, motion, dies, notes: [], stalled: false, ran: 0, frozen: null, ended: -1, offline: false };
  w.server = () => ({ fraction: Math.min(1, w.edge / 270), playable_seconds: Math.min(270, w.edge), ...w.motion });
  const api = t.ctx.api;
  let opened = false;
  t.ctx.api = (url, opts = {}) => {
    if (opened && url.split('?')[0].endsWith('/playback-info')) {
      if (w.offline) return offline();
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
    // A session's first listings are live (hls.js's first loads); past `dies` the encoder then ends there (2 s in at least).
    if (w.session !== t.requests.length) { w.session = t.requests.length; w.lists = 0; }
    const v = w.v(), died = w.edge >= w.dies && ++w.lists > 3, live = !died && w.ended !== t.requests.length;
    const least = w.edge >= w.dies ? 2 : 0;
    const to = died ? Math.max(2, Math.floor((w.dies - w.offset()) / 2) * 2)
      : live ? Math.max(least, Math.floor((Math.min(w.edge, w.dies, 270) - w.offset()) / 2) * 2) : w.shown;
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
      if (t.card()) return;
      if (t.pending().length && !w.offline) { // a new session: answered, listed, and it plays from its start
        await t.answer();
        w.shown = undefined;
        w.stalled = false;
        w.v().buffered = { length: 0 };
        await w.list();
        w.v().readyState = 4;
        await t.plays(0);
      }
      const el = w.v();
      w.edge += (w.rate * step) / 1000;
      if (!w.offline) await w.list();
      if (!el.paused) {
        const end = el.buffered.length ? el.buffered.end(0) : 0;
        if (el.currentTime + step / 1000 <= end) {
          if (w.stalled) { w.stalled = false; el.emit('playing'); }
          el.currentTime += step / 1000;
          el.emit('timeupdate');
        } else if (!w.stalled) {
          w.stalled = true;
          el.currentTime = end;
          el.paused = true; el.emit('pause'); el.emit('ended');
        }
      }
      await t.advance(step, { answer: !w.offline }); // a NAS that answers nothing answers no session either
      w.ran += step;
      const note = t.note();
      if (w.notes.at(-1) !== note) w.notes.push(note);
    }
  };
  w.at = () => w.offset() + w.v().currentTime;
  return w;
}

// Apple's own player (no hls.js) with its element ended at 2:14 of a download that stands still at 2:14.
async function apple({ edge = 134 } = {}) {
  const t = harness.player({ watchdog: true, mediaEvents: true, recordClasses: true, position: 100, limit: 7200, ignore: IGNORE,
    intervals: (fn) => /stuckSince|playback-info/.test(fn.toString()), context: { navigator: APPLE },
    info: { mode: 'remux', duration: 270, downloading: { fraction: edge / 270, playable_seconds: edge } } });
  const a = { t, answer: () => Promise.resolve({ ...t.info, downloading: { fraction: edge / 270, playable_seconds: edge, speed: 0, arriving: false } }) };
  const api = t.ctx.api;
  let opened = false;
  t.ctx.api = (url, opts = {}) => (opened && url.split('?')[0].endsWith('/playback-info') ? a.answer() : api(url, opts));
  await t.open(); await t.answer();
  opened = true;
  assert.equal(t.client(), undefined, 'Apple\'s own player (no hls.js)');
  const v = a.v = t.video();
  v.readyState = 4;
  v.seekable = v.buffered = range(0, edge - 100);
  await t.plays(0);
  for (let i = 0; i < 20; i++) { v.currentTime += 0.25; v.emit('timeupdate'); await t.advance(250); }
  v.currentTime = edge - 100; // its playlist ended at the edge: Apple's player plays to it and ends its element
  v.paused = true;
  v.emit('pause');
  v.emit('ended');
  await t.advance(1000);
  assert.ok(stageClasses(t).includes('is-loading'), `waiting at the edge (${stageClasses(t)})`);
  assert.match(t.note(), /^Waiting for/);
  return a;
}

// ---------- W1: an ended listing counts as the download's limit only near it, and a same-spot loop ends on a card

test('R1. an ended listing far behind the download (its encoder died there) is no edge: no "Waiting for the download", no stream of new sessions (before: it stood still 6 s and counted as the limit)', async () => {
  const w = await world({ position: 100, edge: 250, rate: 0.3, motion: { speed: 900000, arriving: true }, dies: 134 });
  await w.run(60000);
  assert.ok(!w.notes.some((n) => /^Waiting for the download/.test(n || '')), JSON.stringify(w.notes));
  assert.ok(!stageClasses(w.t).includes('is-loading'), `no download wait (${stageClasses(w.t)})`);
  assert.equal(w.t.requests.length, 1, 'no new session after new session');
});

test('R2. an encoder that dies at the same spot within the room: one new session there, then the damage card (before: a new session every few seconds)', async () => {
  const w = await world({ position: 100, edge: 160, rate: 0, motion: { speed: 0, arriving: false }, dies: 134 });
  await w.run(90000);
  assert.equal(w.t.requests.length, 2, 'one new session at the spot');
  assert.ok(Math.abs(w.t.start(w.t.requests[1]) - 134) < 1.5, `at the spot (${w.t.start(w.t.requests[1])})`);
  assert.equal(w.t.card()?.title, 'This copy is damaged');
  assert.match(w.t.card().text, /around 2:1[34]/);
});

test('R3. the family\'s path: two qBittorrent freezes 20 s apart each hold and play on in a new session, no card', async () => {
  const w = await world({ position: 100, edge: 134, rate: 0.6 });
  const { t } = w;
  await w.run(3000);
  w.freeze();
  await w.run(10000);
  w.endList();
  await w.run(40000);
  const first = w.at();
  w.thaw(1.2);
  for (let i = 0; i < 120 && t.requests.length < 2; i++) await w.run(1000);
  w.rate = 0.3; // slower than the film once it plays on
  for (let i = 0; i < 60 && w.at() <= first + 12; i++) await w.run(1000);
  assert.ok(w.at() > first + 12, `played on past the first spot (${first} → ${w.at()})`);
  w.freeze(); // again, 12 s on: the encoder ends this session's listing where the download stopped
  w.endList();
  await w.run(30000);
  const second = w.at();
  assert.ok(second - first < 30, `the second stop is within 30 s of the first (${first}, ${second})`);
  assert.ok(stageClasses(t).includes('is-loading'), `held (${stageClasses(t)})`);
  w.thaw(1.2);
  await w.run(60000);
  assert.ok(!t.card(), `no card (${t.card()?.title})`);
  assert.equal(t.requests.length, 3);
  assert.ok(w.at() > second + 10, `it plays on (${second} → ${w.at()})`);
});

// ---------- W2: a seek ends Apple's own player's wait at its ended element

test('R4. Apple\'s own player waiting at its ended element: a seek back plays at once and its words go, no jump forward later (before: paused under "Waiting for the download…", then a new session at 2:14)', async () => {
  const a = await apple();
  const { t, v } = a;
  await seekTo(t, 124);
  await t.advance(1000);
  assert.equal(v.paused, false, 'it plays where it landed');
  assert.ok(Math.abs(v.currentTime - 24) < 0.5, `landed at 2:04 (${v.currentTime})`);
  assert.ok(!/^Waiting for/.test(t.note() || ''), `the wait's words go (${t.note()})`);
  const classes = stageClasses(t);
  assert.ok(!classes.includes('is-loading') && !classes.includes('is-paused'), `playing (${classes})`);
  a.answer = () => Promise.resolve({ ...t.info, downloading: { fraction: 160 / 270, playable_seconds: 160, speed: 900000, arriving: true } });
  for (let s = 0; s < 11; s++) { v.currentTime += 0.5; await t.advance(1000); } // element keeps playing after seek back
  assert.equal(t.requests.length, 1, 'no new session at the old spot');
});

// ---------- W3: the NAS stops answering during a wait at an ended listing

test('R5. Apple\'s own player waiting at its ended element when the NAS stops answering: its words go and it reconnects (before: "Waiting for the download…" for good)', async () => {
  const a = await apple();
  const { t } = a;
  a.answer = offline;
  await t.advance(20000);
  assert.match(t.note(), /^Waiting for/, 'still within EDGE_FRESH_MS');
  assert.equal(t.requests.length, 1);
  for (let i = 0; i < 80 && t.requests.length < 2; i++) await t.advance(250, { answer: false });
  const said = { note: t.note(), classes: stageClasses(t) }; // the NAS answers nothing: the new session waits
  assert.equal(said.note, 'Reconnecting…', 'the wait\'s words go: it reconnects');
  assert.ok(said.classes.includes('is-loading') && !said.classes.includes('is-paused'), `the spinner (${said.classes})`);
  await t.advance(5000, { answer: false });
  assert.ok(!/^Waiting for/.test(t.note() || ''), `no download wait while nothing answers (${t.note()})`);
  assert.equal(t.requests.length, 2, 'a new session');
  assert.ok(Math.abs(t.start(t.requests[1]) - 134) < 1, `at the spot (${t.start(t.requests[1])})`);
});

test('R6. the iPhone app (hls.js) held at an ended listing when the NAS stops answering: the hold\'s words go and it reconnects (before: "your NAS is slow to answer" for good, no reconnect)', async () => {
  const w = await world({ position: 100, edge: 134, rate: 0.6 });
  const { t } = w;
  await w.run(3000);
  w.freeze();
  await w.run(10000);
  w.endList();
  await w.run(40000);
  const held = w.at();
  assert.equal(t.note(), SLOW);
  w.offline = true;
  await w.run(20000, 500);
  assert.equal(t.note(), SLOW, 'still within EDGE_FRESH_MS');
  assert.equal(t.requests.length, 1);
  await w.run(15000, 500);
  assert.equal(t.note(), 'Reconnecting…', JSON.stringify(w.notes));
  const classes = stageClasses(t);
  assert.ok(classes.includes('is-loading') && !classes.includes('is-paused'), `the spinner (${classes})`);
  assert.equal(t.requests.length, 2, 'a new session, waiting for the NAS');
  assert.ok(Math.abs(t.start(t.requests[1]) - held) < 1.5, `at the spot (${t.start(t.requests[1])} vs ${held})`);
});
