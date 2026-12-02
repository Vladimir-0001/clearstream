'use strict';
// Day 12 review fixes: web (docs/IOS-PLAYBACK.md "Day 12 review fixes: web"). The real openPlayer (and greedyFeed) in
// the shared harness. The owner's rule: nothing plays unasked.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d12_review_web.cjs
// W1  Pause pressed while a mid-film restart is still asking the NAS for its new session holds: the answer no longer
//     starts the refill wait anyway (before: the film played on its own once two fragments were in), and a pause in
//     the refill wait is the viewer's pause, so a later restart stays paused too (before: heldPaused() read false)
// W2  the lock screen's / headset's pause during the refill wait pauses for good (before: el.pause() on an element
//     already paused, so the wait went on and played up to 10 s later)
// W3  the greedy feed never writes again a fragment its store already holds (a store late to answer: the NAS served
//     it, then it was written again and its bytes counted twice in the index)
// W4  a paused viewer who comes back with a decode error stays paused through the re-attach (before: it played)
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const harness = require('./player_harness.js');

const playButtons = (t) => t.elements.filter((e) => e.tag === 'button' && /(^| )(player-big|player-touch-hide)( |$)/.test(e.attrs.class)
  && ['Play', 'Pause', 'Watch again'].includes(e.getAttribute('aria-label')));
const labels = (t) => playButtons(t).map((b) => b.getAttribute('aria-label'));

// A lock screen / headset / Control Center (navigator.mediaSession) the test can press.
function mediaSession() {
  const handlers = {};
  return { handlers, metadata: null, playbackState: 'none', setActionHandler(action, fn) { handlers[action] = fn; }, setPositionState() {} };
}

// tests/d12_player3.cjs's restart stopped with its new session asked, not answered, and `restarted` (answered): moved
// into the shared harness on day 13 (tests/player_harness.js `restarting`, `restarted`).
const { restarting, restarted } = harness;
const fragIn = async (t, v, start, duration = 2) => {
  v.buffered = { length: 1, start: () => 0, end: () => start + duration };
  await t.fragLoaded(start, duration);
};
const press = async (t) => { playButtons(t)[0].emit('click', { detail: 1 }); await t.flush(); };

// ---------- W1: Pause while the restart asks for its session

test('W1. harness: a restart can be stopped with its new session asked and not answered', async () => {
  const { t, v } = await restarting();
  assert.equal(v.paused, true, 'the load detached the element');
  assert.deepEqual(labels(t), ['Pause', 'Pause'], 'the film is playing to the viewer during the ask');
});

test('W1. "Pause" pressed while the restart asks for its new session holds: the answer plays nothing (before: it played on its own)', async () => {
  const { t, v, answered } = await restarting();
  await press(t);
  assert.deepEqual(labels(t), ['Play', 'Play'], 'paused now');
  await answered();
  assert.deepEqual(labels(t), ['Play', 'Play'], `before: the answer started the refill wait again (${labels(t).join(', ')})`);
  await fragIn(t, v, 0); await fragIn(t, v, 2);
  await t.advance(11_000);
  assert.equal(v.paused, true, 'nothing plays unasked');
  assert.deepEqual(labels(t), ['Play', 'Play']);
  v.emit('canplay'); await t.flush();
  assert.equal(t.note(), '', 'the picture is ready: "Reconnecting…" goes, as for a paused film\'s restart');
  await press(t);
  assert.equal(v.paused, false, 'Play plays');
});

test('W1. a pause in the refill wait is the viewer\'s: a later restart stays paused (before: heldPaused() was false and it played)', async () => {
  const { t, v } = await restarted();
  await press(t); // Pause in the wait
  assert.equal(v.paused, true);
  const second = t.client();
  second.raise({ type: 'networkError', details: 'fragLoadError', fatal: true, frag: { start: 30, duration: 2 }, response: { code: 404 } });
  await t.flush();
  for (let i = 0; i < 40 && t.requests.length < 3; i++) await t.advance(250);
  assert.equal(t.requests.length, 3, 'the second restart');
  v.emit('pause'); await t.flush();
  await fragIn(t, v, 0); await fragIn(t, v, 2);
  await t.advance(11_000);
  assert.equal(v.paused, true, 'the viewer paused it: nothing plays unasked');
  assert.deepEqual(labels(t), ['Play', 'Play']);
});

