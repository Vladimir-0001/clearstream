'use strict';
// Day 14, player 2 (docs/IOS-PLAYBACK.md "Day 14: player 2"). The real openPlayer in the shared harness, on the shared
// fake NAS (tests/player_harness.js `fakeNas`), with the element firing its own play/pause events (mediaEvents).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d14_player2.cjs
// P1  (U14-1) a Pause pressed during "Reconnecting…" holds on every way back: the session's /stats ask that never
//     answers (a new session, then nothing plays), and the one that answers (the same session loads again, paused);
//     paused before the trouble, then Play during that ask: it plays
// N2  (U14-2) the picture stopped with nothing arriving from the NAS (no fragment, no playlist answer: hls.js's
//     LEVEL_LOADED) says so within 2–3 s of the stop, and "Reconnecting…" once it reconnects; not while the NAS
//     answers, and gone once the film moves
// S3  (U14-3) a far seek the NAS doesn't answer: "Loading…" from the press, then after a few seconds that the NAS is slow
//     to answer (also a paused seek); the play button says "Pause" through the wait, and pressing it holds it paused
// K4  (U14-6) a quality switch's words stay for the whole switch (the old stream's waiting/playing while it fills)
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const WAITING = 'Nothing is arriving from your NAS. Waiting for the connection…';
const SLOW_ANSWER = 'Your NAS is taking a while to answer. Still loading…';
// Day 16, player 2 (U16-6): a held link holds the player's /healthz probe too, so neither side can be told apart.
const UNSURE = /^Nothing has arrived for \d+ s\. Checking your connection and your NAS…$/;
const SWITCHING = 'Switching to a lower quality…';

// The link between the page and the NAS (the kit's `net hold`): while `t.link.held`, every fetch of the page waits,
// and is let through by `t.release()`, or fails when its signal aborts (the player's own timeouts). Session asks are
// the harness's own: held until the test answers them.
function link(t) {
  const route = t.ctx.fetch, waiting = [];
  t.link = { held: false, waiting, asked: [] };
  t.ctx.fetch = (url, opts = {}) => {
    t.link.asked.push(url);
    if (!t.link.held) return route(url, opts);
    return new Promise((resolve, reject) => {
      waiting.push({ url, go: () => route(url, opts).then(resolve, reject) });
      opts.signal?.addEventListener?.('abort', () => reject(Object.assign(new Error('The operation was aborted.'), { name: 'AbortError' })));
    });
  };
  t.release = async () => { t.link.held = false; for (const w of waiting.splice(0)) w.go(); await t.flush(); };
}
const playButton = (t) => t.elements.find((e) => e.tag === 'button' && /player-touch-hide/.test(e.attrs.class ?? ''));
const press = async (t) => { playButton(t).emit('click', { detail: 1 }); await t.flush(); };
const label = (t) => playButton(t).getAttribute('aria-label');
const bar = (t) => t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
const seekTo = async (t, to) => { const b = bar(t); b.value = to; b.emit('input'); b.emit('change'); await t.flush(); };
const statsAsks = (t) => t.link.asked.filter((url) => /\/stats/.test(url)).length;
// hls.js 1.6's own playlist timeout (non-fatal: it tries again), as the sandbox's p1/p2 logged it 10 s into the hold.
const levelTimeout = (t, fatal = false) => t.client().raise({ type: 'networkError', details: 'levelLoadTimeOut', fatal });

