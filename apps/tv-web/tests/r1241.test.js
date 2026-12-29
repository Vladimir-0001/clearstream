// #1241 round 1 (the desk's review of #335 + #300 r2): four presses a slow answer could still lose, one test each.
// Each answer is held open (an answer that waits for the test), as a slow server or a busy NAS holds it. Elements are
// compared with ===, never assert.equal: a failing assert.equal prints the fake DOM's whole tree.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film, reply } = require("./tv_harness.js");

function gate() {
  let open;
  const held = new Promise((resolve) => { open = resolve; });
  return { held, open };
}
const modal = (t) => t.document.body.querySelector(".modal");
const media = (id) => ({ id, title: "Film " + id, kind: "video", size: 1, mtime: 1, rel_path: "Films/Film " + id + ".mkv" });
const point = (id) => ({ media: media(id), position: 300, duration: 1500, played_at: 5000 - id, display: { title: "Film " + id, kind: "movie" } });
const row = (t) => t.H.screens.home.el.querySelectorAll("section.row").filter((r) => r.getAttribute("data-row") === "continue")[0];
const focused = (t) => (t.H.nav.current ? t.H.nav.current.getAttribute("aria-label") || t.H.nav.current.textContent : "");
const tiles = (t) => row(t).querySelectorAll(".card").filter((c) => /^Hidden/.test(c.getAttribute("aria-label") || ""));

// Blocker 1: the merge with #325. A late title answer under an open dialog keeps the place the dialog's Back returns to
// by its key too, not only by its index.
test("#1241 r1: a late title answer under an open dialog keeps My List for its Back (merge with #325: the key is the place under it)", async () => {
  const g = gate();
  const t = await tv({ library: [film(1, "Sample")], position: 1200, answers: {
    "/api/entertainment/title/movie/tt0000001": async () => { await g.held; return { id: "tt0000001", kind: "movie", title: "Sample" }; } } });
  const page = t.H.screens.title;
  t.H.show("title", { entry: { title: { id: "tt0000001", kind: "movie", title: "Sample" }, lib: t.H.lib.items[0], name: "Sample" } });
  await t.flush();
  await t.key("right");
  assert.match(focused(t), /My List/);
  t.H.openModal("A question", "", [{ label: "Yes", primary: true, run: () => {} }, { label: "No", run: () => {} }]);
  g.open(); // Resume and Start over come: My List moves from the second button to the third
  await t.flush();
  assert.ok(page.el.querySelectorAll(".btn").some((b) => /Start over/.test(b.textContent)));
  assert.ok(modal(t), "the dialog is still open");
  await t.key("back");
  assert.ok(!modal(t));
  assert.match(focused(t), /My List/, "Back lands on My List (with the dialog's button as the key: whatever is now at its place)");
});

// Blocker 2: Hide, Back (Exit Static?), the library answers and redraws Home, Back. The redraw drew the Undo tile again
// while the dialog was open, and its Back went to the old tile, no longer on the page.
test("#1241 r1: Hide, Back, the library answers, Back: the focus is on the Undo tile drawn again, and Right goes to the next film", async () => {
  const g = gate();
  const t = await tv({ library: [film(1, "Sample")], answers: {
    "/api/library": async () => { await g.held; return { items: [film(1, "Sample")], total: 1 }; },
    "/api/playback": () => [1, 2, 3, 4, 5].map(point), "/api/playback/next-up": [], "/api/playback/2/restore": reply(204, null) } });
  assert.equal(focused(t), "Continue Film 1");
  await t.key("right");
  await t.key("info");
  await t.key("right");
  await t.key("ok"); // Hide Film 2
  await t.flush();
  assert.equal(focused(t), "Hidden Film 2 from Continue watching. OK: Undo");
  await t.key("back");
  assert.ok(modal(t), "Exit Static?");
  g.open(); // the library answers: Home draws its rows again, the tile with them
  await t.flush();
  await t.key("back");
  assert.ok(!modal(t));
  assert.equal(focused(t), "Hidden Film 2 from Continue watching. OK: Undo", "before: the old tile, no longer on the page");
  await t.key("right");
  assert.equal(focused(t), "Continue Film 3", "before: Right fell back to the page's first card");
});

// Blocker 3: an owned film opened from My List before the library's first answer. Play's press was dropped (no library
// group yet looked like a title not on the NAS).
test("#1241 r1: OK on Play before the library's first answer plays an owned My List film once the library says it is there", async () => {
  const g = gate();
  const t = await tv({ library: [film(1, "Sample")], answers: {
    "/api/library": async () => { await g.held; return { items: [film(1, "Sample")], total: 1 }; } } });
  t.H.show("title", { entry: { title: { id: "tt0000001", kind: "movie", title: "Sample" }, lib: null, name: "Sample" } });
  await t.flush();
  assert.match(t.H.screens.title.el.querySelector(".btn.primary").textContent, /Loading…/);
  await t.key("ok");
  g.open();
  await t.flush();
  assert.equal(t.screen(), "player", "before: the press was dropped and the page sat on Play");
});

