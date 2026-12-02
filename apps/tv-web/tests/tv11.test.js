// Day 11, TV team (clearstream-nas/docs/PLAY-NOW.md "Day 11: TV page"): the day-11 user team's TV findings against
// production 4cd11e0 (scratchpad ut11/: drv/title1.png, r7, r11, r13).
// - U11-5: the same spot read "Resume S2 E2 · 0:53" on the web and "Resume S2 · E2 · from 0:51" on the TV. Two forms,
//   and two numbers: the TV named the point its player starts at (3 s before the saved one, CS.resumePoint), and the
//   TV had played on to 0:54 after the web's sheet was drawn. The TV now names the saved point in the web's form.
// - U11-6: at the end of a film started from Continue watching, the TV went back to Home with the focus on the first
//   "New in your library" card (the film's own Continue card is gone once it is finished).
// - U11-9: the title page's meta line wrapped inside "7 episodes" ("· 7" on one line, "episodes" on the next).
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { tv, film } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const SHOW = { id: "tt8100001", title: "Mr Halfway", kind: "series", year: "2018" };
const n2 = (x) => String(x).padStart(2, "0");
function ep(id, season, episode, position, duration, playedAt) {
  return { season, episodes: [episode], position, duration, played_at: playedAt || 0, hidden: false,
    media: { id, title: "Mr Halfway S" + n2(season) + "E" + n2(episode), kind: "video", size: 1,
      rel_path: "Mr Halfway (2018)/Season " + n2(season) + "/Mr Halfway S" + n2(season) + "E" + n2(episode) + ".mkv" } };
}
const catalog = [];
for (let s = 1; s <= 3; s++) for (let e = 1; e <= 6; e++) catalog.push({ season: s, episode: e, title: "Episode " + e, released: "2018-09-25" });
// The user team's sandbox: 7 episodes here (S1 E1-E3 of 20 s, S2 E1-E4 of 3:00); S2 E2 played last. The library list
// (a minute old) still says 0:53; the server's point is 54.25 s, where the TV's Back saved it (r13).
const show = () => ({ kind: "series", name: "Mr Halfway", year: "2018", title: SHOW, files: [ep(11, 1, 1, 20, 20, 900),
  ep(12, 1, 2, 20, 20, 910), ep(13, 1, 3, 20, 20, 920), ep(21, 2, 1, 180, 180, 1000), ep(22, 2, 2, 53.2, 180, 1100),
  ep(23, 2, 3, 0, 180), ep(24, 2, 4, 0, 180)] });
const answers = { "/api/library/series/tt8100001/episodes": { episodes: catalog }, "/api/entertainment/title/series/tt8100001": SHOW,
  "/api/playback/22": { position: 54.25, duration: 180, updated_at: 1101, server_time: 1102 } };
const actions = (t) => t.H.screens.title.el.querySelector(".t-actions").children;
const buttons = (t) => actions(t).map((b) => b.textContent);
async function title(t, group, name) {
  t.H.show("title", { entry: { title: group.title, lib: group, name: name || group.name, year: group.year } });
  await t.flush();
}

// ----- U11-5: one resume label

test("U11-5: the TV's Resume names the saved point in the web's form (\"Resume S2 E2 · 0:54\")", async () => {
  const t = await tv({ library: [show()], answers, info: { duration: 180 } });
  await title(t, t.H.lib.items[0]);
  // Was ["ResumeS2 · E2 · from 0:51", …]: the player's start, 3 s before the point, in the player's heading form.
  assert.deepEqual(buttons(t), ["ResumeS2 E2 · 0:54", "Start over", "My List"]);
  // The web's sheet builds the same words from the same point: epShort "S2 E2", then " · " and fmtClock (floored).
  const web = fs.readFileSync(path.join(__dirname, "..", "..", "..", "app", "static", "app.js"), "utf8");
  assert.match(web, /label && isResumable\(have\) \? `\$\{label\} · \$\{fmtClock\(have\.position\)\}`/, "the web's day-10 form");
  // The player still starts with its few seconds of context (CS.resumePoint), as before.
  t.H.nav.current = actions(t)[0];
  await t.key("ok");
  assert.match(t.sessions.at(-1).query, /^start=51\.25&/);
});

test("U11-5: Play names its episode in the same form; a film's Resume says from where", async () => {
  const fresh = show();
  fresh.files.forEach((f) => { f.position = 0; f.played_at = 0; });
  const t = await tv({ library: [fresh, film(1)], answers: Object.assign({}, answers, { "/api/playback/11": { position: 0, duration: 20 } }),
    position: 120, info: { duration: 240 } });
  await title(t, t.H.lib.items[0]);
  assert.deepEqual(buttons(t), ["PlayS1 E1", "My List"], "was \"PlayS1 · E1\"");
  await title(t, t.H.lib.items[1]);
  assert.deepEqual(buttons(t), ["Resumefrom 2:00", "Start over", "My List"], "was \"Resumefrom 1:57\" (the start)");
});

test("core: resumeLabel and episodeShort", () => {
  assert.equal(CS.episodeShort({ season: 2, episode: 2 }), "S2 E2");
  assert.equal(CS.resumeLabel("S2 E2", 54.25), "S2 E2 · 0:54");
  assert.equal(CS.resumeLabel("S2 E2", 0), "S2 E2");
  assert.equal(CS.resumeLabel("", 3725.9), "from 1:02:05");
  assert.equal(CS.resumeLabel("", 0), "");
});

