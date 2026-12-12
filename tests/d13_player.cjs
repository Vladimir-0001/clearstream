'use strict';
// Day 13, player (docs/IOS-PLAYBACK.md "Day 13: player"). The real openPlayer in the shared harness.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d13_player.cjs
// Q1  a switch of quality keeps the playing stream on screen until the new one holds the spot (warmSwitch): an event
//     playlist that lists 4 s past it, or on a whole-film (VOD) timeline the fragment at it answered (a one-byte range);
//     then the switch plays that session with no second ask. At most 10 s, then with the restart's refill wait. A
//     refused lower quality changes nothing; a seek or a newer pick drops the new session; a pause holds paused
// N2  Apple's own player back from the background with a decode error: the same session's playlist loads again (the
//     session asked first), at the spot, with the frame held; a session gone: the load again, as before
// R3  a seek made while the film plays on event HLS waits for two fragments, as day 12's restart does; the wait plays
//     at the fragment that makes it enough
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const low = (r) => /[?&]quality=low(&|$)/.test(r.path);
const onlyLow = (r) => /[?&]only_low=true(&|$)/.test(r.path);
const SWITCHING = 'Switching to a lower quality…';
const OWN = 'Switching to the film’s own quality…';

// An event playlist of `seconds` written in 2 s fragments.
const eventList = (seconds) => ['#EXTM3U', '#EXT-X-VERSION:7', '#EXT-X-PLAYLIST-TYPE:EVENT', '#EXT-X-MAP:URI="init.mp4"',
  ...Array.from({ length: Math.floor(seconds / 2) }, (_, i) => `#EXTINF:2.000000,\nseg${String(i).padStart(5, '0')}.m4s`), ''].join('\n');
// A native-VOD playlist (app/vod.py manifest): 6 s fragments over the whole film, each with its own init section.
const vodList = (duration = 5657.12) => ['#EXTM3U', '#EXT-X-VERSION:7', '#EXT-X-PLAYLIST-TYPE:VOD', '#EXT-X-TARGETDURATION:6',
  ...Array.from({ length: Math.ceil(duration / 6) }, (_, i) => `#EXT-X-MAP:URI="init${String(i).padStart(5, '0')}.mp4?playback_token=T"\n#EXTINF:6.000000,\nseg${String(i).padStart(5, '0')}.m4s?playback_token=T`),
  '#EXT-X-ENDLIST', ''].join('\n');

// The page's fetch, routed: `route(url, opts)` -> { status, text } or a Promise of it (a fragment the NAS still writes).
function fetches(t, route) {
  const calls = [];
  t.ctx.fetch = async (url, opts = {}) => {
    calls.push({ url, range: opts.headers?.Range ?? null });
    const r = (await route(url, opts)) ?? { status: 200, text: '#EXTM3U\n' };
    const status = r.status ?? 200;
    return { ok: status >= 200 && status < 300, status, headers: { get: (k) => r.headers?.[k.toLowerCase()] ?? null }, text: async () => r.text ?? '' };
  };
  return calls;
}
function spy(t) {
  const calls = [], api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { calls.push({ url, method: opts.method || 'GET' }); return api(url, opts); };
  return calls;
}
const deletes = (calls) => calls.filter((c) => c.method === 'DELETE').map((c) => c.url);
const deferred = () => { let resolve; const promise = new Promise((r) => { resolve = r; }); return { promise, resolve }; };

