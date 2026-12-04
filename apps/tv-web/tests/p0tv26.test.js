// Day 26, P0 TV team (clearstream-nas/docs/DOWNLOADS.md "Day 26: the TV plays a download"). The owner, on the Hisense:
// "if I start a pre-Fetch on my phone and then I open up that same page on the TV it shows it downloading instead of a
// play button and it won't allow me to play". Reproduced in a sandbox: the phone's Get & play of The Matrix played from
// the partial file ("Play · Waiting for sources · 40%. You can start watching now."), while the TV's title page, same
// account, had only My List and "Downloading to your library now. It plays on this TV once it has finished." The
// server's /api/library already listed the playable file in `downloading`; the TV read only `files`.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv } = require("./tv_harness.js");

const MATRIX = { id: "tt0133093", title: "The Matrix", kind: "movie", year: "1999" };
const SHOW = { id: "tt8100001", title: "Mr Halfway", kind: "series", year: "2018" };
// /api/library's card for a film whose only file is still downloading, as the sandbox's member got it (media 78661).
const matrix = (coming) => ({ key: "movie:tt0133093", kind: "movie", name: "The Matrix", year: "1999", title: MATRIX, files: [],
  downloading: coming === undefined ? [{ media: { id: 78661, title: "The Matrix (1999)", kind: "video", rel_path: "The Matrix (1999)", size: 69893866 },
    season: null, episodes: [], progress: 0.404, position: 0, duration: 0, label: "Waiting for sources" }] : coming });
const page = (t) => t.H.screens.title.el;
const buttons = (t) => page(t).querySelector(".t-actions").children.map((b) => b.textContent);
const note = (t) => page(t).querySelector(".t-note").textContent;
const hls = (t) => t.requests.filter((r) => /\/hls$/.test(r.path));
async function open(t, lib, title) {
  t.H.show("title", { entry: { title, lib, name: lib.name, year: lib.year } });
  await t.flush();
}

test("the owner's P0: a film still downloading that this account may play offers Play, and OK plays it", async () => {
  const lib = matrix();
  const t = await tv({ library: [lib], info: { duration: 8160, downloading: { fraction: 0.404, playable_seconds: 3296 } } });
  await open(t, lib, MATRIX);
  assert.deepEqual(buttons(t), ["Play", "My List"], "was [\"My List\"]: no Play");
  assert.equal(page(t).querySelector(".pill").textContent, "Waiting for sources", "the server's word, not always \"Downloading\"");
  assert.equal(note(t), "Waiting for sources · 40 %. You can watch what has downloaded so far.",
    "was \"Downloading to your library now. It plays on this TV once it has finished.\"");
  await t.key("ok");
  assert.match(hls(t).at(-1).path, /^\/api\/media\/78661\/hls$/, "the partial file plays, as on the phone");
});

test("hand-off: the phone's point on the downloading film is the TV's Resume, and the player starts there", async () => {
  const lib = matrix();
  const t = await tv({ library: [lib], position: 600, info: { duration: 8160, downloading: { fraction: 0.404, playable_seconds: 3296 } } });
  await open(t, lib, MATRIX);
  assert.deepEqual(buttons(t), ["Resumefrom 10:00", "Start over", "My List"]);
  await t.key("ok");
  const start = +/start=([\d.]+)/.exec(hls(t).at(-1).query)[1];
  assert.ok(start >= 590 && start <= 600, "the phone's 10:00, less the player's few seconds back: " + start);
});

test("a ready-ahead opening (primed, S1 E1 of a show) plays on the TV and says \"Ready to play\"", async () => {
  const ep1 = { media: { id: 501, title: "Mr Halfway S01E01", kind: "video", rel_path: "Mr Halfway S01/Mr Halfway S01E01.mkv", size: 4833700000 },
    season: 1, episodes: [1], progress: 0.04, position: 0, duration: 0, label: "Ready to play", resume: "ab".repeat(20) };
  const lib = { key: "series:tt8100001", kind: "series", name: "Mr Halfway", year: "2018", title: SHOW, files: [], downloading: [ep1] };
  const catalog = [1, 2, 3].map((e) => ({ season: 1, episode: e, title: "Episode " + e, released: "2018-09-25", status: e === 1 ? "downloading" : "missing" }));
  const t = await tv({ library: [lib], answers: { "/api/library/series/tt8100001/episodes": { episodes: catalog } },
    info: { duration: 1500, downloading: { fraction: 0.04, playable_seconds: 60 } } });
  await open(t, lib, SHOW);
  assert.deepEqual(buttons(t), ["PlayS1 E1", "My List"], "was \"Next: S1 E1 · downloading\", which played nothing");
  assert.equal(page(t).querySelector(".pill").textContent, "Ready to play", "it is paused on purpose: not \"Downloading\"");
  assert.equal(note(t), "Ready to play.");
  await t.key("ok");
  assert.match(hls(t).at(-1).path, /^\/api\/media\/501\/hls$/);
  // Review: the opening is paused at its 200 MB; Play resumes it first, as the phone's does, or it stops at 8:00 for good
  const paths = t.requests.map((r) => r.method + " " + r.path);
  const resumed = paths.indexOf("POST /api/torrents/" + "ab".repeat(20) + "/resume");
  assert.ok(resumed >= 0 && resumed < paths.findIndex((p) => /\/hls$/.test(p)), "the resume before the stream: " + paths.join(", "));
});

test("review guard: a downloading copy without the server's `resume` (not paused, or not this account's) is not resumed", async () => {
  const lib = matrix();
  const t = await tv({ library: [lib], info: { duration: 8160, downloading: { fraction: 0.404, playable_seconds: 3296 } } });
  await open(t, lib, MATRIX);
  await t.key("ok");
  assert.ok(hls(t).length && !t.requests.some((r) => /\/resume$/.test(r.path)), "no resume asked");
});

test("rule 13: another account's download (none of it listed for this one) still offers no Play, in true words", async () => {
  const lib = matrix([]);
  const t = await tv({ library: [lib] });
  await open(t, lib, MATRIX);
  assert.deepEqual(buttons(t), ["My List"]);
  assert.equal(page(t).querySelector(".pill").textContent, "Downloading", "no state of someone else's download");
  assert.equal(note(t), "Its download hasn’t finished yet. It plays on this TV once it has.", "not \"Downloading … now\"");
  await t.key("ok");
  assert.equal(hls(t).length, 0);
});
