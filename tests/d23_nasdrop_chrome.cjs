'use strict';
// Day 23, Chrome plays through a NAS drop (docs/STREAMING.md "Day 23: Chrome plays through a NAS drop"). The family
// promise gate (scripts/sandbox/promises.sh --only 1) saw production stop 4.4 s in Chrome with 30.7 s buffered at a
// 25 s cut: hls.js's tries came 1.1, 3.1, 4.1, 6.1 and 10.1 s apart, its own ≤ 2 s delay plus the day-4 fragment
// guard's 1, 2, 4, 8 s for a fragment asked again. Here each try goes through the player's real fLoader (the guard),
// on hls.js 1.6.13's real policy merge (DefaultConfig.fragLoadPolicy), as hls.js sends it.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d23_nasdrop_chrome.cjs
// A second run (a playlist still growing) showed hls.js's own rule too: no answer (HTTP 0) is retried only while
// navigator.onLine is false, so with the device online the fragment was skipped as a gap and the playlist given up.
// C1  a fragment the NAS never answers (a dropped link, "HTTP Error 0"), the device online: tries at most 2 s apart all
//     through, ~27 s in all, the film playing meanwhile (before: a growing playlist skipped it as a gap; an ended one
//     tried 1, 3, 4, 6, 10 s apart: a NAS back went unasked up to 10 s)
// C2  a fragment the NAS answers with an error, again and again: the guard still spaces those (the day-4 storm rule)
// C3  the playlist's reload with no answer: retried as the fragments; answered errors keep hls.js's own count
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const LEVEL = 'hlsLevelLoaded';
const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const IGNORE = ['audioCheck', 'slowStart', 'hideResumed', 'deferredFallback', 'hideChrome'];
const stage = (t) => t.classesOf(t.elements.filter((e) => t.classesOf(e).includes('player-stage')).find((e) => t.classesOf(e).includes('is-active')));

// A film at 1:40 with 40 s buffered, hls.js 1.6.13's DefaultConfig.fragLoadPolicy (the player merges its own over it).
async function world() {
  const info = { mode: 'remux', duration: 3000, audio: [{ codec: 'aac', channels: 2, language: 'eng' }] };
  const t = harness.player({ watchdog: true, mediaEvents: true, recordClasses: true, position: 100, limit: 7200, ignore: IGNORE,
    intervals: (fn) => !/audioWatch/.test(fn.toString()), info });
  t.Hls.Events.LEVEL_LOADED = LEVEL;
  t.Hls.DefaultConfig.fragLoadPolicy = { default: harness.HLS_FRAG_POLICY };
  t.Hls.DefaultConfig.playlistLoadPolicy = { default: PLAYLIST_POLICY };
  const w = { t, seen: new Set(), notes: new Set() };
  await t.open(); await t.answer();
  const v = w.v = t.video();
  v.readyState = 4;
  v.seekable = v.buffered = range(0, 40);
  t.client().fire(LEVEL, { details: { live: true, edge: 40 } });
  await t.plays(0);
  w.seconds = async (n) => {
    for (let i = 0; i < n * 4; i++) {
      if (!v.paused && v.currentTime + 0.25 <= v.buffered.end(0)) { v.currentTime += 0.25; v.emit('timeupdate'); }
      await t.advance(250);
      for (const c of stage(t)) w.seen.add(c);
      if (t.note()) w.notes.add(t.note());
    }
  };
  w.errors = [];
  t.client().on(t.Hls.Events.ERROR, (_e, data) => { if (data.frag) w.errors.push({ at: t.now(), fatal: data.fatal, code: data.response?.code }); });
  w.gaps = () => w.errors.slice(1).map((e, i) => e.at - w.errors[i].at);
  return w;
}