// ----- U11-6: the end of a film

const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" });
// Two films; the second ("Night of the Living Dead") is part-watched and on Continue watching until it is finished.
function films() {
  return [film(1, "Sandbox Test Film"), film(2, "Night of the Living Dead", { title: { id: "tt0063350", title: "Night of the Living Dead" } })];
}
async function home() {
  const lib = films();
  let rows = [{ media: lib[1].files[0].media, position: 600, duration: 1300, display: { title: "Night of the Living Dead", kind: "movie" } }];
  const t = await tv({ library: lib, info: { duration: 1300, mode: "remux" }, session: vod,
    answers: { "/api/playback": () => rows, "/api/media/2/display": { title: "Night of the Living Dead", kind: "movie", next: null } } });
  return { t, finish: () => { rows = []; } };
}
async function playToEnd(t, at) {
  await t.answer();
  await t.manifest();
  await t.plays(at);
  const v = t.video();
  Object.assign(v, { currentTime: at, paused: true, ended: true });
  v.emit("pause");
  v.emit("ended");
  await t.flush();
}

test("U11-6: a film started from Continue watching ends on its title page, Play focused (Replay from 0:00)", async () => {
  const h = await home();
  const t = h.t;
  assert.equal(t.screen(), "home");
  const cont = t.H.screens.home.el.querySelectorAll(".card").filter((c) => /^Continue/.test(c.getAttribute("aria-label")))[0];
  assert.ok(cont, "the film's Continue card");
  t.H.nav.current = cont;
  await t.key("ok"); // Continue watching plays at once
  assert.equal(t.screen(), "player");
  h.finish(); // finished: the server lists it no more
  await playToEnd(t, 1295);
  // Was: Home, with the focus on the first card of the first row ("New in your library").
  assert.equal(t.screen(), "title", "the film's title page");
  assert.equal(t.H.screens.title.entry.lib, t.H.lib.byMedia[2]);
  assert.deepEqual([...t.H.stack].map((e) => e.name), ["home", "title"], "in the player's place, not on top of it");
  assert.equal(t.H.nav.current, actions(t)[0], "the focus is on the main button");
  assert.equal(actions(t)[0].textContent, "Play", "a finished film plays from its 0:00 (day 10/11 Replay)");
  // Back: Home, with the focus on the film's own card (its Continue card is gone).
  await t.key("back");
  await t.flush();
  assert.equal(t.screen(), "home");
  assert.ok(t.H.nav.current && t.H.nav.current._entry, "a card has the focus");
  assert.equal(t.H.nav.current._entry.lib, t.H.lib.byMedia[2], "the film just watched, not the first card");
});

test("U11-6: a film started from its title page goes back there (as before), and an end before the credits goes back", async () => {
  const { t } = await home();
  await title(t, t.H.lib.items[1]);
  t.H.nav.current = actions(t)[0];
  await t.key("ok");
  assert.equal(t.screen(), "player");
  await playToEnd(t, 1295);
  assert.equal(t.screen(), "title");
  assert.deepEqual([...t.H.stack].map((e) => e.name), ["home", "title"], "the same title page, not a second one");
  // An end that isn't the film's end (the stream stopped at 10:00 of 21:40): back where it was opened from.
  t.H.show("home", {}, { reset: true });
  await t.flush();
  await t.open(2);
  await playToEnd(t, 600);
  assert.equal(t.screen(), "home");
});

// ----- U11-9: the meta line keeps "7 episodes" together

test("U11-9: each part of the meta line is one unbreakable piece (\"7 episodes\", \"25 min\", \"★ 8.7\")", async () => {
  const t = await tv({ library: [show()], answers: Object.assign({}, answers,
    { "/api/entertainment/title/series/tt8100001": Object.assign({}, SHOW, { runtime: "25 min", genres: ["Comedy", "Crime", "Drama"], rating: "8.7" }) }),
  info: { duration: 180 } });
  await title(t, t.H.lib.items[0]);
  const meta = t.H.screens.title.el.querySelector(".meta");
  // Day 12 (U12-5, tv12.test.js): each part now ends with its "·" (inside the piece); its own words come first.
  const parts = meta.querySelectorAll(".part").map((p) => p.childNodes[0].textContent);
  // Was bare text nodes between the "·" separators: a line could break at any space inside them.
  assert.deepEqual(parts, ["2018", "25 min", "Comedy, Crime, Drama", "★ 8.7", "7 episodes"]);
  assert.equal(meta.querySelectorAll(".sep").length, 4);
  // The line can still wrap: a space between parts (day 12: after each "·", not before it).
  const gaps = meta.childNodes.filter((n) => n.nodeType === 3);
  assert.deepEqual(gaps.map((n) => n.textContent), [" ", " ", " ", " "]);
  assert.equal(meta.textContent, "In your library2018· 25 min· Comedy, Crime, Drama· ★ 8.7· 7 episodes");
  const css = fs.readFileSync(path.join(__dirname, "..", "www", "css", "tv.css"), "utf8");
  assert.match(css, /\.meta \.part \{[^}]*white-space: nowrap/, "a part never wraps inside itself");
});
