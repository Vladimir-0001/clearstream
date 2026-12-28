'use strict';
// 12-28 (docs/STREAMING.md "12-28: a frozen page's player lets go"): the NAS counts a bare playlist read as watching
// only 4 minutes past a session's last sign of life, so the page marks its own paused 30 s probe as one
// (X-Clearstream-Keep: 1): a real pause keeps its session, a frozen page's Apple player does not.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/idle_keep_web.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

test('a paused page\'s 30 s probe marks its playlist read as the page\'s own', async () => {
  const t = harness.player({ info: { mode: 'transcode', duration: 700 }, intervals: (fn) => fn.toString().includes('probeSession') });
  await t.open(); await t.answer(); await t.plays(20);
  const asked = [];
  const base = t.ctx.fetch;
  t.ctx.fetch = (url, opts = {}) => { asked.push({ url, opts }); return base(url, opts); };
  t.video().paused = true;
  await t.advance(31_000);
  const probes = asked.filter((a) => a.url === '/api/media/hls/s0/index.m3u8');
  assert.equal(probes.length, 1, 'one probe in 30 s');
  assert.equal(probes[0].opts.headers?.['X-Clearstream-Keep'], '1');
  assert.equal(probes[0].opts.credentials, 'same-origin');
  await t.advance(9 * 60_000);
  assert.ok(asked.filter((a) => a.url === '/api/media/hls/s0/index.m3u8').length >= 18, 'a 10-minute pause keeps asking');
  assert.equal(t.requests.length, 1, 'no new session');
});
