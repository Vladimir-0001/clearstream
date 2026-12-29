// #335, TV half ("I can't tell if it's doing anything"): every wait over a second shows a small moving sign, rows and
// grids fill in place, and a late answer never moves the focus (docs/notes/tv/335-waits-you-can-see.md).
// Each wait here is held open (an answer that waits for the test), as a slow server or a busy NAS holds it. On the
// base every one of these waits drew nothing that moved, and the title page's and the search's late answers moved the
// focus to another button or swapped the card under it.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { tv, film } = require("./tv_harness.js");

function gate() {
  let open;
  const held = new Promise((resolve) => { open = resolve; });
  return { held, open };
}
const sign = (el) => el && el.querySelector(".wait");
// Elements are compared with ===, never assert.equal: a failing assert.equal prints the fake DOM's whole tree.

// ----- 1. Who's watching? and the PIN

const PEOPLE = { people: [{ id: 4, name: "ana", current: false, asks: true, pin: true }, { id: 5, name: "ben", current: false }, { id: 7, name: "viewer", current: true }] };
const switched = (name) => (req) => ({ authenticated: true, setup_required: false, username: name, csrf_token: "csrf-" + name, admin: false, asked: req.body });
const tile = (t, name) => t.H.screens.whos.el.querySelectorAll(".person").filter((el) => el._tile.name === name)[0];

test("#335: the picture pressed on Who's watching? has the moving sign under it while the switch runs, gone after", async () => {
  const g = gate();
  const t = await tv({ who: null, library: [film(1)], answers: { "/api/auth/tv/people": PEOPLE, "/api/playback": [],
    "/api/auth/tv/switch": async (req) => { await g.held; return switched("ben")(req); } } });
  assert.equal(t.screen(), "whos");
  const ben = tile(t, "ben");
  ben._activate();
  await t.flush();
  assert.equal(t.screen(), "whos", "the switch is still running");
  assert.ok(sign(ben), "before #335: the pressed picture showed nothing while the TV switched");
  assert.ok(!sign(tile(t, "ana")), "only on the picture pressed");
  g.open();
  await t.flush();
  assert.equal(t.screen(), "home");
  assert.ok(!sign(ben), "the sign goes with the wait");
});

test("#335: a PIN sent has the moving sign where the server's words go; a wrong PIN's words replace it", async () => {
  const g = gate();
  const t = await tv({ who: null, library: [film(1)], answers: { "/api/auth/tv/people": PEOPLE, "/api/playback": [],
    "/api/auth/tv/switch": async () => { await g.held; return { __reply: true, status: 401, body: { detail: "That PIN isn’t right." } }; } } });
  tile(t, "ana")._activate();
  await t.flush();
  assert.equal(t.screen(), "whoskey");
  for (const ch of "4821") await t.key(48 + Number(ch), { key: ch });
  const key = t.H.screens.whoskey.el;
  key.querySelector(".osk-done")._activate();
  await t.flush();
  assert.ok(sign(key.querySelector(".form-error")), "before #335: nothing changed on screen while the PIN was checked");
  g.open();
  await t.flush();
  assert.ok(!sign(key.querySelector(".form-error")));
  assert.equal(key.querySelector(".form-error").textContent, "That PIN isn’t right.", "the server's own words, no new sentence");
});

// ----- 2. Home's first load and a grid

test("#335: Home's first load draws grey places with the moving sign, then the rows fill in and a card takes the focus", async () => {
  const g = gate();
  const t = await tv({ library: [film(1, "Sample")], answers: {
    "/api/library": async () => { await g.held; return { items: [film(1, "Sample")], total: 1 }; } } });
  const home = t.H.screens.home;
  assert.equal(t.screen(), "home");
  assert.ok(home.rows.querySelectorAll(".skel").length >= 7, "before #335: empty rows under the welcome until every answer came");
  assert.ok(sign(home.rows), "the moving sign over the places");
  assert.equal(home.rows.querySelectorAll(".card").length, 0, "the places are not cards (no card selector finds them)");
  assert.ok(!home.rows.querySelectorAll(".skel").some((el) => el.classList.contains("f")), "the places never take the focus");
  g.open();
  await t.flush();
  assert.equal(home.rows.querySelectorAll(".skel").length, 0, "the places go once the library answers");
  assert.ok(!home.rows.querySelector(".waiting"));
  assert.ok(home.rows.querySelectorAll(".card").length >= 1);
  assert.ok(t.H.nav.current && t.H.nav.current.classList.contains("card"), "the first card has the focus");
});

