// Day 28, the UI pass (clearstream-nas/docs/UI.md "Day 28: the UI pass"; the owner: "I want all the excess text
// trimmed"). A row on Home is its name and its cards: no card count beside the name ("New in your library 4").
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv } = require("./tv_harness.js");

const media = (id) => ({ id, title: "Film " + id, kind: "video", size: 1, mtime: 1, rel_path: "Film " + id + ".mkv" });
const point = (id, playedAt) => ({ media: media(id), position: 300, duration: 1500, played_at: playedAt,
  display: { title: "Film " + id, kind: "movie" } });
const SHOW = { id: "tt8100001", title: "Mr Halfway", kind: "series", year: "2018" };

// Round 2 (the blind judges): a show's season chips are one line each; a season with nothing here is dimmed, not
// "Season 3 · none here" (8 seasons wrapped "Season / 1").
const catalog = [];
for (let s = 1; s <= 3; s++) for (let e = 1; e <= 2; e++) catalog.push({ season: s, episode: e, title: "Episode " + e, released: "2018-09-25" });
const file = (id, season, episode) => ({ season, episodes: [episode], position: 0, duration: 1500, played_at: 0, hidden: false,
  media: { id, title: "Mr Halfway S0" + season + "E0" + episode, kind: "video", rel_path: "Mr Halfway S0" + season + "E0" + episode + ".mkv", size: 1 } });

test("round 2: season chips are one line each; a season with nothing here is dimmed, without words", async () => {
  const group = { kind: "series", name: "Mr Halfway", year: "2018", title: SHOW, files: [file(11, 1, 1), file(21, 2, 1)] };
  const t = await tv({ library: [group], answers: { "/api/library/series/tt8100001/episodes": { episodes: catalog },
    "/api/entertainment/title/series/tt8100001": SHOW } });
  const lib = t.H.lib.items[0];
  t.H.show("title", { entry: { title: SHOW, lib, name: lib.name, year: lib.year } });
  await t.flush();
  const chips = t.H.screens.title.el.querySelectorAll(".chip");
  assert.deepEqual(chips.map((c) => c.textContent), ["Season 1", "Season 2", "Season 3"], "before: \"Season 3 · none here\"");
  assert.deepEqual(chips.map((c) => c.classList.contains("none")), [false, false, true]);
});

// The check on a card for a title that's here: followup9.test.js U9-5 (search's "In your library" card).

// Round 3: Home's hero is the art, the name and its facts; the synopsis is the title page's. A next-up card's note
// (where its episode is) still shows: apps17.test.js.
test("round 3: Home's hero says no synopsis for a Continue card; its name and facts stay", async () => {
  const withText = { ...SHOW, description: "A long synopsis of the show." };
  const t = await tv({ library: [], answers: { "/api/playback": [point(7, 900)], "/api/entertainment/watchlist": [withText] } });
  const home = t.H.screens.home;
  const row = home.el.querySelectorAll("section.row").filter((r) => r.getAttribute("data-row") === "mylist")[0];
  home.preview(row.querySelectorAll(".f")[0]._entry);
  await t.advance(300);
  assert.equal(home.hero.title.textContent, "Mr Halfway");
  assert.equal(home.hero.desc.textContent, "", "before: the synopsis, four lines over the art");
});

test("a Home row's heading is its name alone; its cards and the remote's way through them are as before", async () => {
  const t = await tv({ library: [], answers: { "/api/playback": [point(7, 900), point(8, 800)],
    "/api/entertainment/watchlist": [SHOW] } });
  assert.equal(t.screen(), "home");
  const rows = t.H.screens.home.el.querySelectorAll("section.row");
  const heads = rows.map((r) => r.querySelector("h2").textContent);
  assert.deepEqual(heads.slice(0, 2), ["Continue watching", "My List"], "before: \"Continue watching2\", \"My List1\"");
  // Guard: the cards are all there, and Down still goes from one row to the next (polish26.test.js's layout).
  rows.forEach((row, i) => row.querySelectorAll(".f").forEach((card, j) => {
    card.getBoundingClientRect = () => ({ left: 96 + j * 248, top: 290 + i * 360, width: 236, height: 260 });
  }));
  assert.equal(rows[0].querySelectorAll(".f").length, 2);
  assert.equal(rows[1].querySelectorAll(".f").length, 1);
  const before = t.H.nav.current;
  await t.key("down");
  assert.notEqual(t.H.nav.current, before);
  assert.ok(rows[1].contains(t.H.nav.current), "Down reaches My List's card");
});
