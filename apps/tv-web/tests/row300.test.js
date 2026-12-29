// bugfinder #300 (12-28): a long Continue watching row kept moving on the TV with no key pressed, and went on moving
// while the hold menu was open to remove a title. Hide's tile folded away 5.75 s after the Hide (day 19,
// foldHidden). It stopped being a card the rail counts, but the rail kept its old offset, so when the person had moved
// on to the right every card right of the tile slid one card left with no press, the focused one off the screen's
// edge (Hisense, 150 entries: the focused card went 87 -> -361 px, 4.2-4.5 s after the last key).
// r2 (12-28): the fold itself still moved by itself, after a Hide.
// 6 s after a Hide a different film slid under the focus with nobody touching the remote, and an OK then opened it
// instead of Undo. Now nothing under the focus moves without a press: the tile, and Undo, stay until a press moves the
// focus off it, Home is left, or the app closes, and that press closes the gap (foldHidden, dropHidden).
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, reply } = require("./tv_harness.js");

const N = 30; // the harness's cards are 100 px wide: a 128 px step, 1728 px visible, so 30 cards scroll
const media = (id) => ({ id, title: "Film " + id, kind: "video", size: 1, mtime: 1, rel_path: "Films/Film " + id + ".mkv" });
const point = (id) => ({ media: media(id), position: 300, duration: 1500, played_at: 5000 - id, display: { title: "Film " + id, kind: "movie" } });
const row = (t) => t.H.screens.home.el.querySelectorAll("section.row").filter((r) => r.getAttribute("data-row") === "continue")[0];
const rail = (t) => row(t).querySelector(".rail");
const focused = (t) => t.H.nav.current.getAttribute("aria-label");
const labels = (t) => row(t).querySelectorAll(".card").filter((c) => !c.classList.contains("folding")).map((c) => c.getAttribute("aria-label"));
const step = (i) => "translateX(" + -i * 128 + "px)"; // CS.railOffset away from the row's ends

// Hide Film 3, then go on right to Film 8: the tile (Film 3's "Hidden …") sits left of the focus until it folds.
async function movedOn(rights = 5, n = N, hide = 3) {
  const state = { points: Array.from({ length: n }, (_, i) => point(i + 1)) };
  const t = await tv({ answers: { "/api/playback": () => state.points, "/api/playback/next-up": [], ["/api/playback/" + hide + "/restore"]: reply(204, null) } });
  assert.equal(focused(t), "Continue Film 1");
  for (let i = 1; i < hide; i++) await t.key("right");
  await t.key("info");
  await t.key("right");
  await t.key("ok"); // Hide Film <hide>
  state.points = state.points.filter((p) => p.media.id !== hide);
  for (let i = 0; i < rights; i++) await t.key("right");
  return t;
}

test("#300 r2: hide a title, 15 s without a key: the same tile, the same focus, nothing moves; then Right is one step (before: the tile folded at 6 s, a film slid under the focus)", async () => {
  const t = await movedOn(0); // the focus is on the tile itself (Hidden Film 3 · OK: Undo)
  const tile = row(t).querySelectorAll(".card")[2], transform = rail(t).style.transform;
  assert.equal(focused(t), "Hidden Film 3 from Continue watching. OK: Undo");
  await t.advance(15000);
  assert.ok(row(t).querySelectorAll(".card")[2] === tile && tile.parentNode, "the same tile, in its place");
  assert.ok(!tile.classList.contains("folding") && tile.classList.contains("f"), "it doesn't fold by itself (before: folding at 5.75 s)");
  assert.equal(focused(t), "Hidden Film 3 from Continue watching. OK: Undo", "the focus stays on Undo (before: Film 4, with no press)");
  assert.equal(rail(t).style.transform, transform, "the row doesn't move");
  await t.key("right");
  assert.equal(focused(t), "Continue Film 4", "one step: the film right of the tile, which takes its place");
  assert.ok(tile.classList.contains("folding") && !tile.classList.contains("f"), "the gap closes with the press");
  assert.equal(rail(t).style.transform, transform, "the rail stays: Film 4 slides into the tile's place under the focus");
  await t.advance(300);
  assert.equal(labels(t).slice(0, 4).join(" | "), "Continue Film 1 | Continue Film 2 | Continue Film 4 | Continue Film 5");
  assert.equal(focused(t), "Continue Film 4");
  await t.advance(15000);
  assert.equal(rail(t).style.transform, transform, "and nothing moves after it");
  assert.equal(focused(t), "Continue Film 4");
});