// A converted film (event HLS, desktop hls.js) playing at 10:03. The NAS grants the lower quality. `list(i)`: the text
// of session i's playlist (default: what it holds of the switch's spot, written as `written[i]` seconds).
async function converted({ refuse = null, written = {} } = {}) {
  const t = harness.player({ position: 600, info: { mode: 'transcode' },
    session: (r, i) => (refuse && low(r) ? refuse
      : { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: t.start(r), timeline: 'event', quality: low(r) ? 'low' : 'auto' }) });
  t.written = written;
  t.fetches = fetches(t, (url) => {
    const m = /\/hls\/s(\d+)\/index\.m3u8/.exec(url);
    return m ? { text: eventList(t.written[m[1]] ?? 600) } : null;
  });
  t.api = spy(t);
  await t.open(); await t.answer();
  const v = t.video();
  Object.assign(v, { videoWidth: 1920, videoHeight: 1080, readyState: 4, seeking: false });
  await t.plays(3);
  t.Element.prototype.getContext = function getContext() { return { drawImage() {}, getImageData: () => ({ data: [1, 2, 3, 255] }) }; };
  Object.assign(t.elements.find((e) => e.kids?.includes?.(v)), { clientWidth: 1280, clientHeight: 720 });
  t.first = t.client();
  return t;
}

// ---------- Q1: a switch of quality keeps the old stream playing until the new one holds the spot

test('Q1. Lower on event HLS: the film plays on until the new playlist lists 4 s past the spot, then switches with no second ask (before: torn down at the press)', async () => {
  const t = await converted({ written: { 1: 2 } }); // the new encoder has written one fragment so far
  const v = t.video();
  await t.choose('Quality', 'Lower');
  assert.equal(t.first.destroyed, false, 'before: the playing stream was thrown away at the press');
  assert.equal(v.paused, false, 'still playing');
  assert.equal(t.note(), SWITCHING, 'and it says what is happening');
  assert.equal(t.requests.length, 2);
  assert.ok(low(t.requests[1]) && onlyLow(t.requests[1]), 'asked for the lower quality (only_low: the film plays already)');
  await t.answer();
  await t.advance(900);
  assert.equal(t.first.destroyed, false, 'the new stream lists 2 s: not yet');
  v.currentTime = 4.2; // the film played on meanwhile
  t.written[1] = 8; // 603 → 611 written: 6.8 s past 604.2
  await t.advance(300);
  assert.equal(t.first.destroyed, true, 'switched');
  assert.notEqual(t.client(), t.first);
  assert.equal(t.requests.length, 2, 'the answered session plays: no second ask');
  assert.equal(t.client().config.startPosition.toFixed(2), '1.20', 'from where the film is (604.2), not where it was asked (603)');
});

test('Q1. the switch holds the frame on screen over the re-attach, and the words stay until the new stream plays', async () => {
  const t = await converted();
  const still = t.elements.find((e) => e.attrs?.class === 'player-still');
  await t.choose('Quality', 'Lower');
  assert.equal(still.hidden, true, 'nothing covers the film while it plays on');
  await t.answer();
  assert.equal(t.first.destroyed, true, 'the playlist already holds the spot: at once');
  assert.equal(still.hidden, false, 'the frame on screen is held');
  assert.equal(t.note(), SWITCHING);
  await t.plays(0.1);
  assert.equal(t.note(), '');
});

test('Q1. Auto back from Lower: the lower quality plays on, with true words, until the film\'s own holds the spot', async () => {
  const t = await converted();
  await t.choose('Quality', 'Lower'); await t.answer(); await t.plays(0.1);
  const lower = t.client();
  t.written[2] = 2;
  await t.choose('Quality', 'Auto');
  assert.equal(t.requests.length, 3);
  assert.ok(!low(t.requests[2]) && !onlyLow(t.requests[2]));
  assert.equal(t.note(), OWN);
  await t.answer(); await t.advance(600);
  assert.equal(lower.destroyed, false, 'not yet: 2 s written');
  t.written[2] = 6;
  await t.advance(300);
  assert.equal(lower.destroyed, true);
  assert.equal(t.requests.length, 3);
});

test('Q1. a new stream that never holds the spot switches after 10 s all the same, and plays once two fragments are in', async () => {
  const t = await converted({ written: { 1: 2 } });
  const v = t.video();
  await t.choose('Quality', 'Lower'); await t.answer();
  await t.advance(9500);
  assert.equal(t.first.destroyed, false);
  await t.advance(800); // the look after 10 s
  assert.equal(t.first.destroyed, true, 'at most 10 s');
  Object.assign(v, { readyState: 4, seeking: false, currentTime: 0, buffered: { length: 0 } });
  assert.equal(v.paused, true, 'the restart\'s refill wait: not on its first fragment');
  await t.fragLoaded(0, 2); await t.fragLoaded(2, 2);
  assert.equal(v.paused, false, 'two fragments in: it plays');
});

