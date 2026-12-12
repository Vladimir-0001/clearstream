// Day 12 review fixes, TV (clearstream-nas/docs/PLAY-NOW.md "Day 12 review fixes: TV and Roku"):
// 1. U12-1's writeCheckpoint guard (no 0:00 over this load's start unless the viewer went there) refused every save
//    for the first second after Replay on a whole-film timeline (native VOD): Replay there is the element's own
//    play() from its 0:00, with `s.seeked` false and `loadStart` the resume point. Back within that second kept the end.
// 3. The seek pacing (2 s between event-HLS starts) and the 429 wait never drop the viewer's final seek, even when the
//    429 arrives while presses are still adding up.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, series, film } = require("./tv_harness.js");

const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" });

// E1 of a 3-episode show (21:40) on native VOD, resumed at 20:00, Up next dismissed, played to its real end (21:40).
async function vodAtTheEnd({ pauseAtEnd = true } = {}) {
  const t = await tv({ library: [series(11, 3)], info: { duration: 1300 }, session: vod });
  await t.open(11, { startAt: 1200 });
  await t.answer();
  await t.manifest();
  await t.plays(1280);
  await t.key("back"); // keep watching (Up next)
  const v = t.video();
  Object.assign(v, { currentTime: 1300, paused: pauseAtEnd, ended: true });
  if (pauseAtEnd) v.emit("pause");
  v.emit("ended");
  await t.flush();
  assert.equal(t.screen(), "player");
  await t.advance(20000, { answer: false }); // past both save throttles
  return { t, v };
}
// Chrome's element on play() at its end: back at its own 0:00, then "play" (only from paused, as the spec says).
function elementReplays(v) {
  v.play = function () { this.plays += 1; this.ended = false; this.currentTime = 0; this.emit("timeupdate"); if (this.paused) { this.paused = false; this.emit("play"); } return Promise.resolve(); };
}
const endCard = (t) => t.H.screens.player.el.querySelector(".end-card");

test("review 1: Replay on native VOD, then Back 0.3 s later, saves the film's 0:00 (the viewer's choice), not nothing", async () => {
  const { t, v } = await vodAtTheEnd();
  const before = t.saves().length;
  elementReplays(v);
  await t.key("playpause");
  assert.equal(t.sessions.length, 1, "Replay on a whole-film timeline starts nothing");
  await t.advance(300, { answer: false });
  await t.key("back");
  await t.advance(1000, { answer: false });
  const after = t.saves().slice(before).map((r) => r.body.position);
  // Was []: the guard read the element's 0:00 as a point not yet reached, so the server kept 21:40 (finished).
  assert.ok(after.length >= 1 && after.every((p) => p < 1), `saved ${after}`);
});

test("review 1: Watch again on the end card counts as the viewer's 0:00 even when the engine fires no \"play\" there", async () => {
  // An engine that leaves `paused` false at its end: play() replays from 0:00 without a "play" event (replayDue unrun).
  const { t, v } = await vodAtTheEnd({ pauseAtEnd: false });
  const card = endCard(t);
  assert.equal(card.classList.contains("hidden"), false, "the end card shows");
  const before = t.saves().length;
  elementReplays(v);
  t.H.nav.current = card.querySelectorAll(".btn")[1];
  assert.equal(t.focused().text, "Watch again");
  await t.key("ok");
  await t.advance(300, { answer: false });
  await t.key("back");
  await t.advance(1000, { answer: false });
  const after = t.saves().slice(before).map((r) => r.body.position);
  assert.ok(after.length >= 1 && after.every((p) => p < 1), `saved ${after}`);
});

