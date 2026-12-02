// iPhone audio dropout after a pause or a 10 s skip back (docs/IOS-PLAYBACK.md, "Audio health after pause
// and seek (2026-11-20)"). These drive the real greedy feed with a fake ManagedMediaSource SourceBuffer that keeps
// separate audio and video track ranges, the way WebKit does inside one muxed hls.js "audiovideo" buffer.
// Run: node --test tests/player_audio_health.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync('app/static/app.js', 'utf8');
const block = source.slice(source.indexOf('const greedyKeys'), source.indexOf('// The player is a full-viewport dialog'));

function feedApi() {
  const storage = new Map();
  const localStorage = { getItem: (k) => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, String(v)), removeItem: (k) => storage.delete(k) };
  const ctx = vm.createContext({
    localStorage, URL, Response, AbortController, Promise, Math, JSON, Date, Set, Map, Error, Number,
    location: { href: 'https://nas.test/' }, navigator: { userAgent: 'test-agent', storage: { persist: async () => true } },
    document: { addEventListener() {} }, performance: { now: () => Date.now() }, setTimeout, ReactNativeWebView: {},
  });
  ctx.globalThis = ctx;
  vm.runInContext(`${block}; this.api = { greedyFeed };`, ctx);
  return ctx.api;
}
function fakeCaches() {
  const stores = new Map();
  return {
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
const playlist = (n) => {
  const lines = ['#EXTM3U', '#EXT-X-PLAYLIST-TYPE:VOD'];
  for (let i = 0; i < n; i++) {
    const id = String(i).padStart(5, '0');
    lines.push(`#EXT-X-MAP:URI="init${id}.mp4"`, '#EXTINF:6.000000,', `seg${id}.m4s`);
  }
  return { url: '/api/media/hls/s1/index.m3u8', text: [...lines, '#EXT-X-ENDLIST'].join('\n') };
};
// A NAS whose fragments carry the id of the encoder ("run") that produced them in every byte.
function fakeNas(run) {
  const log = [];
  return {
    log,
    fetcher(url) {
      log.push(/(init|seg)\d{5}/.exec(url)[0]);
      return Promise.resolve({ ok: true, status: 200, headers: { get: () => null },
        arrayBuffer: async () => new Uint8Array(64).fill(run).buffer });
    },
  };
}
// One muxed SourceBuffer with per-track coded-frame ranges. A restarted encoder cuts audio up to an AAC frame
// away from the first one (docs/IOS-PLAYBACK.md: 45-64 ms measured), modelled as a per-run audio offset.
function fakeMuxedBuffer(audioOffset = { 1: 0, 2: 0.045 }) {
  const tracks = { audio: [], video: [] };
  const remove = (list, a, b) => list.flatMap(([s, e, r]) => e <= a || s >= b ? [[s, e, r]] : [...(s < a ? [[s, a, r]] : []), ...(e > b ? [[b, e, r]] : [])]);
  return {
    tracks,
    append(index, bytes) {
      const run = new Uint8Array(bytes)[0], start = index * 6, shift = audioOffset[run] || 0;
      tracks.video = [...remove(tracks.video, start, start + 6), [start, start + 6, run]];
      tracks.audio = [...remove(tracks.audio, start + shift, start + 6 + shift), [start + shift, start + 6 + shift, run]];
    },
    evict(a, b) { tracks.video = remove(tracks.video, a, b); tracks.audio = remove(tracks.audio, a, b); },
    // Holes in a track between a and b (merged ranges, tolerance 1 ms).
    holes(kind, a, b) {
      const ranges = [...tracks[kind]].sort((x, y) => x[0] - y[0]), out = [];
      let at = a;
      for (const [s, e] of ranges) {
        if (e <= at) continue;
        if (s > at + 0.001 && s < b) out.push([at, Math.min(s, b)]);
        at = Math.max(at, e);
        if (at >= b) break;
      }
      if (at < b - 0.001) out.push([at, b]);
      return out;
    },
  };
}
const until = async (check, ms = 3000) => {
  const end = Date.now() + ms;
  while (!check()) {
    if (Date.now() > end) throw new Error('timed out');
    await new Promise((r) => setTimeout(r, 2));
  }
};
// hls.js asking the feed for fragment i and appending it (init + media, as for every greedy fragment).
const appendFrom = async (feed, sb, i) => {
  await feed.get(i, 'init');
  sb.append(i, await feed.get(i, 'media'));
};

test('pause, eviction and a 10 s skip back refill the audio from storage without a gap or a new encoder', async () => {
  const { greedyFeed } = feedApi(), nas = fakeNas(1), p = playlist(20), sb = fakeMuxedBuffer();
  const feed = greedyFeed({ playlist: p.url, text: p.text, name: 'clearstream-frag:a', store: fakeCaches(), fetcher: nas.fetcher, wait: () => Promise.resolve() });
  feed.start();
  await until(() => feed.complete); // the whole episode is on the phone, as in the owner's 2026-11-19 session
  for (let i = 0; i < 10; i++) await appendFrom(feed, sb, i); // watched to 0:60
  const fetched = nas.log.length;
  // Paused at 0:42; ManagedMediaSource evicts everything behind 0:40 (memory pressure while paused).
  sb.evict(0, 40);
  // Resume and skip back 10 s to 0:32: hls.js asks for the evicted fragment 5 (0:30-0:36) again, then 6.
  feed.position(32);
  await appendFrom(feed, sb, 5);
  await appendFrom(feed, sb, 6);
  assert.equal(nas.log.length, fetched, 'refilled from device storage: no request, so no server encoder restart');
  assert.deepEqual(sb.holes('video', 30, 60), []);
  assert.deepEqual(sb.holes('audio', 30, 60), [], 'same encoder: the refilled audio meets the buffered audio exactly');
  feed.destroy();
});

test('fragments stored from an earlier session next to a new encoder leave an audio seam (latent, logged as a limit)', async () => {
  // Device storage outlives server sessions: fragments 0-4 from a first visit (encoder run 1), the rest from a
  // later session whose encoder (run 2) started at fragment 5. The server's "never mix two encoders" guard does
  // not reach Cache Storage, so playback crosses a seam of up to an AAC frame (here 45 ms).
  const { greedyFeed } = feedApi(), caches = fakeCaches(), p = playlist(10), sb = fakeMuxedBuffer();
  // The first visit stopped after fragment 4 (its feed saw a 5-fragment plan so it cannot prefetch further).
  const first = greedyFeed({ playlist: p.url, text: playlist(5).text, name: 'clearstream-frag:b', store: caches, fetcher: fakeNas(1).fetcher, wait: () => Promise.resolve() });
  for (let i = 0; i < 5; i++) await first.get(i, 'media');
  await until(() => first.stored >= 5);
  first.destroy();
  const later = greedyFeed({ playlist: p.url, text: p.text, name: 'clearstream-frag:b', store: caches, fetcher: fakeNas(2).fetcher, wait: () => Promise.resolve() });
  for (let i = 0; i < 8; i++) await appendFrom(later, sb, i);
  assert.deepEqual(sb.holes('video', 0, 48), []);
  const seam = sb.holes('audio', 0, 48);
  assert.equal(seam.length, 1);
  assert.equal(+seam[0][0].toFixed(3), 30);
  assert.ok(seam[0][1] - seam[0][0] < 0.084, 'shorter than WebKit\'s buffered-range fudge: a glitch, not a stall or lasting silence');
  later.destroy();
});
