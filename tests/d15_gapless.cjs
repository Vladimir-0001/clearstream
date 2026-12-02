'use strict';
// Day 15, the gapless switch (docs/IOS-PLAYBACK.md "Day 15: gapless switch"). The real openPlayer in the shared harness,
// on the shared fake NAS (fakeNas) with the page's fetch answering fragments as bytes.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d15_gapless.cjs
// G1  event HLS (desktop hls.js): once the new stream holds the spot, its init section and first fragment are fetched
//     while the film plays on; the switch comes as the last frame before that fragment shows, the new stream starts on
//     the fragment's first frame, its playlist is not asked for again, and hls.js gets the bytes from memory
// G2  the whole-film timeline on the iPhone app (greedy feed): the feed gets the fetched fragment from memory and the
//     fill's playlist, so the re-attach waits on neither; a moving film switches at the next fragment's start
// G3  what is not waited for: a paused switch stays paused and switches at once; a playhead that stops, a seek
// G4  the re-attach under the held frame doesn't look like a wait (`is-switching`): the spinner and the hidden controls
//     stay as they were until the new stream plays, or GAPLESS_SPIN_MS
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const SWITCHING = 'Switching to a lower quality…';
const low = (r) => /[?&]quality=low(&|$)/.test(r.path);

// Each fragment's bytes: an ArrayBuffer whose length says which URL it is.
const sizeOf = (url) => 1000 + [...String(url)].reduce((n, c) => n + c.charCodeAt(0), 0);
const answer = (status, text = '', url = '') => ({
  ok: status >= 200 && status < 300, status, headers: { get: () => null },
  text: async () => text, arrayBuffer: async () => new ArrayBuffer(sizeOf(url)),
});

// The page's fetch on the fake NAS: playlists as it writes them (`t.written[id]` s of event fragments), /stats,
// one-byte probes (206) and whole fragments (bytes; `t.gate(url)` may hold one: a Promise, or a status to answer).
function route(t, { timeline = 'event' } = {}) {
  t.written = {};
  t.calls = [];
  t.ctx.fetch = async (url, opts = {}) => {
    const range = opts.headers?.Range ?? null;
    const call = { url, range, at: t.now(), signal: opts.signal ?? null };
    t.calls.push(call);
    const id = /\/hls\/(s\d+)\//.exec(url)?.[1];
    const s = id ? t.nas.status(id) : { status: 200 };
    if (s.status !== 200) return answer(s.status);
    if (/index\.m3u8/.test(url)) {
      return answer(200, timeline === 'vod' ? harness.playlists.vod(t.info.duration, '?playback_token=T')
        : harness.playlists.event(t.written[id] ?? 600));
    }
    if (/\/stats/.test(url)) return answer(200, '{}');
    if (range) return answer(206);
    const gate = await t.gate?.(url);
    if (typeof gate === 'number') return answer(gate, '', url);
    return answer(200, '', url);
  };
}
// hls.js's network loader, as the player's fLoader wraps it: it records what it is asked for.
function netLoader(t) {
  t.net = [];
  t.Hls.DefaultConfig.loader = class NetLoader {
    constructor() { this.stats = { loading: {}, loaded: 0, total: 0 }; }
    load(context) { t.net.push(context.url); }
    abort() {} destroy() {}
  };
}
// The new client's fragment loader asked for `url`: what it answered (onSuccess's data), or null when it went to the
// network loader.
async function loads(t, client, url) {
  const Loader = client.config.fLoader;
  const loader = new Loader({});
  let data = null;
  loader.load({ url }, {}, { onSuccess: (response) => { data = response.data; }, onError() {}, onTimeout() {} });
  await t.flush();
  return data;
}
// The film plays on for `ms` (10 ms steps, the playhead moving with the clock), until `until()` holds. Returns where
// the playhead was at the step `until()` came true (a load then resets the element), else where it is.
async function playOn(t, ms, until = () => false) {
  const v = t.video();
  for (let n = 0; n < ms / 10; n++) {
    v.currentTime += 0.01;
    const at = v.currentTime;
    await t.advance(10);
    if (until()) return at;
  }
  return v.currentTime;
}