test('Q1. a lower quality the NAS refuses changes nothing: the film plays on, the refusal is said, Lower greys out', async () => {
  const REASON = 'The NAS’s converters are all in use right now. This one keeps the original quality.';
  const t = await converted({ refuse: { quality: 'auto', quality_reason: REASON, quality_code: 'busy' } });
  await t.choose('Quality', 'Lower'); await t.answer(); await t.advance(2000);
  assert.equal(t.first.destroyed, false, 'before: a reload into the same quality');
  assert.equal(t.requests.length, 2, 'nothing asked again');
  assert.equal(t.video().paused, false);
  assert.equal(t.note(), REASON);
  assert.equal(t.menu('Quality').items.find((i) => i.checked)?.label, 'Auto', 'the menu says what plays');
});

test('Q1. a lower quality that fails to start (422, or its playlist\'s 500) changes nothing either: the film plays on, said', async () => {
  const FAILED = 'Your library couldn’t start the lower quality. Going on at the film’s own quality…';
  const t = await converted({ refuse: Object.assign(new Error('This film couldn’t be converted at a lower quality.'), { status: 422 }) });
  await t.choose('Quality', 'Lower'); await t.answer();
  assert.equal(t.first.destroyed, false, 'before: the film\'s own quality loaded again at the same spot');
  assert.equal(t.requests.length, 2);
  assert.equal(t.note(), FAILED);
  const u = await converted();
  u.fetches.length = 0;
  const route = u.ctx.fetch;
  u.ctx.fetch = (url, opts) => (/\/s1\//.test(url) ? Promise.resolve({ ok: false, status: 500, headers: { get: () => null }, text: async () => '' }) : route(url, opts));
  await u.choose('Quality', 'Lower'); await u.answer();
  assert.equal(u.first.destroyed, false);
  assert.equal(u.requests.length, 2);
  assert.equal(u.note(), FAILED);
  assert.ok(deletes(u.api).includes('/api/media/hls/s1'), 'its session is ended');
});

test('Q1. a seek while the new session fills drops it (DELETE) and loads the seek; a newer pick drops the older one', async () => {
  const t = await converted({ written: { 1: 2 } });
  await t.choose('Quality', 'Lower'); await t.answer();
  const bar = t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
  bar.value = 1500; bar.emit('input'); bar.emit('change'); await t.flush();
  await t.advance(400);
  assert.ok(deletes(t.api).includes('/api/media/hls/s1'), 'the filling session is ended');
  assert.equal(t.start(t.requests.at(-1)), 1500);
  const u = await converted({ written: { 1: 2, 2: 2 } });
  await u.choose('Quality', 'Lower'); await u.answer();
  await u.choose('Quality', 'Auto'); await u.answer(); await u.advance(400);
  assert.ok(deletes(u.api).includes('/api/media/hls/s1'), 'the Lower that was filling is ended');
  assert.equal(u.first.destroyed, false, 'Auto plays what plays: the film\'s own stream goes on until s2 holds the spot');
});

test('Q1. a pause while the new session fills: the switch holds paused (nothing plays unasked)', async () => {
  const t = await converted({ written: { 1: 2 } });
  const v = t.video();
  await t.choose('Quality', 'Lower'); await t.answer();
  v.pause(); v.emit('pause'); await t.flush();
  t.written[1] = 20;
  await t.advance(300);
  assert.equal(t.first.destroyed, true, 'switched');
  await t.advance(15_000);
  assert.equal(v.paused, true, 'still paused');
});

test('Q1. the ask-first Lower of a copied film: granted, the copy plays on until the lower quality holds the spot (before: switched at the grant)', async () => {
  const t = harness.player({ position: 600, info: { mode: 'remux' },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: t.start(r), timeline: 'event', quality: low(r) ? 'low' : 'auto' }) });
  let written = 2;
  fetches(t, (url) => (/\/s1\/index\.m3u8/.test(url) ? { text: eventList(written) } : null));
  await t.open(); await t.answer(); await t.plays(3);
  const copy = t.client();
  await t.choose('Quality', 'Lower');
  assert.ok(onlyLow(t.requests[1]), 'the day-11 ask-first path');
  await t.answer(); await t.advance(900);
  assert.equal(copy.destroyed, false, 'granted, but its stream lists 2 s: the copy plays on');
  assert.equal(t.note(), SWITCHING);
  written = 8;
  await t.advance(300);
  assert.equal(copy.destroyed, true);
  assert.equal(t.requests.length, 2, 'the granted session plays');
});

