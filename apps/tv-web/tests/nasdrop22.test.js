// Day 22 P0, play through a NAS drop (clearstream-nas/docs/STREAMING.md "Day 22: P0 — play through a NAS drop").
// 1. hls.js gives up with 2 min buffered: the film plays on with no words or spinner, hls.js is asked again quietly,
//    and a fragment that lands ends the outage in the same session (before: "Reconnecting…" and a new session at once).
// 2. The NAS stays away: it reconnects once the buffer runs out, where the film got to.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film } = require("./tv_harness.js");

async function playing() {
  const t = await tv({ library: [film(1)] });
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(40);
  const v = t.video();
  v.ranges = [[0, 160]];
  const c = t.client();
  c.starts = 0;
  c.startLoad = () => { c.starts++; };
  t.client().raise({ fatal: true, type: t.Hls.ErrorTypes.NETWORK_ERROR, details: "levelLoadError" });
  await t.flush();
  return t;
}
// The film plays `s` seconds from its buffer (no new session answered: the NAS answers nothing).
async function play(t, s) {
  const v = t.video();
  for (let i = 0; i < s * 4; i++) {
    if (!v.paused && v.currentTime + 0.25 <= v.ranges[0][1]) v.currentTime += 0.25;
    await t.advance(250, { answer: false });
  }
}

test("hls.js gives up with 2 min buffered: it plays on, asks again quietly, and goes on in the same session", async () => {
  const t = await playing();
  await play(t, 30);
  assert.equal(t.note(), "", "no words over the picture");
  assert.equal(t.spinner(), false);
  assert.equal(t.video().paused, false);
  assert.equal(t.sessions.length, 1, "no new session");
  assert.ok(t.client().starts >= 2, `hls.js asked again (${t.client().starts})`);
  t.video().ranges = [[0, 260]];
  t.client().fire(t.Hls.Events.FRAG_LOADED, { frag: { start: 160, duration: 6, sn: 27, stats: {} } });
  await play(t, 120);
  assert.equal(t.sessions.length, 1, "the same session");
  assert.ok(t.video().currentTime > 180, `played past the old end (${t.video().currentTime})`);
});

test("the NAS stays away: it reconnects once the buffer runs out, where the film got to", async () => {
  const t = await playing();
  await play(t, 110);
  assert.equal(t.sessions.length, 1);
  await play(t, 15);
  assert.equal(t.note(), "Reconnecting…");
  await t.advance(2000, { answer: false });
  assert.equal(t.sessions.length, 2);
  assert.match(t.sessions[1].query, /^start=1[56]\d\./, t.sessions[1].query);
});