// A converted film (event HLS, desktop hls.js) playing at 10:03 on the fake NAS. Lower asked; the NAS grants it.
async function converted() {
  const nas = harness.fakeNas({ others: [] });
  const t = harness.player({ position: 600, info: { mode: 'transcode' }, nas });
  route(t);
  netLoader(t);
  await t.open(); await t.answer();
  const v = t.video();
  Object.assign(v, { videoWidth: 1920, videoHeight: 1080, readyState: 4, seeking: false });
  await t.plays(3);
  t.Element.prototype.getContext = function getContext() { return { drawImage() {}, getImageData: () => ({ data: [1, 2, 3, 255] }) }; };
  t.stage = t.elements.find((e) => e.kids?.includes?.(v));
  Object.assign(t.stage, { clientWidth: 1280, clientHeight: 720 });
  const classes = new Set();
  t.stage.classList = { add: (c) => classes.add(c), remove: (c) => classes.delete(c), toggle: (c, on) => (on ?? !classes.has(c) ? classes.add(c) : classes.delete(c)), contains: (c) => classes.has(c) };
  t.classes = classes;
  t.first = t.client();
  return t;
}
const playlistAsks = (t, id, from = 0) => t.calls.slice(from).filter((c) => c.url.includes(`/hls/${id}/index.m3u8`)).length;
const fragFetches = (t, id) => t.calls.filter((c) => !c.range && new RegExp(`/hls/${id}/(init|seg)`).test(c.url));

// ---------- G1: event HLS

test('G1. Lower while playing: the new stream\'s first fragment is fetched while the film plays on, the switch comes at that fragment\'s first frame, and starts on it (before: at once, mid-fragment)', async () => {
  const t = await converted();
  const v = t.video();
  t.written.s1 = 2; // the lower quality's encoder has one fragment so far
  let release;
  t.gate = (url) => (/seg00001/.test(url) ? new Promise((r) => { release = r; }) : null);
  await t.choose('Quality', 'Lower');
  assert.ok(low(t.requests[1]));
  await t.answer(); await t.advance(600);
  v.currentTime = 4.2; // 604.2: the film played on
  t.written.s1 = 12;
  await t.advance(300);
  assert.equal(t.first.destroyed, false, 'before: the switch came here, as soon as the playlist held the spot');
  assert.deepEqual(fragFetches(t, 's1').map((c) => c.url), ['/api/media/hls/s1/init.mp4', '/api/media/hls/s1/seg00001.m4s'],
    'the init section and the fragment that starts at 605 (2 s into the new session), while the film plays on');
  assert.equal(t.note(), SWITCHING);
  release();
  await t.flush();
  const at = await playOn(t, 1200, () => t.first.destroyed);
  assert.equal(t.first.destroyed, true, 'switched');
  assert.ok(at >= 4.95 && at < 5, `as the last frame before 605 showed (at ${at.toFixed(2)})`);
  assert.equal(t.client().config.startPosition.toFixed(2), '2.01', 'the new stream starts on the fragment\'s first frame (605.01), not mid-fragment');
  assert.equal(t.requests.length, 2, 'no second ask');
  assert.equal(t.note(), SWITCHING, 'the words stay until the new stream plays');
  await t.plays(2.02);
  assert.equal(t.note(), '');
});

test('G1. the new client gets the fill\'s playlist and the fetched bytes from memory, once; the rest from the network (before: all over the link)', async () => {
  const t = await converted();
  await t.choose('Quality', 'Lower');
  const asked = t.calls.length;
  await t.answer(); // 600 s written: it holds the spot at once; the film isn't moving (paused-still clock): no edge wait
  assert.equal(t.first.destroyed, true, 'switched');
  assert.equal(playlistAsks(t, 's1', asked), 1, 'its playlist was asked for once, by the fill (before: twice, the load asked again)');
  const client = t.client();
  const init = await loads(t, client, '/api/media/hls/s1/init.mp4');
  const first = await loads(t, client, '/api/media/hls/s1/seg00000.m4s');
  assert.equal(init?.byteLength, sizeOf('/api/media/hls/s1/init.mp4'), 'the init section from memory');
  assert.equal(first?.byteLength, sizeOf('/api/media/hls/s1/seg00000.m4s'), 'the fragment at the spot from memory');
  assert.deepEqual(t.net, [], 'nothing over the link for them');
  assert.equal(await loads(t, client, '/api/media/hls/s1/seg00000.m4s'), null, 'taken once: a second load goes to the network');
  assert.equal(await loads(t, client, '/api/media/hls/s1/seg00007.m4s'), null);
  assert.deepEqual(t.net, ['/api/media/hls/s1/seg00000.m4s', '/api/media/hls/s1/seg00007.m4s']);
});

