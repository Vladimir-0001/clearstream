// Day 44 (clearstream-nas/docs/TV-FINDING-AND-PLAYER.md "Day 44: the keyboard's foot"): on the real TV, Down from the
//   search keyboard's last row once passed over "In your library" and landed in the results row below it: the keyboard's
//   foot sits level with the results' second row, so the nearest thing below the key was a card there. Down from the
//   foot now goes to the first result row's first card (wherever that row is on the screen), and Up from that row or
//   Left from that card comes back to the key. With no results the focus stays put, and doesn't jump when they arrive.
//   The harness has no layout, so each test lays the screen out as the TV draws it at 1920x1080: the keyboard on the
//   left (its foot at y 700-772) and the results on the right in rows of 300 px cards, the focused card scaled 1.08 about
//   its centre as tv.css draws it (its top 12 px higher: Up from it once missed "the top row").
"use strict";
// Asserts compare elements with === only: a failing deep assert on a fake-DOM element renders the whole tree.
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film } = require("./tv_harness.js");

function quietConsole() {
  const said = [];
  const c = Object.assign({}, console, { error: (...a) => said.push(a.join(" ")), warn: (...a) => said.push(a.join(" ")) });
  return { c, said };
}

const rect = (left, top, width, height) => () => ({ left, top, width, height, right: left + width, bottom: top + height });

// The top bar's tabs along y 40-104; six key rows 84 px apart from y 280 (the foot row is 700-772); result cards four to a row from x 930, the first row's
// top at `firstTop` (200 as drawn; above the screen once the results were scrolled).
function layOut(t, firstTop = 200) {
  const s = t.H.screens.search;
  s.el.querySelector(".topbar").querySelectorAll(".tab").forEach((tab, i) => { tab.getBoundingClientRect = rect(360 + i * 220, 40, 180, 64); });
  s.osk.querySelectorAll(".osk-row").forEach((row, r) => {
    row.querySelectorAll(".key").forEach((k, c) => { k.getBoundingClientRect = rect(96 + c * 104, 280 + r * 84, 92, 72); });
  });
  s.results.querySelectorAll(".card").forEach((card, i) => {
    const flat = rect(930 + (i % 4) * 226, firstTop + Math.floor(i / 4) * 400, 200, 300);
    const big = rect(930 + (i % 4) * 226 - 8, firstTop + Math.floor(i / 4) * 400 - 12, 216, 324);
    card.getBoundingClientRect = () => (card.classList.contains("is-focus") ? big : flat)(); // tv.css: the focused card is scaled 1.08
  });
}

// `library`: your films; `catalog`: the catalog's movies for "arr" (ids), answered at once or, with `held`, only when
// `release()` is called.
async function search({ library, catalog, held }) {
  const q = quietConsole();
  let release = () => {};
  const gate = held ? new Promise((resolve) => { release = resolve; }) : null;
  const t = await tv({
    library,
    globals: { console: q.c },
    answers: {
      "/api/entertainment/catalog": async (req) => {
        if (gate) await gate;
        return /kind=movie/.test(req.query)
          ? { items: catalog.map((id) => ({ id, title: "Arrivals " + id.slice(-1), kind: "movie", year: 2019 })) }
          : { items: [] };
      },
    },
  });
  t.said = q.said;
  t.H.show("search");
  t.H.screens.search.set("arr");
  await t.advance(400);
  if (!held) { await t.flush(); await t.advance(50); }
  layOut(t);
  return { t, release: async () => { release(); await t.flush(); await t.advance(50); layOut(t); } };
}
const s = (t) => t.H.screens.search;
const cards = (t) => s(t).results.querySelectorAll(".card");
const footKey = (t) => { const rows = s(t).osk.querySelectorAll(".osk-row"); return rows[rows.length - 1].querySelectorAll(".key")[1]; };
const owned = (n) => film(n, "Arrival " + n, { title: { id: "tt000000" + n, title: "Arrival " + n } });

