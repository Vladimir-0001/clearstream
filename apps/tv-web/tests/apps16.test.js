// Day 16, apps team (clearstream-nas/docs/PLAY-NOW.md "Day 16: apps"): the day-15 device QA findings on the TV page.
// S1 E1-E3 watched to the end (E3 last), S1 E4 on its way or missing, S2 E1 on the NAS.
// - D15-6: the season chips opened on Season 2 while the main button named S1 E4 (devqa15b tv2/01-stuck.png). The first
//   draw, before the show's own list, guessed from the files alone (S1 E3's next file is S2 E1), and that season stuck.
// - D15-7: S1 E4 still downloading but playable now (the server's `next_status` carries its `media_id`): the button said
//   "Next: S1 E4 · downloading · 40 %" and played nothing, while the web's Up next plays what has arrived.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const SHOW = { id: "tt8100001", title: "Mr Halfway", kind: "series", year: "2018" };
const n2 = (x) => String(x).padStart(2, "0");
function ep(id, season, episode, position, duration, playedAt) {
  return { season, episodes: [episode], position: position || 0, duration: duration || 180, played_at: playedAt || 0, hidden: false,
    media: { id, title: "Mr Halfway S" + n2(season) + "E" + n2(episode), kind: "video", size: 1,
      rel_path: "Mr Halfway (2018)/Season " + n2(season) + "/Mr Halfway S" + n2(season) + "E" + n2(episode) + ".mkv" } };
}
const files = () => [ep(11, 1, 1, 180, 180, 1000), ep(12, 1, 2, 180, 180, 1100), ep(13, 1, 3, 180, 180, 1200), ep(21, 2, 1)];
const listed = (s, e, status, ids) => ({ season: s, episode: e, title: "Episode " + e, released: "2018-09-25", status, media_ids: ids || [] });
const catalog = (e4) => [listed(1, 1, "ready", [11]), listed(1, 2, "ready", [12]), listed(1, 3, "ready", [13]), e4, listed(2, 1, "ready", [21]),
  listed(3, 1, "missing")];
const status = (state, extra) => Object.assign({ season: 1, episode: 4, title: "Episode 4", state, media_id: null, progress: null, released: "2018-09-25" }, extra);
const NEXT = { media_id: 21, season: 2, episode: 1, last: 1, title: "Mr Halfway", subtitle: "S2 · E1 · Episode 1", episode_title: "Episode 1" };
const display = (s) => ({ kind: "series", title: "Mr Halfway", season: 1, episode: 3, next: NEXT, next_status: s });

const group = (list) => ({ kind: "series", name: "Mr Halfway", year: "2018", title: SHOW, files: list });
const page = (t) => t.H.screens.title.el;
const buttons = (t) => page(t).querySelector(".t-actions").children.map((b) => b.textContent);
const note = (t) => page(t).querySelector(".t-note").textContent;
const season = (t) => page(t).querySelector(".chip.current").textContent;
async function title(t) {
  const lib = t.H.lib.items[0];
  t.H.show("title", { entry: { title: SHOW, lib, name: lib.name, year: lib.year } });
  await t.flush();
  await t.flush();
}
const answers = (e4, shown) => ({ "/api/library/series/tt8100001/episodes": { episodes: catalog(e4) },
  "/api/entertainment/title/series/tt8100001": SHOW, "/api/media/13/display": shown });
const hls = (t) => t.requests.filter((r) => /\/hls$/.test(r.path)).map((r) => r.path);

// ----- D15-6: the season chips open on the main button's season

test("D15-6 rule: the picked season, else the main button's episode's, else the first", () => {
  assert.equal(CS.openingSeason([1, 2, 3], { season: 1, episode: 4 }, null), 1);
  assert.equal(CS.openingSeason([1, 2, 3], { season: 2, episode: 1 }, 3), 3, "a chip the viewer picked stays");
  assert.equal(CS.openingSeason([1, 2, 3], { season: 5, episode: 1 }, 9), 1, "neither on the page: the first");
  assert.equal(CS.openingSeason([2, 3], null, null), 2);
  assert.equal(CS.openingSeason([], null, null), null);
});

test("D15-6: S1 E4 on its way: the episodes open on Season 1, not the first draw's guess (Season 2)", async () => {
  const t = await tv({ library: [group(files())], answers: answers(listed(1, 4, "downloading"), display(status("downloading", { progress: 0.4 }))) });
  await title(t);
  assert.deepEqual(buttons(t), ["Next: S1 E4downloading · 40\u00a0%", "My List"]); // day 15's rule for no media_id stays
  // Day 15: "Season 2" (devqa15b tv2/01-stuck.png).
  assert.equal(season(t), "Season 1");
  assert.ok(page(t).querySelectorAll(".ep").some((c) => /4\. Episode 4/.test(c.textContent)), "S1 E4's card is on the rail");
});

