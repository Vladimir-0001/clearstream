// Greedy playback cache: the feed that downloads fragments ahead into device storage, and the hls.js
// loader that reads from it. Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync('app/static/app.js', 'utf8');
const block = source.slice(source.indexOf('const greedyKeys'), source.indexOf('// The player is a full-viewport dialog'));

function harness({ app = false, homeScreen = false, budgetGb = null } = {}) {
  const storage = new Map();
  if (budgetGb != null) storage.set('clearstream.cache.budgetGb', String(budgetGb));
  const localStorage = {
    getItem: (k) => storage.get(k) ?? null,
    setItem: (k, v) => storage.set(k, String(v)),
    removeItem: (k) => storage.delete(k),
  };
  const ctx = vm.createContext({
    localStorage, URL, Response, AbortController, Promise, Math, JSON, Date, Set, Map, Error, Number,
    location: { href: 'https://nas.test/' },
    navigator: { userAgent: 'test-agent', standalone: homeScreen, storage: { persist: async () => true } },
    document: { addEventListener() {} },
    performance: { now: () => Date.now() },
    setTimeout,
    ReactNativeWebView: app ? {} : undefined,
  });
  ctx.globalThis = ctx;
  vm.runInContext(`${block}; this.api = { greedyKeys, greedyWanted, greedyName, parseVodPlaylist, greedyFeed, greedyLoader, greedyClear, greedyIndex, greedyUsage, GREEDY_BUFFER, GREEDY_DEEP_BUFFER };`, ctx);
  return { ...ctx.api, storage };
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

function playlist(n, { session = 'abc', token = 'tok', duration = 6 } = {}) {
  const lines = ['#EXTM3U', '#EXT-X-PLAYLIST-TYPE:VOD'];
  for (let i = 0; i < n; i++) {
    const id = String(i).padStart(5, '0');
    lines.push(`#EXT-X-MAP:URI="init${id}.mp4?playback_token=${token}"`, `#EXTINF:${duration.toFixed(6)},`, `seg${id}.m4s?playback_token=${token}`);
  }
  return { url: `/api/media/hls/${session}/index.m3u8?playback_token=${token}`, text: [...lines, '#EXT-X-ENDLIST'].join('\n') };
}

// A NAS that answers one request at a time after `delay` ms, honouring aborts, with scripted statuses.
function fakeNas({ delay = 1, size = 1000, statuses = {} } = {}) {
  const log = [];
  let active = 0;
  const nas = {
    log, maxActive: 0,
    ahead: [],
    fetcher(url, { signal, headers = {} }) {
      const name = /(init|seg)\d{5}/.exec(url)[0];
      log.push(name);
      if (headers['X-Clearstream-Ahead'] === '1') nas.ahead.push(name);
      active++;
      nas.maxActive = Math.max(nas.maxActive, active);
      return new Promise((resolve, reject) => {
        const timer = setTimeout(() => {
          active--;
          const script = statuses[name];
          const status = Array.isArray(script) ? (script.shift() ?? 200) : (script ?? 200);
          resolve({ ok: status === 200, status, headers: { get: () => '0' },
                    arrayBuffer: async () => new Uint8Array(name.startsWith('init') ? 10 : size).fill(7).buffer });
        }, delay);
        signal.addEventListener('abort', () => { clearTimeout(timer); active--; reject(new Error('aborted')); });
      });
    },
  };
  return nas;
}

const until = async (check, ms = 3000) => {
  const end = Date.now() + ms;
  while (!check()) {
    if (Date.now() > end) throw new Error('timed out');
    await new Promise((r) => setTimeout(r, 2));
  }
};
const fast = (ms) => new Promise((r) => setTimeout(r, Math.min(ms, 2)));

test('greedy is on by default in the app and off in a browser unless chosen', () => {
  assert.equal(harness({ app: true }).greedyWanted(), true);
  assert.equal(harness({ homeScreen: true }).greedyWanted(), true, 'the Home Screen web app counts as the app');
  const web = harness();
  assert.equal(web.greedyWanted(), false);
  web.storage.set('clearstream.cache.mode', 'on');
  assert.equal(web.greedyWanted(), true);
  web.storage.set('clearstream.cache.failed', 'test-agent');
  assert.equal(web.greedyWanted(), false, 'a device that failed falls back to normal streaming');
});

test('cache names survive new sessions and tokens but not a different fragment plan', () => {
  const h = harness();
  const item = { id: 7, mtime: 1700000000.5 };
  const a = h.greedyName(item, 'a0', playlist(4, { session: 's1', token: 't1' }).text);
  const b = h.greedyName(item, 'a0', playlist(4, { session: 's2', token: 't2' }).text);
  assert.equal(a, b);
  assert.notEqual(a, h.greedyName(item, 'a1', playlist(4).text), 'another audio track is another cache');
  assert.notEqual(a, h.greedyName(item, 'a0', playlist(4, { duration: 5 }).text));
});

test('downloads every fragment, one request at a time, in order, into storage', async () => {
  const h = harness({ app: true });
  const caches = fakeCaches(), nas = fakeNas();
  const p = playlist(5);
  const feed = h.greedyFeed({ playlist: p.url, text: p.text, name: 'clearstream-frag:1', store: caches, fetcher: nas.fetcher, wait: fast });
  assert.equal(feed.segments.length, 5);
  assert.match(feed.segments[2].media, /^https:\/\/nas\.test\/api\/media\/hls\/abc\/seg00002\.m4s\?playback_token=tok$/);
  feed.start();
  await until(() => feed.complete);
  assert.equal(nas.maxActive, 1);
  assert.deepEqual(nas.log, ['init00000', 'seg00000', 'init00001', 'seg00001', 'init00002', 'seg00002', 'init00003', 'seg00003', 'init00004', 'seg00004']);
  assert.deepEqual(JSON.parse(JSON.stringify(feed.ranges())), [[0, 30]]);
  assert.equal(h.greedyUsage(), 5 * 1010);
  const data = await feed.get(3, 'media');
  assert.equal(data.byteLength, 1000);
  assert.equal(nas.log.length, 10, 'stored fragments are not fetched again');
  feed.destroy();

  // Reopening the film (a new session, or the app restarted) reuses what is stored.
  const again = h.greedyFeed({ playlist: playlist(5, { session: 'xyz' }).url, text: p.text, name: 'clearstream-frag:1', store: caches, fetcher: nas.fetcher, wait: fast });
  again.start();
  assert.equal((await again.get(4, 'init')).byteLength, 10);
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(nas.log.length, 10);
  assert.equal(again.complete, true);
  again.destroy();
});

test('a seek far from the download in flight aborts it and fetches the target next', async () => {
  const h = harness({ app: true });
  const nas = fakeNas({ delay: 15 });
  const p = playlist(60);
  const feed = h.greedyFeed({ playlist: p.url, text: p.text, name: 'clearstream-frag:2', store: fakeCaches(), fetcher: nas.fetcher, wait: fast });
  feed.start();
  await until(() => nas.log.length >= 2);
  const got = feed.get(40, 'media');
  assert.equal((await got).byteLength, 1000);
  assert.ok(nas.log.indexOf('init00040') <= 4, `seek target fetched promptly: ${nas.log.join(' ')}`);
  await until(() => nas.log.includes('seg00042'));
  assert.ok(!nas.log.slice(nas.log.indexOf('seg00040')).includes('init00001'), 'continues after the seek target');
  assert.equal(nas.maxActive, 1);
  feed.destroy();
});

test('a resumed start downloads from the resume point, not from the first fragment', async () => {
  // Fragment 0 first restarted the server's encoder there, then again for the fragment hls.js asked for.
  const h = harness({ app: true });
  const nas = fakeNas();
  const p = playlist(60);
  const feed = h.greedyFeed({ playlist: p.url, text: p.text, name: 'clearstream-frag:resume', store: fakeCaches(), fetcher: nas.fetcher, wait: fast });
  feed.position(130); // 6 s fragments: fragment 21
  feed.start();
  await until(() => nas.log.length >= 4);
  assert.deepEqual(nas.log.slice(0, 4), ['init00021', 'seg00021', 'init00022', 'seg00022']);
  feed.destroy();
  assert.match(source, /feed\.position\(localStart\);\s*feed\.start\(\);/, 'the player places the feed before starting it');
});

test('Picture in Picture buffers far ahead; on screen the buffer stays small', () => {
  const h = harness({ app: true });
  assert.ok(h.GREEDY_DEEP_BUFFER.maxBufferLength >= 600 && h.GREEDY_DEEP_BUFFER.maxMaxBufferLength >= 600);
  assert.equal(h.GREEDY_BUFFER.maxMaxBufferLength, 60);
  const merged = Object.assign({ ...h.GREEDY_BUFFER }, h.GREEDY_DEEP_BUFFER);
  assert.equal(Object.assign(merged, h.GREEDY_BUFFER).maxBufferLength, 30, 'returning on screen restores the small buffer');
});

test('downloads ahead are marked so the NAS can hold them while someone starts a film; waited ones are not', async () => {
  const h = harness({ app: true });
  const nas = fakeNas({ delay: 5, statuses: { init00003: [503, 503] } });
  const p = playlist(8);
  const feed = h.greedyFeed({ playlist: p.url, text: p.text, name: 'clearstream-frag:prio', store: fakeCaches(), fetcher: nas.fetcher, wait: fast });
  const first = feed.get(0, 'media'); // the player waits for fragment 0
  feed.start();
  await first;
  await until(() => feed.complete);
  assert.ok(!nas.ahead.includes('init00000') && !nas.ahead.includes('seg00000'), 'a fragment the player waits for is not marked');
  assert.ok(nas.ahead.includes('seg00005'), `fragments nobody waits for yet are marked: ${nas.ahead.join(' ')} / ${nas.log.join(' ')}`);
  assert.equal(nas.log.filter((n) => n === 'init00003').length, 3, 'a held download is retried, then completes');
  feed.destroy();
});

test('a loader that gives up no longer pulls the download back to its fragment', async () => {
  const h = harness({ app: true });
  const nas = fakeNas({ delay: 15 });
  const p = playlist(80);
  const feed = h.greedyFeed({ playlist: p.url, text: p.text, name: 'clearstream-frag:3', store: fakeCaches(), fetcher: nas.fetcher, wait: fast });
  const old = {};
  const first = feed.get(10, 'media', old).catch((e) => e.message);
  await until(() => nas.log.includes('init00010'));
  feed.release(old); // hls.js aborted that load on a seek
  assert.equal(await first, 'aborted');
  await feed.get(70, 'media', {});
  const after = nas.log.slice(nas.log.indexOf('seg00070'));
  assert.ok(!after.includes('init00010'), `released fragment not fetched again before moving on: ${nas.log.join(' ')}`);
  feed.destroy();
});

test('a busy NAS is retried; an ended session reports once and fails waiting loads', async () => {
  const h = harness({ app: true });
  const nas = fakeNas({ statuses: { init00000: [503, 503, 200], init00002: 404 } });
  const p = playlist(4);
  let dead = 0;
  const feed = h.greedyFeed({ playlist: p.url, text: p.text, name: 'clearstream-frag:4', store: fakeCaches(), fetcher: nas.fetcher,
                              wait: fast, onDead: () => dead++ });
  assert.equal((await feed.get(0, 'media')).byteLength, 1000);
  assert.deepEqual(nas.log.slice(0, 4), ['init00000', 'init00000', 'init00000', 'seg00000']);
  await until(() => dead === 1);
  await assert.rejects(feed.get(3, 'media'), (e) => e.status === 404);
  assert.equal(dead, 1);
  feed.destroy();
});

test('space runs out: older films are evicted first, then the download stops a short way ahead', async () => {
  const h = harness({ app: true, budgetGb: 0.5 });
  const caches = fakeCaches();
  const half = 0.5 * 1024 ** 3;
  await caches.open('clearstream-frag:old');
  h.storage.set('clearstream.cache.index', JSON.stringify({ 'clearstream-frag:old': { bytes: half - 1500, used: 1 } }));
  const nas = fakeNas();
  const p = playlist(3);
  const feed = h.greedyFeed({ playlist: p.url, text: p.text, name: 'clearstream-frag:new', store: caches, fetcher: nas.fetcher, wait: fast });
  feed.start();
  await until(() => feed.complete);
  assert.equal(caches.stores.has('clearstream-frag:old'), false, 'the least recently watched film made room');
  assert.deepEqual(Object.keys(h.greedyIndex()), ['clearstream-frag:new']);
  feed.destroy();

  // This film alone fills the space: only a short run ahead is kept, in memory.
  h.storage.set('clearstream.cache.index', JSON.stringify({ 'clearstream-frag:big': { bytes: half, used: 2 } }));
  await caches.open('clearstream-frag:big');
  const big = fakeNas({ size: 6 * 1024 * 1024 });
  const long = playlist(40);
  const capped = h.greedyFeed({ playlist: long.url, text: long.text, name: 'clearstream-frag:big', store: caches, fetcher: big.fetcher,
                                wait: fast, memoryCap: 20 * 1024 * 1024 });
  capped.start();
  await new Promise((r) => setTimeout(r, 80));
  const fetched = big.log.filter((n) => n.startsWith('seg')).length;
  assert.ok(fetched >= 2 && fetched <= 4, `kept a short run ahead (${fetched})`);
  assert.equal(capped.stored, 0);
  capped.position(60); // playback moved on: download ahead of the new position
  await until(() => big.log.includes('seg00010'));
  capped.destroy();
});

test('hls.js loader serves fragments from the feed and releases them on abort', async () => {
  const h = harness({ app: true });
  const nas = fakeNas({ delay: 10 });
  const p = playlist(10);
  const feed = h.greedyFeed({ playlist: p.url, text: p.text, name: 'clearstream-frag:5', store: fakeCaches(), fetcher: nas.fetcher, wait: fast });
  const passed = [];
  class Base {
    constructor() { this.stats = { aborted: false, loaded: 0, total: 0, loading: { start: 0, first: 0, end: 0 } }; }
    load(context) { passed.push(context.url); }
    abort() {}
    destroy() {}
  }
  const Loader = h.greedyLoader(feed, Base);
  const loader = new Loader({});
  const result = await new Promise((resolve, reject) => loader.load(
    { url: 'https://nas.test/api/media/hls/abc/seg00002.m4s?playback_token=tok' }, {},
    { onSuccess: (response, stats) => resolve({ response, stats }), onError: reject }));
  assert.equal(result.response.data.byteLength, 1000);
  assert.equal(result.stats.loaded, 1000);
  new Loader({}).load({ url: 'https://nas.test/api/media/hls/abc/index.m3u8' }, {}, {});
  assert.deepEqual(passed, ['https://nas.test/api/media/hls/abc/index.m3u8'], 'playlists use the normal loader');

  const aborting = new Loader({});
  let aborted = 0, succeeded = 0;
  aborting.load({ url: 'https://nas.test/api/media/hls/abc/init00009.mp4' }, {},
    { onSuccess: () => succeeded++, onError: () => {}, onAbort: () => aborted++ });
  aborting.abort();
  await new Promise((r) => setTimeout(r, 60));
  assert.equal(aborted, 1);
  assert.equal(succeeded, 0);
  feed.destroy();
});

test('without CacheStorage (private browsing, plain http) the feed still opens and plays from memory', async () => {
  const h = harness({ app: true });
  const nas = fakeNas();
  const p = playlist(3);
  const feed = h.greedyFeed({ playlist: p.url, text: p.text, name: 'clearstream-frag:nostore', store: null, fetcher: nas.fetcher, wait: fast });
  feed.start();
  const data = await Promise.race([feed.get(0, 'media'), new Promise((r) => setTimeout(() => r('hung'), 2000))]);
  assert.notEqual(data, 'hung', 'it waited for a storage that does not exist');
  assert.equal(data.byteLength, 1000);
  feed.destroy();
});

// Use the wire sizes without allocating hundreds of MB. The pump runs to its next
// wait in microtasks. Bound a broken pump so it cannot starve the test runner.
function fullFilm(size, { store = fakeCaches(), memoryCap } = {}) {
  const h = harness({ app: true }), name = 'clearstream-frag:4k', p = playlist(80), asked = [];
  h.storage.set(h.greedyKeys.index, JSON.stringify({ [name]: { bytes: 4 * 1024 ** 3 } }));
  const fetcher = async (url) => {
    const [, kind, number] = /(init|seg)(\d+)/.exec(url);
    if (kind === 'seg' && asked.push(+number) >= 48) return new Promise(() => {});
    const byteLength = kind === 'init' ? 1024 : size(+number);
    return { ok: true, arrayBuffer: async () => ({ byteLength, slice: () => ({ byteLength }) }) };
  };
  const feed = h.greedyFeed({ playlist: p.url, text: p.text, name, store, fetcher, memoryCap });
  feed.start();
  return { feed, asked };
}

const drained = () => new Promise((resolve) => setImmediate(resolve));

test('#228: full film at 18 and 35 Mbit/s keeps the play position and stops fetching until it moves', async (t) => {
  for (const [bytes, count] of [[13500000, 5], [26250000, 3]]) {
    const { feed, asked } = fullFilm(() => bytes);
    t.after(() => feed.destroy());
    await drained();
    assert.deepEqual(asked, Array.from({ length: count }, (_, i) => i));
    assert.equal((await feed.get(0, 'media')).byteLength, bytes);
    await drained();
    assert.equal(asked.length, count);
    feed.position(6);
    await drained();
    assert.deepEqual(asked, Array.from({ length: count + 1 }, (_, i) => i));
    assert.ok(feed.memory.hot <= 96 * 1024 ** 2);
    assert.equal((await feed.get(1, 'media')).byteLength, bytes);
  }
});

test('#228: a large next GOP cannot evict the playing run or be fetched in a loop', async (t) => {
  const { feed, asked } = fullFilm(i => i === 2 ? 51000000 : 27000000);
  t.after(() => feed.destroy());
  await drained();
  assert.deepEqual(asked, [0, 1, 2]);
  assert.ok(feed.memory.hot <= 96 * 1024 ** 2);
  assert.deepEqual(JSON.parse(JSON.stringify(feed.ranges())), [[0, 12]]);
  assert.equal((await feed.get(0, 'init')).byteLength, 1024);
  await drained();
  assert.deepEqual(asked, [0, 1, 2]);
  feed.position(6);
  await drained();
  assert.equal((await feed.get(2, 'media')).byteLength, 51000000);
  assert.deepEqual(asked.slice(0, 4), [0, 1, 2, 2]);
});

test('#228: memory-only playback counts init bytes and excludes pieces behind a seek', async (t) => {
  const { feed, asked } = fullFilm(() => 99000, { store: null, memoryCap: 500000 });
  t.after(() => feed.destroy());
  await drained();
  assert.deepEqual(asked, [0, 1, 2]);
  feed.position(60);
  await drained();
  assert.deepEqual(asked, [0, 1, 2, 10, 11, 12]);
  assert.ok(feed.memory.hot <= 500000);
  feed.position(0);
  await drained();
  // Four pieces fit. The last piece of the old run survived the first seek.
  assert.deepEqual(asked.slice(6), [0, 1]);
  assert.deepEqual(Array.from(feed.ranges()[0]), [0, 18]);
});

test('#228: after a stored read times out, keep the network piece for the media request', async (t) => {
  const keys = Array.from({ length: 77 }, (_, i) =>
    ['init', 'media'].map(k => ({ url: `https://nas.test/__clearstream-cache/${i}.${k}` }))).flat();
  const store = { open: async () => ({ keys: async () => keys, match: async url => /\/[012]\./.test(url) ? new Promise(() => {}) : undefined }) };
  const { feed, asked } = fullFilm(() => 26250000, { store });
  feed.position(77 * 6);
  t.after(() => feed.destroy());
  await drained();
  assert.equal(feed.stored, 77);
  assert.deepEqual(asked, [77, 78, 79]);
  for (const i of [0, 1, 2]) {
    feed.position(i * 6);
    await feed.get(i, 'init');
    await drained();
    assert.equal((await feed.get(i, 'media')).byteLength, 26250000);
    assert.equal(asked.filter(n => n === i).length, 1, 'the init and media share one download');
  }
  assert.ok(feed.memory.hot <= 96 * 1024 ** 2);
});

test('#228: small pieces stay within the previous prefetch limits', async (t) => {
  for (const [store, count] of [[fakeCaches(), 10], [null, 32]]) {
    const { feed, asked } = fullFilm(() => 1500000, { store });
    t.after(() => feed.destroy());
    await drained();
    assert.equal(asked.length, count);
    feed.position(6);
    await drained();
    assert.equal(asked.length, count + 1);
  }
});