// A converted film (event HLS, desktop hls.js) playing at 10:10 on the fake NAS, with the stall watchdog.
async function playing({ watchdog = true } = {}) {
  const nas = harness.fakeNas({ others: [] });
  const t = harness.player({ position: 600, info: { mode: 'transcode' }, watchdog, mediaEvents: true, nas });
  t.Hls.Events.LEVEL_LOADED = 'hlsLevelLoaded'; // hls.js's playlist answers (the real one has it; the fake leaves it out)
  link(t);
  await t.open(); await t.answer();
  const v = t.video();
  Object.assign(v, { readyState: 4, seeking: false, buffered: { length: 1, start: () => 0, end: () => 12 } });
  t.client().fire('hlsLevelLoaded', { details: { live: true, edge: 20, fragments: [] } }); // its playlist answered
  await t.fragLoaded(0, 6); await t.fragLoaded(6, 6);
  await t.plays(10);
  return { t, v, first: t.client() };
}
// The link drops at 10:10.5 (this load's 10.5): the picture plays out what it has and waits there, nothing arrives.
async function dropped(opts) {
  const r = await playing(opts);
  r.t.link.held = true;
  await r.t.waits(10.5);
  return r;
}
// Run the clock to the reconnect ("Reconnecting…", the session's /stats asked and held by the dropped link).
async function toReconnect(t) {
  for (let i = 0; i < 30 && statsAsks(t) === 0; i++) {
    await t.advance(1000, { answer: false });
    if (i === 9) levelTimeout(t);
  }
  assert.equal(statsAsks(t), 1, 'the reconnect asked whether the session still runs');
  assert.equal(t.note(), 'Reconnecting…');
}

// ---------- P1 (U14-1): a Pause pressed during "Reconnecting…" holds on every way back

test('P1. Pause during "Reconnecting…", the /stats ask never answers: the new session loads paused (before: it played on its own)', async () => {
  const { t, v } = await dropped();
  await toReconnect(t);
  assert.equal(label(t), 'Pause');
  await press(t); // the viewer's Pause, while the session's /stats ask waits on the dropped link
  assert.equal(v.paused, true);
  await t.advance(9000, { answer: false }); // the ask gives up (RESUME_ASK_MS)
  assert.equal(t.requests.length, 2, 'a new session asked for');
  await t.release(); await t.answer();
  Object.assign(v, { readyState: 4, seeking: false, currentTime: 0, buffered: { length: 0 } });
  await t.fragLoaded(0, 2); await t.fragLoaded(2, 2); await t.advance(12_000);
  assert.equal(v.paused, true, 'before: the reload played, though the viewer had paused');
  assert.equal(label(t), 'Play', 'and the button says what it does');
});

test('P1. Pause during "Reconnecting…", the /stats ask answers (the session still runs): it loads again paused (before: played)', async () => {
  const { t, v, first } = await dropped();
  await toReconnect(t);
  await press(t);
  await t.release(); // the link is back: /stats answers 200
  await t.advance(1000, { answer: false });
  assert.equal(t.requests.length, 1, 'no new session: the same one goes on');
  assert.ok(first.loads.starts >= 1, 'hls.js loads from it again (startLoad)');
  await t.fragLoaded(10, 2); await t.advance(5000, { answer: false });
  assert.equal(v.paused, true, 'before: el.play() after the answer, though the viewer had paused');
  assert.equal(label(t), 'Play');
});

test('P1. paused before the link dropped, then Play during that /stats ask: the film comes back playing (before: paused)', async () => {
  const { t, v } = await playing({ watchdog: false });
  await press(t); // paused
  assert.equal(v.paused, true);
  t.link.held = true;
  levelTimeout(t, true); // hls.js gives up on the playlist: connectionLost, the reconnect waits
  await t.advance(1500, { answer: false });
  assert.equal(statsAsks(t), 1);
  await press(t); // the viewer's Play, while the /stats ask waits
  assert.equal(v.paused, false);
  await t.advance(9000, { answer: false });
  assert.equal(t.requests.length, 2);
  await t.release(); await t.answer();
  Object.assign(v, { readyState: 4, seeking: false, currentTime: 0, buffered: { length: 0 } });
  await t.fragLoaded(0, 2); await t.fragLoaded(2, 2); await t.advance(12_000);
  assert.equal(v.paused, false, 'before: held paused by the pause from before the trouble');
});