test("#335: Continue watching comes in place while the library is still asked; its card keeps the focus after", async () => {
  const g = gate();
  const point = { media: { id: 1, title: "Sample", kind: "video", rel_path: "Sample/Sample.mp4", size: 1 }, position: 600, duration: 5657,
    played_at: 1_699_999_000, display: { title: "Sample", subtitle: "2024", kind: "movie" } };
  const t = await tv({ library: [film(1, "Sample")], answers: {
    "/api/library": async () => { await g.held; return { items: [film(1, "Sample")], total: 1 }; },
    "/api/playback": [point] } });
  const home = t.H.screens.home;
  const first = home.rows.querySelector("section");
  assert.ok(first && !first.classList.contains("waiting") && first.querySelector(".card"),
    "before #335: nothing under the welcome until the library answered too");
  assert.ok(home.rows.querySelector(".waiting"), "the library's place is kept below it");
  const card = first.querySelector(".card");
  assert.ok(t.H.nav.current === card, "the first card takes the focus as soon as it is there");
  g.open();
  await t.flush();
  assert.ok(!home.rows.querySelector(".waiting"));
  assert.ok(t.H.nav.current === card, "the library's answer leaves the focus on the same card");
});

test("#335: My List's grid shows grey places with the moving sign until the list answers, then the cards", async () => {
  let g = null;
  const t = await tv({ library: [film(1, "Sample")], answers: {
    "/api/entertainment/watchlist": async () => { if (g) await g.held; return [{ id: "tt0000001", title: "Sample", kind: "movie", year: 2024 }]; } } });
  g = gate();
  t.H.show("grid", { tab: "mylist" });
  await t.flush();
  const grid = t.H.screens.grid.el;
  assert.ok(grid.querySelectorAll(".skel").length >= 12, "before #335: the grid was blank until the list answered");
  assert.ok(sign(grid));
  g.open();
  await t.flush();
  assert.equal(grid.querySelectorAll(".skel").length, 0);
  assert.ok(grid.querySelectorAll(".card").length >= 1);
});

// ----- 3. The title page

test("#335: the title page's Play · Loading… has the moving sign; the description's place is kept while it is asked", async () => {
  const g = gate();
  const t = await tv({ library: [film(1, "Sample")], answers: {
    "/api/entertainment/title/movie/tt0000001": async () => { await g.held; return { id: "tt0000001", kind: "movie", title: "Sample", description: "Words about it." }; } } });
  const page = t.H.screens.title;
  t.H.show("title", { entry: { title: { id: "tt0000001", kind: "movie", title: "Sample" }, lib: t.H.lib.items[0], name: "Sample" } });
  await t.flush();
  const play = page.el.querySelector(".btn.primary");
  assert.match(play.textContent, /Loading…/);
  assert.ok(sign(play), "before #335: Play · Loading… stood still");
  assert.ok(page.el.querySelector(".desc-wait"), "two grey lines where the description goes");
  g.open();
  await t.flush();
  assert.ok(!page.el.querySelector(".desc-wait"));
  assert.equal(page.el.querySelector(".desc").textContent, "Words about it.");
  assert.ok(!sign(page.el.querySelector(".btn.primary")), "Play is ready: no sign");
});

test("#335: a late title answer that brings Resume and Start over keeps the focus on My List, where the remote was", async () => {
  const g = gate();
  const t = await tv({ library: [film(1, "Sample")], position: 1200, answers: {
    "/api/entertainment/title/movie/tt0000001": async () => { await g.held; return { id: "tt0000001", kind: "movie", title: "Sample" }; } } });
  const page = t.H.screens.title;
  t.H.show("title", { entry: { title: { id: "tt0000001", kind: "movie", title: "Sample" }, lib: t.H.lib.items[0], name: "Sample" } });
  await t.flush();
  const list = () => page.el.querySelectorAll(".btn").filter((b) => /My List/.test(b.textContent))[0];
  await t.key("right");
  assert.ok(t.H.nav.current === list(), "the remote rests on My List while Play is loading");
  g.open();
  await t.flush();
  assert.ok(page.el.querySelectorAll(".btn").some((b) => /Start over/.test(b.textContent)), "the saved point brought Start over");
  assert.match(t.H.nav.current.textContent, /My List/, "before #335: the focus stayed at its index, now Start over");
});

