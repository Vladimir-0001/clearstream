// Day 7 review fixes, client (docs/IOS-PLAYBACK.md "Day 7 review fixes (client)"): the real openPlayer in the shared
// harness (tests/player_harness.js), and the real greedy feed and loader from app.js's source.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d7_review_client.cjs
// V1  a link that dies mid-body is no slow link: no bytes for SEEK_ARRIVING_MS and the words go, and at 15 s a new
//     session as before day 7; while bytes move the speeds in the words follow them
// V2  a NAS that isn't answering (no headers, hls.js's timeout and retry) is not blamed on the connection, and
//     "Reconnecting…" is not pre-empted; a normal wait for headers keeps the words
// V3  "Play here instead": no reopen after the player closed (or another film started) while the NAS answered; a
//     failure says why and the button works again; a 409 goes ahead; one tap one ask; aria-busy while asked
// V5  the greedy feed reports its download's headers and bytes to the hls.js loader, so the words can show there
// V6  a /display that never answers: the file name is the heading after 1.5 s; the real title still replaces it
// V9  Next for an unmatched show: two folders holding the same episode give Next only from this file's folder
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const buffered = (from, to) => ({ length: 1, start: () => from, end: () => to });
const STOPPED_ARRIVING = 'The film stopped arriving here. Trying again…';
const SLOW = /^Your connection is slower than this film needs/;

// ---------- V1, V2: the slow-link words and the 15 s rule (as tests/d7_followup.cjs's L1)

async function slowPlayer() {
  const perf = { now: () => 0 };
  const t = harness.player({ watchdog: true, position: 600, info: { mode: 'transcode' }, context: { responses: new Map(), HEALTH_URL: '/api/health', performance: perf } });
  t.Hls.Events.FRAG_LOADING = 'hlsFragLoading';
  perf.now = () => 100000 + t.elapsed();
  t.perf = perf;
  await t.open();
  await t.answer();
  await t.plays(0);
  return t;
}
async function delivered(t, from, to, { bytes = 550000, wireMs = 12000 } = {}) {
  for (let at = from; at < to; at += 2) {
    const end = t.perf.now();
    t.client().fire('hlsFragLoaded', { frag: { start: at, duration: 2, stats: { loaded: bytes, loading: { start: end - wireMs - 50, first: end - wireMs, end } } } });
  }
  await t.flush();
}
async function waits(t, at) {
  const v = t.video();
  v.currentTime = at;
  v.readyState = 2;
  v.buffered = buffered(0, at);
  v.emit('timeupdate');
  v.emit('waiting');
  await t.flush();
}
// The note each second for `seconds` seconds, with the sessions asked so far; `each(s)` runs before each second.
async function watch(t, seconds, each = () => {}) {
  const log = [];
  for (let s = 1; s <= seconds; s++) {
    each(s);
    await t.advance(1000);
    log.push({ s, note: t.note(), sessions: t.requests.length });
  }
  return log;
}

test('V1. a link that dies mid-body (headers in, 20 kB, then nothing): the words go, and at 15 s a new session', async () => {
  const t = await slowPlayer();
  await delivered(t, 0, 4, { wireMs: 300 }); // fast so far
  const frag = { start: 4, duration: 2, stats: { loaded: 20000, loading: { start: t.perf.now() - 10, first: t.perf.now() } } };
  t.client().fire('hlsFragLoading', { frag });
  await waits(t, 4);
  const log = await watch(t, 30);
  // Before: "slower… (40 kbit/s of 2.2 Mbit/s)", unchanged, for 68 s in one session.
  // (The watchdog counts a stall from its first still second, so its 15 s rule acts at about 18 s here.)
  assert.ok(log.slice(7, 16).every((x) => x.note === '' && x.sessions === 1), 'no bytes for SEEK_ARRIVING_MS: no slow-link words');
  const said = log.find((x) => x.note === STOPPED_ARRIVING), renewed = log.find((x) => x.sessions === 2);
  assert.ok(said && said.s <= 18, `the 15 s rule's words (at ${said?.s} s)`);
  assert.ok(renewed && renewed.s <= 20, `a new session (at ${renewed?.s} s)`);
});