test('W1. guard: no press during the ask: the restart still waits for two fragments, then plays', async () => {
  const { t, v, answered } = await restarting();
  await answered();
  assert.equal(v.paused, true);
  await fragIn(t, v, 0);
  await t.advance(250);
  assert.equal(v.paused, true, 'one fragment: still waiting');
  await fragIn(t, v, 2);
  await t.advance(250);
  assert.equal(v.paused, false, 'two: it plays');
});

test('W1. guard: Pause then Play during the ask: the restart plays (the viewer asked)', async () => {
  const { t, v, answered } = await restarting();
  await press(t); // Pause
  await press(t); // Play
  v.emit('play'); await t.flush();
  assert.equal(v.paused, false);
  await answered();
  await fragIn(t, v, 0); await fragIn(t, v, 2);
  await t.advance(11_000);
  assert.equal(v.paused, false);
  await t.plays(4);
  // A later pause is a plain pause: no refill wait left over from that answer (it would read "Pause" and not play).
  v.pause(); v.emit('pause'); await t.flush();
  assert.deepEqual(labels(t), ['Play', 'Play']);
  await press(t);
  assert.equal(v.paused, false, 'Play plays');
});

// ---------- W2: the lock screen's pause during the refill wait

test('W2. the lock screen\'s pause during the refill wait pauses for good (before: it played up to 10 s later)', async () => {
  const session = mediaSession();
  const { t, v } = await restarted({ session });
  assert.equal(typeof session.handlers.pause, 'function');
  session.handlers.pause();
  await t.flush();
  assert.deepEqual(labels(t), ['Play', 'Play'], 'the buttons say paused');
  await fragIn(t, v, 0); await fragIn(t, v, 2);
  await t.advance(11_000);
  assert.equal(v.paused, true, 'AirPods out: nothing plays on the speaker');
});

test('W2. the lock screen\'s pause during the session ask holds too', async () => {
  const session = mediaSession();
  const { t, v, answered } = await restarting({ session });
  session.handlers.pause();
  await t.flush();
  await answered();
  await fragIn(t, v, 0); await fragIn(t, v, 2);
  await t.advance(11_000);
  assert.equal(v.paused, true);
});

test('W2. guard: the lock screen\'s pause of a paused film does nothing else, and of a playing film pauses it', async () => {
  const session = mediaSession();
  const t = harness.player({ position: 600, info: { mode: 'transcode' },
    context: { navigator: { vendor: 'Google Inc.', userAgent: 'Chrome test', mediaSession: session } } });
  await t.open(); await t.answer(); await t.plays(10);
  const v = t.video();
  session.handlers.pause();
  assert.equal(v.paused, true, 'paused');
  session.handlers.pause();
  assert.equal(v.paused, true, 'still paused (never a toggle back to playing)');
  session.handlers.play();
  assert.equal(v.paused, false);
});