for (const live of [true, false]) test(`C1${live ? 'a' : 'b'}. a fragment the NAS never answers (${live ? 'a playlist still growing' : 'an ended playlist'}, the device online): hls.js tries at most 2 s apart through the guard, ~27 s in all, and the film plays on (production, Chrome: ${live ? 'the fragment skipped as a gap' : '1, 3, 4, 6, 10 s apart, a 4.4 s stop'})`, async () => {
  const w = await world();
  const { t, v } = w;
  await w.seconds(2);
  const f = t.fragment({ start: 40, duration: 6, status: 0, headersMs: 2, loader: true, growing: live }); // a reset link fails at once
  await w.seconds(30);
  assert.notEqual(f.state, 'gap', 'hls.js retried it (not skipped as a gap)');
  const gaps = w.gaps();
  assert.ok(Math.max(...gaps) <= 2100, `tries at most 2 s apart (${gaps})`);
  assert.equal(f.errors, 15, `14 retries, then hls.js's fatal error (${f.errors})`);
  assert.ok(w.errors.every((e) => e.code === 0), 'no answer: HTTP Error 0');
  assert.ok(w.errors.at(-1).fatal && w.errors.at(-1).at - w.errors[0].at >= 25000, `about as long in all (${w.errors.at(-1).at - w.errors[0].at} ms)`);
  assert.equal(v.paused, false, 'still playing');
  assert.ok(!w.seen.has('is-loading') && !w.seen.has('is-paused'), `no spinner, no pause (${[...w.seen]})`);
  assert.deepEqual([...w.notes], [], 'no words over the picture');
});

test('C2. a fragment the NAS answers with an error again and again: the guard still waits 1, 2, 4… s on top (day 4\'s storm rule kept)', async () => {
  const w = await world();
  const { t } = w;
  await w.seconds(2);
  t.fragment({ start: 40, duration: 6, status: 503, headersMs: 2, loader: true });
  await w.seconds(30);
  const gaps = w.gaps().map((g) => Math.round(g / 100) / 10);
  assert.deepEqual(gaps.slice(0, 5), [1, 3, 4, 6, 10], 'hls.js\'s 1 s, 2 s… plus the guard\'s 0, 1, 2, 4, 8 s');
});

// hls.js 1.6.13's Et (shouldRetry): the decision for a playlist reload's error, with the policy the player gave it.
const PLAYLIST_POLICY = { maxTimeToFirstByteMs: 10000, maxLoadTimeMs: 20000, timeoutRetry: { maxNumRetry: 2, retryDelayMs: 0, maxRetryDelayMs: 0 },
  errorRetry: { maxNumRetry: 2, retryDelayMs: 1000, maxRetryDelayMs: 8000 } };
const hlsRetries = (r, n, code, online = true) => {
  const would = n < r.maxNumRetry && ((code === 0 && !online) || (!!code && (code < 400 || code > 499)));
  return r.shouldRetry ? r.shouldRetry(r, n, false, { code, text: '' }, would) : would;
};
const tries = (r, code) => { let n = 0; while (hlsRetries(r, n, code)) n += 1; return n; };
const delays = (r, count) => Array.from({ length: count }, (_, n) => Math.min((r.backoff === 'linear' ? 1 : 2 ** n) * r.retryDelayMs, r.maxRetryDelayMs));

test('C3. the playlist\'s reload with no answer, the device online: retried at most 2 s apart for ~27 s, as the fragments (before: not retried, fatal 4 s into the drop); an answered error keeps its 2 tries', async () => {
  const w = await world();
  const r = w.t.client().config.playlistLoadPolicy?.default?.errorRetry;
  assert.ok(r, 'the player sets hls.js\'s playlistLoadPolicy');
  const n = tries(r, 0), gaps = delays(r, n);
  assert.equal(n, 14, `no answer: 14 tries (${n})`);
  assert.ok(Math.max(...gaps) <= 2000 && gaps.reduce((a, b) => a + b, 0) >= 25000, `≤ 2 s apart, ~27 s (${gaps})`);
  assert.equal(tries(r, 503), 2, 'a 503: hls.js\'s own 2 tries');
  assert.equal(tries(r, 404), 0, 'a 404 (the session gone): none, as before');
  assert.deepEqual(delays(r, 2), [1000, 2000], 'and the same delays as before');
  const f = w.t.client().config.fragLoadPolicy.default.errorRetry;
  assert.equal(tries(f, 0), 14, 'a fragment with no answer: 14 tries');
  assert.equal(tries(f, 404), 0, 'a fragment\'s 404: none (its own rules speak)');
});

