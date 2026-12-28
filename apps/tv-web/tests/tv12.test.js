// Day 12, TV team (clearstream-nas/docs/PLAY-NOW.md "Day 12: TV page"): the day-12 user team's TV findings against
// production 0b6fc83 (scratchpad ut12_tvback.py, ut12_labels/).
// - U12-1: Continue watching's episode (saved at 1:34), Back ~0.3 s after OK: the TV saved 0:00 over 1:34 and the
//   episode left Continue watching. On native VOD (offset 0) MANIFEST_PARSED marked the position known with the
//   element still at its 0:00, before hls.js reached startPosition. A start that failed at once also wrote 0:00.
// - U12-4: one point, two times left: 85.9 s left read "1 min left" on the TV and "2 min left" on the web.
// - U12-5: a wrapped meta line started with "·" ("· 7 episodes", "· S2 · E2 · …"); and the same show was "7 episodes"
//   on the TV, "6 episodes + 1 special" on the web.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { tv } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const SHOW = { id: "tt8100001", title: "Mr Halfway", kind: "series", year: "2018", runtime: "25 min",
  genres: ["Comedy", "Crime", "Drama"], rating: "8.7" };
const n2 = (x) => String(x).padStart(2, "0");
function ep(id, season, episode, position, duration) {
  return { season, episodes: [episode], position: position || 0, duration: duration || 180, played_at: 0, hidden: false,
    media: { id, title: "Mr Halfway S" + n2(season) + "E" + n2(episode), kind: "video", size: 1, mtime: 1,
      rel_path: "Mr Halfway (2018)/Season " + n2(season) + "/Mr Halfway S" + n2(season) + "E" + n2(episode) + ".mkv" } };
}
// The user team's sandbox: S1 E1-E3, S2 E1-E3 and the special S00E01 "The Visitor" (7 files, 6 episodes + 1 special).
const show = () => ({ kind: "series", name: "Mr Halfway", year: "2018", title: SHOW, files: [ep(11, 1, 1), ep(12, 1, 2),
  ep(13, 1, 3), ep(21, 2, 1, 180), ep(22, 2, 2, 94.2, 180.07), ep(23, 2, 3), ep(9, 0, 1)] });
const ROW = { media: show().files[4].media, position: 94.2, duration: 180.07, display: { title: "Mr Halfway", kind: "series",
  subtitle: "S2 · E2 · Don’t Be a Stranger" } };
const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" });

async function home(extra = {}) {
  const t = await tv({ library: [show()], position: 94.2, info: { duration: 180.07, mode: "remux" }, session: vod,
    answers: Object.assign({ "/api/playback": [ROW], "/api/media/22/display": { kind: "series", title: "Mr Halfway", subtitle: ROW.display.subtitle, next: null } }, extra) });
  return t;
}
const continueCard = (t) => t.H.screens.home.el.querySelectorAll(".card").filter((c) => /^Continue/.test(c.getAttribute("aria-label")))[0];
async function openContinue(t) {
  const card = continueCard(t);
  assert.ok(card, "the episode's Continue card");
  t.H.nav.current = card;
  await t.key("ok"); // Continue watching plays at once
  assert.equal(t.screen(), "player");
  await t.answer();
  assert.match(t.sessions[0].query, /^start=91\.20&.*native_vod=true/, "the start: 3 s before the point, native VOD");
}

// ----- U12-1: Back before hls.js reaches the start

test("U12-1: Back 0.3 s after opening Continue watching (hls.js not at its start yet) saves nothing, not 0:00", async () => {
  const t = await home();
  await openContinue(t);
  await t.manifest(); // MANIFEST_PARSED; the element is still at its 0:00
  assert.equal(t.video().currentTime, 0);
  await t.advance(300, { answer: false });
  await t.key("back");
  await t.advance(1000, { answer: false });
  assert.equal(t.screen(), "home");
  // Was: PUT {"position":0} 0.03 s after Back; the point went 94.2 -> 0.0 and the episode left Continue watching.
  assert.deepEqual(t.saves().map((r) => r.body.position), [], "no save: the position was never known");
  assert.equal(t.storage.get("resume:viewer:22") ?? null, null, "no local checkpoint of 0:00 either");
});

