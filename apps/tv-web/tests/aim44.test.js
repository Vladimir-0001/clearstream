// Day 44 (clearstream-nas/docs/UI.md "Day 44: nothing you aim at moves"): TV search draws your own matches first and
//   the catalog's a moment later. That second draw rebuilt the grid under a remote resting on one of your own titles and
//   sent the focus to the keyboard, so the OK meant for the title typed a letter instead. Rendered through the whole app
//   (tv_harness), with the catalog's answer held back until the remote has aimed.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film } = require("./tv_harness.js");

function quietConsole() {
  const said = [];
  const c = Object.assign({}, console, { error: (...a) => said.push(a.join(" ")), warn: (...a) => said.push(a.join(" ")) });
  return { c, said };
}

// Two of your films that match, and a catalog that answers only when `release()` is called: one title you own (it
// joins your group, so the grid is drawn again) and one you don't.
async function lateCatalog() {
  const q = quietConsole();
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  const owned = [film(1, "Arrival"), film(2, "Arrival Day", { title: { id: "tt0000003", title: "Arrival Day" } })];
  const t = await tv({
    library: owned,
    globals: { console: q.c },
    answers: {
      "/api/entertainment/catalog": async (req) => {
        await held;
        return /kind=movie/.test(req.query)
          ? { items: [{ id: "tt0000003", title: "Arrival Day", kind: "movie", year: 2024 }, { id: "tt0000009", title: "Arrivals", kind: "movie", year: 2019 }] }
          : { items: [] };
      },
    },
  });
  t.said = q.said;
  t.H.show("search");
  t.H.screens.search.set("arr");
  await t.advance(400);
  return { t, release: async () => { release(); await t.flush(); await t.advance(50); } };
}
const cards = (t) => t.H.screens.search.results.querySelectorAll(".card");
const name = (el) => el && el._entry && el._entry.name;

test("the catalog answers while the remote rests on your second title: the focus stays on it, OK opens it", async () => {
  const { t, release } = await lateCatalog();
  assert.deepEqual(cards(t).map(name), ["Arrival", "Arrival Day"], "your own matches first, before the catalog answers");
  t.H.nav.current = cards(t)[1];
  await release();
  assert.ok(cards(t).map(name).includes("Arrivals"), "the catalog's answer is drawn");
  const now = t.H.nav.current;
  assert.ok(t.H.screens.search.results.contains(now), "before day 44: the focus went to the keyboard");
  assert.equal(name(now), "Arrival Day", "the title that was aimed at, not the first card");
  await t.key("ok");
  assert.equal(t.H.screens.search.query, "arr", "OK typed nothing");
  assert.notEqual(t.screen(), "search", "OK opened the title");
  assert.deepEqual(t.said, [], "no console error");
});

test("the remote rests on the keyboard when the catalog answers: it stays there", async () => {
  const { t, release } = await lateCatalog();
  const key = t.H.screens.search.osk.querySelectorAll(".key")[3];
  t.H.nav.current = key;
  await release();
  assert.equal(t.H.nav.current, key, "typing goes on where it was");
  assert.deepEqual(t.said, [], "no console error");
});