// U23-4 (a lead decision): a finished film on a desktop keeps up to 3 minutes ahead, within 100 MB of film ahead.
const desk = async ({ navigator, downloading = false } = {}) => {
  const info = { mode: 'remux', duration: 3000, audio: [{ codec: 'aac', channels: 2, language: 'eng' }] };
  if (downloading) info.downloading = { fraction: 0.5, playable_seconds: 1500, speed: 900000, arriving: true };
  const t = harness.player({ info, ignore: IGNORE, ...(navigator ? { context: { navigator } } : {}) });
  await t.open(); await t.answer();
  return t;
};
const loaded = async (t, mbit, sn = 1) => { t.fragment({ start: sn * 6, duration: 6, sn, bytes: (mbit * 1e6 / 8) * 6, kbps: 1e6 }); await t.advance(1500); };

test('D1. a finished film on a desktop: up to 180 s ahead (before: 30 s, a 90 s drop stopped the laptop 60 s); the film\'s own rate keeps it within 100 MB', async () => {
  const t = await desk();
  const c = t.client().config;
  assert.equal(c.maxBufferLength, 180);
  assert.equal(c.maxMaxBufferLength, 300);
  assert.equal(c.maxBufferSize, 100e6);
  assert.equal(c.backBufferLength, 30, 'behind: as before');
  await loaded(t, 4); // a 1080p remux: 0.5 MB a second
  assert.equal(c.maxBufferLength, 180, '4 Mbit/s: the 3 minutes (90 MB)');
  for (let sn = 2; sn <= 11; sn++) await loaded(t, 10, sn); // sustained 10 Mbit/s fills the 10-frag rolling window
  assert.equal(Math.round(c.maxBufferLength), 80, '10 Mbit/s sustained: 80 s (100 MB)');
  for (let sn = 12; sn <= 21; sn++) await loaded(t, 2, sn); // quieter stretch recovers (Slice B P1-14 rolling window)
  assert.equal(c.maxBufferLength, 180, 'a sustained quieter stretch recovers toward 180 s');
  for (let sn = 22; sn <= 31; sn++) await loaded(t, 60, sn); // 4K
  assert.equal(c.maxBufferLength, 30, '60 Mbit/s: never under the old 30 s');
});

test('D2. the rest keep 30 s: a film still downloading (its edge rules), a phone, Safari, a device with under 4 GB, Firefox', async () => {
  const cases = [
    ['downloading', { downloading: true }],
    ['Android', { navigator: { vendor: 'Google Inc.', userAgent: 'Mozilla/5.0 (Linux; Android 14) Mobile Chrome' } }],
    ['Safari', { navigator: { vendor: 'Apple Computer, Inc.', userAgent: 'Mozilla/5.0 (Macintosh) Safari' } }],
    ['2 GB', { navigator: { vendor: 'Google Inc.', userAgent: 'Chrome test', deviceMemory: 2 } }],
    // Day 23 review (S5): Firefox has no deviceMemory and was never measured with 180 s ahead.
    ['Firefox', { navigator: { vendor: '', userAgent: 'Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0' } }],
  ];
  for (const [name, opts] of cases) {
    const t = await desk(opts);
    const c = t.client()?.config;
    if (!c) { assert.equal(name, 'Safari', `${name}: hls.js`); continue; } // Safari plays the playlist itself
    assert.equal(c.maxBufferLength, 30, name);
    assert.equal(c.maxMaxBufferLength, undefined, `${name}: hls.js's own`);
    await loaded(t, 1);
    assert.equal(c.maxBufferLength, 30, `${name}: not raised by the rate`);
  }
});

