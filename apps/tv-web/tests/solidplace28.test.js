"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, reply } = require("./tv_harness.js");

const START = 1_700_000_000_000; // tv_harness's clock
const SHOW = { id: "tt7000041", title: "VIP", kind: "series", year: "2024" };
const n2 = (x) => String(x).padStart(2, "0");
const DURATION = 2700;
function ep(id, episode, position, playedAt, season) {
  return { season: season || 2, episodes: [episode], position: position || 0, duration: DURATION, played_at: playedAt || 0, hidden: false,
    media: { id, title: "VIP S0" + (season || 2) + "E" + n2(episode), kind: "video", size: 1, mtime: 1, rel_path: "VIP (2024)/Season 0" + (season || 2) + "/VIP S0" + (season || 2) + "E" + n2(episode) + ".mkv" } };
}
const show = (files) => ({ kind: "series", name: "VIP", year: "2024", title: SHOW, files });
const display = (id, episode) => ({ kind: "series", title: "VIP", title_id: SHOW.id, subtitle: "S2 · E" + episode + " · Part " + episode, next: null });
const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: +((/start=([\d.]+)/.exec(r.query) || [])[1] || 0), timeline: "vod" });
const busy = () => reply(429, { detail: "Too many requests" });
const continueCards = (t) => t.H.screens.home.el.querySelectorAll(".card").filter((c) => /^Continue/.test(c.getAttribute("aria-label")));
const subs = (t) => continueCards(t).map((c) => c.querySelector(".sub").textContent);
const buttons = (t) => t.H.screens.title.el.querySelector(".t-actions").children.map((b) => b.textContent);
const aRow = (id, episode, position) => ({ media: ep(id, episode).media, position, duration: DURATION, played_at: START / 1000 - 60, display: display(id, episode) });
const BEE_PATHS = ["/api/playback", "/api/entertainment/watchlist", "/api/library", "/api/playback/next-up", "/api/entertainment/recommendations"];
const RECS = { personalized: true, for_you: [SHOW], explore: [] };
const PLAYER = { session: vod, position: 0, info: { duration: DURATION, mode: "remux" } };
const token = (r) => r.headers["X-CSRF-Token"];
const startOf = (r) => +((/start=([\d.]+)/.exec(r.query) || [])[1] || 0);

async function titlePage(t) {
  const lib = t.H.lib.items[0];
  t.H.show("title", { entry: { title: SHOW, lib, name: lib.name, year: lib.year } });
  await t.flush(); await t.flush();
}
// A's session ends (a Continue ask answers 401; nobody else linked: the sign-in form), and bee signs in on a busy
// server: every one of bee's asks 429 (`extra`: more of bee's answers).

// Solid case 2 (12-28; clearstream-nas/docs/notes/playback/lost-places.md): a place that didn't
// change keeps the time it was really watched. The TV kept the stamp of a pause whose save was on its way or
// accepted, but not of one whose save failed: Back then stamped the same place with the closing time, which would
// write over a place saved on another screen during the pause. Rendered through the app's own screens (tv_harness).
async function pausedThenBack(failPause) {
  const answers = { "/api/media/42/display": display(42, 2) };
  const t = await tv(Object.assign({ library: [show([ep(41, 1), ep(42, 2, 600, START / 1000 - 60), ep(43, 3)])], answers }, PLAYER));
  let failing = false;
  answers["/api/playback/42"] = (r) => (r.method === "PUT" ? (failing ? reply(503, { detail: "Your NAS is busy." }) : reply(204, null))
    : { position: 600, duration: DURATION, updated_at: t.now() / 1000 - 5, server_time: t.now() / 1000 });
  await titlePage(t);
  t.H.nav.current = t.H.screens.title.el.querySelector(".t-actions").children[0];
  await t.key("ok");
  await t.flush(); await t.flush();
  await t.answer();
  await t.manifest();
  await t.plays(640);
  await t.advance(16000);
  failing = failPause;
  const mark = t.requests.length;
  await t.plays(700); // a new place since the last save
  await t.key("pause");
  await t.flush(); await t.advance(30000); // paused 30 s; another screen could save meanwhile
  await t.key("back");
  await t.flush(); await t.flush();
  failing = false;
  await t.advance(20000);
  const puts = t.requests.slice(mark).filter((r) => r.method === "PUT" && r.path === "/api/playback/42");
  return puts.map((r) => ({ position: r.body.position, observed_at: r.body.observed_at, at: r.at }));
}

test("Solid case 2: Back on a paused film whose pause save failed keeps the time it was watched", async () => {
  const puts = await pausedThenBack(true);
  assert.ok(puts.length >= 2, "the pause's save, then Back's: " + JSON.stringify(puts));
  const first = puts[0];
  const same = puts.filter((p) => p.position === first.position);
  assert.equal(same.length, puts.length, "the place didn't change");
  for (const p of same) assert.ok(Math.abs(p.observed_at - first.observed_at) < 0.01, `stamped when it was watched, not ${Math.round(p.observed_at - first.observed_at)} s later (before: Back's closing time)`);
});

test("Solid case 2 guard: the same with the pause's save accepted: one time, as before", async () => {
  const puts = await pausedThenBack(false);
  assert.ok(puts.length >= 1);
  for (const p of puts) assert.ok(Math.abs(p.observed_at - puts[0].observed_at) < 0.01);
});