test('P1. guard: no Pause during the reconnect: the reload plays (as before)', async () => {
  const { t, v } = await dropped();
  await toReconnect(t);
  await t.advance(9000, { answer: false });
  await t.release(); await t.answer();
  Object.assign(v, { readyState: 4, seeking: false, currentTime: 0, buffered: { length: 0 } });
  await t.fragLoaded(0, 2); await t.fragLoaded(2, 2); await t.advance(12_000);
  assert.equal(v.paused, false);
});

test('P1. guard: paused before the trouble, no Play since: the way back stays paused (nothing plays unasked)', async () => {
  const { t, v } = await playing({ watchdog: false });
  await press(t);
  t.link.held = true;
  levelTimeout(t, true);
  await t.advance(1500, { answer: false });
  await t.release(); // /stats answers: the same session goes on
  await t.advance(5000, { answer: false });
  await t.fragLoaded(10, 2); await t.advance(5000, { answer: false });
  assert.equal(v.paused, true);
});

// Back from the background with a decode error (tests/d12_player3.cjs R3's iPhone app: greedy hls.js on native VOD):
// hls.js re-attaches on the same session, plays, and loads again if nothing shows within 4 s (reattach).
async function reattaching() {
  const feed = { name: 'clearstream-frag:1', stored: 666, position() {}, start() {}, destroy() {}, ranges: () => [] };
  const t = harness.player({ apple: true, position: 554.8, info: { mode: 'remux' },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: 'vod' }),
    context: { greedyWanted: () => true, greedyFeed: () => feed } });
  t.ctx.window.ManagedMediaSource = class {};
  t.Element.prototype.getContext = function getContext() { return { drawImage() {}, getImageData: () => ({ data: [1, 2, 3, 255] }) }; };
  const fire = async (name) => { for (const fn of t.docListeners.get(name) || []) fn({}); await t.flush(); };
  await t.open(); await t.answer(); await t.plays(554.8);
  const v = t.video();
  Object.assign(v, { videoWidth: 1920, videoHeight: 1080, readyState: 4, seeking: false });
  Object.assign(t.elements.find((e) => e.kids?.includes?.(v)), { clientWidth: 390, clientHeight: 844 });
  t.document.hidden = true; await fire('visibilitychange');
  await t.advance(30000);
  t.document.hidden = false; await fire('visibilitychange');
  await t.advance(1000);
  await t.decodeError();
  assert.equal(t.client().recovered, 1, 're-attached');
  assert.equal(v.paused, false, 'and playing');
  return { t, v };
}

test('P1. Pause during a re-attach that then shows nothing: the load again stays paused (before: it played)', async () => {
  const { t, v } = await reattaching();
  playButton(t).emit('click', { detail: 1 }); v.emit('pause'); await t.flush(); // the viewer's Pause
  assert.equal(v.paused, true);
  await t.advance(4100);
  assert.equal(t.requests.length, 2, 'the load again');
  await t.answer(); await t.advance(3000);
  assert.equal(v.paused, true, 'before: played, though the viewer had paused');
});

test('P1. guard: no Pause during the re-attach: the load again plays (as before)', async () => {
  const { t, v } = await reattaching();
  await t.advance(4100);
  assert.equal(t.requests.length, 2);
  await t.answer(); await t.advance(3000);
  assert.equal(v.paused, false);
});

// ---------- N2 (U14-2): words within 2–3 s of the picture stopping with nothing arriving

test('N2. the link drops: words within 3 s of the stop (before: none until "Reconnecting…" at ~16 s), then "Reconnecting…"', async () => {
  const { t } = await dropped();
  const seen = [];
  for (let s = 1; s <= 19; s++) {
    await t.advance(1000, { answer: false });
    if (s === 10) levelTimeout(t);
    seen.push(t.note());
  }
  assert.match(seen[2], UNSURE, `3 s after the stop: ${JSON.stringify(seen.slice(0, 4))}`);
  assert.ok(seen.slice(0, 2).every((n) => n === '' || UNSURE.test(n)));
  assert.equal(seen.at(-1), 'Reconnecting…', `the reconnect: ${JSON.stringify(seen.slice(-4))}`);
  const first = seen.findIndex((n) => UNSURE.test(n)), recon = seen.indexOf('Reconnecting…');
  assert.ok(seen.slice(first, recon).every((n) => UNSURE.test(n)), 'steady until the reconnect');
});

