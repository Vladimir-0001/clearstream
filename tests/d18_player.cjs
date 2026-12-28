'use strict';
// Day 18, player (docs/IOS-PLAYBACK.md "Day 18: player"). The real openPlayer, greedyFeed and upNextFrom.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d18_player.cjs
// M1  the iPhone app out of sight with the film paused: the greedy feed keeps only the next 30 s in memory (the rest
//     dropped, the stored copy kept), fetches nothing past it, serves a resume from memory at once, and downloads
//     ahead again on play; hls.js keeps its on-screen buffer, not 900 s; closing frees everything
// B2  tools 2's cut1: a reconnect while seconds are buffered plays them first; the held frame and the words come
//     when they run out, and the reload starts where the film got to
// U3  the Up next card never before 85 % of the runtime (the server's FINISH_FLOOR)
// L4  a hanging link (probes time out, never fail) after a failed request counts as down, so the reload goes within
//     seconds of the link's return
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const source = fs.readFileSync(path.join(__dirname, '..', 'app', 'static', 'app.js'), 'utf8');
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const MB = 1024 * 1024;

// ---------- M1: memory out of sight

// greedyFeed and its helpers, cut from app.js as tests/d12_player3.cjs cuts them, in a context of their own.
function feedApi() {
  const block = source.slice(source.indexOf('const greedyKeys'), source.indexOf('// The player is a full-viewport dialog'));
  const storage = new Map();
  const ctx = vm.createContext({
    localStorage: { getItem: (k) => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, String(v)), removeItem: (k) => storage.delete(k) },
    URL, Response, AbortController, Promise, Math, JSON, Date, Set, Map, Error, Number, Uint8Array,
    location: { href: 'https://nas.test/' }, navigator: { userAgent: 'test', storage: { persist: async () => true } },
    document: { addEventListener() {} }, performance: { now: () => Date.now() }, setTimeout,
  });
  ctx.globalThis = ctx;
  vm.runInContext(`${block}; this.api = { greedyKeys, greedyFeed };`, ctx);
  return { ...ctx.api, storage };
}
function vodPlaylist(n) {
  const lines = ['#EXTM3U', '#EXT-X-PLAYLIST-TYPE:VOD'];
  for (let i = 0; i < n; i++) {
    const id = String(i).padStart(5, '0');
    lines.push(`#EXT-X-MAP:URI="init${id}.mp4"`, '#EXTINF:6.000000,', `seg${id}.m4s`);
  }
  return { url: '/api/media/hls/abc/index.m3u8', text: [...lines, '#EXT-X-ENDLIST'].join('\n') };
}
// A NAS that answers at once: 4 MB per fragment's media (6 s at ~5.6 Mbit/s), 2 kB per init section.
function quickNas() {
  const asked = [];
  return { asked, fetcher: async (url) => {
    const name = /(init|seg)\d{5}/.exec(url)[0];
    asked.push(name);
    await sleep(1);
    const size = name.startsWith('init') ? 2048 : 4 * MB;
    return { ok: true, status: 200, headers: { get: () => null }, arrayBuffer: async () => new ArrayBuffer(size) };
  } };
}
// "At once" means served from memory: the answer comes before the event loop's next check phase, so it waited on no
// fetch and no timer, however busy the machine. A read that goes to the NAS waits on its answer and can't.
const settlesThisTurn = async (promise) => {
  let settled = false;
  promise.then(() => { settled = true; }, () => { settled = true; });
  await new Promise((r) => setImmediate(r));
  return settled;
};
const until = async (check, ms = 5000) => { const end = Date.now() + ms; while (!check() && Date.now() < end) await sleep(5); };

