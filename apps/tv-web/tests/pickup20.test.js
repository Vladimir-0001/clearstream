// Day 20, Pick up here (clearstream-nas/docs/EPISODES.md "Day 20: Pick up here"; the owner's pick for TVs, option B:
// "a looks better on laptop and b looks better on tv"): no banner. When another screen of this account saved the newest
// point in Continue watching less than 30 minutes ago and the film isn't finished, that first card says "From your
// iPhone · 4 min ago", has the focus, and OK continues it at the server's point. Never for this TV's own point, a
// finished film or a next episode. The server's `saved_from`: clearstream-nas/tests/test_d20_pickup.py.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const START = 1_700_000_000_000; // tv_harness's clock
const media = (id, title) => ({ id, title, kind: "video", size: 1, mtime: 1, rel_path: title + "/" + title + ".mkv" });
const dune = (over) => Object.assign({ media: media(1, "Dune Part Two"), position: 4324, duration: 9960, played_at: START / 1000 - 240,
  display: { title: "Dune: Part Two", subtitle: "2024", kind: "movie", title_id: "tt15239678", backdrop: "https://image.tmdb.org/d2.jpg" },
  saved_from: { screen: "iPhone", here: false, ago: 240 } }, over || {});
const got = (over) => Object.assign({ media: media(2, "Crown of Embers S01E03"), position: 1200, duration: 3500, played_at: START / 1000 - 3600,
  display: { title: "Crown of Embers", subtitle: "S1 E3 · Cold Gate", kind: "series", title_id: "tt8100006" },
  saved_from: { screen: "Samsung TV", here: true, ago: 3600 } }, over || {});
const cards = (t) => t.H.screens.home.el.querySelectorAll(".card").filter((c) => /^Continue/.test(c.getAttribute("aria-label")));
const badge = (card) => card.querySelector(".badge.pickup");

test("the phone's film is the first Continue card, focused, \"From your iPhone · 4 min ago\"", async () => {
  const t = await tv({ library: [film(1, "Dune Part Two")], answers: { "/api/playback": [dune(), got()] } });
  const [first, second] = cards(t);
  assert.ok(first.classList.contains("pickup"));
  assert.equal(badge(first).textContent, "From your iPhone · 4 min ago");
  assert.equal(first.querySelector(".sub").textContent, "1:12:04 · OK continues here");
  assert.equal(first.getAttribute("aria-label"), "Continue Dune: Part Two here. From your iPhone · 4 min ago");
  assert.ok(first.querySelector(".progress"), "how far, as every Continue card");
  assert.equal(t.H.nav.current, first, "focused: OK is one press away");
  assert.equal(badge(second), null, "the TV's own point is an ordinary card");
  assert.equal(second.querySelector(".sub").textContent, "S1 E3 · Cold Gate · 39 min left");
});

test("OK continues it at the server's point (a point saved meanwhile wins)", async () => {
  const t = await tv({ library: [film(1, "Dune Part Two")], position: 4400, answers: { "/api/playback": [dune()] } });
  await t.key("ok");
  assert.equal(t.screen(), "player");
  assert.equal(t.asked(/\/api\/playback\/1$/).length, 1, "the player asks the server for the point");
  await t.answer();
  // The server's 1:13:20 (less the TV's usual 3 s of context, CS.resumePoint), not the card's 1:12:04.
  assert.equal(+/start=([\d.]+)/.exec(t.sessions[0].query)[1], CS.resumePoint({ position: 4400 }, 9960));
  assert.equal(CS.resumePoint({ position: 4400 }, 9960), 4397);
});

test("only when it's true: this TV's own point, a finished film, a next episode, an old or unknown point offer nothing", () => {
  const pick = (rows) => CS.pickupOf(rows, START);
  assert.equal(pick([dune()]).at, START - 240000);
  assert.equal(pick([dune({ saved_from: { screen: "iPhone", here: true, ago: 240 } })]), null);
  assert.equal(pick([got(), dune()]), null, "this TV played something since");
  assert.equal(pick([dune({ position: 9462 })]), null, "at 95 %: finished");
  assert.equal(pick([dune({ position: 0 })]), null);
  assert.equal(pick([dune({ up_next: { words: "Next: S2 E4" } })]), null);
  assert.equal(pick([{ next_up: true, title: { id: "tt1" }, after_media_id: 3 }]), null);
  assert.equal(pick([dune({ saved_from: null })]), null, "a point from before day 20");
  assert.equal(pick([dune({ saved_from: { screen: "iPhone", here: false, ago: 1800 } })]), null, "30 minutes: too old");
  assert.equal(pick([]), null);
  assert.equal(pick(null), null);
  assert.equal(pick([dune({ saved_from: { screen: "iPhone", here: false, ago: 20 } })]), null,
    "saved 20 s ago: that screen may still be playing (day 20 review fix)");
  assert.equal(CS.pickupWords(pick([dune({ saved_from: { screen: "", here: false, ago: 40 } })]), START), "From another screen · just now");
});

test("the badge's minutes count on while Home is open; past 30 minutes the card is an ordinary one", async () => {
  const t = await tv({ library: [film(1, "Dune Part Two")], answers: { "/api/playback": [dune()] } });
  await t.advance(5 * 60000);
  assert.equal(badge(cards(t)[0]).textContent, "From your iPhone · 9 min ago");
  await t.advance(21 * 60000 + 30000);
  assert.equal(badge(cards(t)[0]), null, "no claim past 30 minutes");
  assert.equal(cards(t)[0].querySelector(".sub").textContent, "2024 · 94 min left", "as before day 20");
});

test("the focus is never taken from a card the viewer is on", async () => {
  const t = await tv({ library: [film(1, "Dune Part Two")], answers: { "/api/playback": [dune(), got()] } });
  await t.key("right");
  const on = t.H.nav.current;
  assert.notEqual(on, cards(t)[0]);
  t.H.screens.home.render(t.H.screens.home.resumeRows, t.H.screens.home.watchlist, null); // the picks arriving
  await t.flush();
  assert.equal(t.H.nav.current.getAttribute("aria-label"), on.getAttribute("aria-label"));
});

test("compat: the TV code stays ES2016 and the badge uses the brand's aqua", () => {
  const fs = require("node:fs");
  const css = fs.readFileSync(require("node:path").join(__dirname, "..", "www", "css", "tv.css"), "utf8");
  assert.match(css, /\.card \.badge\.pickup \{ color: var\(--aqua\); \}/);
});
