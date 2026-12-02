// Day 8, apps team (clearstream-nas/docs/PLAY-NOW.md "Day 8: apps").
// The next episode from the server: /api/media/ID/display names the show's next episode on the NAS (`next`, the
// server team's day 8, docs/EPISODES.md "Day 8: server"), matched by the catalog or not and never one still
// downloading. The TV guessed it from its own library list only: a gap, another folder of the same show, or a file
// still downloading made its Next wrong or missing.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, series } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" });
const nextBtn = (t) => t.H.screens.player.el.querySelector(".osd-buttons").children.find((b) => /Next episode/.test(b.textContent));

test("the server's next wins over the library's guess, and Up next plays it with its heading", async () => {
  // E2 is still downloading (the server skips it); the library lists it, so the TV offered it.
  const t = await tv({ library: [series(11, 3)], info: { duration: 1300, mode: "remux" }, session: vod,
    answers: { "/api/media/11/display": { title: "Sandbox Show", subtitle: "S1 · E1", kind: "series",
      next: { media_id: 13, season: 1, episode: 3, last: 3, title: "Sandbox Show", subtitle: "S1 · E3" } } } });
  await t.open(11, { startAt: 0 });
  await t.answer();
  await t.manifest();
  await t.plays(1280);
  assert.match(t.upnext(), /Up next\s*S1 E3/);
  await t.advance(10500);
  assert.match(t.sessions.at(-1).path, /^\/api\/media\/13\/hls$/);
  assert.equal(t.subtitle(), "S1 E3", "the server's heading (day 14: \"S1 E3\")");
});

test("a show the library page doesn't group: Next comes from the server alone", async () => {
  const show = series(11, 2); // the library page has E1 and E2 under one name; E3 sits in another folder
  const other = series(31, 1, "Sandbox Show (2019)");
  const t = await tv({ library: [show, other], info: { duration: 1300, mode: "remux" }, session: vod,
    answers: { "/api/media/12/display": { title: "Sandbox Show", subtitle: "S1 · E2", kind: "series",
      next: { media_id: 31, season: 1, episode: 3, last: 3, title: "Sandbox Show", subtitle: "S1 · E3" } } } });
  await t.open(12, { startAt: 0 });
  assert.equal(nextBtn(t).classList.contains("hidden"), false, "the Next button shows");
  await t.answer();
  await t.manifest();
  await t.plays(1280);
  assert.match(t.upnext(), /Up next\s*S1 E3/);
  await t.key("ok");
  assert.match(t.sessions.at(-1).path, /^\/api\/media\/31\/hls$/);
});

// Day 9: `next: null` is the server's "none" and hides the library's guess (next9.test.js), so it left this list.
test("guards: an older server (no next) or none keeps the library's next, as before", async () => {
  for (const display of [{ title: "Sandbox Show", subtitle: "S1 · E1" }, undefined]) {
    const answers = display ? { "/api/media/11/display": display } : {}; // undefined: /display answers 404
    const t = await tv({ library: [series(11, 3)], info: { duration: 1300, mode: "remux" }, session: vod, answers });
    await t.open(11, { startAt: 0 });
    await t.answer();
    await t.manifest();
    await t.plays(1280);
    assert.match(t.upnext(), /Up next\s*S1 E2/, JSON.stringify(display));
  }
});

test("core: nextFromDisplay keeps the library's file, and refuses itself, a special and nothing", () => {
  const show = series(11, 3);
  const byMedia = { 12: show, 13: show };
  const n = CS.nextFromDisplay({ media_id: 13, season: 1, episode: 3, last: 3, title: "Show", subtitle: "S1 · E3" }, 11, byMedia);
  assert.equal(n.file, show.files[2], "the library's own file");
  assert.equal(n.group, show);
  assert.deepEqual([n.season, n.episode, n.display.subtitle], [1, 3, "S1 · E3"]);
  const away = CS.nextFromDisplay({ media_id: 40, season: 2, episode: 1, title: "Show" }, 11, byMedia);
  assert.deepEqual(away.file.media, { id: 40, title: "Show", kind: "video" });
  assert.equal(away.group, null);
  assert.equal(CS.nextFromDisplay({ media_id: 11, season: 1, episode: 2 }, 11, byMedia), null);
  assert.equal(CS.nextFromDisplay({ media_id: 14, season: 0, episode: 1 }, 11, byMedia), null);
  assert.equal(CS.nextFromDisplay(null, 11, byMedia), null);
  assert.equal(CS.nextFromDisplay(undefined, 11, byMedia), null);
});
