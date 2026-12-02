// Day 15, apps team (clearstream-nas/docs/PLAY-NOW.md "Day 15: apps", D14-9): one next-episode rule with the server.
// Day-14 device QA 2: S1 E1-E3 watched to the end, S1 E4 aired but not on the NAS, S2 E1 on it. The server's /display
// `next` was S2 E1, Android said "Start over S1 E1", and this TV page said "Next: S1 E4 not downloaded" and played
// nothing. The page now asks the server where the next episode is (/display `next_status` of the file watched to the
// end): ready, play it; downloading, say it's on its way (how far); missing, say so and offer the next one on the NAS.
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
// S1 E1-E3 watched to the end (E3 last); S1 E4 not here; S2 E1 here, never played.
const files = () => [ep(11, 1, 1, 180, 180, 1000), ep(12, 1, 2, 180, 180, 1100), ep(13, 1, 3, 180, 180, 1200), ep(21, 2, 1)];
const listed = (s, e, status, ids) => ({ season: s, episode: e, title: "Episode " + e, released: "2018-09-25", status, media_ids: ids || [] });
const catalog = (e4) => [listed(1, 1, "ready", [11]), listed(1, 2, "ready", [12]), listed(1, 3, "ready", [13]), e4, listed(2, 1, "ready", [21])];
const status = (state, extra) => Object.assign({ season: 1, episode: 4, title: "Episode 4", state, media_id: null, progress: null, released: "2018-09-25" }, extra);
const NEXT = { media_id: 21, season: 2, episode: 1, last: 1, title: "Mr Halfway", subtitle: "S2 · E1 · Episode 1" };

// ----- the rule (core)

test("D14-9 rule: missing → the next one on the NAS; downloading → how far; ready → its file; no answer → the list", () => {
  const list = files();
  const target = CS.showTarget(list, catalog(listed(1, 4, "missing")));
  assert.equal(target.file, null);
  assert.equal(target.after.media.id, 13, "the file watched to the end, whose /display speaks for S1 E4");
  const missing = CS.waitingTarget(target, catalog(listed(1, 4, "missing")), list, { next: NEXT, next_status: status("missing") });
  assert.deepEqual([missing.state, missing.instead.season, missing.instead.episode, missing.instead.file.media.id], ["missing", 2, 1, 21]);
  assert.equal(CS.waitingWords(missing), "S1 E4 isn’t in your library yet, so Play starts S2 E1, the next one you have.");
  // Downloading: nothing to play; the server's progress in the words.
  const coming = CS.waitingTarget(target, catalog(listed(1, 4, "missing")), list, { next: NEXT, next_status: status("downloading", { progress: 0.4 }) });
  assert.deepEqual([coming.state, coming.file, coming.instead], ["downloading", null, null]);
  assert.equal(CS.waitingWords(coming), "S1 E4 is on its way to your library (40 %). It plays on this TV once it has finished.");
  // Ready by the server's word (the library list was a minute old): its file.
  const ready = CS.waitingTarget(target, catalog(listed(1, 4, "missing")), list, { next: NEXT, next_status: status("ready", { media_id: 14, progress: 1 }) });
  assert.deepEqual([ready.state, ready.file.media.id], ["ready", 14]);
  // No /display answer (an older server, a timeout): the show's list says the same states.
  assert.equal(CS.waitingTarget(target, catalog(listed(1, 4, "downloading")), list, null).state, "downloading");
  const fromList = CS.waitingTarget(target, catalog(listed(1, 4, "missing")), list, null);
  assert.equal(fromList.instead.file.media.id, 21, "the first file after S1 E4 on this TV's list");
  // Nothing after it on the NAS: day 14's words.
  const alone = CS.waitingTarget(target, catalog(listed(1, 4, "missing")), list.slice(0, 3), { next: null, next_status: status("missing") });
  assert.equal(alone.instead, null);
  // Day 27: the TV's main button is its Get & play (getplay27.test.js), so the words say what that press does.
  assert.equal(CS.waitingWords(alone), "S1 E4 isn’t in your library yet. Get & play plays it while it downloads, as soon as its opening is in.");
  // A target that has its file is no waiting at all.
  assert.equal(CS.waitingTarget(CS.showTarget(list.concat([ep(14, 1, 4)]), catalog(listed(1, 4, "ready", [14]))), [], list, null), null);
});

// ----- the title page

const group = (list) => ({ kind: "series", name: "Mr Halfway", year: "2018", title: SHOW, files: list });
const buttons = (t) => t.H.screens.title.el.querySelector(".t-actions").children.map((b) => b.textContent);
const note = (t) => t.H.screens.title.el.querySelector(".t-note").textContent;
async function title(t) {
  const lib = t.H.lib.items[0];
  t.H.show("title", { entry: { title: SHOW, lib, name: lib.name, year: lib.year } });
  await t.flush();
  await t.flush();
}
const answers = (e4, display) => ({ "/api/library/series/tt8100001/episodes": { episodes: catalog(e4) },
  "/api/entertainment/title/series/tt8100001": SHOW, "/api/media/13/display": display });

test("D14-9: S1 E4 missing and S2 E1 on the NAS: the page says so and Play opens S2 E1 (and warms it)", async () => {
  const t = await tv({ library: [group(files())], answers: answers(listed(1, 4, "missing"),
    { kind: "series", title: "Mr Halfway", season: 1, episode: 3, next: NEXT, next_status: status("missing") }) });
  await title(t);
  assert.equal(t.asked(/\/api\/media\/13\/display$/).length, 1, "asked the server about the episode after S1 E3");
  // Day 14: ["Next: S1 E4not downloaded", "My List"], and OK played nothing.
  assert.deepEqual(buttons(t), ["PlayS2 E1", "My List"]);
  assert.equal(note(t), "S1 E4 isn’t in your library yet, so Play starts S2 E1, the next one you have.");
  // D14-10's rule on the TV: the file the button plays is the one warmed.
  assert.deepEqual(t.requests.filter((r) => /\/warm$/.test(r.path)).map((r) => r.path), ["/api/media/21/warm"]);
  await t.key("ok");
  assert.match(t.requests.filter((r) => /\/hls$/.test(r.path)).at(-1).path, /\/api\/media\/21\/hls$/);
});

test("D14-9: S1 E4 on its way: the button and the words say how far, from the server's next_status", async () => {
  const t = await tv({ library: [group(files())], answers: answers(listed(1, 4, "downloading"),
    { kind: "series", title: "Mr Halfway", season: 1, episode: 3, next: NEXT, next_status: status("downloading", { progress: 0.4 }) }) });
  await title(t);
  // Day 14: "Next: S1 E4not downloaded" / "S1 E4 isn't in your library yet. Download it…", which wasn't true.
  assert.deepEqual(buttons(t), ["Next: S1 E4downloading · 40 %", "My List"]);
  assert.equal(note(t), "S1 E4 is on its way to your library (40 %). It plays on this TV once it has finished.");
  await t.key("ok");
  assert.equal(t.requests.filter((r) => /\/hls$/.test(r.path)).length, 0, "nothing plays: S2 E1 would skip S1 E4");
});

test("D14-9: no /display answer: the show's list decides, by the same rule", async () => {
  const t = await tv({ library: [group(files())], answers: answers(listed(1, 4, "missing"), undefined) });
  await title(t);
  assert.deepEqual(buttons(t), ["PlayS2 E1", "My List"]);
});
