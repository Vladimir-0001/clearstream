'use strict';
// Day 22 P0, play through a NAS drop (docs/STREAMING.md "Day 22: P0 — play through a NAS drop"). The owner: "I think
// the player pauses when the NAS disconnects but the player basically has the rest in cache." The real openPlayer in
// the shared harness on the virtual clock, in a world where the NAS answers nothing (no session, no playback-info, no
// fetch) while two minutes of film are buffered.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d22_p0_nasdrop.cjs
// N1  Apple's own player (the iPhone app): its network error with 2 min buffered plays on, no spinner, no words, no new
//     session until the buffer runs out (before: "Reconnecting…" and a new session 1 s after the error, buffer gone)
// N2  hls.js gave up with 2 min buffered and the NAS came back 50 s later: the same session goes on under the playing
//     film, no stop, no new session (before: hls.js was never asked again: a stop and a new session at the buffer's end)
// N3  the same, still downloading: the same session goes on too
// N4  a hold at the end of the buffer while playback-info has gone unanswered for 25 s says the NAS can't be reached,
//     not that it waits for the download (before: "Waiting for more of the film to download…")
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const LEVEL = 'hlsLevelLoaded';
const APPLE = { vendor: 'Apple Computer, Inc.', userAgent: 'Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 clearstream-app' };
const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const IGNORE = ['audioCheck', 'slowStart', 'hideResumed', 'deferredFallback', 'hideChrome'];
const down = () => Promise.reject(Object.assign(new TypeError('Failed to fetch'), { status: 0 }));
const HLS_DEFAULT = { maxTimeToFirstByteMs: 10000, maxLoadTimeMs: 120000, timeoutRetry: { maxNumRetry: 4, retryDelayMs: 0, maxRetryDelayMs: 0 },
  errorRetry: { maxNumRetry: 6, retryDelayMs: 1000, maxRetryDelayMs: 8000 } };
const stage = (t) => t.classesOf(t.elements.filter((e) => t.classesOf(e).includes('player-stage')).find((e) => t.classesOf(e).includes('is-active')));

// A film at 1:40 with `ahead` seconds buffered. `w.off`: the NAS answers nothing. `w.second()` plays a second.
async function world({ apple = false, downloading = false, ahead = 120, live = true, policy = false } = {}) {
  const info = { mode: 'remux', duration: 3000, audio: [{ codec: 'aac', channels: 2, language: 'eng' }] };
  if (downloading) info.downloading = { fraction: 0.5, playable_seconds: 1500, speed: 900000, arriving: true };
  const t = harness.player({ watchdog: true, mediaEvents: true, recordClasses: true, position: 100, limit: 7200, ignore: IGNORE,
    intervals: (fn) => !/audioWatch/.test(fn.toString()), info, ...(apple ? { context: { navigator: APPLE } } : {}) });
  t.Hls.Events.LEVEL_LOADED = LEVEL;
  if (policy) t.Hls.DefaultConfig.fragLoadPolicy = { default: HLS_DEFAULT }; // hls.js 1.6.13's own, as the real one has it
  const w = { t, off: false, seen: new Set(), notes: new Set() };
  const api = t.ctx.api;
  let opened = false;
  t.ctx.api = (url, opts = {}) => (opened && url.split('?')[0].endsWith('/playback-info') ? (w.off ? down() : Promise.resolve({ ...t.info })) : api(url, opts));
  await t.open(); await t.answer();
  opened = true;
  const fetch = t.ctx.fetch;
  t.ctx.fetch = (url, opts) => (w.off ? down() : fetch(url, opts));
  const v = w.v = t.video();
  v.readyState = 4;
  v.seekable = v.buffered = range(0, ahead);
  t.client()?.fire(LEVEL, { details: { live, edge: ahead } });
  await t.plays(0);
  w.second = async () => {
    for (let k = 0; k < 4; k++) {
      if (!v.paused && v.currentTime + 0.25 <= v.buffered.end(0)) { v.currentTime += 0.25; v.emit('timeupdate'); }
      await t.advance(250, { answer: !w.off });
      for (const c of stage(t)) w.seen.add(c);
      if (t.note()) w.notes.add(t.note());
    }
  };
  w.seconds = async (n) => { for (let i = 0; i < n; i++) await w.second(); };
  w.fatal = () => t.client().raise({ type: t.Hls.ErrorTypes.NETWORK_ERROR, details: 'levelLoadError', fatal: true, response: { code: 0 } });
  return w;
}
const playing = (w, why) => {
  assert.equal(w.v.paused, false, `${why}: still playing`);
  assert.ok(!w.seen.has('is-loading') && !w.seen.has('is-paused'), `${why}: no spinner, no pause (${[...w.seen]})`);
  assert.deepEqual([...w.notes].filter((n) => !/^Still downloading/.test(n)), [], `${why}: no words over the picture`);
};

