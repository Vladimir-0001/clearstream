// Day 18 review fixes, TV and apps team (clearstream-nas/docs/PLAY-NOW.md "Day 18 review fixes: apps"). Item 1: the
// OK held to open a Continue card's menu repeats, and a repeat pressed the menu's Resume. Item 3: Hide and Undo match
// the row by what the server hides, in the lists as they are now (a Home refresh replaces them; a next-up row is a copy).
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, reply } = require("./tv_harness.js");

const SHOW = { id: "tt8100001", title: "Mr Halfway", kind: "series", year: "2018", backdrop: "b.jpg", episodes: [] };
const n2 = (x) => String(x).padStart(2, "0");
const media = (id, season, episode) => ({ id, title: "Mr Halfway S" + n2(season) + "E" + n2(episode), kind: "video", size: 1,
  mtime: 1, rel_path: "Mr Halfway (2018)/Season " + n2(season) + "/Mr Halfway S" + n2(season) + "E" + n2(episode) + ".mkv" });
const file = (id, season, episode, position) => ({ season, episodes: [episode], position: position || 0, duration: 1500, played_at: 0,
  hidden: false, media: media(id, season, episode) });
const library = () => [{ kind: "series", name: "Mr Halfway", year: "2018", title: SHOW, files: [file(23, 2, 3, 1500), file(15, 1, 5, 400)] }];
const entry = (extra) => Object.assign({ title: SHOW, show: "Mr Halfway", season: 2, episode: 4, episode_title: "Hard Rain",
  state: "missing", progress: null, released: "2019-03-01", words: "Next: S2 E4 · Hard Rain", status_words: "Not on your NAS yet",
  after_media_id: 23, played_at: 950, display: { title: "Mr Halfway", kind: "series", title_id: SHOW.id } }, extra);
const point = (id, playedAt, extra) => Object.assign({ media: media(id, 1, id), position: 300, duration: 1500, played_at: playedAt,
  display: { title: "Film " + id, kind: "movie" } }, extra);
const larkspur = () => point(31, 2000, { media: Object.assign(media(31, 2, 2), { title: "Larkspur S02E02" }), display: { title: "Larkspur", kind: "series", title_id: "tt8100002", subtitle: "S2 E2" } });

const home = (t) => t.H.screens.home.el;
const cards = (t) => {
  const row = home(t).querySelectorAll("section.row").filter((r) => r.getAttribute("data-row") === "continue")[0];
  return row ? row.querySelectorAll(".card") : [];
};
const labels = (t) => cards(t).map((c) => c.getAttribute("aria-label"));
const appEl = (t) => home(t).parentNode;
const modalButtons = (t) => (appEl(t).querySelector(".modal") ? appEl(t).querySelector(".modal").querySelectorAll(".btn").map((b) => b.textContent) : null);
const plays = (t, id) => t.requests.filter((r) => r.path === "/api/media/" + id + "/playback-info").length;
const deletes = (t) => t.requests.filter((r) => r.method !== "GET" && /^\/api\/playback\/\d+(\/restore)?$/.test(r.path)).map((r) => r.method + " " + r.path);
const HIDDEN_LARKSPUR = "Hidden Larkspur from Continue watching. OK: Undo";
// A request the test answers when it says (`go()`), to hold the server's answer across a Home refresh.
function held() {
  const h = { waiting: null };
  h.answer = () => new Promise((resolve) => { h.waiting = resolve; });
  h.go = (body) => { const w = h.waiting; h.waiting = null; w(body); };
  return h;
}
// What GET /api/playback answers now (a test changes it to what the server says after a Hide or an Undo).
async function homeWith(extra = {}) {
  const state = { points: [larkspur(), point(7, 900)] };
  // Larkspur S02E02 (31) is on the server though not in this library list: the fake server plays it (bugfinder #96: a 404
  // from it would be a file gone from the server, its own card).
  const t = await tv({ library: library(), media: [31], answers: Object.assign({ "/api/playback": () => state.points, "/api/playback/next-up": [entry()],
    "/api/playback/31/restore": reply(204, null), "/api/playback/23/restore": reply(204, null) }, extra) });
  t.state = state;
  return t;
}
// A remote that sends key releases (t.tap) and repeats while a key is held: OK down, its repeats every 100 ms.
async function holdOk(t, ms, repeatFlag = true) {
  await t.key("ok");
  for (let at = 0; at < ms; at += 100) { await t.advance(100); await t.key("ok", { repeat: repeatFlag }); }
}

// ----- item 1

test("item 1: the held OK's repeats after the menu opens press nothing (before: Resume played)", async () => {
  const t = await homeWith();
  await t.tap("left"); // this TV sends key releases
  assert.equal(t.H.nav.current.getAttribute("aria-label"), "Continue Larkspur");
  await holdOk(t, 1200); // six repeats after the menu opened at 600 ms
  assert.deepEqual(modalButtons(t), ["Resume", "Hide from Continue watching", "Cancel"], "before the fix: the menu closed, Resume ran");
  assert.equal(plays(t, 31), 0, "nothing played while OK is still held");
  assert.equal(t.screen(), "home");
  assert.equal(t.focused().text, "Resume");
  await t.keyup("ok");
  assert.equal(plays(t, 31), 0, "the release plays nothing either");
  assert.deepEqual(modalButtons(t), ["Resume", "Hide from Continue watching", "Cancel"]);
  await t.tap("ok"); // a fresh press on Resume does what it says
  assert.equal(t.screen(), "player");
  assert.equal(plays(t, 31), 1);
});