test('V1. while its bytes move, the words follow the speed each second; when they stop moving the words go', async () => {
  const t = await slowPlayer();
  await delivered(t, 0, 4, { wireMs: 300 });
  const frag = { start: 4, duration: 2, stats: { loaded: 0, loading: { start: t.perf.now() - 10, first: t.perf.now() } } };
  t.client().fire('hlsFragLoading', { frag });
  await waits(t, 4);
  const shown = new Set();
  const log = await watch(t, 20, (s) => {
    if (s <= 12) frag.stats.loaded += s < 6 ? 30000 : 4000; // ~240 kbit/s, then ~32 kbit/s, then nothing
    shown.add(t.note());
  });
  const speeds = [...shown].filter((n) => SLOW.test(n));
  assert.ok(speeds.length >= 3, `the speeds change as the bytes come (${speeds.join(' | ')})`);
  assert.ok(log.slice(0, 15).every((x) => x.sessions === 1), 'waited for while it arrives');
  assert.doesNotMatch(log.find((x) => x.s === 19).note, SLOW, 'no bytes since 12 s: the words are gone by 19 s');
});

test('V2. a NAS that never sends headers (hls.js times out and asks again) after a slow history: not the connection; "Reconnecting…" at 15 s', async () => {
  const t = await slowPlayer();
  await delivered(t, 0, 4); // the link measured slow
  await waits(t, 4);
  let last = null;
  const log = await watch(t, 20, (s) => {
    if (s % 10 !== 1) return;
    if (last) t.client().fire('hlsError', { type: 'networkError', details: 'fragLoadTimeOut', fatal: false, frag: last });
    last = { start: 4, duration: 2, stats: { loaded: 0, loading: { start: t.perf.now(), first: 0 } } };
    t.client().fire('hlsFragLoading', { frag: last });
  });
  // Before: "Your connection is slower… (367 kbit/s of 2.2 Mbit/s)" for a minute, and no reconnect.
  assert.ok(log.slice(7, 14).every((x) => !SLOW.test(x.note)), 'no headers for SEEK_ARRIVING_MS, then a network error: no slow-link words');
  const at = log.find((x) => x.note === 'Reconnecting…');
  assert.ok(at && at.s <= 18, `Reconnecting… at the 15 s rule (at ${at?.s} s)`);
});

test('V2. guard: a slow link\'s next fragment waiting a moment for its headers keeps the words (no flicker)', async () => {
  const t = await slowPlayer();
  await delivered(t, 0, 4);
  await waits(t, 4);
  t.client().fire('hlsFragLoading', { frag: { start: 4, duration: 2, stats: { loaded: 0, loading: { start: t.perf.now(), first: 0 } } } });
  const log = await watch(t, 5);
  assert.ok(log.slice(3).every((x) => SLOW.test(x.note)), log.map((x) => x.note).join(' | '));
});

test('V2. a fragment still arriving slowly after a network error in this load is not waited for past 15 s', async () => {
  const t = await slowPlayer();
  await delivered(t, 0, 4);
  t.client().fire('hlsError', { type: 'networkError', details: 'fragLoadError', fatal: false });
  const frag = { start: 4, duration: 2, stats: { loaded: 1000, loading: { start: t.perf.now() - 10, first: t.perf.now() } } };
  t.client().fire('hlsFragLoading', { frag });
  await waits(t, 4);
  const log = await watch(t, 20, () => { frag.stats.loaded += 40000; });
  assert.ok(log.some((x) => x.note === 'Reconnecting…'), 'the stall rules, as before day 7');
});

// ---------- V3: "Play here instead"