test("#335: Get & play's wait has the moving sign beside its words; only the words change, the sign stays the same", async () => {
  const g = gate();
  const t = await tv({ answers: {
    "/api/entertainment/title/movie/tt0000005": { id: "tt0000005", kind: "movie", title: "Elsewhere", year: 2020 },
    "/api/entertainment/releases/movie/tt0000005": async (r) => { if (/order=true/.test(r.query)) await g.held; return { complete: true, choices: [] }; } } });
  t.storage.set("cs-tv:rights:viewer", "1");
  t.H.show("title", { entry: { title: { id: "tt0000005", kind: "movie", title: "Elsewhere" }, lib: null, name: "Elsewhere", year: "2020" } });
  await t.flush();
  await t.key("ok");
  const note = t.H.screens.title.el.querySelector(".t-note");
  assert.equal(note.textContent, "Asking your sources for a copy…", "the same words, no new sentence");
  const s = sign(note);
  assert.ok(s, "before #335: the words stood still for 25 s and more");
  t.H.screens.title.gp.say("Still asking.");
  assert.equal(note.textContent, "Still asking.");
  assert.ok(sign(note) === s, "the same sign, its movement not restarted");
  await t.key("back");
  assert.ok(!sign(t.H.screens.title.el.querySelector(".t-note")), "cancelled: no sign");
  g.open();
});

// ----- 5. Search

async function lateCatalog() {
  const g = gate();
  const owned = [film(1, "Arrival"), film(2, "Arrival Day", { title: { id: "tt0000003", title: "Arrival Day" } })];
  const t = await tv({ library: owned, answers: {
    "/api/entertainment/catalog": async (req) => {
      await g.held;
      return /kind=movie/.test(req.query) ? { items: [{ id: "tt0000009", title: "Arrivals", kind: "movie", year: 2019 }] } : { items: [] };
    } } });
  t.H.show("search");
  t.H.screens.search.set("arr");
  await t.advance(400);
  return { t, release: async () => { g.open(); await t.flush(); await t.advance(50); } };
}
const cards = (t) => t.H.screens.search.results.querySelectorAll(".card");

test("#335: your own titles first, the moving sign where the catalog's cards will come; gone once it answers", async () => {
  const { t, release } = await lateCatalog();
  const results = t.H.screens.search.results;
  assert.equal(cards(t).length, 2);
  assert.ok(sign(results.querySelector(".waiting")), "before #335: nothing said the catalog was still being asked");
  await release();
  assert.ok(!sign(results), "answered: no sign");
  assert.equal(cards(t).length, 3);
});

test("#335: the catalog's answer keeps the very card under the remote (and the others drawn), not a new one in its place", async () => {
  const { t, release } = await lateCatalog();
  const [first, second] = cards(t);
  t.H.nav.current = second;
  await release();
  assert.ok(t.H.nav.current === second, "before #335: a new card for the same title (its picture and its grow drawn again)");
  assert.ok(cards(t)[0] === first, "the other card drawn before is kept too");
});

test("#335: nothing typed matches yet: Searching… has the moving sign", async () => {
  const g = gate();
  const t = await tv({ library: [film(1, "Sample")], answers: {
    "/api/entertainment/catalog": async () => { await g.held; return { items: [] }; } } });
  t.H.show("search");
  t.H.screens.search.set("zz");
  await t.advance(400);
  const label = t.H.screens.search.results.querySelector(".section-label");
  assert.match(label.textContent, /^Searching…$/);
  assert.ok(sign(label), "before #335: Searching… stood still");
  g.open();
  await t.flush();
  await t.advance(50);
  assert.equal(t.H.screens.search.results.querySelector(".section-label").textContent, "No matches. Try fewer letters.");
});

// ----- light for a cheap TV stick, and reduced motion

test("#335: the signs move by opacity and transform only, wait a second before showing, and still change under reduced motion", () => {
  const css = fs.readFileSync(path.join(__dirname, "..", "www", "css", "tv.css"), "utf8");
  const frames = (name) => {
    const m = new RegExp("@keyframes " + name + " \\{([\\s\\S]*?\\})\\s*\\}").exec(css);
    assert.ok(m, "@keyframes " + name);
    return m[1];
  };
  for (const name of ["wait-in", "wait-dot", "wait-step", "skel"]) {
    const props = frames(name).match(/[a-z-]+(?=\s*:)/g) || [];
    assert.ok(props.length, name + " changes something");
    for (const p of props) assert.ok(p === "opacity" || p === "transform", name + " animates " + p + ": only opacity and transform");
  }
  assert.match(css, /\.wait \{[^}]*animation: wait-in \.2s 1s forwards;/, "the sign shows after a second: a quick answer shows none");
  const reduced = /@media \(prefers-reduced-motion: reduce\) \{([\s\S]*?)\n\}/.exec(css);
  assert.ok(reduced, "a reduced-motion block");
  assert.match(reduced[1], /\.wait i \{ animation-name: wait-step; animation-timing-function: steps\(1, end\); \}/,
    "reduced motion: the dots step between two looks, no gliding, but still change");
  assert.doesNotMatch(reduced[1], /\.wait[^{]*\{[^}]*animation: none/, "the sign is never stopped");
});