test("with an \"In your library\" row: Down from the keyboard's foot goes to its first card; Up and Left come back", async () => {
  const { t } = await search({ library: [1, 2, 3, 4].map(owned), catalog: ["tt0000005", "tt0000006", "tt0000007"] });
  const c = cards(t), key = footKey(t);
  assert.ok(c.length === 7, "two rows of results: your four, then three more");
  assert.ok(c[0]._entry.lib, "the first row is \"In your library\"");
  t.H.nav.current = key;
  await t.key("down");
  assert.ok(t.H.nav.current === c[0], "before day 44: Down landed on a card in the second row, past \"In your library\"");
  await t.key("up");
  assert.ok(t.H.nav.current === key, "Up from the first row goes back to the key");
  await t.key("down");
  await t.key("right");
  assert.ok(t.H.nav.current === c[1], "Right walks the first row");
  await t.key("up");
  assert.ok(t.H.nav.current === key, "Up from anywhere in that row goes back to the key");
  await t.key("down");
  await t.key("left");
  assert.ok(t.H.nav.current === key, "Left from the first card goes back to the key");
  await t.key("down");
  await t.key("down");
  assert.ok(t.H.nav.current === c[4], "Down from the first card still goes to the card below it");
  assert.ok(t.said.length === 0, "no console error");
});

test("without a library row, scrolled above the keyboard: Down from the foot goes to the top row's first card", async () => {
  const { t } = await search({ library: [], catalog: ["tt0000005", "tt0000006", "tt0000007", "tt0000008", "tt0000009"] });
  layOut(t, -300); // the results were scrolled: the top row is out of view, the second row (100-400) above the foot
  const c = cards(t), key = footKey(t);
  assert.ok(c.length === 5 && !c[0]._entry.lib, "only titles you don't have yet");
  t.H.nav.current = key;
  await t.key("down");
  assert.ok(t.H.nav.current === c[0], "before day 44: nothing was below the key, so Down did nothing");
  await t.key("left");
  assert.ok(t.H.nav.current === key, "Left from the first card goes back to the key");
  assert.ok(t.said.length === 0, "no console error");
});

test("a late \"In your library\" group: Down waits on the key, nothing jumps when it arrives, then Down goes to it", async () => {
  // Your film is called otherwise, so only the catalog's answer (#1037: drawn after your own matches) finds it.
  const mine = film(1, "Zed", { title: { id: "tt0000001", title: "Arrival 1" } });
  const { t, release } = await search({ library: [mine], catalog: ["tt0000005", "tt0000001"], held: true });
  const key = footKey(t);
  assert.ok(cards(t).length === 0, "nothing yet: the catalog hasn't answered");
  t.H.nav.current = key;
  await t.key("down");
  assert.ok(t.H.nav.current === key, "no results: the focus stays on the key");
  await release();
  const c = cards(t);
  assert.ok(c.length === 2 && c[0]._entry.lib === mine, "your film first, under \"In your library\"");
  assert.ok(t.H.nav.current === key, "the answer moved nothing");
  await t.key("down");
  assert.ok(t.H.nav.current === c[0], "Down goes to your film");
  assert.ok(t.said.length === 0, "no console error");
});

test("no matches: Down from the foot stays put; Down inside the keyboard and Right from Results work as before", async () => {
  const { t } = await search({ library: [], catalog: [] });
  assert.ok(cards(t).length === 0, "no matches");
  const key = footKey(t);
  t.H.nav.current = key;
  await t.key("down");
  assert.ok(t.H.nav.current === key, "the focus stays on the key");
  const rows = s(t).osk.querySelectorAll(".osk-row");
  t.H.nav.current = rows[0].querySelector(".key");
  await t.key("down");
  assert.ok(rows[1].contains(t.H.nav.current), "Down from the top key row goes to the next key row");
  assert.ok(t.said.length === 0, "no console error");
});

test("one short results row: Right from the Results key reaches it (before day 44 nothing was level on the right), OK too", async () => {
  const { t } = await search({ library: [1, 2].map(owned), catalog: ["tt0000005"] });
  const done = s(t).osk.querySelector(".osk-done");
  t.H.nav.current = done;
  await t.key("right");
  assert.ok(s(t).results.contains(t.H.nav.current), "before day 44: one short row sat above the key, so Right found nothing level with it and stayed");
  t.H.nav.current = done;
  await t.key("ok");
  assert.ok(t.H.nav.current === cards(t)[0], "the Results key goes to the first card");
  assert.ok(t.said.length === 0, "no console error");
});
