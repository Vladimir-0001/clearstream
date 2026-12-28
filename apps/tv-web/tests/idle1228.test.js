// 12-28 (docs/STREAMING.md "12-28: a frozen page's player lets go"): the NAS counts a bare playlist read as watching
// only 4 minutes past a session's last sign of life, and a paused TV's player only reads its playlist. So a paused TV
// in sight asks /stats (no playing=1) every KEEP_BEATS beat: a real pause keeps its session; hidden, it asks nothing.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const CS = require("../www/js/core.js");
const { tv, film } = require("./tv_harness.js");

const BEAT = 10000;
const keeps = (t, session) => t.asked(new RegExp(`^/api/media/hls/${session}/stats$`));
const beats = (t, session) => t.asked(new RegExp(`^/api/media/hls/${session}/stats\\?playing=1$`));

async function paused(options = {}) {
  const t = await tv({ library: [film(1)], ...options });
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(30);
  t.video().pause();
  await t.flush();
  return t;
}

test("CS.sessionBeat: paused and kept, /stats without playing=1 every KEEP_BEATS beat, its answer left alone", async () => {
  const asked = [];
  let playing = false, kept = true, gone = 0;
  const beat = CS.sessionBeat({
    session: () => "e1", playing: () => playing, kept: () => kept, onGone: () => { gone++; },
    fetch: (url) => { asked.push(url); return Promise.resolve({ status: 404, headers: new Map() }); },
  });
  for (let i = 0; i < 7; i++) assert.equal(await beat(), false);
  assert.deepEqual(asked, Array(3).fill("/api/media/hls/e1/stats"), "beats 1, 4 and 7");
  assert.equal(gone, 0, "a paused keep's 404 decides nothing (the play path does)");
  kept = false;
  for (let i = 0; i < 6; i++) await beat();
  assert.equal(asked.length, 3, "not kept: nothing asked");
  playing = true;
  await beat();
  assert.equal(asked.at(-1), "/api/media/hls/e1/stats?playing=1");
  playing = false; kept = true;
  await beat();
  assert.equal(asked.at(-1), "/api/media/hls/e1/stats", "after play, the first paused beat asks at once");
  assert.equal(CS.KEEP_BEATS * CS.BEAT_MS, 30000);
});

test("CS.sessionBeat with no kept(): paused asks nothing, as before", async () => {
  const asked = [];
  const beat = CS.sessionBeat({ session: () => "e1", playing: () => false, fetch: (url) => { asked.push(url); return Promise.resolve({ status: 200 }); } });
  for (let i = 0; i < 4; i++) await beat();
  assert.equal(asked.length, 0);
});

test("a paused TV in sight on an event session says it's still there every 30 s; hidden, nothing", async () => {
  const t = await paused();
  const before = beats(t, "s0").length;
  await t.advance(9 * BEAT);
  assert.equal(keeps(t, "s0").length, 3, "every 30 s");
  assert.equal(beats(t, "s0").length, before, "never as playing");
  t.document.hidden = true;
  await t.advance(9 * BEAT);
  assert.equal(keeps(t, "s0").length, 3, "out of sight: nothing (a frozen app lets go)");
  assert.equal(t.sessions.length, 1);
});

test("a paused TV on a native-VOD session asks nothing: that session parks and revives instead", async () => {
  const t = await paused({ session: (r, i) => ({ session: `v${i}`, playlist: `/api/media/hls/v${i}/index.m3u8`,
    start: +/start=([\d.]+)/.exec(r.query)[1], timeline: "vod" }) });
  await t.advance(9 * BEAT);
  assert.equal(keeps(t, "v0").length, 0);
});