test('Q1. the iPhone app (VOD timeline): the fragment at the spot is asked for with a one-byte range, and the switch waits for its answer', async () => {
  const SPOT = 554.8;
  const feed = { name: 'clearstream-frag:1', stored: 0, position() {}, start() {}, destroy() {}, ranges: () => [] };
  const t = harness.player({ apple: true, position: SPOT, info: { mode: 'transcode', audio: [{ codec: 'aac', channels: 6, default: true }] },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8?playback_token=T`, start: 0, timeline: 'vod', quality: low(r) ? 'low' : 'auto' }),
    context: { greedyWanted: () => true, greedyFeed: () => feed } });
  t.ctx.window.ManagedMediaSource = class {};
  const written = deferred();
  const calls = fetches(t, (url, opts) => (opts.headers?.Range ? written.promise.then(() => ({ status: 206 }))
    : /index\.m3u8/.test(url) ? { text: vodList() } : null));
  await t.open(); await t.answer(); await t.plays(SPOT);
  const first = t.client();
  await t.choose('Quality', 'Lower'); await t.answer(); await t.advance(1500);
  const probe = calls.find((c) => c.range);
  assert.ok(probe, 'before: no probe; the switch threw the stream away and waited 2.0 s for the NAS\'s encoder (sandbox)');
  assert.equal(probe.range, 'bytes=0-0');
  assert.equal(probe.url, '/api/media/hls/s1/seg00092.m4s?playback_token=T', 'the fragment the film is in (552–558 s)');
  assert.equal(first.destroyed, false, 'the film plays on while the NAS writes it');
  written.resolve();
  await t.flush(); await t.flush();
  assert.equal(first.destroyed, true, 'written: the switch');
  assert.equal(t.requests.length, 2);
});

test('Q1. Lower on a file that plays directly: the file plays on until the conversion answers; Auto back loads the file at once, as before', async () => {
  const t = harness.player({ position: 600, info: { mode: 'direct' },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: t.start(r), timeline: 'event', quality: 'low' }) });
  fetches(t, () => null);
  await t.open(); await t.plays(10);
  await t.choose('Quality', 'Lower');
  assert.equal(t.requests.length, 1, 'the direct file plays on while the lower quality is asked for');
  assert.equal(t.video().getAttribute('src'), '/api/media/1/stream');
  await t.answer();
  assert.ok(t.client(), 'then the lower quality');
  await t.plays(0.1);
  await t.choose('Quality', 'Auto');
  assert.equal(t.video().getAttribute('src'), '/api/media/1/stream', 'the file itself again, at once');
});

// ---------- N2: Apple's own player re-attaches on its session after a background return

const SPOT = 554.8;
function apple({ gone = false } = {}) {
  const t = harness.player({ apple: true, position: SPOT, info: { mode: 'remux', audio: [{ codec: 'aac', channels: 6, default: true }] },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8?playback_token=T${i}`, start: 0, timeline: 'vod' }) });
  t.drawn = [];
  t.Element.prototype.getContext = function getContext() { return { drawImage: () => t.drawn.push(1), getImageData: () => ({ data: [1, 2, 3, 255] }) }; };
  t.reports = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { if (/\/diagnostic$/.test(url)) t.reports.push(opts.json); return api(url, opts); };
  let statsAfterBack = 0;
  t.calls = fetches(t, (url) => (gone && /s0\/stats/.test(url) && t.back && ++statsAfterBack >= 2 ? { status: 404 } : null));
  return t;
}
const fire = async (t, name) => { for (const fn of t.docListeners.get(name) || []) fn({}); await t.flush(); };
async function backWithDecodeError(t, { paused = false } = {}) {
  await t.open(); await t.answer(); await t.plays(SPOT);
  const v = t.video();
  Object.assign(v, { videoWidth: 1920, videoHeight: 1080, readyState: 4, seeking: false });
  Object.assign(t.elements.find((e) => e.kids?.includes?.(v)), { clientWidth: 390, clientHeight: 844 });
  if (paused) { v.pause(); v.emit('pause'); await t.flush(); }
  t.document.hidden = true; await fire(t, 'visibilitychange');
  await t.advance(30000);
  t.document.hidden = false; await fire(t, 'visibilitychange');
  await t.advance(1000);
  t.back = true;
  t.srcs = [];
  const set = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(v), 'src').set;
  Object.defineProperty(v, 'src', { configurable: true, get() { return this.attrs.src || ''; }, set(value) { t.srcs.push(value); set.call(this, value); } });
  await t.decodeError();
  await t.flush();
}

