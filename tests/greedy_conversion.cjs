'use strict';
// #334 (docs/IOS-PLAYBACK.md "12-28: one store per conversion"): the iPhone app keeps a film's fragments in a store
// named by the film, its audio and its piece grid. Two different conversions of one film (say a VAAPI run, then a CPU
// one after the GPU was switched off, or a deploy with other encoder settings) have the same grid, so the second
// played the first one's stored pieces: init sections and fragments of two encodes mixed in one picture. The NAS now
// names its conversion in the session answer and the store name carries it.
// The real openPlayer (player_harness greedyApp) names the store; the real greedy feed (app.js's greedy block, as
// greedy_cache.cjs loads it) plays from it.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/greedy_conversion.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const SOURCE = fs.readFileSync(path.join(__dirname, '..', 'app', 'static', 'app.js'), 'utf8');
const block = SOURCE.slice(SOURCE.indexOf('const greedyKeys'), SOURCE.indexOf('// The player is a full-viewport dialog'));

function greedy() {
  const storage = new Map();
  const ctx = vm.createContext({
    localStorage: { getItem: (k) => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, String(v)), removeItem: (k) => storage.delete(k) },
    URL, Response, AbortController, Promise, Math, JSON, Date, Set, Map, Error, Number,
    location: { href: 'https://nas.test/' }, navigator: { userAgent: 'test-agent', storage: { persist: async () => true } },
    document: { addEventListener() {} }, performance: { now: () => Date.now() }, setTimeout,
  });
  ctx.globalThis = ctx;
  vm.runInContext(`${block}; this.api = { greedyName, greedyFeed };`, ctx);
  return ctx.api;
}

function fakeCaches() {
  const stores = new Map();
  return {
    stores,
    async open(name) {
      if (!stores.has(name)) stores.set(name, new Map());
      const m = stores.get(name);
      return {
        async keys() { return [...m.keys()].map((url) => ({ url })); },
        async put(url, response) { m.set(url, Buffer.from(await response.arrayBuffer())); },
        async match(url) { return m.has(url) ? new Response(m.get(url)) : undefined; },
      };
    },
    async delete(name) { return stores.delete(name); },
    async keys() { return [...stores.keys()]; },
  };
}

// The same piece grid for both conversions (6 s fragments); only the session differs.
function playlist(n, session) {
  const lines = ['#EXTM3U', '#EXT-X-PLAYLIST-TYPE:VOD'];
  for (let i = 0; i < n; i++) {
    const id = String(i).padStart(5, '0');
    lines.push(`#EXT-X-MAP:URI="init${id}.mp4?playback_token=t"`, '#EXTINF:6.000000,', `seg${id}.m4s?playback_token=t`);
  }
  return { url: `/api/media/hls/${session}/index.m3u8?playback_token=t`, text: [...lines, '#EXT-X-ENDLIST'].join('\n') };
}

// The NAS of one conversion: every byte of its pieces is `fill`.
function nas(fill) {
  const log = [];
  return {
    log,
    fetcher: async (url) => {
      const name = /(init|seg)\d{5}/.exec(url)[0];
      log.push(name);
      return { ok: true, status: 200, headers: { get: () => '0' },
               arrayBuffer: async () => new Uint8Array(name.startsWith('init') ? 10 : 1000).fill(fill).buffer };
    },
  };
}
const until = async (check, ms = 3000) => {
  const end = Date.now() + ms;
  while (!check()) {
    if (Date.now() > end) throw new Error('timed out');
    await new Promise((r) => setImmediate(r)); // poll the state, no timer bet
  }
};
const fast = (ms) => new Promise((r) => setTimeout(r, Math.min(ms, 2)));

// The store name the real openPlayer gives this film when the NAS answers with `conversion` (undefined: an older NAS).
async function storeName(real, conversion) {
  const { t } = await harness.greedyApp({ before: (t) => {
    t.ctx.greedyName = real.greedyName;
    const api = t.ctx.api;
    t.ctx.api = async (url, opts) => {
      const r = await api(url, opts);
      return /\/hls\?/.test(String(url)) && r?.session && conversion !== undefined ? { ...r, conversion } : r;
    };
  } });
  return t.feed.options.name;
}

const VAAPI = 'vaapiauto3f2a91', CPU = 'cpuauto7c04de';

test('C1. two conversions of one film on the same piece grid: the first one\'s store never feeds the second', async () => {
  const real = greedy();
  const first = await storeName(real, VAAPI), second = await storeName(real, CPU);
  const store = fakeCaches();
  const p = playlist(5, 's1');
  const nas1 = nas(1);
  const feed1 = real.greedyFeed({ playlist: p.url, text: p.text, name: first, store, fetcher: nas1.fetcher, wait: fast });
  feed1.start();
  await until(() => feed1.complete);
  feed1.destroy();
  assert.equal(nas1.log.length, 10, 'the first conversion stored the whole film');

  const nas2 = nas(2);
  const p2 = playlist(5, 's2');
  const feed2 = real.greedyFeed({ playlist: p2.url, text: p2.text, name: second, store, fetcher: nas2.fetcher, wait: fast });
  feed2.start();
  for (let i = 0; i < 5; i++) {
    for (const kind of ['init', 'media']) {
      const bytes = new Uint8Array(await feed2.get(i, kind));
      assert.equal(bytes[0], 2, `piece ${i} (${kind}) comes from the second conversion, not the first one's store`);
    }
  }
  await until(() => feed2.complete);
  feed2.destroy();
  assert.equal(nas2.log.filter((n) => n.startsWith('seg')).length, 5, 'every fragment of the second conversion was fetched');
});

test('C2. the same conversion again reuses its store (the point of the store stays)', async () => {
  const real = greedy();
  assert.equal(await storeName(real, CPU), await storeName(real, CPU));
});

test('C3. an old store (named before the tag) never matches a tagged session, and an untidy tag stays a safe name', async () => {
  const real = greedy();
  const old = await storeName(real, undefined), tagged = await storeName(real, CPU);
  // The real pre-#334 name: this film, audio and grid with the params as they were before the tag (no `c` at all).
  const parts = /^(clearstream-frag:\d+-\d+-)(a0)c(\w*)(-\w+)$/.exec(tagged);
  assert.ok(parts && parts[3] === CPU, tagged);
  const before334 = parts[1] + parts[2] + parts[4];
  assert.notEqual(tagged, before334, 'a store from before #334 never feeds a tagged session');
  assert.notEqual(old, before334, 'nor an untagged one (an older NAS): it ages out');
  assert.notEqual(tagged, old);
  assert.match(await storeName(real, 'cpu auto/../x'), /^clearstream-frag:[\w.-]+$/);
});