test("#300 r2: OK 15 s after a Hide is still Undo, never the next film", async () => {
  const t = await movedOn(0);
  await t.advance(15000);
  await t.key("ok");
  assert.ok(t.requests.some((r) => r.method === "POST" && r.path === "/api/playback/3/restore"), "Undo asked the server");
  assert.equal(t.screen(), "home", "no player opened (before: OK at 6 s played Film 4)");
});

test("#300 r2: the Hide is saved at once, not when the tile goes", async () => {
  const t = await movedOn(0);
  assert.equal(t.requests.filter((r) => r.method === "DELETE").map((r) => r.path).join(), "/api/playback/3");
});

test("#300: after a Hide and five Rights the row stays still with no press", async () => {
  const t = await movedOn();
  assert.equal(focused(t), "Continue Film 8");
  assert.equal(rail(t).style.transform, step(6), "Film 8 is the 7th card: the tile went with the first Right");
  await t.advance(300);
  assert.ok(!labels(t).some((l) => /^Hidden/.test(l)), "the tile is gone");
  await t.advance(15000);
  assert.equal(focused(t), "Continue Film 8", "the focus stays where the person left it");
  assert.equal(rail(t).style.transform, step(6), "nothing moves");
});

test("#300: the same with the hold menu open on a card right of where the tile was", async () => {
  const t = await movedOn();
  await t.key("info"); // the hold menu over Film 8 (before: the earlier Hide folded under it)
  await t.advance(15000);
  assert.equal(rail(t).style.transform, step(6), "the card under the menu stays put (before: it slid a card left)");
  await t.key("back");
  assert.equal(focused(t), "Continue Film 8");
  assert.equal(rail(t).style.transform, step(6));
});

test("#300 guard: Left from the tile folds it with that press, and the cards left of it don't move", async () => {
  const t = await movedOn(0); // the focus is on the tile itself (Hidden Film 3 · OK: Undo)
  const tile = row(t).querySelectorAll(".card")[2];
  await t.key("left"); // Film 2, left of the tile
  const before = rail(t).style.transform;
  assert.ok(tile.classList.contains("folding"), "the press that left the tile folds it");
  await t.advance(15000);
  assert.equal(focused(t), "Continue Film 2");
  assert.equal(rail(t).style.transform, before, "cards left of the tile never move");
  assert.notEqual(tile.style.transition, "none", "it narrows as day 19 made it (tv.css .folding)");
});

// The no-glide fold is only right when the rail moves a whole card with it. In a row that doesn't
// scroll (13 cards or fewer here) the rail stays at 0, and in one that scrolls less than a card past the screen (14) it
// moves part of one: a tile gone in one frame jumped every card right of it left (day-19 U19-10 again).
for (const [n, why] of [[3, "a row that never scrolls"], [13, "the longest row that never scrolls"], [14, "a row the rail can only move part of a card"]]) {
  test("#300 guard: " + why + " (" + n + " cards) keeps the day-19 glide when a Right folds the tile", async () => {
    const t = await movedOn(1, n, 1); // Hide Film 1, then Right to Film 2
    assert.equal(focused(t), "Continue Film 2");
    const before = rail(t).style.transform;
    const tile = row(t).querySelectorAll(".card")[0];
    await t.advance(15000);
    assert.ok(tile.classList.contains("folding"));
    assert.equal(focused(t), "Continue Film 2");
    assert.notEqual(tile.style.transition, "none", "the tile narrows (before: it went in one frame and the cards jumped)");
    assert.equal(rail(t).style.transform, before, "the rail stays where it was, as on the base");
  });
}

// ----- #300 r2: the lead's cases

test("#300 r2: the row's last card: Right stays on the tile (nowhere to go); Left folds it", async () => {
  const t = await movedOn(0, 5, 5); // Hide Film 5, the last card
  await t.key("right");
  assert.equal(focused(t), "Hidden Film 5 from Continue watching. OK: Undo", "a Right with no card after it moves nothing");
  await t.advance(15000);
  assert.equal(labels(t).length, 5, "the tile is still there");
  await t.key("left");
  assert.equal(focused(t), "Continue Film 4");
  await t.advance(300);
  assert.equal(labels(t).join(" | "), "Continue Film 1 | Continue Film 2 | Continue Film 3 | Continue Film 4");
});