test('N2. Apple\'s own player back with a decode error: the same session\'s playlist again, at the spot, playing (before: a new session)', async () => {
  const t = apple();
  await backWithDecodeError(t);
  assert.equal(t.requests.length, 1, `before: a new session ask (${t.requests.map((r) => t.start(r)).join(', ')})`);
  assert.deepEqual(t.srcs, ['/api/media/hls/s0/index.m3u8?playback_token=T0'], 'the same session\'s playlist, loaded again');
  assert.ok(t.calls.some((c) => c.url === '/api/media/hls/s0/stats'), 'asked first: still there (a parked one revives via lightweight /stats)');
  assert.equal(t.note(), 'Loading this part again…');
  assert.ok(t.drawn.length >= 1, 'the frame on screen is held');
  const v = t.video();
  assert.equal(v.paused, false, 'the viewer is looking at it: it plays');
  v.currentTime = 0; v.emit('loadedmetadata');
  assert.equal(v.currentTime, SPOT, 'back at the spot');
  assert.equal(t.reports.find((r) => r.event === 'left_reload')?.reason, 'decode reattach');
  await t.plays(SPOT);
  await t.advance(10000);
  assert.equal(t.requests.length, 1, 'nothing reloaded once it played');
});

test('N2. a session that is gone (its playlist 404): the load again at the spot, as before, with the frame held', async () => {
  const t = apple({ gone: true });
  await backWithDecodeError(t);
  assert.equal(t.requests.length, 2);
  assert.equal(t.start(t.requests[1]), SPOT);
  assert.ok(t.drawn.length >= 1);
});

test('N2. a paused viewer\'s re-attach stays paused; one that shows nothing in 8 s loads again', async () => {
  const t = apple();
  await backWithDecodeError(t, { paused: true });
  assert.equal(t.srcs.length, 1);
  assert.equal(t.video().paused, true, 'nothing plays unasked');
  const u = apple();
  await backWithDecodeError(u);
  await u.advance(8100);
  assert.equal(u.requests.length, 2, 'the load again');
  assert.equal(u.start(u.requests[1]), SPOT);
});

// ---------- R3: the refill wait for a seek on event HLS

async function seeked(to = 1500) {
  const t = harness.player({ position: 600, info: { mode: 'transcode' } });
  await t.open(); await t.answer(); await t.plays(10);
  const v = t.video();
  const bar = t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
  bar.value = to; bar.emit('input'); bar.emit('change'); await t.flush();
  await t.answer();
  Object.assign(v, { readyState: 4, seeking: false, currentTime: 0, buffered: { length: 0 } });
  return { t, v };
}

