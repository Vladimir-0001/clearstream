'use strict';
// 12-28, q4c (#1180 r1, the desk's repro; docs/IOS-PLAYBACK.md "12-28: a jump while the line is gone"). While the line
// is known gone the watchdog steps holes up to LOST_HOLE_S (12 s). On hls.js the line can come back through its own
// play-on (a fragment lands, no new session ask and no probe); "known gone" must end there, or a later normal seek
// with the line up steps an 8 s hole too (and askInTime and the late-ask words act as if the line were still gone).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/q4c_sticky.cjs
// S1  no outage: line up, a seek to 1:00 with 1:08–1:30 held waits for its film at 1:00
// S2  the line lost (fatal networkError), back through a fragment landing; the same seek still waits at 1:00
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');
const ranges = (list) => ({ length: list.length, start: (i) => list[i][0], end: (i) => list[i][1] });
async function film(outage) {
  let cut = false;
  const t = harness.player({ watchdog: true, mediaEvents: true, recordClasses: true, position: 600, limit: 7200, info: { mode: 'transcode' },
    session: (r, i) => (cut ? Object.assign(new TypeError('Failed to fetch'), { status: 0 })
      : { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: t.start(r), timeline: 'event' }) });
  await t.open(); await t.answer();
  const fetch = t.ctx.fetch;
  t.ctx.fetch = (url, opts) => (cut ? Promise.reject(new TypeError('Failed to fetch')) : fetch(url, opts));
  const v = t.video();
  Object.assign(v, { videoWidth: 1280, videoHeight: 720, readyState: 4, seeking: false, buffered: ranges([[0, 30]]), seekable: ranges([[0, 300]]) });
  await t.fragLoaded(0, 6);
  await t.plays(25);
  v.loads = 0; const load = v.load.bind(v); v.load = () => { v.loads++; load(); };
  if (outage) {
    cut = true; t.ctx.navigator.onLine = false;
    t.client().raise({ type: 'networkError', details: 'fragLoadError', fatal: true });
    await t.flush();
    for (let i = 0; i < 4; i++) { v.currentTime += 0.25; v.emit('timeupdate'); await t.advance(250, { answer: false }); }
    cut = false; t.ctx.navigator.onLine = true; // the line is back
    for (let i = 0; i < 12; i++) { v.currentTime += 0.25; v.emit('timeupdate'); await t.advance(250, { answer: false }); }
    await t.fragLoaded(30, 6); v.buffered = ranges([[0, 36]]);
    for (let i = 0; i < 8; i++) { v.currentTime += 0.25; v.emit('timeupdate'); await t.advance(250, { answer: false }); }
  }
  const asks = t.requests.filter((r) => /\/hls\?/.test(r.path)).length;
  // Line up: the viewer seeks to 60 s; hls.js holds 68–90 (8 s hole), nothing arrives yet.
  v.currentTime = 60; v.seeking = true; v.emit('seeking'); v.seeking = false; v.emit('seeked');
  v.buffered = ranges([[0, 36], [68, 90]]); v.readyState = 2; v.emit('waiting');
  for (let i = 0; i < 16; i++) { await t.advance(250, { answer: false }); }
  return { t, v, asks, loads: v.loads, starts: t.client().loads.starts };
}
for (const [name, outage] of [['S1 no outage', false], ['S2 the line lost, then back through a fragment', true]]) test(`${name}: line up, a seek to 1:00 with 1:08 held waits`, async () => {
  const { v, asks, loads, starts, t } = await film(outage);
  if (process.env.Q4C_LOG) console.log('RESULT', outage, 'at', v.currentTime.toFixed(2), 'hlsAsks', asks, 'loads', loads, 'startLoads', starts, 'note', JSON.stringify(t.note()));
  assert.ok(v.currentTime < 61, `the seek waits for its film (at ${v.currentTime.toFixed(2)})`);
});
