// Day 41, episodes team (README "Day 41: Back shows what was just watched"): the user team on beta-202cff1 pressed Back
// from an episode and the title page and Home named the wrong one. Repro A: stopped S2 E1 at 10:19, every refresh GET
// answered 429, and the page said "Play S2 E1" and "My List" (not on it). Repro B: watched S2 E2 to 5:15, the library
// and playback GETs raced the close's PUT, and the page said "Resume S2 E1 · 10:26" while Home's Continue row showed
// E1 (and waited 14 s for a slow /api/library). Rendered through the app's own screens (tv_harness), not source regexes.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, reply } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const START = 1_700_000_000_000; // tv_harness's clock
const SHOW = { id: "tt7000041", title: "VIP", kind: "series", year: "2024" };
const n2 = (x) => String(x).padStart(2, "0");
const DURATION = 2700;
function ep(id, episode, position, playedAt) {
  return { season: 2, episodes: [episode], position: position || 0, duration: DURATION, played_at: playedAt || 0, hidden: false,
    media: { id, title: "VIP S02E" + n2(episode), kind: "video", size: 1, mtime: 1, rel_path: "VIP (2024)/Season 02/VIP S02E" + n2(episode) + ".mkv" } };
}
const show = (files) => ({ kind: "series", name: "VIP", year: "2024", title: SHOW, files });
const display = (id, episode) => ({ kind: "series", title: "VIP", title_id: SHOW.id, subtitle: "S2 · E" + episode + " · Part " + episode, next: null });
const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" });
const busy = () => reply(429, { detail: "Too many requests" });
const buttons = (t) => t.H.screens.title.el.querySelector(".t-actions").children.map((b) => b.textContent);
const continueCards = (t) => t.H.screens.home.el.querySelectorAll(".card").filter((c) => /^Continue/.test(c.getAttribute("aria-label")));
const rowIds = (t) => t.H.screens.home.el.querySelectorAll("section.row").map((s) => s.getAttribute("data-row"));

async function titlePage(t) {
  const lib = t.H.lib.items[0];
  t.H.show("title", { entry: { title: SHOW, lib, name: lib.name, year: lib.year } });
  await t.flush(); await t.flush();
}
// Play `id` to `at` seconds as the player does (a checkpoint saved), then Back.
async function watchThenBack(t, id, at, during) {
  await t.open(id);
  await t.answer();
  await t.manifest();
  await t.plays(at);
  await t.advance(1500);
  if (during) await during();
  await t.key("back");
  await t.flush(); await t.flush();
}

test("Repro A: Back from S2 E1 at 10:19 while every refresh answers 429: Resume S2 E1 · 10:19, still On My List", async () => {
  const answers = { "/api/entertainment/watchlist": [SHOW], "/api/media/41/display": display(41, 1) };
  const t = await tv({ library: [show([ep(41, 1, 300, START / 1000 - 3600), ep(42, 2), ep(43, 3)])], answers, session: vod,
    position: 300, info: { duration: DURATION, mode: "remux" } });
  await titlePage(t);
  assert.equal(buttons(t)[0], "ResumeS2 E1 · 5:00");
  assert.ok(buttons(t).includes("On My List"), buttons(t).join(" | "));
  await watchThenBack(t, 41, 619, async () => {
    await t.advance(61000); // the library this TV holds is a minute old: Back's refresh asks for it again
    // The server is busy: every GET the refresh makes answers 429 (the close's PUT still goes through).
    for (const p of ["/api/library", "/api/entertainment/watchlist", "/api/library/series/" + SHOW.id + "/episodes", "/api/entertainment/title/series/" + SHOW.id]) answers[p] = busy;
    answers["/api/playback/41"] = (r) => (r.method === "PUT" ? reply(204, null) : busy());
  });
  assert.equal(t.screen(), "title");
  assert.ok(t.saves().length >= 1, "the close saved its point");
  const point = t.saves().at(-1).body.position;
  assert.match(buttons(t)[0], /^ResumeS2 E1 · 10:/, "was \"PlayS2 E1\" on beta (the last point here): " + buttons(t).join(" | "));
  assert.equal(buttons(t)[0], "ResumeS2 E1 · " + CS.fmtTime(point));
  assert.ok(buttons(t).includes("On My List"), "was \"My List\" (the 429 read as an empty list): " + buttons(t).join(" | "));
});

