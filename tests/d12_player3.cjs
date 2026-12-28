'use strict';
// Day 12, player 3 (docs/IOS-PLAYBACK.md "Day 12: player 3"). The real openPlayer (and greedyFeed) in the shared harness.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d12_player3.cjs
// G1  the deploy gate for the NAS's start limit (20 event-HLS starts per sign-in in 10 s, then 429 + Retry-After): a
//     burst of seeks asks once its presses settle (ten quick → taps sent 11 asks, a held arrow key 31), while the
//     clock follows every press; a 429 on /hls waits Retry-After with true words, asks nothing meanwhile (a seek
//     pressed during the wait included), then loads the newest spot and plays on: never a stopped film or a card
// S2  the iPhone app's start (the greedy feed): the second fragment is asked for as soon as the first is in, not after
//     storage wrote it; a store slow to open doesn't hold the start (the NAS serves it, the store what it holds once it
//     answers); a store that answers in time is still used; the `start` diagnostic carries the start's timings
// R3  back from the background with a decode error: hls.js re-attaches the element on the same session at the spot,
//     with the frame on screen held; nothing shown in 4 s: the load again; Apple's own player: the load as before
// P4  a restart's refill wait reads "Pause" on the play buttons; pressed, it pauses and nothing plays unasked
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const key = (t, k) => t.dialog().emit('keydown', { key: k, target: t.dialog() });
const clockText = (t) => t.elements.find((e) => e.attrs?.class === 'player-time')?.textContent;
const SLOW = 'Your library asked this screen to slow down. Going on in a moment…';

// A converted film (event HLS: every seek outside the buffer is a new start on the NAS), playing at 10:00.
// `refuse(r, i)`: an Error to answer ask i with instead (a 429), else the session.
async function playing({ refuse = () => null } = {}) {
  const t = harness.player({ position: 600, info: { mode: 'transcode' },
    session: (r, i) => refuse(r, i) ?? { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: t.start(r), timeline: 'event' } });
  await t.open(); await t.answer(); await t.plays(0);
  t.asks = () => t.requests.slice(1);
  return t;
}
const tooMany = (after) => Object.assign(new Error('This screen started the film 20 times in a few seconds. Try again in 4 seconds.'),
  { status: 429, retryAfter: after, body: { detail: 'x' } });

// ---------- G1: seek bursts and the NAS's start limit

test('G1. ten quick → taps (150 ms apart) ask the NAS twice, not 11 times, and the clock follows every tap', async () => {
  const t = await playing();
  const shown = [];
  for (let i = 0; i < 10; i++) {
    key(t, 'ArrowRight'); await t.flush();
    shown.push(clockText(t));
    await t.advance(150);
  }
  await t.advance(2000);
  const asks = t.asks();
  assert.ok(asks.length <= 2, `before: one ask per tap (${asks.length}: ${asks.map(t.start).join(', ')})`);
  assert.equal(t.start(asks[0]), 610, 'the first tap asks at once');
  assert.equal(t.start(asks.at(-1)), 700, 'the burst\'s last spot is asked for');
  assert.equal(new Set(shown).size, 10, `the clock moved on every tap: ${shown.join(' ')}`);
});

test('G1. a held arrow key (30 presses, 33 ms apart: auto-repeat) asks twice, not 31 times', async () => {
  const t = await playing();
  for (let i = 0; i < 30; i++) { key(t, 'ArrowRight'); await t.flush(); await t.advance(33); }
  await t.advance(2000);
  assert.ok(t.asks().length <= 2, `${t.asks().length} asks`);
  assert.equal(t.start(t.asks().at(-1)), 900);
});

test('G1. guard: one tap asks at once, and taps a second apart each ask (no wait added to a single seek)', async () => {
  const t = await playing();
  key(t, 'ArrowRight'); await t.flush();
  assert.equal(t.asks().length, 1, 'asked with no wait');
  await t.advance(1000);
  key(t, 'ArrowLeft'); await t.flush();
  assert.equal(t.asks().length, 2);
  assert.equal(t.start(t.asks()[1]), 600);
});

