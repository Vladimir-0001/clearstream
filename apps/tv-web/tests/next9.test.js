// Day 9, apps team (clearstream-nas/docs/PLAY-NOW.md "Day 9: apps").
// The server's `next: null` (none on the NAS, or the next one still downloading; docs/EPISODES.md "Day 8: server") is
// its rule too. Until day 9 the TV then kept the library's own guess, so Up next offered the episode the server had
// left out on purpose, such as one still downloading.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, series } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" });
const nextBtn = (t) => t.H.screens.player.el.querySelector(".osd-buttons").children.find((b) => /Next episode/.test(b.textContent));

test("next: null hides the library's guess: no Next button, no Up next, and the film's end closes the player", async () => {
  // E2 is still downloading: the server says none; the library page lists E2, so the TV offered it.
  const t = await tv({ library: [series(11, 3)], info: { duration: 1300, mode: "remux" }, session: vod,
    answers: { "/api/media/11/display": { title: "Sandbox Show", subtitle: "S1 · E1", kind: "series", next: null } } });
  await t.open(11, { startAt: 0 });
  assert.equal(nextBtn(t).classList.contains("hidden"), true, "no Next button");
  await t.answer();
  await t.manifest();
  await t.plays(1280);
  assert.equal(t.upnext(), "", "no Up next");
  await t.key("next");
  assert.equal(t.sessions.length, 1, "the remote's Next plays nothing");
  t.video().ended = true;
  t.video().emit("ended");
  await t.flush();
  assert.notEqual(t.screen(), "player", "the film's end leaves the player, as for a last episode");
});

test("core: nextSaid tells the server's none from an older server's silence", () => {
  assert.equal(CS.nextSaid({ title: "Show", next: null }), true);
  assert.equal(CS.nextSaid({ title: "Show", next: { media_id: 3, season: 1, episode: 3 } }), true);
  assert.equal(CS.nextSaid({ title: "Show" }), false);
  assert.equal(CS.nextSaid(null), false);
  assert.equal(CS.nextSaid(undefined), false);
});
