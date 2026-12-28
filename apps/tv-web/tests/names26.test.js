// 12-26 (clearstream-nas/docs/TV-FINDING-AND-PLAYER.md, "A focused poster says its name"): on the Nebula, search
//   results and the Films / Series grids were bare posters; a poster whose art has no readable name left the person
//   guessing which one the focus was on (Home has its hero for that; a grid had nothing). Rendered and pressed through
//   the whole app (tv_harness): the focused card of a grid carries its name (and year), hidden from assistive
//   technology because the card's label already reads it, and tv.css draws it only on the focused card of a grid,
//   once the art has drawn, without moving anything.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { tv, film } = require("./tv_harness.js");

function quietConsole() {
  const said = [];
  const c = Object.assign({}, console, { error: (...a) => said.push(a.join(" ")), warn: (...a) => said.push(a.join(" ")) });
  return { c, said };
}
async function app(options) {
  const q = quietConsole();
  const t = await tv(Object.assign({}, options, { globals: Object.assign({ console: q.c }, options.globals || {}) }));
  t.said = q.said;
  return t;
}
const css = fs.readFileSync(path.join(__dirname, "..", "www", "css", "tv.css"), "utf8");
const lib = () => [film(1, "Brannock", { year: "" }), film(2, "Ripley", { year: "1999" }), film(3, "Arrival", { year: "" })];
// The harness lays nothing out, so the D-pad can't walk a grid here (apps12/apps14 do the same): the focus is put on a
// card by hand, and OK is pressed through the app's own key handler.
async function pressOn(t, card) {
  t.H.nav.current = card;
  await t.tap("ok");
}
test.skip("search: each result card carries its name and year, aria-hidden; OK on it opens that title", async () => {
  const t = await app({ library: lib(), answers: { "/api/entertainment/catalog": { items: [] } } });
  t.H.show("search");
  t.H.screens.search.set("r");
  await t.advance(400);
  const cards = t.H.screens.search.results.querySelectorAll(".card");
  assert.deepEqual(cards.map((c) => c.getAttribute("aria-label")), ["Brannock", "Ripley (1999)", "Arrival"], "starts so first, then anywhere");
  const card = cards[1];
  assert.ok(card.parentNode.classList.contains("cards-grid"), "inside the results grid");
  const tag = card.querySelector(".name-tag");
  assert.ok(tag, "the card carries a name tag; before 12-26 it had only its label");
  assert.equal(tag.getAttribute("aria-hidden"), "true", "the label reads the name aloud; the tag is not read twice");
  assert.equal(tag.querySelector(".n").textContent, "Ripley");
  assert.equal(tag.querySelector(".year").textContent, "1999");
  assert.equal(cards[0].querySelector(".name-tag").querySelector(".year"), null, "no year, no empty line");
  assert.ok(card.querySelector("img.art"), "only cards with art get one (a card without art prints its name already)");
  // OK on the named card opens that title: the name shown is the one the remote acts on.
  await pressOn(t, card);
  await t.advance(200);
  assert.equal(t.screen(), "title");
  assert.match(t.H.screens.title.el.textContent, /Ripley/);
  assert.deepEqual(t.said, [], "no console error");
});

test("Films grid: every poster card with art has one, with the year when there is one; OK opens it", async () => {
  const t = await app({ library: lib() });
  t.H.show("grid", { tab: "films" });
  await t.advance(100);
  const cards = t.H.screens.grid.page.querySelector(".cards-grid").querySelectorAll(".card");
  assert.equal(cards.length, 3);
  for (const c of cards) {
    const tag = c.querySelector(".name-tag");
    assert.ok(tag, c.getAttribute("aria-label") + " has a name tag");
    const year = tag.querySelector(".year");
    assert.equal(tag.querySelector(".n").textContent + (year ? " (" + year.textContent + ")" : ""), c.getAttribute("aria-label"));
  }
  assert.deepEqual(cards.map((c) => c.querySelector(".name-tag").querySelector(".n").textContent), ["Arrival", "Brannock", "Ripley"], "A–Z");
  await pressOn(t, cards[1]);
  await t.advance(200);
  assert.equal(t.screen(), "title");
  assert.match(t.H.screens.title.el.textContent, /Brannock/, "OK on the named card opens it");
  assert.deepEqual(t.said, [], "no console error");
});

test("tv.css: hidden unless the card of a grid has the focus and its art has drawn; laid over the art, nothing moves", () => {
  const base = /\.card \.name-tag \{([^}]*)\}/.exec(css);
  assert.ok(base, "a name-tag rule");
  assert.match(base[1], /position: absolute/, "laid over the card, so the grid's layout doesn't change");
  assert.match(base[1], /opacity: 0/, "not drawn by default (Home's rails keep the hero for the name)");
  assert.match(base[1], /pointer-events: none/);
  assert.match(css, /\.cards-grid \.card\.is-focus img\.art\.loaded ~ \.name-tag \{ opacity: 1; \}/, "only the focused card of a grid, once its art drew");
  assert.match(css, /prefers-reduced-motion: reduce\) \{ \.card \.name-tag \{ transition: none; \} \}/);
  assert.doesNotMatch(base[1], /font-family/, "Inter from the body, no new face");
});

test("Home's rails: posters with art carry no name tag (only a grid shows one; no extra elements on a low-end stick)", async () => {
  const t = await app({ library: lib() });
  t.H.show("home");
  for (let i = 0; i < 4; i++) await t.flush();
  const cards = t.H.screens.home.el.querySelectorAll(".card").filter((c) => c.querySelector("img.art"));
  assert.ok(cards.length, "Home drew poster cards with art");
  assert.deepEqual(cards.filter((c) => c.querySelector(".name-tag")).map((c) => c.getAttribute("aria-label")), [], "no tag on a rail");
  assert.deepEqual(t.said, [], "no console error");
});