test('G1. a 429 on /hls waits its Retry-After with true words, asks nothing meanwhile, then plays at the newest spot', async () => {
  const t = await playing({ refuse: (r, i) => (i === 1 ? tooMany(4) : null) });
  key(t, 'ArrowRight'); await t.flush(); await t.answer();
  assert.equal(t.note(), SLOW);
  await t.advance(1500);
  key(t, 'ArrowRight'); await t.flush(); // pressed during the wait
  await t.advance(600);
  assert.equal(t.asks().length, 1, `nothing asked during the NAS's wait (${t.asks().map(t.start).join(', ')})`);
  assert.match(clockText(t), /^.1:23:57$/, 'the clock shows the newest spot meanwhile (10:20: 1:23:57 left)');
  assert.equal(t.note(), SLOW, 'still saying why');
  await t.advance(2000);
  assert.equal(t.asks().length, 2, 'asked once the wait was over');
  assert.equal(t.start(t.asks()[1]), 620, 'the newest spot');
  await t.advance(1000);
  assert.equal(t.asks().length, 2, 'the wait\'s own load (the old spot) asked nothing');
  assert.equal(t.alert(), undefined, 'no card');
  await t.fragLoaded(0, 2); await t.fragLoaded(2, 2); // day 13: a seek made while playing waits for two fragments
  assert.equal(t.video().paused, false, 'not held paused: the film goes on');
  await t.plays(0);
  assert.notEqual(t.note(), SLOW, 'the words go once it plays');
});

test('G1. guard: a 429 with no seek meanwhile loads the same spot after Retry-After (at most 30 s), playing', async () => {
  const t = await playing({ refuse: (r, i) => (i === 1 ? tooMany(7) : null) });
  key(t, 'ArrowRight'); await t.flush();
  await t.advance(6900);
  assert.equal(t.asks().length, 1);
  await t.advance(200);
  assert.equal(t.asks().length, 2);
  assert.equal(t.start(t.asks()[1]), 610);
  assert.equal(t.alert(), undefined);
  assert.equal(t.video().paused, false);
});

// ---------- S2: the start on the iPhone app (the greedy feed), and its timings in the `start` diagnostic

// greedyFeed and its helpers, cut from app.js as tests/greedy_cache.cjs cuts them, in a context of their own.
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
function feedApi() {
  const source = fs.readFileSync(path.join(__dirname, '..', 'app', 'static', 'app.js'), 'utf8');
  const block = source.slice(source.indexOf('const greedyKeys'), source.indexOf('// The player is a full-viewport dialog'));
  const storage = new Map();
  const ctx = vm.createContext({
    localStorage: { getItem: (k) => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, String(v)), removeItem: (k) => storage.delete(k) },
    URL, Response, AbortController, Promise, Math, JSON, Date, Set, Map, Error, Number,
    location: { href: 'https://nas.test/' }, navigator: { userAgent: 'test', storage: { persist: async () => true } },
    document: { addEventListener() {} }, performance: { now: () => Date.now() }, setTimeout,
  });
  ctx.globalThis = ctx;
  vm.runInContext(`${block}; this.api = { greedyKeys, greedyFeed };`, ctx);
  return { ...ctx.api, storage };
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
// A store as slow as WebKit's on a phone that holds a lot (docs/IOS-PLAYBACK.md "Day 12: player 3"): opening a
// film's cache takes `openMs`, each write `putMs`. `stored`: fragments already in it.
function slowStore({ openMs = 0, putMs = 0, stored = [] } = {}) {
  const entries = new Map();
  for (const i of stored) for (const k of ['init', 'media']) entries.set(`https://nas.test/__clearstream-cache/${i}.${k}`, Buffer.from(`${k}${i}`));
  return {
    entries,
    async open() {
      await sleep(openMs);
      return {
        async keys() { return [...entries.keys()].map((url) => ({ url })); },
        async put(url, response) { await sleep(putMs); entries.set(url, Buffer.from(await response.arrayBuffer())); },
        async match(url) { return entries.has(url) ? new Response(entries.get(url)) : undefined; },
      };
    },
    async delete() { return true; },
    async keys() { return ['clearstream-frag:9']; },
  };
}
function vodPlaylist(n) {
  const lines = ['#EXTM3U', '#EXT-X-PLAYLIST-TYPE:VOD'];
  for (let i = 0; i < n; i++) {
    const id = String(i).padStart(5, '0');
    lines.push(`#EXT-X-MAP:URI="init${id}.mp4"`, '#EXTINF:6.000000,', `seg${id}.m4s`);
  }
  return { url: '/api/media/hls/abc/index.m3u8', text: [...lines, '#EXT-X-ENDLIST'].join('\n') };
}
// A NAS that answers each fragment in 5 ms; `asked` keeps what was asked and when (ms from `t0`).
function quickNas() {
  const t0 = Date.now(), asked = [];
  return { asked, t0, fetcher: async (url) => {
    asked.push({ name: /(init|seg)\d{5}/.exec(url)[0], at: Date.now() - t0 });
    await sleep(5);
    return { ok: true, status: 200, headers: { get: () => null }, arrayBuffer: async () => new Uint8Array(64).buffer };
  } };
}

