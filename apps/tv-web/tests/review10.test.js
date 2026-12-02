// Day 10 review fixes (clearstream-nas/docs/PLAY-NOW.md "Day 10 review fixes", R10-1): the TV title page kept the
// previous show's episode list. Open show A, Back, open show B: until B's list came back, CS.showTarget read A's
// list for B's files, so Play named the wrong episode ("Next: S1 · E4 not downloaded") with the focus on it, and the
// saved point was asked for the file that guess picked, not the one Play opens in the end ("Play" at 0:00 while
// Continue watching said "10 min left", U9-9 again).
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv } = require("./tv_harness.js");

const A = { id: "tt1000001", title: "Show A", kind: "series" };
const B = { id: "tt1000002", title: "Show B", kind: "series" };
const n2 = (x) => String(x).padStart(2, "0");
function ep(show, id, season, episode, position, duration, playedAt) {
  return { season, episodes: [episode], position, duration, played_at: playedAt || 0, hidden: false,
    media: { id, title: show + " S" + n2(season) + "E" + n2(episode), kind: "video", size: 1,
      rel_path: show + "/Season " + n2(season) + "/" + show + " S" + n2(season) + "E" + n2(episode) + ".mkv" } };
}
const listing = (pairs) => pairs.map(([season, episode]) => ({ season, episode, title: "Episode " + episode, released: "2018-01-01" }));
// A: one season of six. B: S1 E1-E3 and S2 E1, all here; S1 E3 watched to the end last. B's own list goes on to
// S2 E1 (here, 10 minutes in by the server's point; the library list, a minute old, still says 0); A's list would
// make it S1 E4, which B doesn't have.
const showA = { kind: "series", name: "Show A", title: A, files: [ep("Show A", 101, 1, 1, 0, 1500), ep("Show A", 102, 1, 2, 0, 1500)] };
const showB = { kind: "series", name: "Show B", title: B, files: [ep("Show B", 201, 1, 1, 1500, 1500, 100),
  ep("Show B", 202, 1, 2, 1500, 1500, 200), ep("Show B", 203, 1, 3, 1500, 1500, 300), ep("Show B", 211, 2, 1, 0, 1500)] };
const catalogA = listing([[1, 1], [1, 2], [1, 3], [1, 4], [1, 5], [1, 6]]);
const catalogB = listing([[1, 1], [1, 2], [1, 3], [2, 1], [2, 2]]);

function setup(holdB) {
  let releaseB = null;
  const answers = {
    "/api/entertainment/title/series/tt1000001": A, "/api/entertainment/title/series/tt1000002": B,
    "/api/library/series/tt1000001/episodes": { episodes: catalogA },
    "/api/library/series/tt1000002/episodes": holdB ? () => new Promise((resolve) => { releaseB = () => resolve({ episodes: catalogB }); })
      : { episodes: catalogB },
    "/api/playback/211": { position: 600, duration: 1500, updated_at: 1000, server_time: 1001 },
  };
  return { answers, release: async (t) => { releaseB(); await t.flush(); await t.flush(); } };
}
const buttons = (t) => t.H.screens.title.el.querySelector(".t-actions").children.map((b) => b.textContent);
async function open(t, group) {
  const lib = t.H.lib.items.filter((it) => it.title.id === group.title.id)[0];
  t.H.show("title", { entry: { title: group.title, lib, name: lib.name } });
  await t.flush();
}
const hls = (t) => t.requests.filter((r) => /\/hls$/.test(r.path)).map((r) => r.path);

test("R10-1: show B's title page never shows show A's next episode, and OK before B's list plays B's own", async () => {
  const s = setup(true);
  const t = await tv({ library: [showA, showB], answers: s.answers, info: { duration: 1500 } });
  await open(t, showA);
  assert.deepEqual(buttons(t), ["PlayS1 E1", "My List"], "show A on its own"); // day 11 (U11-5): the web's form
  await t.key("back");
  await open(t, showB); // B's list is held: the page is drawn without it
  // Was "Next: S1 · E4not downloaded" (A's list), with the focus on it.
  assert.deepEqual(buttons(t), ["PlayLoading…", "My List"]);
  assert.equal(t.H.nav.current, t.H.screens.title.el.querySelector(".t-actions").children[0], "the focus is on Play");
  await t.key("ok"); // pressed before B's list came back
  assert.deepEqual(hls(t), [], "nothing plays from a guess");
  const toast = t.document.body.querySelector(".toast");
  assert.ok(!toast || !/isn’t in your library/.test(toast.textContent), "no \"S1 · E4 isn't in your library\"");
  await s.release(t);
  assert.deepEqual(hls(t), ["/api/media/211/hls"], "the press played S2 E1, the episode B's own list names");
});

test("R10-1: the saved point is the one of the file Play opens (Resume from 9:57, not Play at 0:00)", async () => {
  const s = setup(false);
  const t = await tv({ library: [showA, showB], answers: s.answers, info: { duration: 1500 } });
  await open(t, showA);
  await t.key("back");
  await open(t, showB);
  // Was ["PlayS2 · E1", "My List"]: the point was asked for A's-list guess (none here: S1 E4), so the
  // minute-old library position (0) stood. Day 11 (U11-5): the saved point, in the web's form.
  assert.deepEqual(buttons(t), ["ResumeS2 E1 · 10:00", "Start over", "My List"]);
  assert.ok(t.asked(/\/api\/playback\/211$/).length >= 1, "asked for S2 E1's saved point");
});

test("R10-1: a title page opened first asks for the saved point once when the show's list agrees with the files", async () => {
  // No show before it: the first ask is for the files-only pick, and B's list names the same file (S2 E1).
  const s = setup(false);
  const t = await tv({ library: [showA, showB], answers: s.answers, info: { duration: 1500 } });
  await open(t, showB);
  assert.deepEqual(buttons(t), ["ResumeS2 E1 · 10:00", "Start over", "My List"]);
  assert.equal(t.asked(/\/api\/playback\/211$/).length, 1);
});