test('G1. a fragment whose fetch failed goes to the network when hls.js asks for it; the switch does not wait for it', async () => {
  const t = await converted();
  t.gate = (url) => (/seg00000/.test(url) ? 503 : null);
  await t.choose('Quality', 'Lower'); await t.answer();
  assert.equal(t.first.destroyed, true, 'switched');
  assert.equal((await loads(t, t.client(), '/api/media/hls/s1/init.mp4'))?.byteLength, sizeOf('/api/media/hls/s1/init.mp4'));
  assert.equal(await loads(t, t.client(), '/api/media/hls/s1/seg00000.m4s'), null);
  assert.deepEqual(t.net, ['/api/media/hls/s1/seg00000.m4s'], 'the 503\'d fragment: hls.js\'s own loader');
});

// Day 15 review (item 1): a fetch still on its way at the switch is stopped and hls.js asks for it itself (before: the
// load waited on the same fetch, which reported no headers time and no progress until its last byte).
test('G1. bytes slower than GAPLESS_BYTES_MS: the switch comes then, from where the film is; what is all in is handed over, the fetch still on its way is stopped and hls.js asks for it itself', async () => {
  const t = await converted();
  const v = t.video();
  t.written.s1 = 2;
  let release;
  t.gate = (url) => (/seg00001/.test(url) ? new Promise((r) => { release = r; }) : null);
  await t.choose('Quality', 'Lower'); await t.answer(); await t.advance(600);
  v.currentTime = 4.2; t.written.s1 = 12;
  t.asked = t.now();
  await t.advance(300);
  assert.equal(t.first.destroyed, false);
  const at = await playOn(t, 2800, () => t.first.destroyed);
  assert.equal(t.first.destroyed, true, 'at most 2.5 s (and a look) for the bytes');
  assert.ok(t.now() - t.asked <= 2800 + 300, 'within 2.5 s and a look');
  assert.equal(t.client().config.startPosition.toFixed(2), (at - 3).toFixed(2), `from where the film is (${(600 + at).toFixed(2)}): no edge without the bytes`);
  const fetched = fragFetches(t, 's1').find((c) => /seg00001/.test(c.url));
  assert.equal(fetched.signal?.aborted, true, 'the fetch still on its way is stopped (before: handed over as it was)');
  assert.equal((await loads(t, t.client(), '/api/media/hls/s1/init.mp4'))?.byteLength, sizeOf('/api/media/hls/s1/init.mp4'),
    'the init section, all in, from memory');
  let data = null;
  const loader = new (t.client().config.fLoader)({});
  loader.load({ url: '/api/media/hls/s1/seg00001.m4s' }, {}, { onSuccess: (r) => { data = r.data; }, onError() {} });
  await t.flush();
  assert.deepEqual(t.net, ['/api/media/hls/s1/seg00001.m4s'], 'hls.js\'s own loader asks for it (its headers time, progress, timeout and retries)');
  release(); await t.flush();
  assert.equal(data, null, 'the stopped fetch\'s late bytes go nowhere');
});

// ---------- G2: the iPhone app (greedy feed, whole-film VOD timeline)

async function iphoneApp() {
  const nas = harness.fakeNas({ others: [], timeline: 'vod', token: '?playback_token=T' });
  const feeds = [];
  const feed = { name: 'clearstream-frag:1', stored: 0, position() {}, start() {}, destroy() {}, ranges: () => [] };
  const t = harness.player({ apple: true, position: 554.8, info: { mode: 'transcode' }, nas,
    context: { greedyWanted: () => true, greedyFeed: (opts) => { feeds.push(opts); return feed; } } });
  t.ctx.window.ManagedMediaSource = class {};
  route(t, { timeline: 'vod' });
  netLoader(t);
  t.feeds = feeds;
  t.Element.prototype.getContext = function getContext() { return { drawImage() {}, getImageData: () => ({ data: [1, 2, 3, 255] }) }; };
  await t.open(); await t.answer(); await t.plays(554.8);
  const v = t.video();
  Object.assign(v, { videoWidth: 1920, videoHeight: 1080, readyState: 4, seeking: false });
  Object.assign(t.elements.find((e) => e.kids?.includes?.(v)), { clientWidth: 390, clientHeight: 844 });
  t.first = t.client();
  return t;
}
const SEG = (i) => `/api/media/hls/s1/seg${String(i).padStart(5, '0')}.m4s?playback_token=T`;
const INIT = (i) => `/api/media/hls/s1/init${String(i).padStart(5, '0')}.mp4?playback_token=T`;

