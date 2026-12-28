'use strict';
// Bugfinder #270 (docs/STREAMING.md "#270: a warm answer's clock"): the player measures the NAS's clock against the
// device's from the saved-point answer's server_time. A title page or the next-up card warms that answer early
// (warmPlayback) and Play may use it up to 60 s later (takeWarmStart), so the offset fell short by the answer's age
// and every save of that play was stamped that much in the past. The offset now counts from when the answer arrived.
// Runs app.js's real warmPlayback, takeWarmStart and openPlayer (tests/player_harness.js) on the virtual clock.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/b270_warm_clock.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const harness = require('./player_harness.js');

const SOURCE = fs.readFileSync('app/static/app.js', 'utf8');
const between = (from, to) => {
  const at = SOURCE.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  const end = SOURCE.indexOf(to, at);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return SOURCE.slice(at, end);
};

test('a warm answer 45 s old: the saves carry the NAS time, within 1 s', async () => {
  const SKEW = 10_000; // the NAS's clock runs 10 s ahead of this device's
  const t = harness.player({ info: { mode: 'transcode' } });
  const saves = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && url === '/api/playback/1') saves.push({ ...opts.json, nas: (t.now() + SKEW) / 1000 });
    if (url === '/api/playback/1' && !opts.method) {
      return Promise.resolve({ position: 0, duration: 5657.12, updated_at: 0, server_time: (t.now() + SKEW) / 1000 });
    }
    return api(url, opts);
  };
  // The real warm-up and its hand-over to Play, in the player's own context.
  Object.assign(t.ctx, { sessionGeneration: 0, hevcParam: () => '', preloadPlayerEngine() {} });
  t.ctx.state.resumeSeq = 0;
  vm.runInContext(between('const warmedPlayback = new Map();', '// Day 6 (docs/IOS-PLAYBACK.md'), t.ctx);
  t.ctx.warmPlayback({ id: 1 });
  await t.flush();
  await t.advance(45_000); // the next-up card warmed it; the episode starts 45 s later
  await t.open();
  await t.answer();
  await t.plays(0);
  const v = t.video();
  v.currentTime = 120; v.emit('timeupdate');
  await t.advance(2000);
  v.paused = true; v.emit('pause');
  await t.flush();
  assert.ok(saves.length >= 1, 'the player saved its point');
  for (const s of saves) {
    assert.ok(Math.abs(s.observed_at - s.nas) < 1, `a save stamped ${(s.observed_at - s.nas).toFixed(1)} s off the NAS's time`);
  }
});
