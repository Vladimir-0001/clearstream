// Day 11, apps team (clearstream-nas/docs/PLAY-NOW.md "Day 11: apps"), item 1: Replay is the film's 0:00, the web
// player's day-10 rule (docs/IOS-PLAYBACK.md "Day 10: player" item 1). The element's own replay goes back to its own
// 0:00, which on an event session is where this load began: an episode resumed at 20:00 whose credits were watched to
// the end replayed from 20:00, and its first save wrote 20:00 back as the place to resume.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, series } = require("./tv_harness.js");

const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" });

// E1 of a 3-episode show (21:40), resumed at 20:00, its Up next dismissed ("keep watching"), played to its real end.
// The default session answer is an event session at the asked point (a lower quality, a film still downloading).
async function atTheEnd(options = {}) {
  const t = await tv({ library: [series(11, 3)], info: { duration: 1300 }, ...options });
  await t.open(11, { startAt: 1200 });
  await t.answer();
  await t.manifest();
  const base = options.session ? 1200 : 0; // element time: an event load's 0:00 is 20:00, native VOD's is the film's
  await t.plays(base + 80);
  assert.match(t.upnext(), /Up next/);
  await t.key("back"); // keep watching
  assert.equal(t.upnext(), "");
  const v = t.video();
  Object.assign(v, { currentTime: base + 100, paused: true, ended: true });
  v.emit("pause");
  v.emit("ended");
  await t.flush();
  assert.equal(t.screen(), "player", "the credits were watched: the player stays at the end");
  return { t, v, base };
}
// Chrome's element on play() at its end: back at its own 0:00 (the seek's timeupdate can come first), then "play".
function elementReplays(v) {
  v.play = function () { this.plays += 1; this.ended = false; this.currentTime = 0; this.emit("timeupdate"); if (this.paused) { this.paused = false; this.emit("play"); } return Promise.resolve(); };
}

test("day 11: Play at the real end of an event load replays from the film's 0:00, and saves no 20:00", async () => {
  const { t, v } = await atTheEnd();
  const ends = t.saves().filter((r) => r.body.position === 1300);
  assert.equal(ends.length, 1, "the end is saved");
  await t.advance(20000, { answer: false }); // past both save throttles, so a stray save would go out
  const before = t.saves().length;
  elementReplays(v);
  await t.key("playpause");
  assert.equal(t.sessions.length, 2, "a new session");
  assert.match(t.sessions[1].query, /^start=0\.00&audio=0/, "at the film's 0:00, not this load's (20:00)");
  await t.advance(16000);
  const after = t.saves().slice(before);
  assert.deepEqual(after.filter((r) => Math.abs(r.body.position - 1200) < 1), [], "no save of the old start point");
  await t.manifest();
  await t.plays(14);
  await t.advance(16000);
  const last = t.saves()[t.saves().length - 1];
  assert.ok(last.body.position < 60, `the next save is the replay's own (${last.body.position})`);
});

test("day 11: an element that still reads ended (Safari) replays from the film's 0:00 too", async () => {
  const { t } = await atTheEnd();
  await t.key("playpause"); // the fake element stays ended, as Safari's does at "play"
  assert.equal(t.sessions.length, 2);
  assert.match(t.sessions[1].query, /^start=0\.00/);
});

test("day 11: a whole-film timeline (native VOD) replays as it is: no new session", async () => {
  const { t, v } = await atTheEnd({ session: vod });
  elementReplays(v);
  await t.key("playpause");
  assert.equal(t.sessions.length, 1, "its own 0:00 is the film's");
});

test("day 11: a seek after the end plays from there, not from 0:00", async () => {
  const { t } = await atTheEnd();
  const v = t.video();
  v.ended = false;
  v.currentTime = 60; // the element moved: no longer at its end or its 0:00
  await t.key("playpause");
  assert.equal(t.sessions.length, 1, "no Replay");
});
