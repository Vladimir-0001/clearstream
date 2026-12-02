'use strict';
// Day 24 P0 (docs/STREAMING.md "Day 24 P0: play after a long pause"). The real openPlayer in the shared harness.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d24_pause.cjs
// The owner: "when I pause for like longer than 20/32 even when I have it cached when I pressed [play] it does not play
// immediately". The sandbox (a 4-minute 1080p copy, desktop Chrome): the player held the rest of the film (the desk's
// 180 s), so hls.js asked nothing while it played, and the NAS's event-HLS reaper (app/transcode.py HLS_IDLE_SECONDS,
// 75 s) ended the session under it. The next pause's 30 s probe got the 404 and rebuilt the stream ("Reconnecting…",
// the buffer gone), so Play waited for a refill. Now the probe also runs while hls.js is quiet, playing or paused.
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const IDLE_MS = 75_000; // app/transcode.py HLS_IDLE_SECONDS
const OK = { ok: true, status: 200 }, GONE = { ok: false, status: 404 };

// A NAS whose event sessions end after IDLE_MS without a request, as transcode._reap_hls does. `timeline`: the session's.
function quietFilm({ timeline = 'event' } = {}) {
  let t = null, last = null;
  const nas = { gone: new Set(), asks: [] };
  const touch = (id) => {
    const now = t.ctx.Date.now();
    if (timeline === 'event' && last && now - (last[id] ?? now) > IDLE_MS) nas.gone.add(id);
    (last ??= {})[id] = now;
    return !nas.gone.has(id);
  };
  t = harness.player({
    position: 600, info: { mode: 'remux', duration: 5400 },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: +/start=([\d.]+)/.exec(r.path)[1], timeline }),
    intervals: (fn) => fn.toString().includes('probeSession'),
    playlist: (url) => {
      const id = /\/api\/media\/hls\/([^/?]+)\//.exec(url)?.[1];
      nas.asks.push({ at: t.ctx.Date.now(), url });
      return id && !touch(id) ? GONE : OK;
    },
  });
  t.nas = nas;
  t.touch = touch;
  return t;
}

// The film plays `seconds` from its buffer with hls.js asking nothing (the rest is in), from `from` on this load's clock.
async function playsQuietly(t, seconds, from = 0) {
  for (let s = 1; s <= seconds; s++) await t.keepsPlaying(from + s).then(() => t.advance(1000));
}

async function quietThenPause(t, { played = 120, paused = 40 } = {}) {
  await t.open(); await t.answer(); await t.plays(0);
  t.touch('s0'); // the session's first fragment
  await t.fragLoaded(0, 6);
  await playsQuietly(t, played);
  const v = t.video();
  v.paused = true;
  v.emit('pause');
  await t.flush();
  await t.advance(paused * 1000);
  return v;
}

test('P0. a film playing from its buffer with hls.js quiet keeps its event session: no 404 from the reaper', async () => {
  const t = quietFilm();
  await quietThenPause(t);
  assert.deepEqual([...t.nas.gone], [], 'the session lived (before: ended at 75 s of silence while it played)');
  const playing = t.nas.asks.filter((a) => a.at <= t.nas.asks[0]?.at + 120_000);
  assert.ok(playing.length >= 3, `probed while it played, at most 30 s apart (before: none): ${playing.length}`);
  const gaps = t.nas.asks.map((a, i, all) => (i ? a.at - all[i - 1].at : 0));
  assert.ok(Math.max(...gaps) < IDLE_MS, `no gap reaches the reaper's 75 s: ${Math.max(...gaps)} ms`);
});

test('P0. Play after a long pause plays at once from the buffer: no reload, no "Reconnecting…", within 0.5 s', async () => {
  for (const paused of [20, 30, 45, 60, 120, 300]) {
    const t = quietFilm();
    const v = await quietThenPause(t, { paused });
    assert.equal(t.requests.length, 1, `paused ${paused} s: the same session (before: a new one, the buffer thrown away)`);
    assert.doesNotMatch(t.note(), /Reconnecting|connection/i, `paused ${paused} s: no words over a paused film`);
    v.paused = false;
    v.emit('play');
    await t.advance(500);
    await t.keepsPlaying(121.5);
    assert.equal(v.paused, false, `paused ${paused} s: playing 0.5 s after Play`);
    assert.equal(v.currentTime, 121.5, `paused ${paused} s: from where it was paused, nothing reloaded`);
    assert.equal(t.requests.length, 1, `paused ${paused} s: still no new session after Play`);
  }
});

// Day 25, player (the day-24 review's missing test, #124): the probe that now runs while hls.js is quiet also hears a
// session that ended under the playing film (a NAS restart, a deploy). Its 404 goes to recover(): "Reconnecting…" and a
// new session from where the film plays, once, with no second ask of the gone one. Before #124 nothing asked while it
// played, so hls.js met the 404 only at the end of its buffer.
test('day 25: the quiet probe\'s 404 while the film plays goes to recover(): a new session where it plays, said once', async () => {
  const t = quietFilm();
  await t.open(); await t.answer(); await t.plays(0);
  await t.fragLoaded(0, 6);
  t.nas.gone.add('s0'); // the NAS restarted: the session is gone while hls.js holds the rest
  let heard = null;
  for (let s = 1; s <= 40 && t.requests.length === 1; s++) {
    await t.keepsPlaying(s);
    await t.advance(1000);
    heard ??= /Reconnecting…/.test(t.note()) ? s : null;
  }
  assert.ok(heard !== null && heard <= 31, `"Reconnecting…" by the first quiet probe (30 s): ${heard}`);
  assert.equal(t.requests.length, 2, 'a new session (before #124: none while it played)');
  const at = t.start(t.requests[1]);
  assert.ok(at >= 600 + 29 && at <= 600 + 32, `from where the film plays (600 s + its 30 s), not back at the open: ${at}`);
  const goneAsks = t.nas.asks.filter((a) => a.url.includes('/s0/'));
  assert.equal(goneAsks.length, 2, `the open's ask and the one probe: the gone session is asked no more (${goneAsks.length})`);
});

test('P0 guards: a playing film whose hls.js keeps asking, and a native-VOD session, get no extra probes', async () => {
  const busy = quietFilm();
  await busy.open(); await busy.answer(); await busy.plays(0);
  const opened = busy.nas.asks.length; // the open's own playlist fetch, handed to hls.js
  for (let s = 0; s < 120; s += 6) {
    await busy.fragLoaded(s, 6);
    await busy.keepsPlaying(s + 6);
    await busy.advance(6000);
  }
  assert.deepEqual(busy.nas.asks.slice(opened).map((a) => a.url), [], 'hls.js asks for itself: nothing more while it plays');
  const vod = quietFilm({ timeline: 'vod' });
  await vod.open(); await vod.answer(); await vod.plays(0);
  const vodOpened = vod.nas.asks.length;
  await vod.fragLoaded(0, 6);
  await playsQuietly(vod, 120);
  assert.deepEqual(vod.nas.asks.slice(vodOpened).map((a) => a.url), [], 'native VOD parks and revives on its next ask (vod.py): no probe while it plays');
});