test('M1. paused out of sight (lean): memory keeps the next 30 s and drops the rest (before: ~130 MB here, up to 320 MB), fetches nothing past it, and a resume is served from memory at once', async () => {
  const api = feedApi(), nas = quickNas(), p = vodPlaylist(200);
  // No Cache Storage (private browsing, plain http): memory only, its cap 320 MB.
  const feed = api.greedyFeed({ playlist: p.url, text: p.text, name: 'clearstream-frag:1', store: null, fetcher: nas.fetcher });
  feed.position(600);
  feed.start();
  await until(() => feed.memory.fragments >= 30);
  await sleep(100);
  const before = feed.memory.hot;
  assert.ok(before >= 100 * MB, `downloaded ahead into memory: ${(before / MB).toFixed(0)} MB`);
  assert.equal(typeof feed.lean, 'function', 'before: no way to let it go');
  feed.lean(603); // paused at 10:03 (fragment 100), out of sight
  const after = feed.memory.hot;
  assert.ok(after <= 6 * (4 * MB + 2048), `only 30 s ahead stays (fragments 100–105): ${(after / MB).toFixed(1)} MB (was ${(before / MB).toFixed(0)} MB)`);
  assert.ok(after >= 5 * 4 * MB, `the window itself stays: ${(after / MB).toFixed(1)} MB`);
  const asked = nas.asked.length;
  await sleep(200);
  assert.equal(nas.asked.length, asked, `nothing fetched past the window: ${nas.asked.slice(asked).join(' ')}`);
  // Back: the paused frame's fragment and the next ones come from memory, no fetch (an instant resume).
  for (const i of [100, 101, 102, 103, 104, 105]) {
    const read = feed.get(i, 'media');
    assert.ok(await settlesThisTurn(read), `fragment ${i} at once (from memory, no fetch or timer wait)`);
    assert.equal((await read).byteLength, 4 * MB);
    assert.equal(nas.asked.length, asked, `fragment ${i} asked the NAS for nothing`);
  }
  assert.equal(nas.asked.length, asked, 'the resume asked the NAS for nothing');
  feed.lean(null); // play
  await until(() => nas.asked.length > asked + 10);
  assert.ok(nas.asked.length > asked + 10, 'downloading ahead again');
  feed.destroy();
  assert.deepEqual({ ...feed.memory }, { hot: 0, pending: 0, fragments: 0 }, 'closing frees it all');
});

test('M1. lean with Cache Storage: the stored copy stays (a seek back into it is served from storage), memory drops to the window', async () => {
  const api = feedApi(), nas = quickNas(), p = vodPlaylist(60), name = 'clearstream-frag:2';
  api.storage.set(api.greedyKeys.index, JSON.stringify({ [name]: { bytes: 0, used: 0 } }));
  const entries = new Map();
  const store = {
    async open() {
      return {
        async keys() { return [...entries.keys()].map((url) => ({ url })); },
        async put(url, response) { entries.set(url, await response.arrayBuffer()); },
        async match(url) { return entries.has(url) ? new Response(entries.get(url)) : undefined; },
      };
    },
    async delete() { return true; },
    async keys() { return [name]; },
  };
  const feed = api.greedyFeed({ playlist: p.url, text: p.text, name, store, fetcher: nas.fetcher });
  feed.position(0);
  feed.start();
  await until(() => feed.stored >= 20, 8000);
  const before = feed.memory.hot;
  feed.lean(30); // fragment 5
  assert.ok(feed.memory.hot < before, `memory dropped: ${(before / MB).toFixed(0)} → ${(feed.memory.hot / MB).toFixed(0)} MB`);
  assert.ok(feed.memory.hot <= 6 * (4 * MB + 2048));
  const asked = nas.asked.length;
  const media = await feed.get(15, 'media'); // dropped from memory, still stored
  assert.equal(media.byteLength, 4 * MB);
  assert.ok(!nas.asked.slice(asked).includes('seg00015'), 'served from storage, not the NAS');
  feed.destroy();
});