test('R3. a seek while playing on event HLS waits for two fragments before it plays (before: 2 s, then a 1.9 s stop)', async () => {
  const { t, v } = await seeked();
  assert.equal(v.paused, true, 'before: el.play() at once, so its first 2 s fragment played and the stream stopped');
  assert.equal(t.labelOf(t.elements.find((e) => e.tag === 'button' && /player-big/.test(e.attrs.class ?? ''))), 'Pause',
    'the film is playing as far as the viewer is concerned');
  await t.fragLoaded(0, 2);
  await t.advance(1000);
  assert.equal(v.paused, true, 'one fragment is not enough');
  await t.fragLoaded(2, 2);
  assert.equal(v.paused, false, 'at the second fragment: at once, not at the next 250 ms look');
});

test('R3. the seek\'s event playlist is asked for again until it lists 4 s past the start, so hls.js starts with both fragments', async () => {
  const t = harness.player({ position: 600, info: { mode: 'transcode' } });
  let written = 2;
  const calls = fetches(t, (url) => (/\/s1\/index\.m3u8/.test(url) ? { text: eventList(written) } : null));
  await t.open(); await t.answer(); await t.plays(10);
  const first = t.client();
  const bar = t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
  bar.value = 1500; bar.emit('input'); bar.emit('change'); await t.flush();
  await t.answer(); await t.advance(1000);
  assert.equal(t.client(), first, 'before: hls.js began on one fragment and learnt of the second only at its next reload (2–4 s)');
  assert.ok(calls.filter((c) => /\/s1\/index/.test(c.url)).length >= 3, 'asked again every 300 ms');
  written = 4;
  await t.advance(300);
  assert.notEqual(t.client(), first, 'hls.js now, with 4 s listed');
  const u = harness.player({ position: 600, info: { mode: 'transcode' } });
  fetches(u, (url) => (/\/s1\/index\.m3u8/.test(url) ? { text: eventList(2) } : null));
  await u.open(); await u.answer(); await u.plays(10);
  const ubar = u.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
  ubar.value = 1500; ubar.emit('input'); ubar.emit('change'); await u.flush();
  await u.answer(); await u.advance(4500);
  assert.equal(u.clients.length, 1, 'still listing');
  await u.advance(800);
  assert.equal(u.clients.length, 2, 'at most 5 s (then the refill\'s own wait): a slow encoder plays what it has');
});

test('R3. guard: a seek inside the greedy feed\'s timeline only moves the element, with no wait', async () => {
  const feed = { name: 'f', stored: 0, position() {}, start() {}, destroy() {}, ranges: () => [] };
  const t = harness.player({ apple: true, position: 600, info: { mode: 'remux' },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: 'vod' }),
    context: { greedyWanted: () => true, greedyFeed: () => feed } });
  t.ctx.window.ManagedMediaSource = class {};
  await t.open(); await t.answer(); await t.plays(600);
  const bar = t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
  bar.value = 1500; bar.emit('input'); bar.emit('change'); await t.flush();
  assert.equal(t.requests.length, 1);
  assert.equal(t.video().currentTime, 1500);
  assert.equal(t.video().paused, false);
});

// ---------- U13: the user team's day-13 findings in the refill (routed by the lead)

// tests/d12_player3.cjs's restart: a converted film playing at 10:10 loses its session (a fragment's 404, /stats 404).
async function lost({ pauseAt = null } = {}) {
  const t = harness.player({ position: 600, info: { mode: 'transcode' },
    playlist: (url) => (/\/stats/.test(url) ? { ok: false, status: 404 } : { ok: true, status: 200 }) });
  await t.open(); await t.answer(); await t.plays(10);
  t.first = t.client();
  t.first.raise({ type: 'networkError', details: 'fragLoadError', fatal: true, frag: { start: 30, duration: 2 }, response: { code: 404 } });
  await t.flush();
  return t;
}