test("D15-6: S1 E4 missing, Play starts S2 E1: the episodes open on Season 2", async () => {
  const t = await tv({ library: [group(files())], answers: answers(listed(1, 4, "missing"), display(status("missing"))) });
  await title(t);
  assert.deepEqual(buttons(t), ["PlayS2 E1", "My List"]);
  assert.equal(season(t), "Season 2");
});

test("D15-6: a season chip the viewer picks stays through the page's refresh", async () => {
  const t = await tv({ library: [group(files())], answers: answers(listed(1, 4, "downloading"), display(status("downloading"))) });
  await title(t);
  const chip = page(t).querySelectorAll(".chip").find((c) => /^Season 3/.test(c.textContent));
  chip._activate(); // OK on the chip
  assert.match(season(t), /^Season 3/);
  t.H.screens.title.refresh(true); // back from the player: the quiet refresh
  await t.flush();
  await t.flush();
  assert.match(season(t), /^Season 3/);
});

// ----- D15-7: a next episode still downloading that plays now

test("D15-7: S1 E4 downloading with a file this account may play: Play S1 E4 streams what has arrived", async () => {
  const t = await tv({ library: [group(files())], answers: answers(listed(1, 4, "downloading"),
    display(status("downloading", { media_id: 14, progress: 0.4 }))) });
  await title(t);
  // Day 15: ["Next: S1 E4downloading · 40\u00a0%", "My List"], and OK played nothing.
  assert.deepEqual(buttons(t), ["PlayS1 E4", "My List"]);
  assert.equal(note(t), "S1 E4 is still downloading to your library (40 %). You can watch what has downloaded so far.");
  assert.deepEqual(t.requests.filter((r) => /\/warm$/.test(r.path)).map((r) => r.path), ["/api/media/14/warm"]);
  await t.key("ok");
  assert.deepEqual(hls(t), ["/api/media/14/hls"], "S1 E4's own file, never S2 E1");
});

test("D15-7 rule: only the server's media_id makes a download playable; the words follow", () => {
  const list = files();
  const target = CS.showTarget(list, catalog(listed(1, 4, "downloading")));
  const now = CS.waitingTarget(target, catalog(listed(1, 4, "downloading")), list, display(status("downloading", { media_id: 14, progress: 0.4 })));
  assert.deepEqual([now.state, now.file.media.id, now.instead], ["downloading", 14, null]);
  // Another account's download (no media_id) and the show's list alone (never a media_id): nothing to play, day 15's words.
  const hidden = CS.waitingTarget(target, catalog(listed(1, 4, "downloading")), list, display(status("downloading", { progress: 0.4 })));
  assert.equal(hidden.file, null);
  assert.equal(CS.waitingWords(hidden), "S1 E4 is on its way to your library (40 %). It plays on this TV once it has finished.");
  assert.equal(CS.waitingTarget(target, catalog(listed(1, 4, "downloading")), list, null).file, null);
  // Ready has no words (Play just plays it).
  assert.equal(CS.waitingWords({ season: 1, episode: 4, state: "ready", file: list[0] }), "");
});

// ----- the paths around it stay as they were (Up next's next episode, resume)

test("regression: ready by the server's word still plays S1 E4, and a part-watched episode still resumes", async () => {
  const ready = await tv({ library: [group(files())], answers: answers(listed(1, 4, "downloading"),
    display(status("ready", { media_id: 14, progress: 1 }))) });
  await title(ready);
  assert.deepEqual(buttons(ready), ["PlayS1 E4", "My List"]);
  assert.equal(note(ready), "");
  assert.equal(season(ready), "Season 1");
  await ready.key("ok");
  assert.deepEqual(hls(ready), ["/api/media/14/hls"]);
  const part = files().map((f) => (f.media.id === 21 ? ep(21, 2, 1, 43, 180, 1300) : f));
  const t = await tv({ library: [group(part)], answers: Object.assign(answers(listed(1, 4, "downloading"), undefined),
    { "/api/playback/21": { position: 43, duration: 180, updated_at: 1300, server_time: 1301 } }), info: { duration: 180 } });
  await title(t);
  assert.deepEqual(buttons(t), ["ResumeS2 E1 · 0:43", "Start over", "My List"]);
  assert.equal(season(t), "Season 2");
  assert.equal(t.asked(/\/display$/).length, 0, "nothing to ask: it resumes");
});