test('G2. iPhone app, Lower: the feed gets the fetched fragment from memory and the fill\'s playlist, so the re-attach waits on neither (before: both over the link again)', async () => {
  const t = await iphoneApp();
  await t.choose('Quality', 'Lower');
  const asked = t.calls.length;
  await t.answer();
  assert.equal(t.first.destroyed, true, 'switched (the film stands still here: at once)');
  assert.equal(t.feeds.length, 2, 'the new session\'s feed');
  assert.equal(playlistAsks(t, 's1', asked), 1, 'the whole-film playlist (150 KB on the NAS) asked for once, by the fill');
  assert.ok(t.feeds[1].text.includes('#EXT-X-PLAYLIST-TYPE:VOD'), 'the feed has it');
  const fetched = t.calls.length;
  const got = await t.feeds[1].fetcher(SEG(92), { credentials: 'same-origin' });
  const init = await t.feeds[1].fetcher(INIT(92), { credentials: 'same-origin' });
  assert.equal(got.ok, true);
  assert.equal((await got.arrayBuffer()).byteLength, sizeOf(SEG(92)), 'fragment 92 (552-558 s: the spot) from memory');
  assert.equal((await init.arrayBuffer()).byteLength, sizeOf(INIT(92)), 'with its init section');
  assert.equal(t.calls.length, fetched, 'nothing over the link');
  await t.feeds[1].fetcher(SEG(93), {});
  assert.equal(t.calls.length, fetched + 1, 'the next fragment: the feed\'s own fetch, as before');
  assert.deepEqual(t.net, [], 'hls.js\'s own loader is not used for the feed\'s fragments');
});

test('G2. iPhone app, a film playing: the switch comes at the next fragment\'s start (558 s), and the new stream starts on it', async () => {
  const t = await iphoneApp();
  const v = t.video();
  await t.choose('Quality', 'Lower');
  let release;
  t.gate = (url) => (/seg00093/.test(url) ? new Promise((r) => { release = r; }) : null);
  v.currentTime = 555.0; // played on while the NAS answered
  await t.answer();
  assert.equal(t.first.destroyed, false, 'fetching fragment 93 (558-564 s) while the film plays on (before: switched here)');
  assert.ok(fragFetches(t, 's1').some((c) => c.url === SEG(93)) && fragFetches(t, 's1').some((c) => c.url === INIT(93)));
  release(); await t.flush();
  const at = await playOn(t, 3500, () => t.first.destroyed);
  assert.equal(t.first.destroyed, true, 'switched');
  assert.ok(at >= 557.95 && at < 558, `as the last frame before 558 showed (${at.toFixed(2)})`);
  assert.equal(t.client().config.startPosition.toFixed(2), '558.01');
  const got = await t.feeds[1].fetcher(SEG(93), {});
  assert.equal((await got.arrayBuffer()).byteLength, sizeOf(SEG(93)), 'its fragment from memory');
});

// ---------- G3: what is not waited for

test('G3. a paused switch: at once, from where the film is, and it stays paused (nothing plays unasked)', async () => {
  const t = await converted();
  const v = t.video();
  v.currentTime = 4.2; // played on, then paused
  v.pause(); v.emit('pause'); await t.flush();
  let played = 0;
  const play = v.play.bind(v);
  v.play = () => { played += 1; return play(); };
  await t.choose('Quality', 'Lower'); await t.answer();
  assert.equal(t.first.destroyed, true, 'no edge to wait for');
  assert.equal(t.start(t.requests[1]), 604.2, 'asked where it paused');
  assert.equal(t.client().config.startPosition.toFixed(2), '0.00', 'and starts there');
  assert.equal(v.paused, true);
  assert.equal(played, 0, 'no play()');
  assert.equal((await loads(t, t.client(), '/api/media/hls/s1/seg00000.m4s'))?.byteLength, sizeOf('/api/media/hls/s1/seg00000.m4s'),
    'the bytes are still the load\'s');
  await t.advance(10_000);
  assert.equal(v.paused, true, 'still paused');
});