const LIMIT = 'Your account is already playing on 2 other screens, as many as one account can at once.';
const TAKEN = 'Your other screen took this screen’s place.';
const refused = (message, status = 409) => Object.assign(new Error(message), { status });
function takeBackPlayer() {
  const t = harness.player({ session: (r, i) => (i === 0 ? refused(LIMIT) : { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: 'event' }) });
  const base = t.ctx.api;
  t.posts = [];
  t.ctx.api = (url, opts = {}) => {
    if (url === '/api/media/screens/taken') return Promise.resolve({ text: TAKEN, holds: true });
    if (url === '/api/media/screens/take-back') return new Promise((resolve, reject) => t.posts.push({ resolve, reject }));
    return base(url, opts);
  };
  t.here = () => t.elements.find((e) => e.tag === 'button' && harness.text(e) === 'Play here instead');
  t.said = () => t.elements.find((e) => e.attrs?.class === 'player-error-said');
  return t;
}

test('V3. the player closed while the NAS answered: nothing reopens; a double tap asks once', async () => {
  const t = takeBackPlayer();
  await t.open(); await t.answer();
  const here = t.here();
  here.attrs.onclick();
  here.attrs.onclick();
  await t.flush();
  assert.equal(t.posts.length, 1, 'one tap, one ask');
  assert.equal(here.attrs['aria-busy'], 'true', 'busy while asked');
  t.dialog().close();
  t.posts[0].resolve(null);
  await t.flush();
  assert.equal(t.requests.length, 1, 'no start after the viewer closed the player');
});

test('V3. another film started meanwhile: the answer does not replace it', async () => {
  const t = takeBackPlayer();
  await t.open(); await t.answer();
  t.here().attrs.onclick();
  await t.flush();
  t.ctx.state.playerToken = {}; // openPlayer for another film took the dialog
  t.posts[0].resolve(null);
  await t.flush();
  assert.equal(t.requests.length, 1);
});

test('V3. a failed ask says why and the button works again; a 409 (no screen holds this place now) goes ahead', async () => {
  const t = takeBackPlayer();
  await t.open(); await t.answer();
  const here = t.here();
  here.attrs.onclick();
  await t.flush();
  t.posts[0].reject(refused('The server had a problem. Try again.', 500));
  await t.flush();
  assert.equal(t.requests.length, 1, 'no start on a failure');
  assert.equal(here.disabled, false, 'the button works again');
  assert.equal(here.attrs['aria-busy'], undefined);
  assert.equal(t.said().textContent, 'The server had a problem. Try again.');
  here.attrs.onclick();
  await t.flush();
  assert.equal(t.said().textContent, '', 'the old words go with the new ask');
  t.posts[1].reject(refused('Unreachable', 0));
  await t.flush();
  assert.equal(t.said().textContent, 'Can’t reach your NAS. Check your connection, then try again.');
  here.attrs.onclick();
  await t.flush();
  t.posts[2].reject(refused("No other screen of yours took this screen's place"));
  await t.flush();
  assert.equal(t.requests.length, 2, 'a 409: the place is free or ours, so the start goes ahead');
});

// ---------- V6: the heading when /display hangs

test('V6. /display never answers: the file name is the heading after 1.5 s, and the real title still replaces it', async () => {
  const t = harness.player({});
  const base = t.ctx.api;
  let answer;
  t.ctx.api = (url, opts) => (url.endsWith('/display') ? new Promise((r) => { answer = r; }) : base(url, opts));
  await t.open();
  assert.equal(t.$('#player-title').textContent, '', 'no file name flash at once');
  await t.advance(1000, { answer: false });
  assert.equal(t.$('#player-title').textContent, '');
  await t.advance(600, { answer: false });
  assert.equal(t.$('#player-title').textContent, 'Sandbox Broken Film', 'the dialog has a name');
  answer({ title: 'The Real Title', subtitle: '2024' });
  await t.flush();
  assert.equal(t.$('#player-title').textContent, 'The Real Title');
  // Guard: a heading already known is never overwritten by the fallback.
  const u = harness.player({});
  await u.open({ known: { title: 'Known' } });
  await u.advance(2000, { answer: false });
  assert.equal(u.$('#player-title').textContent, 'Known');
});