test("#300 r2: the row's only card: the tile stays; the press that leaves it takes the row away", async () => {
  const t = await movedOn(0, 1, 1); // Hide Film 1, the only card
  await t.advance(15000);
  assert.equal(focused(t), "Hidden Film 1 from Continue watching. OK: Undo");
  const before = t.H.nav.current, tab = t.H.screens.home.el.querySelector(".topbar").querySelector(".f");
  const r = tab.getBoundingClientRect(); // the harness lays everything out on one line: the top bar above the row
  tab.getBoundingClientRect = () => ({ left: r.left, right: r.right, width: r.width || 100, height: 60, top: -300, bottom: -240 });
  await t.key("up");
  assert.ok(t.H.nav.current === tab, "Up went to the top bar");
  assert.ok(!row(t), "Continue watching is gone with that press");
  const went = t.H.nav.current;
  await t.advance(15000);
  assert.ok(t.H.nav.current === went, "and the focus stays where the press went");
});

test("#300 r2: two Hides in a row: each tile in its own place, the first gone at the press that left it", async () => {
  const state = { points: Array.from({ length: 8 }, (_, i) => point(i + 1)) };
  const t = await tv({ answers: { "/api/playback": () => state.points, "/api/playback/next-up": [] } });
  for (let i = 1; i < 3; i++) await t.key("right");
  await t.key("info"); await t.key("right"); await t.key("ok"); // Hide Film 3
  state.points = state.points.filter((p) => p.media.id !== 3);
  await t.key("right"); // Film 4; Film 3's tile is narrowing away
  assert.equal(focused(t), "Continue Film 4");
  await t.key("info"); await t.key("right"); await t.key("ok"); // Hide Film 4 at once
  state.points = state.points.filter((p) => p.media.id !== 4);
  assert.equal(focused(t), "Hidden Film 4 from Continue watching. OK: Undo");
  t.H.screens.home.load(false); // a refresh draws the row again
  await t.flush();
  assert.equal(labels(t).slice(0, 4).join(" | "), "Continue Film 1 | Continue Film 2 | Hidden Film 4 from Continue watching. OK: Undo | Continue Film 5",
    "the second tile in Film 4's place (a narrowing tile isn't counted)");
  assert.equal(focused(t), "Hidden Film 4 from Continue watching. OK: Undo");
  await t.advance(15000);
  assert.equal(focused(t), "Hidden Film 4 from Continue watching. OK: Undo");
});

test("#300 r2: a refresh (and recommendations arriving) while the tile is up: tile, focus and row stay", async () => {
  const t = await movedOn(0);
  const transform = rail(t).style.transform;
  await t.advance(3000);
  t.H.screens.home.load(false);
  await t.flush();
  const s = t.H.screens.home;
  s.render(s.resumeRows, s.watchlist, { for_you: [], explore: [] });
  await t.advance(15000);
  assert.equal(focused(t), "Hidden Film 3 from Continue watching. OK: Undo");
  assert.equal(labels(t)[2], "Hidden Film 3 from Continue watching. OK: Undo");
  assert.equal(rail(t).style.transform, transform);
  await t.key("right");
  assert.equal(focused(t), "Continue Film 4", "still one step");
});

test("#300 r2: Back on the tile asks Exit Static?; staying keeps the tile and Undo", async () => {
  const t = await movedOn(0);
  await t.key("back");
  assert.ok(t.H.nav.current && /btn/.test(t.H.nav.current.className), "Exit Static? is open");
  await t.key("back"); // Back again closes Exit Static?
  assert.equal(focused(t), "Hidden Film 3 from Continue watching. OK: Undo");
  await t.advance(15000);
  assert.equal(labels(t)[2], "Hidden Film 3 from Continue watching. OK: Undo");
  await t.key("ok");
  assert.ok(t.requests.some((r) => r.method === "POST" && r.path === "/api/playback/3/restore"), "Undo still works");
});

test("#300 r2: back from a player opened over the tile: the tile is gone and the focus is on the film in its place", async () => {
  const t = await movedOn(0);
  await t.open(9); // the TV's home row plays a film while the tile is up: Home is left
  assert.equal(t.screen(), "player");
  t.H.back();
  await t.flush();
  assert.equal(t.screen(), "home");
  await t.advance(300);
  assert.ok(!labels(t).some((l) => /^Hidden/.test(l)), "no tile came back");
  assert.equal(focused(t), "Continue Film 4");
});