// ---------- W3: the greedy feed and a store late to answer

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
// WebKit's storage on a phone holding a whole film (d12_player3's slowStore), counting writes per URL.
function slowStore({ openMs = 0, stored = [] } = {}) {
  const entries = new Map(), puts = [];
  for (const i of stored) for (const k of ['init', 'media']) entries.set(`https://nas.test/__clearstream-cache/${i}.${k}`, Buffer.from(`${k}${i}`));
  return {
    entries, puts,
    async open() {
      await sleep(openMs);
      return {
        async keys() { return [...entries.keys()].map((url) => ({ url })); },
        async put(url, response) { puts.push(url); entries.set(url, Buffer.from(await response.arrayBuffer())); },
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
const nas = () => ({ asked: [], fetcher: async function fetcher(url) {
  this.asked.push(/(init|seg)\d{5}/.exec(url)[0]);
  await sleep(5);
  return { ok: true, status: 200, headers: { get: () => null }, arrayBuffer: async () => new Uint8Array(64).buffer };
} });

test('W3. a stored fragment the NAS served while the store was late is not written again, nor counted twice (before: 128 bytes more each start)', async () => {
  const api = feedApi(), name = 'clearstream-frag:9';
  api.storage.set(api.greedyKeys.index, JSON.stringify({ [name]: { bytes: 128, used: 0 } }));
  const store = slowStore({ openMs: 1000, stored: [5, 6, 7, 8, 9, 10, 11] }), link = nas(), p = vodPlaylist(40);
  const feed = api.greedyFeed({ playlist: p.url, text: p.text, name, store, fetcher: (...a) => link.fetcher(...a) });
  feed.position(30);
  feed.start();
  await feed.get(5, 'init');
  await feed.get(5, 'media');
  assert.ok(link.asked.includes('seg00005'), 'the start\'s fragment came from the NAS (the store was late)');
  await sleep(1500);
  const index = JSON.parse(api.storage.get(api.greedyKeys.index));
  const again = store.puts.filter((u) => /\/([5-9]|1[01])\.(init|media)$/.test(u));
  assert.deepEqual(again, [], 'before: the stored fragments 5 and 6 (served by the NAS) were written again');
  // What it already held (128 bytes), plus each fragment written now (64 + 64 bytes), once.
  assert.equal(index[name].bytes, 128 + 128 * (store.puts.length / 2), `the index counts each fragment once (${index[name].bytes} bytes)`);
  feed.destroy();
});

test('W3. guard: a fragment the store doesn\'t hold is still written once, and counted once', async () => {
  const api = feedApi(), name = 'clearstream-frag:9';
  api.storage.set(api.greedyKeys.index, JSON.stringify({ [name]: { bytes: 0, used: 0 } }));
  const store = slowStore({ openMs: 1000 }), link = nas(), p = vodPlaylist(40);
  const feed = api.greedyFeed({ playlist: p.url, text: p.text, name, store, fetcher: (...a) => link.fetcher(...a) });
  feed.position(30);
  feed.start();
  await feed.get(5, 'media');
  await sleep(1500);
  assert.equal(store.puts.filter((u) => /\/5\.(init|media)$/.test(u)).length, 2, 'init and media, once each');
  const index = JSON.parse(api.storage.get(api.greedyKeys.index));
  assert.equal(index[name].bytes % 128, 0);
  assert.equal(index[name].bytes, 128 * (store.puts.length / 2), 'each written fragment counted once');
  feed.destroy();
});

// ---------- W4: back with a decode error, paused

const SPOT = 554.8;
// d12_player3's iPhone app: greedy hls.js on ManagedMediaSource, a remux on native VOD.
function iphone() {
  const feed = { name: 'clearstream-frag:1', stored: 666, position() {}, start() {}, destroy() {}, ranges: () => [] };
  const t = harness.player({ apple: true, position: SPOT, info: { mode: 'remux', audio: [{ codec: 'aac', channels: 6, default: true }] },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: 'vod' }),
    context: { greedyWanted: () => true, greedyFeed: () => feed } });
  t.ctx.window.ManagedMediaSource = class {};
  t.Element.prototype.getContext = function getContext() { return { drawImage() {}, getImageData: () => ({ data: [1, 2, 3, 255] }) }; };
  return t;
}
const fire = async (t, name) => { for (const fn of t.docListeners.get(name) || []) fn({}); await t.flush(); };
async function backWithDecodeError(t, { paused }) {
  await t.open(); await t.answer(); await t.plays(SPOT);
  const v = t.video();
  Object.assign(v, { videoWidth: 1920, videoHeight: 1080, readyState: 4, seeking: false });
  const stage = t.elements.find((e) => e.kids?.includes?.(v));
  stage.clientWidth = 390; stage.clientHeight = 844;
  if (paused) { v.pause(); v.emit('pause'); await t.flush(); }
  t.document.hidden = true; await fire(t, 'visibilitychange');
  await t.advance(30000);
  t.document.hidden = false; await fire(t, 'visibilitychange');
  await t.advance(1000);
  await t.decodeError();
}

test('W4. a paused viewer back with a decode error: the re-attach holds paused (before: it played)', async () => {
  const t = iphone();
  await backWithDecodeError(t, { paused: true });
  assert.equal(t.client().recovered, 1, 'hls.js re-attached the element');
  assert.equal(t.requests.length, 1, 'on the same session');
  assert.equal(t.video().paused, true, 'paused, as the viewer left it');
  t.video().emit('loadeddata');
  t.video().emit('canplay');
  await t.advance(10_000);
  assert.equal(t.video().paused, true, 'nothing plays unasked');
  assert.equal(t.requests.length, 1, 'shown: no reload');
  assert.equal(t.note(), '', 'the picture is ready: "Loading this part again…" goes (canplay while paused)');
});

test('W4. guard: a playing viewer back with a decode error re-attaches playing, as before', async () => {
  const t = iphone();
  await backWithDecodeError(t, { paused: false });
  assert.equal(t.client().recovered, 1);
  assert.equal(t.video().paused, false);
});