test("U12-1: once the element is at its start, Back saves the point there (the 700 ms case, as before)", async () => {
  const t = await home();
  await openContinue(t);
  await t.manifest();
  await t.plays(91.2); // hls.js seeked to startPosition and plays
  await t.advance(400, { answer: false });
  await t.key("back");
  await t.advance(1000, { answer: false });
  const saved = t.saves().map((r) => r.body.position);
  assert.equal(saved.length, 1);
  assert.ok(Math.abs(saved[0] - 91.2) < 0.01, `saved ${saved[0]}`);
});

test("U12-1: a start that fails at once starts again at its start, not 0:00, and saves no 0:00", async () => {
  const t = await home();
  await openContinue(t);
  await t.manifest();
  // hls.js gives up on the playlist before reaching the start: "Reconnecting…", then a new load.
  t.client().raise({ type: t.Hls.ErrorTypes.NETWORK_ERROR, fatal: true, details: "manifestLoadError" });
  await t.flush();
  assert.equal(t.note(), "Reconnecting…");
  await t.advance(1500);
  assert.equal(t.sessions.length, 2, "a second session ask");
  // Was start=0.00: recover(now()) read the element's 0:00, so the episode started over and its next save wrote 0:00.
  assert.match(t.sessions[1].query, /^start=91\.20&/);
  await t.key("back");
  await t.advance(1000, { answer: false });
  assert.deepEqual(t.saves().map((r) => r.body.position), []);
});

test("U12-1: the viewer moving before the start is reached counts (a key from the start, then Back saves there)", async () => {
  const t = await home();
  await openContinue(t);
  await t.manifest();
  await t.key("left"); // OSD hidden: a 10 s step back, from where the film is (the start), not from the element's 0:00
  await t.advance(3000, { answer: false });
  const target = t.video().currentTime;
  assert.ok(Math.abs(target - 81.2) < 0.01, `the step went to ${target}, from the start (91.2)`);
  await t.key("back");
  await t.advance(1000, { answer: false });
  const saved = t.saves().map((r) => r.body.position);
  assert.ok(saved.length >= 1 && saved.every((p) => Math.abs(p - 81.2) < 0.01), `saved ${saved}`);
});

test("U12-1 guard: a ready position at the element's 0:00 never overwrites the start point", async () => {
  const t = await home();
  await openContinue(t);
  await t.manifest();
  await t.plays(91.2);
  await t.advance(20000, { answer: false });
  const before = t.saves().length;
  // Something put the element back to its 0:00 (a detach, a media recovery) with the position marked known.
  t.video().currentTime = 0;
  await t.key("back");
  await t.advance(1000, { answer: false });
  assert.ok(t.saves().slice(before).every((r) => r.body.position >= 1), "no 0:00 written");
});

// ----- U12-4: the same saved point should read the same on both screens.
const vm = require("node:vm");
const { between, fakePage } = require("../../../tests/player_harness.js");

function webLabels(row) {
  const { h } = fakePage();
  const web = vm.createContext({ h, icon: () => null, posterEl: () => h("div"), WIDE_CARD_SIZES: "", attachCardPreview() {} });
  vm.runInContext(between("function episodeText(", "// The watch point the player saves"), web);
  vm.runInContext(between("function libraryCard(", "// Hiding keeps the resume point"), web);
  vm.runInContext(between("function isResumable(", "function playButton("), web);
  vm.runInContext(between("const RESUME_FROM =", "\n"), web); // episodeSeen reads the player's resume floor
  const card = web.libraryCard(row.media, row);
  return { sub: card.querySelector(".card-meta").textContent, episode: web.episodeSeen(row).label };
}

for (const [seconds, label] of [[85.9, "2 min left"], [40, "40 sec left"], [60, "1 min left"]]) {
  test(`U12-4: TV and web show ${label} for ${seconds} seconds remaining`, async () => {
    const row = { ...ROW, duration: 180, position: 180 - seconds };
    const t = await home({ "/api/playback": [row] });
    const sub = "S2 E2 · Don’t Be a Stranger · " + label;
    assert.deepEqual(webLabels(row), { sub, episode: label });
    assert.equal(continueCard(t).querySelector(".sub").textContent, sub);
  });
}