test('U13-1. the refill wait never leaves a frozen frame with no words: "Reconnecting…" stays through canplay; a seek says "Loading…"', async () => {
  const t = await lost();
  for (let i = 0; i < 40 && t.client() === t.first; i++) await t.advance(250);
  const v = t.video();
  Object.assign(v, { readyState: 4, seeking: false, currentTime: 0, buffered: { length: 0 } });
  v.emit('pause'); v.emit('canplay'); await t.flush();
  assert.equal(v.paused, true, 'the refill wait');
  assert.equal(t.note(), 'Reconnecting…', 'before: canplay cleared the words, and the new stream\'s first frame sat frozen with none');
  await t.fragLoaded(0, 2); await t.fragLoaded(2, 2); await t.plays(0.1);
  assert.equal(t.note(), '');
  const { t: s, v: sv } = await seeked();
  sv.emit('canplay'); await s.flush();
  assert.equal(s.note(), 'Loading…', 'a seek\'s wait had no words at all');
  await s.fragLoaded(0, 2); await s.fragLoaded(2, 2); await s.plays(0.1);
  assert.equal(s.note(), '');
});

test('U13-1. Pause during the wait ends it and takes "Loading…" away (nothing is said that isn\'t happening)', async () => {
  const { t, v } = await seeked();
  assert.equal(t.note(), 'Loading…');
  const big = t.elements.find((e) => e.tag === 'button' && /player-big/.test(e.attrs.class ?? ''));
  big.emit('click', { detail: 1 }); await t.flush();
  await t.advance(300);
  assert.equal(v.paused, true);
  assert.equal(t.note(), '');
  await t.fragLoaded(0, 2); await t.fragLoaded(2, 2); await t.advance(11_000);
  assert.equal(v.paused, true, 'nothing plays unasked');
});

test('U13-2. every seek of a quick burst waits for two fragments, the landing one too (before: only a press made while playing)', async () => {
  const t = harness.player({ position: 600, info: { mode: 'transcode' } });
  await t.open(); await t.answer(); await t.plays(10);
  const key = (k) => t.dialog().emit('keydown', { key: k, target: t.dialog() });
  for (let i = 0; i < 4; i++) { key('ArrowRight'); await t.flush(); await t.advance(150); }
  await t.advance(1000);
  const v = t.video();
  Object.assign(v, { readyState: 4, seeking: false, currentTime: 0, buffered: { length: 0 } });
  assert.equal(v.paused, true, 'the landing waits');
  await t.fragLoaded(0, 2); await t.fragLoaded(2, 2);
  assert.equal(v.paused, false);
});

test('U13-2. a film\'s first start on event HLS attaches hls.js immediately on segment 0 (Riptide Neon v2 Slice 3 replaces the 4 s listFirst pre-attach delay with early startup playlist refresh)', async () => {
  const t = harness.player({ position: 600, info: { mode: 'transcode' } });
  const calls = fetches(t, (url) => (/\/s0\/index\.m3u8/.test(url) ? { text: eventList(2) } : null));
  await t.open(); await t.answer();
  assert.equal(t.clients.length, 1, 'attaches hls.js immediately on segment 0 without listFirst loop');
  assert.equal(calls.filter((c) => /\/s0\/index/.test(c.url)).length, 1, 'single playlist fetch handed off to hls.js');
  const u = harness.player({ position: 600, info: { mode: 'transcode' } });
  fetches(u, (url) => (/\/s0\/index\.m3u8/.test(url) ? { text: eventList(2) } : null));
  await u.open({ paused: true }); await u.answer();
  assert.equal(u.clients.length, 1, 'guard: a player opened paused shows its frame at once');
});

test('U13-4. Pause pressed during "Reconnecting…" (before the session ask) stays paused when the stream comes back', async () => {
  const t = await lost();
  const v = t.video();
  v.pause(); v.emit('pause'); await t.flush(); // the viewer's Pause, while the reconnect waits
  for (let i = 0; i < 40 && t.client() === t.first; i++) await t.advance(250);
  assert.notEqual(t.client(), t.first, 'the reconnect came');
  await t.advance(25_000);
  assert.equal(v.paused, true, 'before: it played on its own once the link was back');
});