test("Repro B: Back from S2 E2 at 5:15 while the library and /api/playback still say E1: Resume S2 E2 · 5:15", async () => {
  const asked = (position, playedAt) => (r) => (r.method === "PUT" ? reply(204, null)
    : { position, duration: DURATION, updated_at: playedAt, server_time: t.now() / 1000 });
  const answers = { "/api/media/42/display": display(42, 2),
    "/api/playback/41": asked(626, START / 1000 - 600), "/api/playback/42": asked(0, START / 1000 - 7200) };
  // E1 at 10:26 is the newest the library knows; the server's E2 point is the one from before the close's PUT.
  const t = await tv({ library: [show([ep(41, 1, 626, START / 1000 - 600), ep(42, 2), ep(43, 3)])], answers, session: vod,
    position: 0, info: { duration: DURATION, mode: "remux" } });
  await titlePage(t); // `t` above: the closures read it once the page asks
  assert.equal(buttons(t)[0], "ResumeS2 E1 · 10:26");
  await watchThenBack(t, 42, 315);
  assert.equal(t.screen(), "title");
  const point = t.saves().at(-1).body.position;
  assert.equal(buttons(t)[0], "ResumeS2 E2 · " + CS.fmtTime(point), "was \"ResumeS2 E1 · 10:26\": " + buttons(t).join(" | "));
  assert.ok(point >= 314 && point <= 317, "the point watched to: " + point);
});

test("Home: Back from S2 E2 with a slow /api/library and a stale, then busy, list: Continue shows E2 at once, My List stays", async () => {
  const e1Row = { media: ep(41, 1).media, position: 626, duration: DURATION, played_at: START / 1000 - 600, display: display(41, 1) };
  const answers = { "/api/playback": [e1Row], "/api/entertainment/watchlist": [SHOW], "/api/media/42/display": display(42, 2) };
  const t = await tv({ library: [show([ep(41, 1, 626, START / 1000 - 600), ep(42, 2), ep(43, 3)])], answers, session: vod,
    position: 0, info: { duration: DURATION, mode: "remux" } });
  assert.match(continueCards(t)[0].querySelector(".sub").textContent, /^S2 E1 /);
  assert.ok(rowIds(t).includes("mylist"), rowIds(t).join(" "));
  await watchThenBack(t, 42, 315, async () => {
    answers["/api/library"] = () => new Promise(() => {}); // a busy server's library (14 s on beta): never answers here
    answers["/api/entertainment/watchlist"] = busy;
  });
  assert.equal(t.screen(), "home");
  const cards = continueCards(t);
  assert.match(cards[0].querySelector(".sub").textContent, /^S2 E2 · Part 2 · /, "was S2 E1: " + cards.map((c) => c.getAttribute("aria-label")).join(" | "));
  assert.equal(cards.filter((c) => /VIP/.test(c.getAttribute("aria-label"))).length, 1, "one card for the show");
  assert.ok(rowIds(t).includes("mylist"), "My List stays after a 429 (was emptied): " + rowIds(t).join(" "));
  // The next answer that knows the PUT (newer than the close) wins over the TV's own word.
  answers["/api/playback"] = [Object.assign({}, e1Row, { media: ep(42, 2).media, position: 400, played_at: t.now() / 1000 + 5, display: display(42, 2) })];
  answers["/api/entertainment/watchlist"] = [];
  t.H.screens.home.load(false);
  await t.flush();
  assert.match(continueCards(t)[0].querySelector(".sub").textContent, /^S2 E2 · Part 2 · 39 min left$/);
  assert.ok(!rowIds(t).includes("mylist"), "an answered empty list is the truth");
});

test("core: the just-left point only for its person, 10 minutes, and only over an older word", () => {
  const left = { user: "viewer", id: 42, position: 315, duration: DURATION, played_at: START / 1000, at: START, media: ep(42, 2).media, display: display(42, 2) };
  assert.equal(CS.leftFresh(left, "viewer", START + 60000), left);
  assert.equal(CS.leftFresh(left, "someone", START + 60000), null, "another person's");
  assert.equal(CS.leftFresh(left, "viewer", START + CS.LEFT_MS), null, "10 minutes on: the server's word again");
  assert.equal(CS.leftFresh(null, "viewer"), null);
  const group = show([ep(41, 1, 626, START / 1000 - 600), ep(42, 2), ep(43, 3)]);
  const fixed = CS.withLeft(group, left);
  assert.notEqual(fixed, group);
  assert.equal(fixed.files[1].position, 315);
  assert.equal(group.files[1].position, 0, "the library's own objects stay as listed");
  assert.equal(CS.showTarget(fixed.files).episode, 2);
  const newer = show([ep(41, 1), ep(42, 2, 500, START / 1000 + 60), ep(43, 3)]);
  assert.equal(CS.withLeft(newer, left), newer, "a newer library point wins");
  const rows = [{ media: ep(41, 1).media, position: 626, duration: DURATION, played_at: START / 1000 - 600 }];
  assert.deepEqual(CS.rowsWithLeft(rows, left).map((r) => [r.media.id, r.position]), [[42, 315], [41, 626]]);
  assert.deepEqual(CS.rowsWithLeft(rows, Object.assign({}, left, { position: 2600 })).map((r) => r.media.id), [41], "finished: no row");
  assert.deepEqual(CS.rowsWithLeft([{ media: ep(42, 2).media, position: 500, duration: DURATION, played_at: START / 1000 + 9 }], left).map((r) => r.position), [500]);
});
