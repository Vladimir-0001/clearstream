// Day 14, apps team (clearstream-nas/docs/PLAY-NOW.md "Day 14: apps" item 4): one form for an episode on the TV, the
// web sheet's "S2 E2" (app.js epShort), as on Android. Continue watching, Home's preview line, the player's heading and
// Up next said the server's "S2 · E2 · …" while the title page's button said "S2 E2 · …": one episode, two labels.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const SHOW = { id: "tt8100001", title: "Mr Halfway", kind: "series", year: "2018" };
const n2 = (x) => String(x).padStart(2, "0");
function ep(id, season, episode, position, duration, playedAt) {
  return { season, episodes: [episode], position: position || 0, duration: duration || 180, played_at: playedAt || 0, hidden: false,
    media: { id, title: "Mr Halfway S" + n2(season) + "E" + n2(episode), kind: "video", size: 1, mtime: 1,
      rel_path: "Mr Halfway (2018)/Season " + n2(season) + "/Mr Halfway S" + n2(season) + "E" + n2(episode) + ".mkv" } };
}
const show = () => ({ kind: "series", name: "Mr Halfway", year: "2018", title: SHOW,
  files: [ep(21, 2, 1, 180, 180, 1000), ep(22, 2, 2, 94.2, 180.07, 1100), ep(23, 2, 3)] }); // S2 E2 watched last, to 1:34
const HEADING = "S2 · E2 · Don’t Be a Stranger"; // the server's /display subtitle
const ROW = { media: show().files[1].media, position: 94.2, duration: 180.07, display: { title: "Mr Halfway", kind: "series", subtitle: HEADING } };
const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" });
const continueCard = (t) => t.H.screens.home.el.querySelectorAll(".card").filter((c) => /^Continue/.test(c.getAttribute("aria-label")))[0];

test("core: an episode's heading is the web's \"S2 E1\", and episodeText puts the server's heading in that form", () => {
  assert.equal(CS.episodeShort({ season: 2, episode: 1 }), "S2 E1", "was \"S2 · E1\""); // day 27: episodeHeading was its alias
  assert.equal(CS.episodeText(HEADING), "S2 E2 · Don’t Be a Stranger");
  assert.equal(CS.episodeText("S1 · E3"), "S1 E3");
  assert.equal(CS.episodeText("S10 · E12 · Part 1 · E2"), "S10 E12 · Part 1 · E2", "only the leading episode");
  // Words of another shape stay as they are: a film's year, a title alone, no words.
  for (const same of ["2018", "Pilot", "Season 1 · Episode 1", "S1 · E3x", "", null, undefined]) assert.equal(CS.episodeText(same), same);
});

test("one label for S2 E2: Continue watching, Home's preview, the player's heading and the title page", async () => {
  const t = await tv({ library: [show()], position: 94.2, info: { duration: 180.07, mode: "remux" }, session: vod,
    answers: { "/api/playback": [ROW], "/api/media/22/display": { kind: "series", title: "Mr Halfway", subtitle: HEADING, next: null } } });
  const card = continueCard(t);
  // Was "S2 · E2 · Don’t Be a Stranger · 2 min left".
  assert.equal(card.querySelector(".sub").textContent, "S2 E2 · Don’t Be a Stranger · 2 min left");
  t.H.screens.home.preview(card._entry);
  await t.advance(1000, { answer: false });
  const meta = t.H.screens.home.el.querySelector(".hero-info .meta") || t.H.screens.home.hero.meta;
  assert.equal(meta.querySelectorAll(".part").at(-1).textContent, "S2 E2 · Don’t Be a Stranger", "Home's preview line");
  t.H.nav.current = card;
  await t.key("ok");
  assert.equal(t.screen(), "player");
  assert.equal(t.subtitle(), "S2 E2 · Don’t Be a Stranger", "the player's heading (was the server's \"S2 · E2 · …\")");
  await t.key("back");
  await t.advance(1000, { answer: false });
  const lib = t.H.lib.items[0];
  t.H.show("title", { entry: { title: SHOW, lib, name: lib.name, year: lib.year } });
  await t.flush();
  const main = t.H.screens.title.el.querySelector(".t-actions").children[0].textContent;
  assert.equal(main, "ResumeS2 E2 · 1:34", "the title page's button, in the same form");
  const all = [card.querySelector(".sub").textContent, t.H.screens.title.el.textContent].join(" ");
  assert.ok(!/S\d+ · E\d+/.test(all), "no \"S2 · E2\" left: " + all);
});

test("Up next names the next episode in the same form (the title page's \"Next: S2 E4\": resume10.test.js)", async () => {
  const series = { kind: "series", name: "Sandbox Show", year: "", files: [ep(11, 1, 1), ep(12, 1, 2), ep(13, 1, 3)] };
  const t = await tv({ library: [series], info: { duration: 1300, mode: "remux" }, session: vod,
    answers: { "/api/media/11/display": { title: "Sandbox Show", subtitle: "S1 · E1 · Pilot", kind: "series",
      next: { media_id: 12, season: 1, episode: 2, last: 3, title: "Sandbox Show", subtitle: "S1 · E2 · Second" } } } });
  await t.open(11, { startAt: 0 });
  await t.answer();
  await t.manifest();
  await t.plays(1280);
  assert.match(t.upnext(), /^Up nextS1 E2 · SecondNext episode/, "was \"Up nextS1 · E2 · Second\"");
});
