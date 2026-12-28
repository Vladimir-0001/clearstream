// bugfinder #300 (12-28): a long Continue watching row kept moving on the TV with no key pressed, and went on moving
// while the hold menu was open to remove a title. Hide's tile folds away 5.75 s after the Hide (day 19,
// foldHidden). It stopped being a card the rail counts, but the rail kept its old offset, so when the person had moved
// on to the right every card right of the tile slid one card left with no press, the focused one off the screen's
// edge (Hisense, 150 entries: the focused card went 87 -> -361 px, 4.2-4.5 s after the last key). Now the tile goes at
// once and the rail follows the focused card in the same frame: nothing under the focus moves.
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

test("#300: a tile folding left of the focus doesn't slide the focused card (before: every card right of it moved a card left by itself)", async () => {
  const t = await movedOn();
  assert.equal(focused(t), "Continue Film 8");
  assert.equal(rail(t).style.transform, step(7), "Film 8 is the 8th card; the tile still counts");
  const tile = row(t).querySelectorAll(".card")[2];
  await t.advance(5800); // the fold: no key since the last Right
  assert.ok(tile.classList.contains("folding") && !tile.classList.contains("f"));
  assert.equal(focused(t), "Continue Film 8", "the focus stays where the person left it");
  assert.equal(rail(t).style.transform, step(6), "the rail follows Film 8, now the 7th card, as the tile goes (before: it stayed at 7 steps)");
  assert.equal(tile.style.transition, "none", "the tile goes in the same frame as the rail moves, not in a glide of its own");
  await t.advance(300);
  assert.equal(focused(t), "Continue Film 8");
  assert.equal(rail(t).style.transform, step(6), "and nothing moves after it");
});

test("#300: the same with the hold menu open on a card right of the tile", async () => {
  const t = await movedOn();
  await t.key("info"); // the hold menu over Film 8 when the earlier Hide folds
  await t.advance(5800);
  assert.equal(rail(t).style.transform, step(6), "the card under the menu stays put (before: it slid a card left)");
  await t.key("back");
  assert.equal(focused(t), "Continue Film 8");
  assert.equal(rail(t).style.transform, step(6));
});

test("#300 guard: a tile folding right of the focus leaves the row as it was", async () => {
  const t = await movedOn(0); // the focus is on the tile itself (Hidden Film 3 · OK: Undo)
  await t.key("left"); // Film 2, left of the tile
  const before = rail(t).style.transform;
  const tile = row(t).querySelectorAll(".card")[2];
  await t.advance(5800);
  assert.ok(tile.classList.contains("folding"));
  assert.equal(focused(t), "Continue Film 2");
  assert.equal(rail(t).style.transform, before, "cards left of the tile never move");
  assert.notEqual(tile.style.transition, "none", "it narrows as day 19 made it (tv.css .folding)");
});

// The no-glide fold is only right when the rail moves a whole card with it. In a row that doesn't
// scroll (13 cards or fewer here) the rail stays at 0, and in one that scrolls less than a card past the screen (14) it
// moves part of one: a tile gone in one frame jumped every card right of it left (day-19 U19-10 again).
for (const [n, why] of [[3, "a row that never scrolls"], [13, "the longest row that never scrolls"], [14, "a row the rail can only move part of a card"]]) {
  test("#300 guard: " + why + " (" + n + " cards) keeps the day-19 glide when the tile folds left of the focus", async () => {
    const t = await movedOn(1, n, 1); // Hide Film 1, then Right to Film 2
    assert.equal(focused(t), "Continue Film 2");
    const before = rail(t).style.transform;
    const tile = row(t).querySelectorAll(".card")[0];
    await t.advance(5800);
    assert.ok(tile.classList.contains("folding"));
    assert.equal(focused(t), "Continue Film 2");
    assert.notEqual(tile.style.transition, "none", "the tile narrows (before: it went in one frame and the cards jumped)");
    assert.equal(rail(t).style.transform, before, "the rail stays where it was, as on the base");
  });
}