test('N2. guard: the NAS answers (its playlist every 2 s) though nothing new is listed yet: no claim about the connection', async () => {
  const { t } = await playing();
  await t.waits(10.5);
  const seen = [];
  for (let s = 1; s <= 8; s++) {
    if (s % 2 === 0) t.client().fire('hlsLevelLoaded', { details: { live: true, edge: 12, fragments: [] } });
    await t.advance(1000, { answer: false });
    seen.push(t.note());
  }
  assert.ok(!seen.includes(WAITING), JSON.stringify(seen));
});

test('N2. the link comes back and the film moves: the words go', async () => {
  const { t, v } = await dropped();
  await t.advance(4000, { answer: false });
  assert.match(t.note(), UNSURE);
  await t.release();
  v.buffered = { length: 1, start: () => 0, end: () => 14 };
  await t.fragLoaded(12, 2);
  v.readyState = 4; v.currentTime = 11; v.emit('playing'); v.emit('timeupdate'); await t.flush();
  await t.advance(1000, { answer: false });
  assert.equal(t.note(), '');
});

test('N2. a seek during the words: "Loading…" (the seek\'s own words, not the stale ones)', async () => {
  const { t } = await dropped();
  await t.advance(4000, { answer: false });
  assert.match(t.note(), UNSURE);
  await seekTo(t, 1500);
  assert.equal(t.note(), 'Loading…');
});

// ---------- S3 (U14-3): a far seek the NAS doesn't answer

test('S3. a far seek the NAS doesn\'t answer: "Loading…" from the press, then after a few seconds that the NAS is slow to answer (before: "Loading…" alone)', async () => {
  const { t, v } = await playing({ watchdog: false });
  await seekTo(t, 1500);
  assert.equal(t.note(), 'Loading…', 'from the press');
  await t.advance(2000, { answer: false });
  assert.equal(t.note(), 'Loading…');
  await t.advance(2500, { answer: false });
  assert.equal(t.note(), SLOW_ANSWER, 'the NAS hasn\'t answered for 4 s');
  await t.advance(15_000, { answer: false }); // day 19: within ASK_LIMIT_MS (20 s), after which it asks again
  assert.equal(t.note(), SLOW_ANSWER, 'steady');
  Object.assign(v, { readyState: 0, seeking: false, currentTime: 0, buffered: { length: 0 } }); // the new stream, empty
  await t.answer(); await t.advance(300, { answer: false });
  assert.equal(t.clients.length, 2, 'its stream');
  assert.equal(t.note(), 'Loading…', 'answered: the refill wait');
  v.readyState = 4;
  await t.fragLoaded(0, 2); await t.fragLoaded(2, 2); await t.flush();
  assert.equal(v.paused, false);
  assert.equal(t.note(), '');
});

test('S3. the NAS answers the ask but holds the playlist: slow-to-answer words too', async () => {
  const { t } = await playing({ watchdog: false });
  await seekTo(t, 1500);
  t.link.held = true; // the session's first playlist waits
  // Day 16, player 2 (U16-6): the NAS's liveness page still answers (only the playlist is held): the NAS's words.
  const held = t.ctx.fetch;
  t.ctx.fetch = (url, opts) => (url === '/healthz' ? Promise.resolve({ ok: true, status: 200 }) : held(url, opts));
  await t.answer();
  await t.advance(5000, { answer: false });
  assert.equal(t.note(), SLOW_ANSWER);
});

test('S3. a paused far seek the NAS doesn\'t answer: words after a few seconds (before: none at all)', async () => {
  const { t, v } = await playing({ watchdog: false });
  await press(t);
  await seekTo(t, 1500);
  assert.equal(t.note(), '', 'a paused seek says nothing at once');
  await t.advance(4500, { answer: false });
  assert.equal(t.note(), SLOW_ANSWER);
  await t.answer();
  Object.assign(v, { readyState: 4, seeking: false, currentTime: 0 });
  v.emit('canplay'); await t.flush();
  if (v.paused) assert.equal(t.note(), '', 'its frame is there: the words go');
});

