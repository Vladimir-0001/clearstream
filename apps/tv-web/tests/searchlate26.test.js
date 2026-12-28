// TV team, 12-26 (clearstream-nas/docs/TV-FINDING-AND-PLAYER.md, "Late results keep the focus: a guard"): TV search
// paints what the library holds at once and the catalog's answer when it comes. Day 44 (docs/UI.md "Day 44: nothing you
// aim at moves") already keeps the focus on the title the person walked to through that second paint; these tests hold
// it there with the catalog 1 s and 25 s late (the slow-catalog gate's wait), and pin the fallback: a focused title the
// new paint no longer has sends the focus to the keyboard, never to whichever card now sits in its place (the next OK
// would open a title the person never chose). They pass on the base: a guard, not a fix.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film } = require("./tv_harness.js");

const own = (id, name) => film(id, name, { title: { id: "tt" + id, title: name } });
const LIB = [own(1, "Paddington"), own(2, "Paddington 2"), own(3, "Hollowmere")];
const CATALOG = { items: [{ id: "tt7", kind: "movie", title: "Pan", year: "2015" }, { id: "tt3", kind: "movie", title: "Hollowmere", year: "2019" }] };

function held() {
  const gate = {};
  gate.until = new Promise((resolve) => { gate.go = resolve; });
  return gate;
}
// The harness lays each element out by its place among its siblings; the result cards sit in wrappers, so give them
// the row the TV draws them in (left to right, 110 px apart) for the remote's Right to walk along.
function row(results) {
  results.querySelectorAll(".card").forEach((c, i) => { c.getBoundingClientRect = () => ({ left: 600 + i * 110, top: 100, width: 100, height: 150 }); });
}
const label = (t) => t.H.nav.current && (t.H.nav.current.getAttribute("aria-label") || t.H.nav.current.textContent);

async function searchPa(t) {
  t.H.show("search");
  t.H.screens.search.set("pa");
  await t.advance(400);
  t.H.screens.search.osk.querySelector(".osk-done")._activate();
}

for (const wait of [1000, 25000]) {
  test(`the catalog answering ${wait / 1000} s late leaves the focus on the result the person walked to; OK opens it`, async () => {
    const gate = held();
    const t = await tv({ library: LIB, answers: { "/api/entertainment/catalog": async () => { await gate.until; return CATALOG; } } });
    await searchPa(t);
    const results = t.H.screens.search.results;
    assert.ok(results.contains(t.H.nav.current), "Results puts the focus on the first result");
    row(results);
    await t.tap("right");
    const on = label(t);
    assert.ok(results.contains(t.H.nav.current), "walked along the results");
    assert.notEqual(t.H.nav.current, results.querySelector(".card"), "to a second result");
    await t.advance(wait);
    gate.go();
    await t.advance(400);
    assert.ok(/Not downloaded yet/.test(results.textContent), "the late answer painted the catalog's results");
    assert.ok(results.contains(t.H.nav.current), "the focus stays in the results, not on the keyboard");
    assert.equal(label(t), on, "the same title keeps the focus");
    assert.equal(t.H.screens.search.box.textContent.trim().toLowerCase().indexOf("pa"), 0);
    await t.tap("ok");
    await t.advance(400);
    assert.notEqual(t.screen(), "search", "OK opens the result; it doesn't type a letter");
  });
}

test("while the person is typing, a late answer leaves the focus on the keyboard", async () => {
  const gate = held();
  const t = await tv({ library: LIB, answers: { "/api/entertainment/catalog": async () => { await gate.until; return CATALOG; } } });
  t.H.show("search");
  const key = t.H.nav.current;
  t.H.screens.search.set("pa");
  await t.advance(400);
  gate.go();
  await t.advance(400);
  assert.equal(t.H.nav.current, key, "the key the person is on keeps the focus");
});

test("a focused title the late paint no longer has: the focus goes to the keyboard, not to the card now in its place", async () => {
  const t = await tv({ library: LIB, answers: { "/api/entertainment/catalog": CATALOG } });
  await searchPa(t);
  await t.advance(400);
  const search = t.H.screens.search, cards = search.results.querySelectorAll(".card");
  assert.ok(cards.length >= 2, "two results or more");
  t.H.nav.current = cards[1];
  search.paint({ local: [cards[0]._entry] }, null, false);
  assert.ok(!search.results.contains(t.H.nav.current), "not on a result: " + label(t));
  assert.ok(search.osk.contains(t.H.nav.current), "on the keyboard");
});