// U12-1's own case still holds (tv12.test.js has the full set): a quick Back after opening an episode saved at 1:34
// saves nothing, since no Replay and no move of the viewer's happened in this load.
test("review 1 guard: Back 0.3 s after opening an episode saved at 1:34 still saves no 0:00", async () => {
  const t = await tv({ library: [series(11, 3)], info: { duration: 180 }, session: vod, position: 94.2 });
  await t.open(11, { startAt: 94.2 });
  await t.answer();
  await t.manifest(); // the element is still at its 0:00
  await t.advance(300, { answer: false });
  await t.key("back");
  await t.advance(1000, { answer: false });
  assert.deepEqual(t.saves().map((r) => r.body.position), []);
  assert.equal(t.storage.get("resume:viewer:11") ?? null, null);
});

// ----- 3: the 429 wait and the 2 s pacing keep the final seek

const SLOW = "Your library asked this screen to slow down. Going on in a moment…";
const startOf = (r) => +/start=([\d.]+)/.exec(r.query)[1];
const ok = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: startOf(r), timeline: "event" });
const limited = (after) => Object.assign(new Error("Try again in " + after + " seconds."), { status: 429, headers: { "retry-after": String(after) } });

async function playing(plan) {
  const t = await tv({ library: [film(1)], position: 600, session: (r, i) => (i in plan ? limited(plan[i]) : ok(r, i)) });
  await t.open(1); await t.answer(); await t.manifest(); await t.plays(0);
  await t.advance(2500);
  return t;
}

test("review 3: a 429 that arrives while presses are still adding up: one start after Retry-After, at the final spot", async () => {
  const t = await playing({ 1: 3 });
  const from = startOf(t.sessions[0]);
  await t.key("right");
  await t.advance(800, { answer: false }); // committed (+10 s): the ask is out, not answered yet
  assert.equal(t.sessions.length, 2);
  await t.key("right"); await t.key("right"); // grouping again (+30 s so far)
  await t.answer(); // the 429 comes back mid-grouping
  assert.equal(t.note(), SLOW);
  await t.advance(400);
  await t.key("right"); await t.key("right"); // the final spot: +50 s
  await t.advance(2500);
  assert.equal(t.sessions.length, 2, "nothing asked while the NAS's 3 s run");
  await t.advance(1000);
  assert.equal(t.sessions.length, 3, "one start");
  assert.equal(startOf(t.sessions[2]), from + 50, "at the final spot");
  assert.ok(t.sessions[2].at - t.sessions[1].at >= 3000, "after Retry-After");
  await t.manifest(); await t.plays(0);
  await t.advance(5000);
  assert.equal(t.sessions.length, 3, "and nothing more");
  assert.equal(t.note(), "");
});

test("review 3: the final press lands just as the wait ends (both timers due together): it still goes, once", async () => {
  const t = await playing({ 1: 2 });
  const from = startOf(t.sessions[0]);
  await t.key("right");
  await t.advance(800); // committed and answered 429 (Retry-After 2) at once: the wait ends 2 s from now
  assert.equal(t.note(), SLOW);
  await t.advance(1300);
  await t.key("right"); await t.key("right"); // the accumulator's hold now ends exactly with the wait
  await t.advance(3000);
  assert.equal(t.sessions.length, 3, "one start");
  assert.equal(startOf(t.sessions[2]), from + 30, "the final spot, +30 s");
  await t.manifest(); await t.plays(0);
  await t.advance(5000);
  assert.equal(t.sessions.length, 3);
});

test("review 3: seeks paced 2 s apart, a 429 on the second: the last of the presses is where it plays", async () => {
  const t = await playing({ 2: 1 });
  const from = startOf(t.sessions[0]);
  await t.key("right");
  await t.advance(800); // start 1 (+10)
  await t.manifest(); await t.plays(0);
  for (let i = 0; i < 4; i++) { await t.key("right"); await t.advance(500); } // held by the 2 s spacing
  await t.advance(1000); // start 2 (+50) -> 429 (1 s)
  assert.equal(t.sessions.length, 3);
  assert.equal(startOf(t.sessions[2]), from + 50);
  await t.key("left"); // the viewer steps back once while it waits: the final spot is +40
  await t.advance(3000);
  assert.equal(t.sessions.length, 4);
  assert.equal(startOf(t.sessions[3]), from + 40, "the final seek, not the 429's spot");
});