test('S3. guard (p3): through a far seek\'s wait the button says "Pause", and pressing it holds the film paused when it loads', async () => {
  const { t, v } = await playing({ watchdog: false });
  await seekTo(t, 1500);
  await t.advance(6000, { answer: false });
  assert.equal(label(t), 'Pause', 'the film is playing as far as the viewer is concerned');
  await press(t);
  assert.equal(label(t), 'Play', 'it says what the next press does');
  await t.answer();
  Object.assign(v, { readyState: 4, seeking: false, currentTime: 0, buffered: { length: 0 } });
  await t.fragLoaded(0, 2); await t.fragLoaded(2, 2); await t.advance(12_000, { answer: false });
  assert.equal(v.paused, true);
  assert.equal(label(t), 'Play');
  await press(t);
  assert.equal(v.paused, false, 'Play plays');
});

// ---------- K4 (U14-6): the switch's words for the whole switch

test('K4. Lower: "Switching to a lower quality…" stays while the old stream waits and plays again during the fill (before: gone, then back)', async () => {
  const nas = harness.fakeNas({ others: [] });
  let written = 2; // the lower quality's encoder has one fragment so far
  const t = harness.player({ position: 600, info: { mode: 'transcode' }, nas });
  t.calls = nas.route(t, { text: (id) => harness.playlists.event(id === 's1' ? written : 600) });
  await t.open(); await t.answer();
  const v = t.video();
  Object.assign(v, { readyState: 4, seeking: false, videoWidth: 1920, videoHeight: 1080 });
  await t.plays(3);
  await t.choose('Quality', 'Lower'); await t.answer(); await t.advance(600);
  assert.equal(t.note(), SWITCHING);
  const seen = [];
  v.emit('waiting'); await t.flush(); seen.push(t.note());
  await t.advance(300); v.emit('playing'); await t.flush(); seen.push(t.note()); // the old feed's 503 for a moment (g2)
  await t.advance(600); seen.push(t.note());
  written = 600;
  await t.advance(600); seen.push(t.note());
  assert.equal(t.clients.length, 2, 'the switch came');
  assert.deepEqual([...new Set(seen)], [SWITCHING], `steady: ${JSON.stringify(seen)}`);
  Object.assign(v, { readyState: 4, seeking: false });
  await t.plays(0.1);
  assert.equal(t.note(), '', 'gone once the lower stream plays');
});

// ---------- Lead (from player 2's report): a far seek made while the viewer had paused played by itself

test('L1. paused, then a far seek: the new stream loads paused (before: it played; nothing plays unasked)', async () => {
  const { t, v } = await playing({ watchdog: false });
  await press(t); // the viewer's Pause
  assert.equal(v.paused, true);
  await seekTo(t, 1500);
  Object.assign(v, { readyState: 0, seeking: false, currentTime: 0, buffered: { length: 0 } });
  await t.answer(); await t.advance(300, { answer: false });
  v.readyState = 4;
  await t.fragLoaded(0, 2); await t.fragLoaded(2, 2); await t.advance(500, { answer: false });
  assert.equal(t.clients.length, 2, 'the far seek loaded a new stream');
  assert.equal(v.paused, true, 'still paused');
  assert.equal(label(t), 'Play');
});

test('L1. guard: playing, then a far seek: the new stream plays (as before)', async () => {
  const { t, v } = await playing({ watchdog: false });
  await seekTo(t, 1500);
  Object.assign(v, { readyState: 0, seeking: false, currentTime: 0, buffered: { length: 0 } });
  await t.answer(); await t.advance(300, { answer: false });
  v.readyState = 4;
  await t.fragLoaded(0, 2); await t.fragLoaded(2, 2); await t.flush();
  assert.equal(v.paused, false);
});