// ---------- V9: Next for an unmatched show sharing its group

const fileAt = (id, season, episode, dir) => ({ media: { id, title: `S0${season}E0${episode}.mkv`, kind: 'video', mtime: 1, rel_path: `${dir}/S0${season}E0${episode}.mkv` }, season, episodes: [episode] });
function showPlayer(files, item) {
  const t = harness.player({ item, context: {
    epShort: (s, e) => `S${s} E${e}`,
    titleUrl: (x) => `/api/entertainment/title/${x.kind}/${x.id}`,
    cachedApi: async (url) => (url.startsWith('/api/library?') ? { items: [{ key: 'series:1', kind: 'series', name: 'Show', title: null, files }] } : null),
  } });
  vm.runInContext(harness.between('const UP_NEXT_SECONDS', 'function nextEpisodeAfter('), t.ctx);
  const base = t.ctx.api;
  t.display = null;
  t.ctx.api = (url, opts) => (url.endsWith('/display') ? Promise.resolve(t.display) : base(url, opts));
  t.next = () => t.elements.find((e) => e.tag === 'button' && e.kids?.some((k) => harness.text(k) === 'Next episode'));
  return t;
}
const unmatched = (season, episode) => ({ title: 'Show', subtitle: '', kind: 'series', title_id: null, season, episode });

test('V9. two shows of one name in one group (both have S1E1–E2): Next is this folder\'s E2', async () => {
  // The other show's E2 sorts first by id; before, Next could be either.
  const files = [fileAt(21, 1, 2, 'Show (other)'), fileAt(20, 1, 1, 'Show (other)'), fileAt(11, 1, 1, 'Show.2020'), fileAt(12, 1, 2, 'Show.2020')];
  const t = showPlayer(files, { id: 11, title: 'Show.2020.S01E01.mkv', kind: 'video', mtime: 1 });
  t.display = unmatched(1, 1);
  const opened = [];
  await t.open(); await t.answer(); await t.plays(30);
  t.ctx.openPlayer = (media) => opened.push(media.id);
  t.next().emit('click');
  await t.flush();
  assert.deepEqual(opened, [12]);
});

test('V9. guard: a pack per season (folders that don\'t overlap) is one show: Next crosses into the next season\'s folder', async () => {
  const files = [fileAt(11, 1, 1, 'Show.S01'), fileAt(12, 1, 2, 'Show.S01'), fileAt(21, 2, 1, 'Show.S02')];
  const t = showPlayer(files, { id: 12, title: 'Show.S01E02.mkv', kind: 'video', mtime: 1 });
  t.display = unmatched(1, 2);
  await t.open(); await t.answer(); await t.plays(30);
  assert.equal(t.next().attrs['aria-label'], 'Next episode: S2 E1');
});

// ---------- V5: the greedy feed's progress