test('G3. the playhead stops during the edge wait (a stall): the switch comes within GAPLESS_STILL_MS, from where the film stands', async () => {
  const t = await converted();
  const v = t.video();
  t.written.s1 = 2;
  await t.choose('Quality', 'Lower'); await t.answer(); await t.advance(600);
  v.currentTime = 4.2; t.written.s1 = 12;
  await t.advance(300);
  await playOn(t, 200);
  assert.equal(t.first.destroyed, false, 'waiting for 605');
  const stood = t.now(), at = v.currentTime;
  await t.advance(300); // the playhead stands still
  assert.equal(t.first.destroyed, true, 'not waited for');
  assert.ok(t.client().config.startPosition.toFixed(2) === (at - 3).toFixed(2), `from where it stood (${at.toFixed(2)})`);
  assert.ok(t.now() - stood <= 300);
});

// Day 15 review (item 1): before, the fragments were fetched here and handed to hls.js on their way, with no headers
// time or progress until their last byte (on the day-7 350 kbit/s link a 750 KB fragment is ~17 s: the 15 s rule's
// reload threw it away).
test('G3. a film starved of data (playing, nothing to show: Auto\'s step down on a slow link) switches at once and fetches nothing itself; hls.js asks for the fragments (the playlist still from memory)', async () => {
  const t = await converted();
  const v = t.video();
  v.readyState = 2; // waiting: the old stream's buffer ran out
  await t.choose('Quality', 'Lower');
  const asked = t.calls.length;
  await t.answer();
  assert.equal(t.first.destroyed, true, 'no wait for the bytes: the picture is stopped already');
  assert.deepEqual(fragFetches(t, 's1'), [], 'no fragment fetched by the switch (before: init and fragment, handed over on their way)');
  assert.equal(playlistAsks(t, 's1', asked), 1, 'the fill\'s playlist is still the load\'s');
  assert.equal(await loads(t, t.client(), '/api/media/hls/s1/seg00000.m4s'), null);
  assert.deepEqual(t.net, ['/api/media/hls/s1/seg00000.m4s'], 'hls.js\'s own loader');
});

test('G3. a seek during the edge wait drops the new session (DELETE) and stops its fetches; the seek loads there', async () => {
  const t = await converted();
  const v = t.video();
  const deletes = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { if (opts.method === 'DELETE') deletes.push(url); return api(url, opts); };
  t.written.s1 = 2;
  let release;
  t.gate = (url) => (/seg00001/.test(url) ? new Promise((r) => { release = r; }) : null);
  await t.choose('Quality', 'Lower'); await t.answer(); await t.advance(600);
  v.currentTime = 4.2; t.written.s1 = 12;
  await t.advance(300);
  const fetch = fragFetches(t, 's1').find((c) => /seg00001/.test(c.url));
  assert.ok(fetch, 'fetching');
  const bar = t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
  bar.value = 1500; bar.emit('input'); bar.emit('change'); await t.flush();
  await t.advance(600);
  assert.equal(fetch.signal?.aborted, true, 'its fetch stopped');
  assert.ok(deletes.includes('/api/media/hls/s1'), 'the new session ended');
  assert.equal(t.start(t.requests.at(-1)), 1500, 'the seek asked there');
  release(); await t.flush();
});

// ---------- G4: the re-attach doesn't look like a wait

test('G4. the switch\'s re-attach is marked `is-switching` until the new stream plays (the spinner, controls and words stay as they were)', async () => {
  const t = await converted();
  await t.choose('Quality', 'Lower');
  assert.equal(t.classes.has('is-switching'), false, 'not while the film plays on');
  await t.answer();
  assert.equal(t.first.destroyed, true, 'switched');
  assert.equal(t.classes.has('is-switching'), true, 'the re-attach under the held frame');
  assert.equal(t.classes.has('is-loading'), true, 'the load\'s own class is still set (every rule keyed on it stays)');
  const v = t.video();
  Object.assign(v, { readyState: 4, seeking: false });
  await t.plays(0.1);
  assert.equal(t.classes.has('is-switching'), false, 'gone as the new stream plays');
});

test('G4. a new stream that does not play within GAPLESS_SPIN_MS: `is-switching` goes then, so the wait shows as any load\'s', async () => {
  const t = await converted();
  await t.choose('Quality', 'Lower'); await t.answer();
  assert.equal(t.classes.has('is-switching'), true);
  await t.advance(550);
  assert.equal(t.classes.has('is-switching'), true);
  await t.advance(100);
  assert.equal(t.classes.has('is-switching'), false, 'after 0.6 s: the spinner shows');
});
