// Bugfinder #280: "Get another copy" could hand back the release that just failed to play. The TV's Get & play
// (CS.getPlayRun) passes `o.skip`, the library paths of copies that won't play, as the lookup's `skip`; the server
// leaves their releases out and counts them (`skipped`). With nothing else left the words say so, in a few words.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const CS = require("../www/js/core.js");

const TITLE = { id: "tt0000001", kind: "movie", title: "Sandbox Film" };
function run(found, skip) {
  const asked = [], said = [];
  const o = { title: TITLE, target: null, alive: () => true, say: (w) => said.push(w), skip,
    api: async (path) => { asked.push(path); if (path.includes("/releases/")) return found; throw Object.assign(new Error("no"), { status: 500 }); } };
  return CS.getPlayRun(o).then((media) => ({ media, asked, said }));
}

test("#280: the lookup carries the failed copy's path; with no other copy it says so", async () => {
  const r = await run({ complete: true, sources: 1, play_order: [], packs: [], skipped: 1 }, ["Movies/Film.2010/Film.2010.mkv"]);
  assert.equal(r.media, null);
  assert.ok(r.asked[0].endsWith("&skip=Movies%2FFilm.2010%2FFilm.2010.mkv"), r.asked[0]);
  assert.equal(r.said.at(-1), "No other copy found right now.");
});

test("#280 guard: a plain Get & play sends no skip and keeps its words", async () => {
  const r = await run({ complete: true, sources: 1, play_order: [], packs: [] });
  assert.ok(!r.asked[0].includes("skip="));
  assert.equal(r.said.at(-1), "No copy found right now. Try again later.");
});

test("#280 r1 nit: a season pack left over is not 'No other copy found'", async () => {
  const r = await run({ complete: true, sources: 1, play_order: [], packs: [{ title: "Show.S01.1080p", seeders: 9 }], skipped: 1 }, ["Shows/Show/S01E01.mkv"]);
  assert.ok(!r.said.includes("No other copy found right now."), r.said.join(" | "));
});
