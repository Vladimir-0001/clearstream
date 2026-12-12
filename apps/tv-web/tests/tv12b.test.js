// Day 12, apps team (clearstream-nas/docs/PLAY-NOW.md "Day 12: apps and the start limit"): the NAS now starts at most
// 20 event-HLS sessions per sign-in in 10 s (docs/STREAMING.md "Day 12 follow-up: server" item 4); the 21st `/hls`
// ask gets 429 with Retry-After and starts or stops nothing. The TV showed the server's sentence and stopped: a 429
// was a stopped film. Now it waits Retry-After (1..10 s), says so, and loads the newest spot asked meanwhile; and seeks
// that start a session are spaced so even presses just slower than the accumulator's quiet stay far under the limit.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const SLOW = "Your library asked this screen to slow down. Going on in a moment…";
const startOf = (r) => +/start=([\d.]+)/.exec(r.query)[1];
const limited = (after) => Object.assign(new Error("This screen started the film 20 times in a few seconds. Try again in " + after + " seconds."),
  { status: 429, headers: after == null ? {} : { "retry-after": String(after) } });
const ok = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: startOf(r), timeline: "event" });
// The answers by ask index: an entry of `plan` (a number: 429 with that Retry-After; null: 429 without one), else ok.
const planned = (plan) => (r, i) => (i in plan ? limited(plan[i]) : ok(r, i));

async function playing(session) {
  const t = await tv({ library: [film(1)], position: 600, session });
  await t.open(1); await t.answer(); await t.manifest(); await t.plays(0);
  await t.advance(2500);
  return t;
}
// The busiest 10 s of these ask times (ms).
const busiest = (times) => Math.max(0, ...times.map((a) => times.filter((b) => b >= a && b < a + 10000).length));

// ----- a 429 is a wait, not a stop

test("first start answered 429 (Retry-After 3): the TV says so, waits 3 s, then plays at the newest spot asked meanwhile", async () => {
  const t = await tv({ library: [film(1)], position: 600, session: planned({ 0: 3 }) });
  await t.open(1);
  await t.answer();
  const first = startOf(t.sessions[0]);
  // Was: the server's sentence, the spinner gone, and no other ask ever: a stopped film.
  assert.equal(t.note(), SLOW, "honest words: the NAS asked to slow down, and it goes on");
  assert.ok(t.spinner(), "still loading");
  await t.advance(1000);
  await t.key("right"); await t.key("right"); await t.key("right"); // the viewer moves on meanwhile
  await t.advance(1900);
  assert.equal(t.sessions.length, 1, "nothing asked before Retry-After is over");
  await t.advance(200);
  assert.equal(t.sessions.length, 2, "one ask once the 3 s are over");
  assert.equal(startOf(t.sessions[1]), first + 30, "at the newest spot (+30 s), the intermediate ones dropped");
  assert.ok(t.sessions[1].at - t.sessions[0].at >= 3000);
  await t.manifest(); await t.plays(0);
  assert.equal(t.note(), "", "the words go once the picture plays");
  await t.advance(15000);
  assert.equal(t.sessions.length, 2, "and nothing more");
});

test("a seek answered 429 mid-film: the seeks during the wait only move the spot; one start after Retry-After, at the last", async () => {
  const t = await playing(planned({ 1: 4 }));
  await t.key("right");
  await t.advance(800); // committed after 700 ms of quiet
  assert.equal(t.sessions.length, 2);
  const asked = startOf(t.sessions[1]);
  assert.equal(t.note(), SLOW);
  for (let i = 0; i < 3; i++) { await t.key("right"); await t.advance(900); } // three separate seeks, each committed
  assert.equal(t.sessions.length, 2, "no ask while the NAS's 4 s run");
  await t.advance(2000);
  assert.equal(t.sessions.length, 3, "one start");
  assert.equal(startOf(t.sessions[2]), asked + 30, "the newest spot");
  assert.ok(t.sessions[2].at - t.sessions[1].at >= 4000, "after Retry-After");
  await t.manifest(); await t.plays(0);
  assert.equal(t.note(), "");
});