// The iPhone app's player with a feed of our own (its lean calls kept) and hls.js's buffer configs told apart.
const fireDoc = async (t, name) => { for (const fn of t.docListeners.get(name) || []) fn({}); await t.flush(); };
const hide = async (t) => { t.document.hidden = true; t.document.visibilityState = 'hidden'; await fireDoc(t, 'visibilitychange'); };
const show = async (t) => { t.document.hidden = false; t.document.visibilityState = 'visible'; await fireDoc(t, 'visibilitychange'); };
const pauses = async (t) => { const v = t.video(); v.paused = true; v.emit('pause'); await t.flush(); };
const SPOT = 600;
const vodSession = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8?playback_token=t${i}`, start: 0, timeline: 'vod' });
async function iphoneApp({ complete = false } = {}) {
  const leans = [], destroyed = [];
  const feed = { name: 'clearstream-frag:1', stored: 0, complete, position() {}, start() {}, ranges: () => [], hold() {},
    destroy() { destroyed.push(true); }, lean: (at) => leans.push(at) };
  const t = harness.player({ apple: true, position: SPOT, session: vodSession, mediaEvents: false,
    context: { greedyWanted: () => true, greedyFeed: () => feed,
      GREEDY_BUFFER: { maxBufferLength: 30 }, GREEDY_DEEP_BUFFER: { maxBufferLength: 900 } } });
  t.ctx.window.ManagedMediaSource = class {};
  await t.open(); await t.answer(); await t.plays(SPOT);
  return { t, feed, leans, destroyed };
}

test('M1. the player: paused and out of sight, the feed goes lean at the paused frame and hls.js keeps its on-screen 30 s (before: 900 s and the whole memory store)', async () => {
  const { t, leans } = await iphoneApp();
  await pauses(t);
  await hide(t);
  assert.deepEqual(leans, [SPOT], 'lean at the frame on screen');
  assert.equal(t.client().config.maxBufferLength, 30, 'not the 900 s hidden buffer: nothing plays');
  await show(t);
  assert.deepEqual(leans, [SPOT, null], 'back on screen: ahead again');
  // Played from the lock screen without coming back: ahead again, and the deep buffer for playing out of sight.
  await pauses(t); await hide(t);
  assert.equal(leans.at(-1), SPOT);
  const v = t.video(); v.paused = false; v.emit('play'); await t.flush();
  assert.equal(leans.at(-1), null);
  assert.equal(t.client().config.maxBufferLength, 900, 'playing out of sight: the deep buffer, as before (day 6)');
});

test('M1. guard: playing out of sight (audio, the lock screen) is not lean; iOS pausing the hidden page makes it lean; a stored film too', async () => {
  const { t, leans } = await iphoneApp({ complete: true });
  await hide(t);
  assert.deepEqual(leans, [], 'still playing: untouched');
  assert.equal(t.client().config.maxBufferLength, 900);
  await pauses(t); // iOS pauses a hidden page's video after visibilitychange
  assert.deepEqual(leans, [SPOT], 'a film the device has all of is lean too (parkLeft leaves its feed alone)');
  assert.equal(t.client().config.maxBufferLength, 30);
});

test('M1. closing the player destroys the feed (its memory freed)', async () => {
  const { t, destroyed } = await iphoneApp();
  t.ctx.state.player.destroy();
  await t.flush();
  assert.ok(destroyed.length >= 1);
});

// ---------- B2: tools 2's cut1, playing on from the buffer

const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const QUIET = 'Nothing is arriving. Waiting for the connection…';
const still = (t) => t.elements.find((e) => e.tag === 'canvas' && /player-still/.test(e.attrs.class ?? ''));
const stageOf = (t) => t.elements.filter((e) => /(^|\s)player-stage(\s|$)/.test(e.attrs.class ?? '')).at(-1);
// tests/d17_words.cjs's cutFilm: a converted film playing at 10:25 (25 s into its load) with 30 s buffered.
async function cutFilm() {
  let cut = false;
  const t = harness.player({ watchdog: true, mediaEvents: true, recordClasses: true, position: 600, limit: 7200, info: { mode: 'transcode' },
    item: { id: 1, title: 'Sandbox Long MKV', kind: 'video', mtime: 7, has_poster: true },
    session: (r, i) => (cut ? Object.assign(new TypeError('Failed to fetch'), { status: 0 })
      : { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: t.start(r), timeline: 'event' }) });
  await t.open(); await t.answer();
  const fetch = t.ctx.fetch;
  t.ctx.fetch = (url, opts) => (cut ? Promise.reject(new TypeError('Failed to fetch')) : fetch(url, opts));
  const v = t.video();
  Object.assign(v, { videoWidth: 1280, videoHeight: 720, readyState: 4, seeking: false, buffered: range(0, 30) });
  t.Element.prototype.getContext = function getContext() { return { drawImage() {}, getImageData: () => ({ data: [1, 2, 3, 255] }) }; };
  const stage = t.elements.find((e) => e.kids?.includes?.(v));
  Object.assign(stage, { clientWidth: 1280, clientHeight: 720 });
  await t.fragLoaded(0, 6);
  await t.plays(25);
  const load = v.load.bind(v);
  v.loads = 0;
  v.load = () => { v.loads++; load(); Object.assign(v, { readyState: 0, currentTime: 0, buffered: { length: 0 } }); };
  return { t, v, down: () => { cut = true; }, up: () => { cut = false; }, setFetch: (f) => { t.ctx.fetch = (url, opts) => (cut ? f(url, opts) : fetch(url, opts)); } };
}
// The element plays its buffer in 250 ms ticks while it isn't paused and has some, then waits (`waiting`).
async function playBuffer(t, v, seconds, onTick = () => {}) {
  for (let ms = 0; ms < seconds * 1000; ms += 250) {
    if (!v.paused && v.readyState >= 3 && v.buffered.length && v.currentTime + 0.25 <= v.buffered.end(0) + 1e-9) {
      v.currentTime += 0.25; v.emit('timeupdate');
    } else if (!v.paused && v.readyState >= 3) {
      v.readyState = 2; v.emit('waiting');
    }
    await t.advance(250, { answer: false });
    onTick(ms + 250);
  }
}

test('B2. hls.js gives up with 5 s buffered (cut1): the film plays those 5 s with no reconnect and no words, then the held frame and the words, and the reload starts where it got to (before: stopped at once, the 5 s thrown away)', async () => {
  const { t, v, down } = await cutFilm();
  down();
  const asks = t.requests.length;
  t.client().raise({ type: 'networkError', details: 'levelLoadError', fatal: true });
  await t.flush();
  const seen = [];
  await playBuffer(t, v, 4, (ms) => seen.push({ ms, at: v.currentTime, loads: v.loads, asks: t.requests.length, note: t.note(),
    still: still(t)?.hidden === false, loading: t.classesOf(stageOf(t)).includes('is-loading') }));
  assert.ok(v.currentTime >= 28.9, `played on from its buffer: at ${v.currentTime} (before: stopped at 25)`);
  assert.ok(seen.every((s) => s.loads === 0 && s.asks === asks), `no reload while it plays: ${seen.map((s) => s.loads).join('')}`);
  assert.ok(seen.every((s) => !s.still), 'no held frame over a moving picture');
  assert.ok(seen.every((s) => !/Reconnecting|Nothing is arriving/.test(s.note ?? '')), `no words while it plays: ${[...new Set(seen.map((s) => s.note))].join(' | ')}`);
  assert.ok(seen.every((s) => !s.loading), 'no spinner while it plays');
  // The buffer runs out: now the reconnect, the frame held and the words.
  await playBuffer(t, v, 3);
  assert.ok(t.requests.length > asks || v.loads > 0, 'it reconnects once the buffer ran out');
  assert.equal(still(t)?.hidden, false, 'the frame held');
  assert.ok(/Reconnecting|Nothing is arriving/.test(t.note()), `the words: ${t.note()}`);
  await t.advance(3000, { answer: false });
  const start = t.start(t.requests.at(-1));
  assert.ok(start >= 629 && start <= 630.1, `the reload starts where the film got to (10:29–10:30), not 10:25: ${start}`);
});

test('B2. guard: a Pause while it plays on reconnects at once, held paused at the frame it reached (nothing plays unasked)', async () => {
  const { t, v, down } = await cutFilm();
  down();
  t.client().raise({ type: 'networkError', details: 'levelLoadError', fatal: true });
  await t.flush();
  await playBuffer(t, v, 2);
  const at = v.currentTime;
  assert.ok(at >= 26.5, `played on: ${at}`);
  v.pause(); await t.flush();
  await t.advance(3000, { answer: false });
  assert.ok(t.requests.length >= 2, 'reconnected');
  const start = t.start(t.requests.at(-1));
  assert.ok(Math.abs(start - (600 + at)) <= 0.3, `at the paused frame (${600 + at}), not back at 10:25: ${start}`);
  assert.equal(v.paused, true);
});

test('B2. guard: with nothing ahead (or a frozen element) it reconnects as before', async () => {
  const { t, v, down } = await cutFilm();
  v.buffered = range(0, 25.2);
  down();
  t.client().raise({ type: 'networkError', details: 'levelLoadError', fatal: true });
  await t.flush();
  assert.match(t.note(), /Reconnecting/, 'at once');
  // Buffered but not moving (the harness's element stands still): within about a second.
  const b = await cutFilm();
  b.down();
  b.t.client().raise({ type: 'networkError', details: 'levelLoadError', fatal: true });
  await b.t.flush();
  await b.t.advance(1500, { answer: false });
  assert.ok(b.v.loads > 0 || b.t.requests.length > 1 || /Reconnecting/.test(b.t.note()), 'a still element is no reason to wait');
});

// ---------- U3: the Up next card's floor

const upNext = (() => {
  const ctx = vm.createContext({});
  vm.runInContext(source.slice(source.indexOf('const UP_NEXT_SECONDS'), source.indexOf('function nextEpisodeAfter(')), ctx);
  vm.runInContext(source.slice(source.indexOf('function watchPoint('), source.indexOf('$("#reindex-library")')), ctx);
  return ctx;
})();
const card = (end, at) => JSON.parse(JSON.stringify(upNext.upNextFrom(end, at)));

test('U3. a 25-minute episode with a black run at 15:00 (60 %): no Up next card there, the last 20 s instead (before: the card at 60 %)', () => {
  assert.deepEqual(card(1500, 900), { at: 1480, credits: false });
  assert.equal(upNext.watchPoint(905, 1500, 900), 905, 'and closing there saves the real point, as the server keeps it');
});

test('U3. the floor is the server\'s FINISH_FLOOR (85 %): credits at 86 % are used, at 84 % not', () => {
  const server = fs.readFileSync(path.join(__dirname, '..', 'app', 'routers', 'playback.py'), 'utf8');
  assert.equal(+/^FINISH_FLOOR = ([\d.]+)/m.exec(server)[1], +/const UP_NEXT_FLOOR = ([\d.]+)/.exec(source)[1], 'app.js and playback.py agree');
  assert.deepEqual(card(1500, 1290), { at: 1290, credits: true });
  assert.equal(card(1500, 1260).credits, false);
  assert.equal(upNext.watchPoint(1300, 1500, 1290), 1500, 'past real credits it is still a finish');
});

test('U3. guard: day-17 cases unchanged (the owner\'s S2 E3, a 30-minute episode\'s credits, the fixed last 20 s, short clips)', () => {
  assert.deepEqual(card(1800, 1725), { at: 1725, credits: true });
  assert.deepEqual(card(1800, null), { at: 1780, credits: false });
  assert.deepEqual(card(180.1, 160.1).credits, true);
  assert.equal(upNext.upNextFrom(100, 80), null);
  // A 2-minute-ish clip: the fixed card no earlier than 85 % either (the server finishes from there).
  assert.ok(card(125, null).at >= 125 * 0.85 - 1e-9);
});

// ---------- L4: a hanging link

test('L4. a cut whose probes time out (a hanging link, never failing): reloaded within seconds of the link\'s return (before: the backoff, up to 15 s)', async () => {
  const { t, down, up, setFetch } = await cutFilm();
  t.video().buffered = range(0, 25.1); // nothing to play on (B2): the reconnect at once
  // During the cut every request fails at once except the liveness probe, which hangs until its own timeout aborts it.
  setFetch((url, opts = {}) => (/\/healthz/.test(url)
    ? new Promise((_resolve, reject) => opts.signal?.addEventListener?.('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' }))))
    : Promise.reject(new TypeError('Failed to fetch'))));
  down();
  t.client().raise({ type: 'networkError', details: 'levelLoadError', fatal: true });
  await t.flush();
  let n = t.requests.length;
  const tries = [];
  const began = t.now();
  while (tries.length < 4 && t.now() - began < 60_000) { await t.advance(250); if (t.requests.length !== n) { n = t.requests.length; tries.push(t.now()); } }
  assert.ok(tries.length >= 4, `tries: ${tries.length}`);
  await t.advance(1000); // inside the 4th wait (4–8 s), its probes timing out
  up();
  const back = t.now(), was = t.requests.length;
  while (t.requests.length === was && t.now() - back < 20_000) await t.advance(250, { answer: false });
  const waited = (t.now() - back) / 1000;
  assert.ok(waited <= 4.5, `asked again ${waited} s after the link came back`);
  assert.equal(t.note(), QUIET, 'the connection\'s words until then');
});

test('L4. guard: one probe timing out alone, with no failure before it, is not "down" (a NAS slow to answer once)', async () => {
  const { t, down, setFetch } = await cutFilm();
  t.video().buffered = range(0, 25.1);
  // The NAS answers everything but slowly: the probe times out now and then; the session ask fails (status 0) once.
  let probes = 0;
  setFetch((url, opts = {}) => {
    if (!/\/healthz/.test(url)) return Promise.reject(new TypeError('Failed to fetch'));
    probes++;
    return probes % 2 ? new Promise((_r, reject) => opts.signal?.addEventListener?.('abort', () => reject(new Error('aborted'))))
      : Promise.resolve({ ok: true, status: 200, headers: { get: () => null } });
  });
  down();
  t.client().raise({ type: 'networkError', details: 'levelLoadError', fatal: true });
  await t.flush();
  const at = [];
  let n = t.requests.length;
  for (let s = 0; s < 60; s++) { await t.advance(500); if (t.requests.length !== n) { n = t.requests.length; at.push(t.now()); } }
  const gaps = at.slice(1).map((x, i) => (x - at[i]) / 1000);
  assert.ok(gaps.length >= 2 && gaps.at(-1) >= 4, `the backoff grows, as before: ${gaps}`);
});

// ---------- the family's path: search → Get & play → hand-off

test('P. hand-off after a cut: the point saved while it played on is the frame on screen, never ahead (the next screen resumes there)', async () => {
  const { t, v, down } = await cutFilm();
  const api = t.ctx.api, saves = [];
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && /^\/api\/playback\//.test(url)) saves.push(opts.json?.position);
    return api(url, opts);
  };
  down();
  t.client().raise({ type: 'networkError', details: 'levelLoadError', fatal: true });
  await t.flush();
  await playBuffer(t, v, 3);
  t.ctx.state.player.save(true);
  await t.flush();
  const last = saves.filter(Number.isFinite).at(-1);
  assert.ok(Number.isFinite(last), `a save: ${saves}`);
  assert.ok(last <= 600 + v.currentTime + 0.01 && last >= 600 + v.currentTime - 1, `saved ${last}, on screen ${600 + v.currentTime}`);
});