// Round 2 (the desk): the page drawn before the library's answer keeps that drawing's Play until its title answer
// comes. A press on it after the library answered, while the title answer was still held, was dropped.
test("#1241 r2: the library answers, the title answer is held, OK on Play · Loading…: the owned film plays once it comes", async () => {
  const lg = gate(), tg = gate();
  const t = await tv({ library: [film(1, "Sample")], answers: {
    "/api/library": async () => { await lg.held; return { items: [film(1, "Sample")], total: 1 }; },
    "/api/entertainment/title/movie/tt0000001": async () => { await tg.held; return { id: "tt0000001", kind: "movie", title: "Sample" }; } } });
  t.H.show("title", { entry: { title: { id: "tt0000001", kind: "movie", title: "Sample" }, lib: null, name: "Sample" } });
  await t.flush();
  lg.open();
  await t.flush();
  assert.match(t.H.screens.title.el.querySelector(".btn.primary").textContent, /Loading…/, "the title answer is still held");
  await t.key("ok");
  tg.open();
  await t.flush();
  assert.equal(t.screen(), "player", "before: the press was dropped once the library had answered");
});

test("#1241 r1 guard: the same press on a title the library doesn't have starts nothing (Play never starts a Get & play)", async () => {
  const g = gate();
  const t = await tv({ library: [film(1, "Sample")], answers: {
    "/api/library": async () => { await g.held; return { items: [film(1, "Sample")], total: 1 }; },
    "/api/entertainment/title/movie/tt0000005": { id: "tt0000005", kind: "movie", title: "Elsewhere", year: 2020 } } });
  t.H.show("title", { entry: { title: { id: "tt0000005", kind: "movie", title: "Elsewhere" }, lib: null, name: "Elsewhere" } });
  await t.flush();
  await t.key("ok");
  g.open();
  await t.flush();
  assert.equal(t.screen(), "title");
  assert.ok(!t.H.screens.title.gp, "no Get & play started");
  assert.ok(!t.requests.some((r) => /\/releases\//.test(r.path) && /order=true/.test(r.query || "")), "no copy ordered");
});

// Blocker 4: Hide's DELETE answered after Home was left. Home's leaving had already dropped its tiles (dropHidden), so
// the late answer made an Undo tile that stayed on Home.
test("#1241 r1: a Hide answered after another film opened leaves no Undo tile on Home; the row has closed up", async () => {
  const g = gate();
  let ids = [1, 2, 3, 4, 5];
  const t = await tv({ library: [film(1, "Sample")], answers: {
    "/api/playback": () => ids.map(point), "/api/playback/next-up": [],
    "/api/playback/2": async (req) => { if (req.method === "DELETE") { await g.held; ids = ids.filter((i) => i !== 2); return reply(204, null); } return null; } } });
  await t.key("right");
  await t.key("info");
  await t.key("right");
  await t.key("ok"); // Hide Film 2: its DELETE held
  await t.flush();
  await t.key("right");
  const lib = t.H.lib.items[0];
  t.H.show("title", { entry: { title: lib.title, lib, name: lib.name, year: lib.year } }); // another film's page
  await t.flush();
  g.open();
  await t.flush();
  await t.key("back");
  await t.flush();
  assert.equal(t.screen(), "home");
  assert.equal(tiles(t).length, 0, "before: the late answer made an Undo tile after Home was left");
  assert.ok(!row(t).querySelectorAll(".card").some((c) => c.getAttribute("aria-label") === "Continue Film 2"), "Film 2 is hidden");
  assert.equal(focused(t), "Continue Film 3", "Back lands where the person was");
});

// Nit: a digit typed while the PIN is checked kept the check running but took its moving sign away.
test("#1241 r1 nit: a digit typed while the PIN is checked leaves the moving sign", async () => {
  const g = gate();
  const PEOPLE = { people: [{ id: 4, name: "ana", current: false, asks: true, pin: true }, { id: 7, name: "viewer", current: true }] };
  const t = await tv({ who: null, library: [film(1)], answers: { "/api/auth/tv/people": PEOPLE, "/api/playback": [],
    "/api/auth/tv/switch": async () => { await g.held; return { __reply: true, status: 401, body: { detail: "That PIN isn’t right." } }; } } });
  t.H.screens.whos.el.querySelectorAll(".person").filter((el) => el._tile.name === "ana")[0]._activate();
  await t.flush();
  for (const ch of "4821") await t.key(48 + Number(ch), { key: ch });
  const key = t.H.screens.whoskey.el;
  key.querySelector(".osk-done")._activate();
  await t.flush();
  assert.ok(key.querySelector(".form-error").querySelector(".wait"));
  await t.key(53, { key: "5" });
  assert.ok(key.querySelector(".form-error").querySelector(".wait"), "before: the typed digit took the sign away while the check ran");
  g.open();
  await t.flush();
  assert.equal(key.querySelector(".form-error").textContent, "That PIN isn’t right.");
});