test('S2. a fresh start asks for its second fragment as soon as the first is in, not after storage wrote it (iPhone: 8–10 s)', async () => {
  const api = feedApi(), name = 'clearstream-frag:9';
  api.storage.set(api.greedyKeys.index, JSON.stringify({ [name]: { bytes: 0, used: 0 } }));
  const store = slowStore({ putMs: 700 }), nas = quickNas(), p = vodPlaylist(20);
  const feed = api.greedyFeed({ playlist: p.url, text: p.text, name, store, fetcher: nas.fetcher });
  feed.position(0);
  feed.start();
  await feed.get(0, 'media');
  const first = Date.now() - nas.t0;
  await sleep(300);
  const second = nas.asked.find((a) => a.name === 'seg00001');
  assert.ok(second, `before: the second fragment waited for two writes of 700 ms (asked: ${nas.asked.map((a) => a.name).join(' ')})`);
  // Before, it waited for two 700 ms writes (1400 ms). 150 ms was too tight for a loaded CI runner (247 ms on day 13).
  assert.ok(second.at - first < 600, `asked ${second.at - first} ms after the first was in`);
  await sleep(3000);
  assert.ok(store.entries.has('https://nas.test/__clearstream-cache/1.media'), 'still written to storage, behind the downloads');
  assert.equal(nas.asked.filter((a) => a.name === 'seg00001').length, 1, 'a fragment waiting for its write is never downloaded again');
  feed.destroy();
});

test('S2. a start whose store is slow to open (a phone holding a whole film) plays from the NAS within 0.5 s, not after the store', async () => {
  const api = feedApi(), name = 'clearstream-frag:9';
  api.storage.set(api.greedyKeys.index, JSON.stringify({ [name]: { bytes: 128, used: 0 } }));
  const store = slowStore({ openMs: 2000, stored: [5, 6, 7, 8, 9, 10, 11] }), nas = quickNas(), p = vodPlaylist(40);
  const feed = api.greedyFeed({ playlist: p.url, text: p.text, name, store, fetcher: nas.fetcher });
  feed.position(30);
  feed.start();
  const t = Date.now();
  await feed.get(5, 'init');
  await feed.get(5, 'media');
  assert.ok(Date.now() - t < 600, `the first fragment took ${Date.now() - t} ms (the store opens after 2000)`);
  await sleep(2300);
  const before = nas.asked.length;
  const stored = await feed.get(9, 'media');
  assert.equal(Buffer.from(stored).toString(), 'media9', 'once the store answers, what it holds comes from it');
  assert.ok(!nas.asked.slice(before).some((a) => a.name === 'seg00009'));
  assert.equal(feed.served.fetched, 1, `the start's fragment came from the NAS (${JSON.stringify(feed.served)})`);
  assert.equal(feed.served.stored, 1, 'fragment 9 from the store');
  assert.ok(!nas.asked.some((a) => ['seg00008', 'seg00009', 'seg00010'].includes(a.name)), `nothing far ahead downloaded while the store was late: ${nas.asked.map((a) => a.name).join(' ')}`);
  feed.destroy();
});

test('S2. guard: a store that answers at once still serves a stored start fragment (no download)', async () => {
  const api = feedApi(), name = 'clearstream-frag:9';
  api.storage.set(api.greedyKeys.index, JSON.stringify({ [name]: { bytes: 128, used: 0 } }));
  const store = slowStore({ stored: [5, 6] }), nas = quickNas(), p = vodPlaylist(40);
  const feed = api.greedyFeed({ playlist: p.url, text: p.text, name, store, fetcher: nas.fetcher });
  feed.position(30);
  feed.start();
  assert.equal(Buffer.from(await feed.get(5, 'media')).toString(), 'media5');
  assert.ok(!nas.asked.some((a) => a.name === 'seg00005'));
  feed.destroy();
});

