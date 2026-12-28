'use strict';
// #276 (live 12-27, real iPhone, greedy on): a drag back to the start of a film the phone had stored from an earlier
// watch. Fragment 0 was in the store's listing, so the feed read it from CacheStorage, and that read never answered
// (WebKit's storage, busy with the forward writes). Nothing asked the NAS for it, the forward downloads went on, and
// after 10 s the seek watch gave up and started a new session (docs/IOS-PLAYBACK.md "Stored read deadline (12-27)").
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/stored_read_deadline.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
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
// A store holding fragments `stored` from an earlier watch; reads of `stuck` never answer, reads of `late` answer
// after 2 s; with `jammed`, no write ever finishes.
function store({ stored = [], stuck = [], late = [], jammed = false } = {}) {
  const entries = new Map(), puts = [], reads = [];
  for (const i of stored) for (const k of ['init', 'media']) entries.set(`https://nas.test/__clearstream-cache/${i}.${k}`, Buffer.from(`${k}${i}`));
  const hangs = (url) => stuck.some((i) => url.endsWith(`/${i}.init`) || url.endsWith(`/${i}.media`));
  return {
    entries, puts, reads,
    async open() {
      return {
        async keys() { return [...entries.keys()].map((url) => ({ url })); },
        async put(url, response) {
          puts.push(url);
          if (jammed) return new Promise(() => {});
          entries.set(url, Buffer.from(await response.arrayBuffer()));
        },
        match(url) {
          reads.push(url);
          if (hangs(url)) return new Promise(() => {});
          if (late.some((i) => url.endsWith(`/${i}.media`))) return sleep(2000).then(() => new Response(entries.get(url)));
          return Promise.resolve(entries.has(url) ? new Response(entries.get(url)) : undefined);
        },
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
    lines.push(`#EXT-X-MAP:URI="init${id}.mp4"`, '#EXTINF:3.000000,', `seg${id}.m4s`);
  }
  return { url: '/api/media/hls/abc/index.m3u8', text: [...lines, '#EXT-X-ENDLIST'].join('\n') };
}
const nas = () => ({ asked: [], fetcher: async function fetcher(url) {
  this.asked.push(/(init|seg)\d{5}/.exec(url)[0]);
  await sleep(5);
  return { ok: true, status: 200, headers: { get: () => null }, arrayBuffer: async () => new Uint8Array(64).buffer };
} });
const range = (a, b) => Array.from({ length: b - a }, (_, k) => a + k);

// The live walk: resumed at 865 s (fragment 288 of 3 s), 0..295 stored from an earlier watch.
async function resumed({ stuck = [], late = [], slow = [] }) {
  const api = feedApi(), name = 'clearstream-frag:9';
  api.storage.set(api.greedyKeys.index, JSON.stringify({ [name]: { bytes: 296 * 128, used: 0 } }));
  const s = store({ stored: range(0, 296), stuck, late }), link = nas(), p = vodPlaylist(400);
  const feed = api.greedyFeed({ playlist: p.url, text: p.text, name, store: s, fetcher: (...a) => link.fetcher(...a),
    onStoreSlow: (count, ms) => slow.push([count, ms]) });
  feed.position(865);
  feed.start();
  await feed.get(288, 'init');
  await feed.get(288, 'media');
  await sleep(200); // the listing is done and the forward downloads run
  return { feed, link, s };
}
const within = (promise, ms) => Promise.race([promise.then(() => 'answered', (e) => `failed: ${e.message}`), sleep(ms).then(() => 'nothing')]);

test('#276: a drag to a stored fragment whose stored read never answers gets it from the NAS within seconds (before: nothing for 10 s, then a new session)', async () => {
  const { feed, link } = await resumed({ stuck: [0] });
  feed.position(0);
  const init = feed.get(0, 'init'), media = feed.get(0, 'media');
  assert.equal(await within(init, 3000), 'answered', 'before: the stored read hung and the NAS was never asked for fragment 0');
  assert.equal(await within(media, 1000), 'answered');
  assert.ok(link.asked.includes('seg00000'), `the NAS was asked for fragment 0 (${link.asked.filter((a) => a.endsWith('00000'))})`);
  feed.destroy();
});

test('#276 guard: a stored fragment whose read answers is served from the store, the NAS not asked', async () => {
  const { feed, link, s } = await resumed({ stuck: [] });
  feed.position(0);
  assert.equal(String(Buffer.from(await feed.get(0, 'media'))), 'media0');
  assert.ok(!link.asked.some((a) => a.endsWith('00000')), 'fragment 0 came from the store');
  assert.ok(s.reads.some((u) => u.endsWith('/0.media')));
  feed.destroy();
});

test('#276 guard: the fragment the NAS served for a hung read is not written again, nor counted twice', async () => {
  const api = feedApi();
  const { feed, s } = await resumed({ stuck: [0] });
  feed.position(0);
  await within(feed.get(0, 'media'), 3000);
  await sleep(300);
  assert.deepEqual(s.puts.filter((u) => /\/0\.(init|media)$/.test(u)), [], 'it is still stored: no second write');
  assert.ok(api);
  feed.destroy();
});

test('#276: after two stored reads that missed their deadline the store is suspect: the next stored fragment comes from the NAS at once, each miss logged with its count and wait', async () => {
  const slow = [];
  const { feed, link } = await resumed({ stuck: range(0, 10), slow });
  for (const i of [0, 3]) {
    feed.position(i * 3);
    assert.equal(await within(feed.get(i, 'media'), 3000), 'answered');
  }
  assert.deepEqual(slow.map(([count]) => count), [1, 2], 'one diagnostic per missed read, with the count');
  assert.ok(slow.every(([, ms]) => ms >= 1400 && ms < 3000), `waits ${slow.map(([, ms]) => ms)}`);
  feed.position(18);
  const at = Date.now();
  assert.equal(await within(feed.get(6, 'media'), 3000), 'answered');
  assert.ok(Date.now() - at < 700, `before: every stored fragment waited the deadline again (${Date.now() - at} ms)`);
  assert.ok(link.asked.includes('seg00006'), 'the NAS served it');
  assert.equal(slow.length, 2, 'no wait, no third diagnostic');
  feed.destroy();
});

test('#276: a stored answer that comes after the NAS served the fragment is dropped, the fragment handed over once', async () => {
  const { feed, link, s } = await resumed({ late: [0] });
  feed.position(0);
  let handed = 0;
  const media = feed.get(0, 'media').then((b) => { handed++; return b; });
  assert.equal(await within(media, 3000), 'answered');
  assert.equal((await media).byteLength, 64, 'the NAS bytes, not the stored copy');
  assert.ok(link.asked.includes('seg00000'));
  await sleep(1000); // the stored answer arrives now
  assert.equal(handed, 1);
  assert.equal((await feed.get(0, 'media')).byteLength, 64, 'the next ask gets the downloaded copy from memory');
  assert.deepEqual(s.puts.filter((u) => /\/0\.(init|media)$/.test(u)), [], 'no second write');
  feed.destroy();
});

test('#276: a seek while the pump waits for slow writes is fetched at once (before: up to 10 s behind the writes)', async () => {
  const api = feedApi(), link = nas(), p = vodPlaylist(400), s = store({ jammed: true });
  const feed = api.greedyFeed({ playlist: p.url, text: p.text, name: 'clearstream-frag:9', store: s, memoryCap: 100,
    fetcher: (...a) => link.fetcher(...a) });
  feed.start();
  assert.equal(await within(feed.get(0, 'media'), 2000), 'answered');
  await sleep(300); // the pump downloaded ahead and now waits for the writes that never finish
  feed.position(600);
  assert.equal(await within(feed.get(200, 'media'), 1500), 'answered', 'the seek waited behind the writes');
  feed.destroy();
});
test('#276 (desk r1): with writes that never finish, the next piece asked at the download edge every 300 ms keeps memory within its cap (before: each ask cut the write wait short, the whole film held in memory)', async () => {
  const api = feedApi(), link = nas(), p = vodPlaylist(400), s = store({ jammed: true });
  const feed = api.greedyFeed({ playlist: p.url, text: p.text, name: 'clearstream-frag:9', store: s, memoryCap: 1000,
    fetcher: (...a) => link.fetcher(...a) });
  feed.start();
  let most = 0;
  for (let i = 0; i < 40; i++) { // playback at the edge: each next piece is asked as the one before ends
    feed.position(i * 3);
    await within(feed.get(i, 'media'), 300);
    await sleep(300);
    most = Math.max(most, feed.memory.pending);
  }
  feed.destroy();
  assert.ok(most <= 1000 + 128, `pending in memory reached ${most} B over the 1000 B cap`);
});