test('N1. Apple\'s own player: a network error with 2 min buffered plays on with no spinner or words, and reconnects only when the buffer runs out (before: a new session 1 s after the error)', async () => {
  const w = await world({ apple: true });
  const { t, v } = w;
  assert.equal(t.client(), undefined, 'Apple\'s own player (no hls.js)');
  await w.seconds(10);
  w.off = true;
  await w.seconds(20);
  v.error = { code: 2 }; // MEDIA_ERR_NETWORK: its playlist asks failed
  v.emit('error');
  await w.seconds(80);
  playing(w, '80 s after the error, 30 s left');
  assert.equal(t.requests.length, 1, 'no new session while it holds film');
  assert.ok(v.currentTime > 105, `it played on (${v.currentTime})`);
  await w.seconds(15);
  assert.equal(t.requests.length, 2, 'a new session once the buffer ran out');
  assert.ok(Math.abs(t.start(t.requests[1]) - 220) < 2, `from where it got to (${t.start(t.requests[1])})`);
});

for (const downloading of [false, true]) {
  test(`N${downloading ? 3 : 2}. hls.js gave up with 2 min buffered${downloading ? ' (still downloading)' : ''}, the NAS back 50 s later: the same session goes on under the playing film, no stop (before: never asked again, a stop and a new session at the buffer's end)`, async () => {
    const w = await world({ downloading });
    const { t, v } = w;
    await w.seconds(10);
    w.off = true;
    await w.seconds(20);
    w.fatal();
    const starts = t.client().loads.starts;
    await w.seconds(30);
    playing(w, 'during the outage');
    w.off = false;
    await w.seconds(20);
    assert.ok(t.client().loads.starts > starts, 'hls.js asked the same session again');
    v.seekable = v.buffered = range(0, 240); // what it then loads
    t.client().fire(t.Hls.Events.FRAG_LOADED, { frag: { start: 120, duration: 6, sn: 20, stats: { loaded: 1000, loading: { start: 0, first: 1, end: 100 } } } });
    await w.seconds(100);
    playing(w, 'through the outage and past the old buffer\'s end');
    assert.ok(v.currentTime > 170, `played past the old end (${v.currentTime})`);
    assert.equal(t.requests.length, 1, 'the same session');
  });
}

test('N5. a fragment with no answer while 30 s are buffered: once the NAS answers again, hls.js asks at once, not at its next backed-off try (production, Chrome: the film stopped 9 s with the NAS back 7 s before its buffer ran out)', async () => {
  const w = await world({ ahead: 40, policy: true });
  const { t } = w;
  await w.seconds(5);
  const errors = [];
  t.client().on(t.Hls.Events.ERROR, (_e, data) => errors.push({ at: t.now(), fatal: data.fatal }));
  t.fragment({ start: 40, duration: 6, status: 503 }); // every try fails: hls.js's own retries, on its policy
  await w.seconds(34);
  const gaps = errors.slice(1).map((e, i) => e.at - errors[i].at);
  assert.ok(Math.max(...gaps) <= 2100, `tries at most 2 s apart (${gaps})`);
  assert.ok(errors.at(-1).fatal && errors.at(-1).at - errors[0].at >= 25000, `about as long in all (${errors.at(-1).at - errors[0].at} ms)`);
  playing(w, 'meanwhile');
});

test('N4. a hold at the end of the buffer while the NAS has answered nothing for 25 s says it can\'t be reached, not that it waits for the download (before: "Waiting for more of the film to download…")', async () => {
  const w = await world({ downloading: true, ahead: 40 });
  await w.seconds(5);
  w.off = true;
  await w.seconds(40);
  assert.ok(stage(w.t).includes('is-loading'), `held at the end of what it has (${stage(w.t)})`);
  assert.equal(w.t.note(), 'Nothing from your library for a while · waiting for it');
  assert.ok(![...w.notes].some((n) => /download/i.test(n) && !/^Still downloading/.test(n)), JSON.stringify([...w.notes]));
});
