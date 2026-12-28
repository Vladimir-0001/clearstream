'use strict';
// The offline park (docs/STREAMING.md "Offline park (2026-12-28)"). hls.js 1.6.13 parks a fragment that failed with no
// answer (HTTP 0) while navigator.onLine is false: retryDate = Infinity, "Waiting for connection (offline)", asked
// again only on a tick where the browser says online. Promises p1 (webkit, d66224383): this PC's NetworkManager said
// "local only", so WebKit said offline from start to end; after a 25 s cut ended /healthz answered 200 three times, no
// fragment was asked for, and the picture stopped when the buffer ran out. The player's /healthz probe decides now.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/p1_offline_park.cjs
// O1  onLine false from the start: parked through a cut, loading again within ~2 s of the NAS answering, at the playhead
// O2  onLine flipping false at the cut (late): the same
// O3  the browser saying online: hls.js resumes itself, the probe adds nothing
// O4  a fragment landing (hls.js going on) ends the watch: no extra load
// O5  a new load ends the watch: the parked client is never started again
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const LEVEL = 'hlsLevelLoaded';
const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const IGNORE = ['audioCheck', 'slowStart', 'hideResumed', 'deferredFallback', 'hideChrome'];

// A film at 1:40 with 40 s buffered (tests/d23_nasdrop_chrome.cjs's world), a link that can be cut: while cut every
// request fails as a reset link does (TypeError), /healthz too.
async function world({ offline = false } = {}) {
  const info = { mode: 'remux', duration: 3000, audio: [{ codec: 'aac', channels: 2, language: 'eng' }] };
  const t = harness.player({ watchdog: true, mediaEvents: true, position: 100, limit: 7200, ignore: IGNORE,
    intervals: (fn) => !/audioWatch/.test(fn.toString()), info });
  t.Hls.Events.LEVEL_LOADED = LEVEL;
  t.Hls.DefaultConfig.fragLoadPolicy = { default: harness.HLS_FRAG_POLICY };
  if (offline) t.ctx.navigator.onLine = false;
  const w = { t, cut: false, probes: [] };
  await t.open(); await t.answer();
  const fetch = t.ctx.fetch;
  t.ctx.fetch = (url, opts) => {
    if (/\/healthz/.test(url)) {
      w.probes.push({ at: t.now(), cut: w.cut });
      return w.cut ? Promise.reject(new TypeError('Failed to fetch')) : Promise.resolve({ ok: true, status: 200, headers: { get: () => null } });
    }
    return w.cut ? Promise.reject(new TypeError('Failed to fetch')) : fetch(url, opts);
  };
  const v = w.v = t.video();
  v.readyState = 4;
  v.seekable = v.buffered = range(0, 40);
  t.client().fire(LEVEL, { details: { live: true, edge: 40 } });
  await t.plays(0);
  w.seconds = async (n) => {
    for (let i = 0; i < n * 4; i++) {
      if (!v.paused && v.currentTime + 0.25 <= v.buffered.end(0)) { v.currentTime += 0.25; v.emit('timeupdate'); }
      await t.advance(250);
    }
  };
  w.starts = () => t.client().loads.starts;
  // hls.js's park: the fragment's error with no answer while offline, non-fatal, and no retry after it.
  w.park = () => t.client().raise({ type: t.Hls.ErrorTypes.NETWORK_ERROR, details: 'fragLoadError', fatal: false,
    frag: { sn: 7, start: 40, duration: 6 }, response: { code: 0, text: '' }, reason: t.ctx.navigator.onLine === false ? 'offline' : undefined,
    error: new Error('fragLoadError') });
  return w;
}

for (const offline of [true, false]) test(`O${offline ? 1 : 2}. onLine false ${offline ? 'from the start' : 'from the cut on'}: parked through a 25 s cut, loading again within ~2 s of the NAS answering, at the playhead`, async () => {
  const w = await world({ offline });
  const { t, v } = w;
  await w.seconds(2);
  w.cut = true;
  t.ctx.navigator.onLine = false;
  const before = w.starts();
  w.park();
  await w.seconds(25);
  assert.equal(w.starts(), before, 'nothing loads while the NAS doesn\'t answer');
  w.cut = false; // the link is back; the browser still says offline
  const back = t.now();
  await w.seconds(3);
  assert.equal(w.starts(), before + 1, `loading again once /healthz answered (${w.starts() - before} starts)`);
  const at = t.client().loads.startAt.at(-1);
  assert.ok(at > 25 && at <= v.currentTime, `from the playhead as it was then (${at}; now ${v.currentTime})`);
  assert.ok(w.probes.find((p) => !p.cut && p.at >= back).at - back <= 2250, 'asked within ~2 s of the link coming back');
  await w.seconds(6);
  assert.equal(w.starts(), before + 1, 'once: the watch ended');
  assert.ok(w.probes.some((p) => p.cut), 'the NAS was asked during the cut');
  assert.equal(t.ctx.navigator.onLine, false, 'the browser said offline all through');
});

test('O3. the browser saying online: hls.js asks again itself; the probe starts nothing', async () => {
  const w = await world();
  const { t } = w;
  await w.seconds(2);
  w.cut = true;
  const before = w.starts();
  w.park(); // an online fragment error (hls.js retries it itself)
  await w.seconds(10);
  w.cut = false;
  await w.seconds(6);
  assert.equal(w.starts(), before, 'no extra startLoad');
});

test('O4. a fragment landing ends the watch: hls.js went on, so no extra load', async () => {
  const w = await world({ offline: true });
  const { t } = w;
  await w.seconds(2);
  w.cut = true;
  const before = w.starts();
  w.park();
  await w.seconds(4);
  t.client().fire(t.Hls.Events.FRAG_LOADED, { frag: { sn: 7, start: 40, duration: 6, stats: { loaded: 1000, loading: { start: 0, end: 100 } } } });
  w.cut = false;
  await w.seconds(6);
  assert.equal(w.starts(), before, 'no extra startLoad');
});

test('O5. a new load ends the watch: the parked client is never started again', async () => {
  const w = await world({ offline: true });
  const { t } = w;
  await w.seconds(2);
  w.cut = true;
  const old = t.client();
  w.park();
  await w.seconds(4);
  const before = old.loads.starts;
  w.cut = false;
  // The NAS pruned a part behind the player (410): a new session at once (the ERROR handler's first rule).
  old.raise({ type: t.Hls.ErrorTypes.NETWORK_ERROR, details: 'fragLoadError', fatal: false, frag: { sn: 8, start: 46, duration: 6 }, response: { code: 410 } });
  await t.answer(); await t.answer(); // its info, then its session
  assert.notEqual(t.client(), old, 'a new client');
  await w.seconds(6);
  assert.equal(old.loads.starts, before, 'the old one was not started by the watch');
});