test("item 1: a TV whose repeats don't say so (repeat: false) is held off the same way, till the release", async () => {
  const t = await homeWith();
  await t.tap("left");
  await holdOk(t, 1000, false);
  assert.deepEqual(modalButtons(t), ["Resume", "Hide from Continue watching", "Cancel"]);
  assert.equal(plays(t, 31), 0);
  await t.keyup("ok");
  await t.tap("right");
  await t.tap("ok"); // Hide
  assert.deepEqual(deletes(t), ["DELETE /api/playback/31"]);
  assert.equal(plays(t, 31), 0);
});

test("item 1: a release this TV lost costs one press of another key, never a play", async () => {
  const t = await homeWith();
  await t.tap("left");
  await holdOk(t, 800);
  assert.deepEqual(modalButtons(t), ["Resume", "Hide from Continue watching", "Cancel"]);
  // No keyup for OK. The next key (Right) shows OK is up: it moves the focus, and OK then acts.
  await t.tap("right");
  assert.equal(t.focused().text, "Hide from Continue watching");
  await t.tap("ok");
  assert.deepEqual(deletes(t), ["DELETE /api/playback/31"]);
  assert.equal(plays(t, 31), 0);
});

test("item 1 guard (the family's path): a short OK with repeats still plays on its release; no releases: on the press", async () => {
  const t = await homeWith();
  await t.tap("left");
  await t.key("ok");
  await t.advance(100);
  await t.key("ok", { repeat: true }); // a quick press can repeat once
  await t.advance(100);
  await t.keyup("ok");
  assert.equal(t.screen(), "player", "Continue watching plays on a short press");
  assert.equal(plays(t, 31), 1);
  assert.equal(modalButtons(t), null);
  const quiet = await homeWith(); // a TV that sends no releases
  await quiet.key("ok");
  assert.equal(quiet.screen(), "player");
  assert.equal(plays(quiet, 31), 1);
});

// ----- item 3

test("item 3: Undo while a Home refresh redraws the row brings the card back (before: until the next load)", async () => {
  const restore = held();
  const t = await homeWith({ "/api/playback/31/restore": () => restore.answer() });
  await t.key("info");
  await t.key("right");
  await t.key("ok"); // Hide
  t.state.points = [point(7, 900)]; // the server hid it
  assert.equal(labels(t)[0], HIDDEN_LARKSPUR);
  await t.key("ok"); // Undo: the restore is on its way
  t.H.screens.home.load(false); // a refresh (back to Home, or the 60 s one) answers while it is
  await t.flush();
  // Day 19 (item 2): the refresh keeps the Undo tile in its place (day 18 dropped it here).
  assert.deepEqual(labels(t), [HIDDEN_LARKSPUR, "Mr Halfway, Next: S2 E4 · Hard Rain · Not on your NAS yet", "Continue Film 7"]);
  t.state.points = [larkspur(), point(7, 900)]; // the server restored it
  restore.go(reply(204, null));
  await t.flush();
  assert.equal(labels(t)[0], "Continue Larkspur", "the restored card is back at once, as the server has it");
  assert.equal(labels(t).length, 3);
});

test("item 3: a Hide the server answers after a refresh redrew the card hides the card drawn now", async () => {
  const del = held();
  const t = await homeWith({ "/api/playback/31": (r) => (r.method === "DELETE" ? del.answer() : undefined) });
  await t.key("info");
  await t.key("right");
  await t.key("ok"); // Hide: the DELETE is on its way
  t.H.screens.home.load(false); // the refresh answered before the DELETE: Larkspur still listed
  await t.flush();
  assert.equal(labels(t)[0], "Continue Larkspur");
  t.state.points = [point(7, 900)];
  del.go(reply(204, null));
  await t.flush();
  assert.equal(labels(t)[0], HIDDEN_LARKSPUR, "before the fix: the card stayed, though the server had hidden it");
  await t.key("right"); // #300 r2: the tile goes at the press that leaves it
  await t.advance(300);
  assert.deepEqual(labels(t), ["Mr Halfway, Next: S2 E4 · Hard Rain · Not on your NAS yet", "Continue Film 7"]);
});

test("item 3: a hidden next-up card stays hidden when the row is drawn again (recommendations arriving)", async () => {
  const t = await homeWith();
  t.H.nav.current = cards(t)[1]; // the next-up card
  await t.key("info");
  await t.key("right");
  await t.key("ok");
  assert.deepEqual(deletes(t), ["DELETE /api/playback/23"]);
  const s = t.H.screens.home;
  s.render(s.resumeRows, s.watchlist, s.recs || null); // the draw the recommendations' arrival makes
  // Day 19 (item 2): the Undo tile stays in its place through the draw, and (#300 r2) goes at the press that leaves it.
  assert.deepEqual(labels(t), ["Continue Larkspur", "Hidden Mr Halfway from Continue watching. OK: Undo", "Continue Film 7"],
    "before the fix: the next-up card came back (its row is a copy)");
  await t.key("right");
  await t.advance(300);
  assert.deepEqual(labels(t), ["Continue Larkspur", "Continue Film 7"]);
});

test("item 3 guard: Undo on a next-up card brings it back where it was", async () => {
  const t = await homeWith();
  t.H.nav.current = cards(t)[1];
  await t.key("info");
  await t.key("right");
  await t.key("ok");
  await t.key("ok"); // Undo
  assert.deepEqual(deletes(t), ["DELETE /api/playback/23", "POST /api/playback/23/restore"]);
  assert.deepEqual(labels(t), ["Continue Larkspur", "Mr Halfway, Next: S2 E4 · Hard Rain · Not on your NAS yet", "Continue Film 7"]);
});