const APP = fs.readFileSync(path.join(__dirname, '..', 'app', 'static', 'app.js'), 'utf8');
const GREEDY = APP.slice(APP.indexOf('const greedyKeys'), APP.indexOf('// The player is a full-viewport dialog'));
function greedy(clock) {
  const ctx = vm.createContext({
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} }, URL, Response, AbortController, Promise, Math, JSON,
    Date, Set, Map, Error, Number, Uint8Array, location: { href: 'https://nas.test/' },
    navigator: { userAgent: 'test', storage: { persist: async () => true } }, document: { addEventListener() {} },
    performance: { now: () => clock.now }, setTimeout,
  });
  ctx.globalThis = ctx;
  vm.runInContext(`${GREEDY}; this.api = { greedyFeed, greedyLoader };`, ctx);
  return ctx.api;
}
const playlist = ['#EXTM3U', '#EXT-X-PLAYLIST-TYPE:VOD', '#EXT-X-MAP:URI="init00000.mp4"', '#EXTINF:6.000000,', 'seg00000.m4s', '#EXT-X-ENDLIST'].join('\n');
// A NAS whose media answer streams in chunks the test sends (`chunk(bytes)`, `end()`); `stream: false` gives no body.
function streamingNas({ stream = true } = {}) {
  const nas = { pending: [] };
  nas.fetcher = async (url) => {
    if (/init/.test(url)) return { ok: true, status: 200, headers: { get: () => null }, arrayBuffer: async () => new Uint8Array(10).buffer };
    let push;
    const queue = [];
    const reader = { read: () => (queue.length ? Promise.resolve(queue.shift()) : new Promise((r) => { push = r; })) };
    const send = (item) => (push ? (push(item), push = null) : queue.push(item));
    nas.chunk = (n) => send({ done: false, value: new Uint8Array(n).fill(5) });
    nas.end = () => send({ done: true });
    return { ok: true, status: 200, headers: { get: () => null }, body: stream ? { getReader: () => reader } : null,
      arrayBuffer: () => new Promise((r) => { nas.end = () => r(new Uint8Array(3000).fill(5).buffer); }) };
  };
  return nas;
}
const ticks = () => new Promise((r) => setTimeout(r, 5));
// Device storage that keeps nothing (greedy_cache.cjs's fake, smaller): the feed waits for storage to open.
const noCaches = () => ({
  async open() { return { async keys() { return []; }, async put() {}, async match() { return undefined; } }; },
  async delete() { return true; }, async keys() { return []; },
});

test('V5. the greedy loader reports its fragment\'s headers and bytes as they stream, and plays the same bytes', async () => {
  const clock = { now: 1000 };
  const g = greedy(clock);
  const nas = streamingNas();
  const feed = g.greedyFeed({ playlist: '/api/media/hls/s/index.m3u8', text: playlist, name: 'f', store: noCaches(), fetcher: nas.fetcher });
  const Loader = g.greedyLoader(feed, class { constructor() { this.stats = { loading: { start: 0, first: 0, end: 0 }, loaded: 0 }; } load() {} abort() {} destroy() {} });
  const loader = new Loader({});
  let done = null;
  clock.now = 1100;
  loader.load({ url: 'https://nas.test/api/media/hls/s/seg00000.m4s' }, {}, { onSuccess: (r, stats) => { done = { bytes: r.data.byteLength, stats: { ...stats.loading } }; }, onError: (e) => { done = e; } });
  feed.start();
  await ticks();
  clock.now = 1500;
  nas.chunk(1000);
  await ticks();
  assert.ok(loader.stats.loading.first >= 1100 && loader.stats.loading.first <= 1500, 'headers time reported');
  assert.equal(loader.stats.loaded, 1000, 'bytes so far');
  clock.now = 3500;
  nas.chunk(2000);
  await ticks();
  assert.equal(loader.stats.loaded, 3000);
  clock.now = 4000;
  nas.end();
  await ticks();
  assert.equal(done?.bytes, 3000, 'the whole fragment, joined');
  assert.ok(done.stats.end - done.stats.first >= 2500, 'its time on the wire, for the slow-link measure');
  feed.destroy();
});

test('V5. guard: a browser that gives no body stream still gets the fragment (headers time only)', async () => {
  const clock = { now: 1000 };
  const g = greedy(clock);
  const nas = streamingNas({ stream: false });
  const feed = g.greedyFeed({ playlist: '/api/media/hls/s/index.m3u8', text: playlist, name: 'f', store: noCaches(), fetcher: nas.fetcher });
  const Loader = g.greedyLoader(feed, class { constructor() { this.stats = { loading: { start: 0, first: 0, end: 0 }, loaded: 0 }; } load() {} abort() {} destroy() {} });
  const loader = new Loader({});
  let done = null;
  loader.load({ url: 'https://nas.test/api/media/hls/s/seg00000.m4s' }, {}, { onSuccess: (r) => { done = r.data.byteLength; }, onError: (e) => { done = e; } });
  feed.start();
  await ticks();
  assert.ok(loader.stats.loading.first > 0);
  nas.end();
  await ticks();
  assert.equal(done, 3000);
  feed.destroy();
});