test('S2. the start diagnostic carries the start\'s timings: ask→answer, →first fragment, first→second, →playing', async () => {
  const ignore = harness.IGNORED.filter((n) => n !== 'audioCheck');
  const t = harness.player({ position: 600, info: { mode: 'transcode' }, ignore });
  const posted = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts) => { if (url.endsWith('/diagnostic')) posted.push(opts.json); return api(url, opts); };
  await t.open();
  await t.advance(300, { answer: false });
  await t.answer();
  await t.advance(450);
  await t.fragLoaded(0, 2);
  await t.advance(1200);
  await t.fragLoaded(2, 2);
  await t.advance(150);
  await t.plays(0);
  const v = t.video(); // #252: the start time is the clock's first move (CLOCK_MOVED), here at once
  v.currentTime = 0.3;
  v.emit('timeupdate');
  await t.advance(6100);
  const start = posted.find((d) => d.event === 'start');
  assert.ok(start, `a start report (${posted.map((d) => d.event).join(', ')})`);
  assert.equal(start.start_answer_ms, 300);
  assert.equal(start.start_first_ms, 450);
  assert.equal(start.start_second_ms, 1200);
  assert.equal(start.start_playing_ms, 2100);
  assert.equal(start.start_stored, null, 'no greedy feed here');
  assert.equal(start.reason, 'a300 f450 s1200 p2100 c-/-');
});

// ---------- R3: back from the background with a decode error: re-attach on the same session, the frame held

const SPOT = 554.8;
// An iPhone app (tests/d6_hidden_damage.cjs's): greedy hls.js on ManagedMediaSource, a remux on native VOD. A 2d
// context that records draws (tests/d12_polish.cjs's), so the held frame can be seen.
function iphone({ apple = true, hlsjs = true } = {}) {
  const feed = { name: 'clearstream-frag:1', stored: 666, position() {}, start() {}, destroy() {}, ranges: () => [] };
  const t = harness.player({ apple, position: SPOT, info: { mode: 'remux', audio: [{ codec: 'aac', channels: 6, default: true }] },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: 'vod' }),
    context: hlsjs ? { greedyWanted: () => true, greedyFeed: () => feed } : {} });
  if (hlsjs) t.ctx.window.ManagedMediaSource = class {};
  t.drawn = [];
  t.Element.prototype.getContext = function getContext() {
    return { drawImage: () => t.drawn.push(1), getImageData: () => ({ data: [1, 2, 3, 255] }) };
  };
  t.reports = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { if (/\/diagnostic$/.test(url)) t.reports.push(opts.json); return api(url, opts); };
  return t;
}
const fire = async (t, name) => { for (const fn of t.docListeners.get(name) || []) fn({}); await t.flush(); };
async function backWithDecodeError(t) {
  await t.open(); await t.answer(); await t.plays(SPOT);
  const v = t.video();
  Object.assign(v, { videoWidth: 1920, videoHeight: 1080, readyState: 4, seeking: false });
  const stage = t.elements.find((e) => e.kids?.includes?.(v)); // the player's stage, which the still is sized to
  stage.clientWidth = 390; stage.clientHeight = 844;
  t.document.hidden = true; await fire(t, 'visibilitychange');
  await t.advance(30000);
  t.document.hidden = false; await fire(t, 'visibilitychange');
  await t.advance(1000);
  await t.decodeError();
}

test('R3. back from the background with a decode error: hls.js re-attaches on the same session, at the spot, playing (before: a new session, 6.7 s frozen)', async () => {
  const t = iphone();
  await backWithDecodeError(t);
  assert.equal(t.requests.length, 1, `before: a new session ask (${t.requests.map((r) => t.start(r)).join(', ')})`);
  assert.equal(t.client().recovered, 1, 'hls.js re-attached the element (recoverMediaError)');
  assert.equal(t.client().destroyed, false, 'the same hls.js, feed and session');
  assert.equal(t.note(), 'Loading this part again…');
  assert.equal(t.video().paused, false, 'the viewer is looking at it: it plays');
  const v = t.video();
  v.currentTime = 0; // hls.js re-attached it at 0:00
  v.emit('loadedmetadata');
  assert.equal(v.currentTime, SPOT, 'back at the spot');
  const left = t.reports.find((r) => r.event === 'left_reload');
  assert.equal(left?.reason, 'decode reattach');
  await t.plays(SPOT);
  await t.advance(10000);
  assert.equal(t.requests.length, 1, 'nothing reloaded once it played');
  assert.equal(t.note(), '');
  assert.deepEqual(t.reports.filter((r) => r.event === 'damaged'), []);
});

test('R3. the frame on screen is held over the re-attach (the still), until the element shows its own', async () => {
  const t = iphone();
  await backWithDecodeError(t);
  const still = t.elements.find((e) => e.tag === 'canvas' && e.attrs.class === 'player-still');
  assert.equal(t.client().recovered, 1);
  assert.ok(t.drawn.length >= 1, 'the frame on screen was drawn');
  assert.equal(still.hidden, false, 'and shown');
  assert.ok(Math.abs(still.width / still.height - 16 / 9) < .01, 'video aspect, not portrait-stage letterboxes');
  assert.ok(still.width <= 390 * 2 && still.height <= 844 * 2, 'bounded by the fitted stage at at most 2x');
  t.video().seeking = false;
  t.video().emit('playing');
  assert.equal(still.hidden, true, 'gone once the element plays again');
});