// ----- U12-5: the meta line's separators, and the episode count

function separatorsEndTheirLine(meta) {
  // The "·" is inside the part before it (nowrap), and the only break opportunities are the spaces after it.
  const kids = meta.childNodes;
  kids.forEach((n, i) => {
    if (n.nodeType === 3) {
      assert.equal(n.textContent, " ");
      const prev = kids[i - 1];
      assert.ok(prev && prev.classList.contains("part") && prev.lastChild.classList && prev.lastChild.classList.contains("sep"),
        "a space follows a part that ends with its \"·\"");
    }
  });
  assert.equal(meta.children.filter((c) => c.classList.contains("sep")).length, 0, "no \"·\" of its own between parts");
  const parts = meta.querySelectorAll(".part");
  assert.equal(parts.at(-1).querySelector(".sep"), null, "the last part has none");
}

test("U12-5: the title page's line never starts with \"·\", and counts \"6 episodes + 1 special\" as the web", async () => {
  const t = await home();
  t.H.show("title", { entry: { title: SHOW, lib: t.H.lib.items[0], name: "Mr Halfway", year: "2018" } });
  await t.flush();
  const meta = t.H.screens.title.el.querySelector(".meta");
  separatorsEndTheirLine(meta);
  // Was "… · 7 episodes" (the files, the special included), and its second line read "· 7 episodes".
  assert.equal(meta.textContent, "In your library2018· 25 min· Comedy, Crime, Drama· ★ 8.7· 6 episodes + 1 special");
  const css = fs.readFileSync(path.join(__dirname, "..", "www", "css", "tv.css"), "utf8");
  assert.match(css, /\.meta \.part \{[^}]*white-space: nowrap/);
});

test("U12-5: Home's preview line (\"S2 · E2 · …\") ends a wrapped line with \"·\", not starts the next with it", async () => {
  const t = await home();
  t.H.screens.home.preview(continueCard(t)._entry);
  await t.advance(1000, { answer: false });
  const meta = t.H.screens.home.el.querySelector(".hero-info .meta") || t.H.screens.home.hero.meta;
  separatorsEndTheirLine(meta);
  assert.equal(meta.querySelectorAll(".part").at(-1).textContent, "S2 E2 · Don’t Be a Stranger"); // day 14
});

test("U12-5: the show's list (summary) counts once it's in, as the web's libraryEpisodes", async () => {
  const t = await home({ "/api/library/series/tt8100001/episodes": { episodes: [], summary: { ready: 5, specials_ready: 1 } } });
  t.H.show("title", { entry: { title: SHOW, lib: t.H.lib.items[0], name: "Mr Halfway", year: "2018" } });
  await t.flush();
  assert.match(t.H.screens.title.el.querySelector(".meta").textContent, /· 5 episodes \+ 1 special$/);
});

test("core: episodeCount and libraryEpisodes (the web's words: app.js episodeCount)", () => {
  assert.equal(CS.episodeCount({ episodes: 26, specials: 1 }), "26 episodes + 1 special");
  assert.equal(CS.episodeCount({ episodes: 1, specials: 0 }), "1 episode");
  assert.equal(CS.episodeCount({ episodes: 0, specials: 2 }), "2 specials");
  assert.equal(CS.episodeCount({ episodes: 0, specials: 0 }), "0 episodes");
  const files = show().files;
  assert.deepEqual(CS.libraryEpisodes(files, null), { episodes: 6, specials: 1 });
  // A second copy of an episode and a two-episode file: distinct episodes, as the web's fallback.
  const more = files.concat([ep(31, 1, 1), Object.assign(ep(32, 3, 1), { episodes: [1, 2] })]);
  assert.deepEqual(CS.libraryEpisodes(more, { episodes: [] }), { episodes: 8, specials: 1 });
  assert.deepEqual(CS.libraryEpisodes(files, { summary: { ready: 18, specials_ready: 0 } }), { episodes: 18, specials: 0 });
});