test('C4. a held link (no answer at all) while the film plays on: playOnLook\'s re-ask every 5 s aborts the try before, and each new try still leaves at once (before: the guard\'s wait reached 8 s, each re-ask cancelled it, and nothing left until the NAS dropped the session)', async () => {
  const t = harness.player({ info: { mode: 'remux' }, ignore: IGNORE });
  const sent = [];
  t.Hls.DefaultConfig.loader = class Held { // hls.js's own loader on a held link: the request goes out, nothing comes back
    constructor() { this.stats = { loading: {} }; }
    load(context) { sent.push(t.now()); }
    abort() {} destroy() {}
  };
  await t.open(); await t.answer();
  const Guarded = t.client().config.fLoader;
  const start = t.now();
  let loader = null;
  for (let i = 0; i < 12; i++) { // a minute of re-asks
    loader?.abort();
    loader = new Guarded({});
    loader.load({ url: '/api/media/hls/s0/seg00121.m4s' }, {}, { onSuccess() {}, onError() {}, onTimeout() {} });
    await t.advance(5000);
  }
  const at = sent.map((s) => (s - start) / 1000);
  assert.deepEqual(at, Array.from({ length: 12 }, (_, i) => i * 5), `every re-ask leaves at once (${at})`);
});

// U23-5: a session ask with no answer for 20 s says whose it is only when the page can tell.
// `healthz`: true (it answers), false (it fails: no route), or a status (it answers with that error).
const lateStart = async ({ online = true, healthz = true } = {}) => {
  const t = harness.player({ watchdog: true, mediaEvents: true, position: 0, limit: 7200,
    playlist: (url) => {
      if (!/healthz/.test(url) || healthz === true) return { ok: true, status: 200 };
      if (!healthz) throw new TypeError('Failed to fetch');
      return { ok: false, status: healthz };
    },
    context: { navigator: { vendor: 'Google Inc.', userAgent: 'Chrome test', onLine: online } } });
  await t.open();
  await t.advance(20_500, { answer: false });
  const first = t.note();
  await t.advance(25_000, { answer: false }); // asked again, and that one too goes unanswered
  return { t, first, second: t.note() };
};

test('E1. a start whose ask goes unanswered, the device offline: "You seem to be offline", never the NAS blamed (before: "Your NAS didn\'t answer within 20 s")', async () => {
  const { first, second } = await lateStart({ online: false });
  assert.equal(first, 'You seem to be offline. Asking again…');
  assert.doesNotMatch(second, /NAS didn/);
});

test('E2. the NAS\'s /healthz fails too (asked 2 s before the limit): "Can\'t reach your NAS right now" (before: "Your NAS didn\'t answer within 20 s")', async () => {
  const { first, second } = await lateStart({ healthz: false });
  assert.equal(first, 'Can’t reach your library right now. Asking again…');
  assert.equal(second, 'Can’t reach your library right now. Asking again…');
});

// Day 23 review (N2): askLateWords reads the probe's answer as whose() does (before: only a failed one counted).
test('E3. online, /healthz answering: the link and the NAS\'s web side are fine, so the wait is the NAS\'s work, at either late ask', async () => {
  const { first, second } = await lateStart();
  for (const words of [first, second]) assert.equal(words, 'Your library is slow to answer. Still loading…');
});

test('E5. a session ask that fails at once leaves no /healthz probe due at 18 s (before: askProbe ran for a settled ask)', async () => {
  const t = harness.player({ position: 0, limit: 7200, session: () => new TypeError('Failed to fetch'),
    context: { navigator: { vendor: 'Google Inc.', userAgent: 'Chrome test', onLine: true } } });
  await t.open();
  assert.ok(t.timers.some((x) => x.fn?.name === 'askProbe'), 'asked: its probe is due');
  await t.answer();
  await t.advance(10);
  assert.ok(!t.timers.some((x) => x.fn?.name === 'askProbe'), t.timers.map((x) => x.fn?.name).join(' '));
});

test('E4. /healthz answers with an error (the proxy\'s 502 while the app is down): the NAS isn\'t answering (before: "No answer for 20 s…")', async () => {
  const { first, second } = await lateStart({ healthz: 502 });
  for (const words of [first, second]) assert.equal(words, 'Your library isn\'t answering right now. Waiting for it…');
});