test('R3. a re-attach that shows nothing within 4 s loads again at the spot, as before', async () => {
  const t = iphone();
  await backWithDecodeError(t);
  assert.equal(t.requests.length, 1);
  await t.advance(4100);
  assert.equal(t.requests.length, 2, 'the load again');
  assert.equal(t.start(t.requests[1]), SPOT);
  assert.doesNotMatch(t.requests[1].path, /force=true/);
});

test('R3. Apple\'s own player (no hls.js) re-attaches on its session too (day 13: tests/d13_player.cjs N2)', async () => {
  const t = iphone({ hlsjs: false });
  await backWithDecodeError(t);
  assert.equal(t.requests.length, 1, 'day 12: a new session ask');
  assert.equal(t.video().getAttribute('src'), '/api/media/hls/s0/index.m3u8');
});

// ---------- P4: the play buttons during a restart's refill wait (player 2's next step 4)

// tests/d12_player2.cjs's restart: a converted film playing at 10:10 loses its session (a fragment's 404, /stats 404),
// and the new stream's load waits for two fragments before it plays (refillThenPlay).
async function restarted({ paused = false } = {}) {
  const t = harness.player({ position: 600, info: { mode: 'transcode' },
    playlist: (url) => (/\/stats/.test(url) ? { ok: false, status: 404 } : { ok: true, status: 200 }) });
  await t.open(); await t.answer(); await t.plays(10);
  const v = t.video();
  if (paused) { v.pause(); v.emit('pause'); await t.flush(); }
  const first = t.client();
  first.raise({ type: 'networkError', details: 'fragLoadError', fatal: true, frag: { start: 30, duration: 2 }, response: { code: 404 } });
  await t.flush();
  for (let i = 0; i < 40 && t.client() === first; i++) await t.advance(250);
  assert.equal(t.requests.length, 2, 'one reload');
  Object.assign(v, { readyState: 4, seeking: false, currentTime: 0, buffered: { length: 0 } });
  v.emit('pause'); // the load's own detach, as browsers fire it
  await t.flush();
  return { t, v };
}
const fragIn = async (t, v, start, duration = 2) => {
  v.buffered = { length: 1, start: () => 0, end: () => start + duration };
  await t.fragLoaded(start, duration);
};
const playButtons = (t) => t.elements.filter((e) => e.tag === 'button' && /(^| )(player-big|player-touch-hide)( |$)/.test(e.attrs.class)
  && ['Play', 'Pause', 'Watch again'].includes(e.getAttribute('aria-label')));

test('P4. during a restart\'s refill wait the play buttons say "Pause" (the film is playing to the viewer), before: "Play"', async () => {
  const { t, v } = await restarted();
  assert.equal(v.paused, true, 'the element waits for its fragments');
  const labels = playButtons(t).map((b) => b.getAttribute('aria-label'));
  assert.deepEqual(labels, ['Pause', 'Pause'], `the control bar's and the big one: ${labels.join(', ')}`);
  await fragIn(t, v, 0); await fragIn(t, v, 2);
  await t.advance(250);
  assert.equal(v.paused, false);
  v.emit('play'); await t.flush();
  assert.deepEqual(playButtons(t).map((b) => b.getAttribute('aria-label')), ['Pause', 'Pause'], 'and on, playing');
});

test('P4. "Pause" pressed during the wait pauses: the wait ends and nothing plays afterwards', async () => {
  const { t, v } = await restarted();
  const [bar] = playButtons(t);
  bar.emit('click', { detail: 1 }); await t.flush();
  assert.deepEqual(playButtons(t).map((b) => b.getAttribute('aria-label')), ['Play', 'Play'], 'paused now');
  await fragIn(t, v, 0); await fragIn(t, v, 2);
  await t.advance(11_000);
  assert.equal(v.paused, true, 'the viewer paused it: nothing plays unasked');
  bar.emit('click', { detail: 1 }); await t.flush();
  assert.equal(v.paused, false, 'Play plays');
});

test('P4. guard: a paused film\'s restart says "Play" (it stays paused)', async () => {
  const { t, v } = await restarted({ paused: true });
  assert.deepEqual(playButtons(t).map((b) => b.getAttribute('aria-label')), ['Play', 'Play']);
  await fragIn(t, v, 0); await fragIn(t, v, 2);
  await t.advance(11_000);
  assert.equal(v.paused, true);
});
