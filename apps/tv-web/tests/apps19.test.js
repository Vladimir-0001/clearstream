// Day 19, apps team (clearstream-nas/docs/PLAY-NOW.md "Day 19: apps"). Item 2: a Home redraw keeps the Hidden tile,
// its Undo and its focus. Item 3: Up next and the end's save at the server's credits (GET /api/media/ID/credits), with
// day 18's last 25 s when the server has none.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, reply, series } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const SHOW = { id: "tt8100001", title: "Mr Halfway", kind: "series", year: "2018", backdrop: "b.jpg", episodes: [] };
const n2 = (x) => String(x).padStart(2, "0");
const media = (id, season, episode) => ({ id, title: "Mr Halfway S" + n2(season) + "E" + n2(episode), kind: "video", size: 1,
  mtime: 1, rel_path: "Mr Halfway (2018)/Season " + n2(season) + "/Mr Halfway S" + n2(season) + "E" + n2(episode) + ".mkv" });
const file = (id, season, episode, position) => ({ season, episodes: [episode], position: position || 0, duration: 1500, played_at: 0,
  hidden: false, media: media(id, season, episode) });
const library = () => [{ kind: "series", name: "Mr Halfway", year: "2018", title: SHOW, files: [file(23, 2, 3, 1500), file(15, 1, 5, 400)] }];
const point = (id, playedAt, extra) => Object.assign({ media: media(id, 1, id), position: 300, duration: 1500, played_at: playedAt,
  display: { title: "Film " + id, kind: "movie" } }, extra);
const larkspur = () => point(31, 2000, { media: Object.assign(media(31, 2, 2), { title: "Larkspur S02E02" }), display: { title: "Larkspur", kind: "series", title_id: "tt8100002", subtitle: "S2 E2" } });

const home = (t) => t.H.screens.home.el;
const cards = (t) => {
  const row = home(t).querySelectorAll("section.row").filter((r) => r.getAttribute("data-row") === "continue")[0];
  return row ? row.querySelectorAll(".card") : [];
};
const labels = (t) => cards(t).map((c) => c.getAttribute("aria-label"));
const deletes = (t) => t.requests.filter((r) => r.method !== "GET" && /^\/api\/playback\/\d+(\/restore)?$/.test(r.path)).map((r) => r.method + " " + r.path);
const plays = (t, id) => t.requests.filter((r) => r.path === "/api/media/" + id + "/playback-info").length;
const HIDDEN_LARKSPUR = "Hidden Larkspur from Continue watching. OK: Undo";
const FILM7 = "Continue Film 7";

async function homeWith() {
  const state = { points: [larkspur(), point(7, 900), point(8, 800)] };
  const t = await tv({ library: library(), answers: { "/api/playback": () => state.points, "/api/playback/next-up": [],
    "/api/playback/31/restore": reply(204, null) } });
  t.state = state;
  return t;
}
// Info on the focused Larkspur card, then Hide (the menu's second item); the server then lists the rest.
async function hideLarkspur(t) {
  assert.equal(t.H.nav.current.getAttribute("aria-label"), "Continue Larkspur");
  await t.key("info");
  await t.key("right");
  await t.key("ok");
  t.state.points = [point(7, 900), point(8, 800)];
  assert.deepEqual(labels(t), [HIDDEN_LARKSPUR, FILM7, "Continue Film 8"]);
  assert.equal(t.H.nav.current.getAttribute("aria-label"), HIDDEN_LARKSPUR);
}
const redraw = async (t) => { t.H.screens.home.load(false); await t.flush(); }; // a Home refresh (back to Home, the 60 s one)

// ----- item 2

test("item 2: a Home refresh after a Hide keeps the Hidden tile in its place, with the focus (before: dropped, focus moved)", async () => {
  const t = await homeWith();
  await hideLarkspur(t);
  await t.advance(1000);
  await redraw(t);
  assert.deepEqual(labels(t), [HIDDEN_LARKSPUR, FILM7, "Continue Film 8"], "before: the tile went and Film 7 led the row");
  assert.equal(t.H.nav.current.getAttribute("aria-label"), HIDDEN_LARKSPUR, "the focus stays on Undo");
  await t.key("ok"); // Undo, from the redrawn tile
  assert.deepEqual(deletes(t), ["DELETE /api/playback/31", "POST /api/playback/31/restore"]);
  assert.deepEqual(labels(t), ["Continue Larkspur", FILM7, "Continue Film 8"]);
  assert.equal(t.H.nav.current.getAttribute("aria-label"), "Continue Larkspur", "the restored card has the focus");
});

test("item 2: the redrawn tile still folds when its 6 s are up, the focus to its neighbour", async () => {
  const t = await homeWith();
  await hideLarkspur(t);
  await t.advance(3000);
  await redraw(t);
  const s = t.H.screens.home;
  s.render(s.resumeRows, s.watchlist, { for_you: [], explore: [] }); // recommendations arriving: a second redraw
  assert.deepEqual(labels(t), [HIDDEN_LARKSPUR, FILM7, "Continue Film 8"]);
  await t.advance(3100); // 6.1 s after the Hide, whatever the redraws
  assert.deepEqual(labels(t), [FILM7, "Continue Film 8"]);
  assert.equal(t.H.nav.current.getAttribute("aria-label"), FILM7);
  await t.advance(10000);
  await redraw(t);
  assert.deepEqual(labels(t), [FILM7, "Continue Film 8"], "a folded tile never comes back");
});

