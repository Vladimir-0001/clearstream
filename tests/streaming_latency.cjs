// Playback start latency (docs/PLAYBACK-LATENCY.md): the playlist handed to hls.js instead of fetched twice, the
// greedy feed's first download not waiting for a whole-cache listing, and the title page's warm start used once.
// Run: node --test tests/streaming_latency.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync('app/static/app.js', 'utf8');
const greedy = source.slice(source.indexOf('const greedyKeys'), source.indexOf('// The player is a full-viewport dialog'));
const warm = source.slice(source.indexOf('const warmStarts = new Map();'), source.indexOf('// A library copy is on the title page'));

function harness() {
  const storage = new Map();
  const ctx = vm.createContext({
    localStorage: { getItem: (k) => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, String(v)), removeItem: (k) => storage.delete(k) },
    URL, Response, AbortController, Promise, Math, JSON, Date, Set, Map, Error, Number,
    location: { href: 'https://nas.test/' },
    navigator: { userAgent: 'test-agent', storage: { persist: async () => true } },
    document: { addEventListener() {} },
    performance: { now: () => Date.now() },
    setTimeout, clearTimeout,
    sessionGeneration: 0, // day 24 (PT-83): takeWarmStart hands on only its own session generation's entry
  });
  ctx.globalThis = ctx;
  vm.runInContext(`${greedy}; ${warm}; this.api = { greedyFeed, handoffLoader, greedyKeys, warmStarts, takeWarmStart };`, ctx);
  return { ...ctx.api, storage };
}

function playlist(n) {
  const lines = ['#EXTM3U', '#EXT-X-PLAYLIST-TYPE:VOD'];
  for (let i = 0; i < n; i++) {
    const id = String(i).padStart(5, '0');
    lines.push(`#EXT-X-MAP:URI="init${id}.mp4"`, '#EXTINF:6.000000,', `seg${id}.m4s`);
  }
  return { url: '/api/media/hls/abc/index.m3u8', text: [...lines, '#EXT-X-ENDLIST'].join('\n') };
}

const until = async (check, ms = 3000) => {
  const end = Date.now() + ms;
  while (!check()) {
    if (Date.now() > end) throw new Error('timed out');
    await new Promise((r) => setTimeout(r, 2));
  }
};

class BaseLoader {
  constructor() { this.stats = { loading: { start: 0, first: 0, end: 0 }, loaded: 0, total: 0 }; this.loads = []; BaseLoader.made.push(this); }
  load(context, _config, callbacks) { this.loads.push(context.url); callbacks.onSuccess({ url: context.url, data: 'network' }, this.stats, context, null); }
  abort() {}
  destroy() {}
}
BaseLoader.made = [];

test('hls.js gets the playlist the player already fetched; later reloads go to the network', async () => {
  const h = harness();
  BaseLoader.made = [];
  const Loader = h.handoffLoader('/api/media/hls/abc/index.m3u8', '#EXTM3U\n#EXTINF:2,\nseg00000.m4s\n', BaseLoader);
  const got = [];
  const callbacks = { onSuccess: (response, stats) => got.push({ data: response.data, total: stats.total }) };
  new Loader({}).load({ url: 'https://nas.test/api/media/hls/abc/index.m3u8' }, {}, callbacks);
  assert.equal(got.length, 0, 'answered asynchronously, as a network load is');
  await until(() => got.length === 1);
  assert.match(got[0].data, /seg00000/);
  assert.equal(BaseLoader.made[0].loads.length, 0, 'no second fetch of the first playlist');
  new Loader({}).load({ url: 'https://nas.test/api/media/hls/abc/index.m3u8' }, {}, callbacks);
  assert.equal(got[1].data, 'network', 'the next reload (a growing event playlist) is fetched');
  new Loader({}).load({ url: 'https://nas.test/api/media/hls/other/index.m3u8' }, {}, callbacks);
  assert.equal(BaseLoader.made[2].loads.length, 1);
});

test("the first fragment is requested before the film's whole cache has been listed", async () => {
  const h = harness();
  const name = 'clearstream-frag:1';
  h.storage.set(h.greedyKeys.index, JSON.stringify({ [name]: { bytes: 0, used: 0 } }));
  const entries = new Map();
  const caches = {
    async open() {
      return {
        async keys() { await new Promise((r) => setTimeout(r, 800)); return [...entries.keys()].map((url) => ({ url })); },
        async put(url, response) { entries.set(url, Buffer.from(await response.arrayBuffer())); },
        async match(url) { return entries.has(url) ? new Response(entries.get(url)) : undefined; },
      };
    },
    async delete() { return true; },
    async keys() { return [name]; },
  };
  const began = Date.now(), asked = [];
  const fetcher = async (url) => {
    asked.push({ name: /(init|seg)\d{5}/.exec(url)[0], at: Date.now() - began });
    return { ok: true, status: 200, headers: { get: () => null }, arrayBuffer: async () => new Uint8Array(16).buffer };
  };
  const p = playlist(20);
  const feed = h.greedyFeed({ playlist: p.url, text: p.text, name, store: caches, fetcher, wait: async () => {} });
  feed.position(60); // a resume in fragment 10
  feed.start();
  await until(() => asked.length >= 1);
  assert.equal(asked[0].name, 'init00010');
  assert.ok(asked[0].at < 300, `first request after ${asked[0].at} ms (the listing takes 800 ms)`);
  feed.destroy();
});

test('a fragment already stored is read from storage before the listing finishes, not downloaded', async () => {
  const h = harness();
  const name = 'clearstream-frag:2';
  h.storage.set(h.greedyKeys.index, JSON.stringify({ [name]: { bytes: 32, used: 0 } }));
  const entries = new Map([
    ['https://nas.test/__clearstream-cache/3.init', Buffer.from('i3')],
    ['https://nas.test/__clearstream-cache/3.media', Buffer.from('media3')],
  ]);
  const caches = {
    async open() {
      return {
        async keys() { await new Promise((r) => setTimeout(r, 800)); return [...entries.keys()].map((url) => ({ url })); },
        async put(url, response) { entries.set(url, Buffer.from(await response.arrayBuffer())); },
        async match(url) { return entries.has(url) ? new Response(entries.get(url)) : undefined; },
      };
    },
    async delete() { return true; },
    async keys() { return [name]; },
  };
  const asked = [];
  const fetcher = async (url) => {
    asked.push(/(init|seg)\d{5}/.exec(url)[0]);
    return { ok: true, status: 200, headers: { get: () => null }, arrayBuffer: async () => new Uint8Array(16).buffer };
  };
  const p = playlist(20);
  const feed = h.greedyFeed({ playlist: p.url, text: p.text, name, store: caches, fetcher, wait: async () => {} });
  feed.position(18);
  feed.start();
  const media = await feed.get(3, 'media');
  assert.equal(Buffer.from(media).toString(), 'media3');
  assert.ok(!asked.includes('seg00003'), 'the stored fragment was not downloaded again');
  feed.destroy();
});

test("the title page's plan and resume point serve the next Play once, while fresh", () => {
  const h = harness();
  const entry = { at: Date.now(), generation: 0, plan: Promise.resolve({ mode: 'remux' }), progress: Promise.resolve({ position: 10 }) };
  h.warmStarts.set(5, entry);
  assert.equal(h.takeWarmStart(5), entry);
  assert.equal(h.takeWarmStart(5), null, 'used once: a position saved since then is never overridden');
  h.warmStarts.set(6, { ...entry, at: Date.now() - 61000 });
  assert.equal(h.takeWarmStart(6), null, 'stale after a minute');
});