test("Retry-After is bounded: 60 waits 10 s, none waits 2 s, and a 429 again waits again (never a stop)", async () => {
  const t = await playing(planned({ 1: 60, 2: null, 3: 1 }));
  await t.key("right");
  await t.advance(800);
  assert.equal(t.sessions.length, 2);
  await t.advance(9000);
  assert.equal(t.sessions.length, 2, "still waiting at 9 s");
  await t.advance(1100);
  assert.equal(t.sessions.length, 3, "asked again at 10 s, not 60");
  await t.advance(1700); // the ask went at 10.0 s (0.1 s ago)
  assert.equal(t.sessions.length, 3);
  await t.advance(200);
  assert.equal(t.sessions.length, 4, "no Retry-After: 2 s");
  await t.advance(1100);
  assert.equal(t.sessions.length, 5, "Retry-After 1: 1 s");
  const spots = t.sessions.slice(1).map(startOf);
  assert.deepEqual([...new Set(spots)], [spots[0]], "the same spot each time");
  await t.manifest(); await t.plays(0);
  assert.equal(t.note(), "");
});

// ----- grouped seeks: a held key or fast presses are a handful of starts

test("30 presses 100 ms apart, and a key held 10 s (auto-repeat every 50 ms): one start each, at the final spot", async () => {
  const t = await playing();
  const before = t.sessions.length;
  for (let i = 0; i < 30; i++) { await t.key("right"); await t.advance(100); }
  await t.advance(3000);
  const quick = t.sessions.slice(before);
  assert.equal(quick.length, 1);
  await t.manifest(); await t.plays(0);
  await t.advance(3000);
  const mid = t.sessions.length;
  for (let i = 0; i < 200; i++) { await t.key("left", { repeat: i > 0 }); await t.advance(50); }
  await t.advance(3000);
  assert.equal(t.sessions.length - mid, 1, "the held key: one start, after it settles");
  assert.equal(startOf(t.sessions[mid]), 0, "the held Left reached 0:00");
});

test("30 presses 750 ms apart (each just past the 700 ms quiet): at most 5 starts in any 10 s (was 14), the last at the final spot", async () => {
  const t = await playing();
  const before = t.sessions.length;
  const from = startOf(t.sessions[0]);
  for (let i = 0; i < 30; i++) { await t.key("right"); await t.advance(750); }
  await t.advance(4000);
  const asks = t.sessions.slice(before);
  assert.ok(busiest(asks.map((r) => r.at)) <= 5, "busiest 10 s: " + busiest(asks.map((r) => r.at)));
  assert.ok(asks.length <= 13, "starts: " + asks.length);
  assert.equal(startOf(asks[asks.length - 1]), from + 300, "the final spot: 30 presses of +10 s");
});

test("native VOD's seeks start nothing, so they keep the plain 700 ms quiet (no spacing)", async () => {
  const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" });
  const t = await playing(vod);
  await t.plays(600);
  await t.key("right");
  await t.advance(750);
  assert.equal(t.video().currentTime, 610);
  await t.key("right");
  await t.advance(750);
  assert.equal(t.video().currentTime, 620, "the second seek is not held for a spacing");
  assert.equal(t.sessions.length, 1);
});

// ----- core

test("core: limitWaitMs bounds Retry-After to 1..10 s, 2 s without one", () => {
  assert.equal(CS.limitWaitMs("3"), 3000);
  assert.equal(CS.limitWaitMs("11"), 10000);
  assert.equal(CS.limitWaitMs("0"), 1000);
  assert.equal(CS.limitWaitMs(null), 2000);
  assert.equal(CS.limitWaitMs("soon"), 2000);
});

test("core: SeekAccumulator waits out holdFor beyond its quiet", () => {
  const waits = [];
  let hold = 0;
  const acc = new CS.SeekAccumulator({ onCommit() {}, holdFor: () => hold, schedule: (fn, ms) => waits.push(ms), cancel() {} });
  acc.nudge(1, 0, 100);
  hold = 2500;
  acc.nudge(1, 0, 100);
  assert.deepEqual(waits, [700, 2500]);
});