test("item 2: a refresh asked before the Hide (still listing Larkspur) shows the tile, not the card", async () => {
  const t = await homeWith();
  await hideLarkspur(t);
  t.state.points = [larkspur(), point(7, 900), point(8, 800)]; // an answer from before the DELETE
  await redraw(t);
  assert.deepEqual(labels(t), [HIDDEN_LARKSPUR, FILM7, "Continue Film 8"]);
});

test("item 2 guard: with the focus elsewhere, a redraw keeps the tile and leaves the focus where it is", async () => {
  const t = await homeWith();
  await hideLarkspur(t);
  t.H.nav.current = cards(t)[1]; // the remote moved on to Film 7 (the harness has no layout for arrows on Home)
  assert.equal(t.H.nav.current.getAttribute("aria-label"), FILM7);
  await redraw(t);
  assert.deepEqual(labels(t), [HIDDEN_LARKSPUR, FILM7, "Continue Film 8"]);
  assert.equal(t.H.nav.current.getAttribute("aria-label"), FILM7);
  await t.tap("ok"); // Continue watching still plays at once (the family's path)
  assert.equal(t.screen(), "player");
  assert.equal(plays(t, 7), 1);
});

// ----- item 3

const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" });
// Episode 11 of a 3-episode season (12 is next), 1300 s long; the server's credits answer for it.
async function episode(credits) {
  const answers = credits === undefined ? {} : { "/api/media/11/credits": credits };
  const t = await tv({ library: [series(11, 3)], info: { duration: 1300, mode: "remux" }, session: vod, answers });
  await t.open(11, { startAt: 0 });
  await t.answer();
  await t.manifest();
  return t;
}
const creditAsks = (t) => t.asked(/\/api\/media\/11\/credits$/).length;
async function closeAt(t, at) {
  await t.advance(1100); // the checkpoint's 1 s
  await t.plays(at);
  await t.key("back");
  await t.advance(100);
  if (t.screen() === "player") { await t.key("back"); await t.advance(100); } // the first Back put the Up next card away
  return t.saves().filter((r) => r.path === "/api/playback/11").pop().body;
}

test("item 3: Up next comes at the server's credits, and a close there saves the end (before: 25 s before the end only)", async () => {
  const t = await episode({ start: 1180, duration: 1300 });
  await t.plays(600);
  assert.equal(creditAsks(t), 0, "not asked mid-episode (the NAS samples the file's end on the first ask)");
  await t.plays(1100); // 200 s left: asked now
  assert.equal(creditAsks(t), 1);
  assert.equal(t.upnext(), "", "before the credits: no card");
  await t.plays(1190);
  assert.match(t.upnext(), /Up next/, "before day 19: no card at 110 s left");
  const body = await closeAt(t, 1195);
  assert.deepEqual([body.position, body.duration], [1300, 1300], "watched: the show's Play moves on");
  assert.equal(creditAsks(t), 1, "asked once");
});

test("item 3 guards: no credits, an older server, or implausible credits keep the last 25 s; mid-episode saves as watched", async () => {
  for (const [credits, why] of [[{ start: null, duration: 1300 }, "none found"], [undefined, "no route (404)"],
    [{ start: 1000, duration: 1300 }, "300 s left is under the 85 % floor"], [{ start: 1295, duration: 1300 }, "5 s left"]]) {
    const t = await episode(credits);
    await t.plays(1100);
    await t.plays(1200);
    assert.equal(t.upnext(), "", why + ": no card at 100 s left");
    assert.equal((await closeAt(t, 1200)).position, 1200, why);
  }
  const t = await episode({ start: 1180, duration: 1300 });
  assert.equal((await closeAt(t, 600)).position, 600, "the hand-off point mid-episode is the point watched");
  const late = await episode({ start: null });
  await late.plays(1290);
  assert.match(late.upnext(), /Up next/, "day 18's window still works");
});

test("item 3: the rules (CS.upNextDue, CS.watchPoint) with and without credits", () => {
  assert.deepEqual([CS.upNextDue(1179, 1300, 1180), CS.upNextDue(1180, 1300, 1180), CS.upNextDue(1280, 1300, null)], [false, true, true]);
  assert.equal(CS.watchPoint(1190, 1300, true, 1180), 1300);
  assert.equal(CS.watchPoint(1190, 1300, false, 1180), 1190, "no next episode: as watched");
  assert.equal(CS.watchPoint(1190, 1300, true, null), 1190, "no credits: day 18's 25 s");
  assert.equal(CS.creditsUsable(100, 90), false, "a 100 s episode never uses credits (the web's 120 s)");
});
