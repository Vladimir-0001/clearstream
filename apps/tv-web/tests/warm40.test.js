// Day 40, owner P0 (apps/tv-web/README.md "Day 40: TV warm-ups"): "also fix warms in 10 foot ui we have so so much more
// warms on big committed screens people actually read synopsis and click around". Before today the TV warmed only the
// library file a title page opened on (from 0:00): a card the focus rested on, a Continue card, a title not on the NAS,
// the episode the focus rested on and the one after it warmed nothing, so Play and Get & play started cold. Now each is a
// warm-up, after a dwell (a rail scrolled past warms nothing), capped (LIVE at once, PER_MIN a minute, once per title).
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film } = require("./tv_harness.js");

const movie = (i) => ({ id: "tt10000" + String(i).padStart(2, "0"), title: "Catalog Film " + i, kind: "movie", year: "2020" });
const FILMS = Array.from({ length: 30 }, (_, i) => movie(i + 1));
const recs = (list = FILMS) => ({ "/api/entertainment/recommendations": { personalized: true, for_you: list, explore: [] } });
// The warm-ups the TV sent: the local index's lookups (prefetch=true), the greedy title lookups (play=true&wait=0), the
// file warms (POST /api/media/ID/warm) and the cancels (DELETE /api/entertainment/warm).
const prefetches = (t) => t.requests.filter((r) => /\/releases\//.test(r.path) && /prefetch=true/.test(r.query));
const greedy = (t) => t.requests.filter((r) => /\/releases\//.test(r.path) && /play=true&wait=0/.test(r.query));
const fileWarms = (t) => t.requests.filter((r) => r.method === "POST" && /^\/api\/media\/\d+\/warm$/.test(r.path));
const cancels = (t) => t.requests.filter((r) => r.method === "DELETE" && r.path === "/api/entertainment/warm");
const idOf = (r) => r.path.split("/").at(-1);

async function home(more = {}) {
  const t = await tv({ ...more, answers: { ...recs(), ...(more.answers || {}) } });
  await t.advance(50);
  return t;
}

test("a card the focus rests on is warmed (the local index asked for its copy); one scrolled past is not", async () => {
  const t = await home();
  assert.equal(t.H.nav.current._entry.title.id, FILMS[0].id, "Home opens on the first catalog card");
  await t.key("right");
  await t.advance(300);
  await t.key("right"); // 300 ms on film 2: a pass, not a dwell
  assert.equal(prefetches(t).length, 0, "nothing yet: before day 40 nothing ever");
  await t.advance(800);
  assert.deepEqual(prefetches(t).map(idOf), [FILMS[2].id], "only the card the focus rested on");
  assert.match(prefetches(t)[0].query, /^wait=0&prefetch=true$/, "the local index, never a public source");
  await t.key("left");
  await t.key("right"); // back on film 3: asked within 5 minutes, not again
  await t.advance(2000);
  assert.equal(prefetches(t).length, 1);
});

test("the cap: scrolling a rail with dwells warms at most 12 a minute, and never more than 2 at once", async () => {
  const t = await home();
  for (let i = 0; i < 29; i++) { await t.key("right"); await t.advance(800); } // 29 dwells in 23 s
  assert.equal(prefetches(t).length, 12, "PER_MIN: the indexer and qBittorrent are never flooded");
  await t.advance(60000);
  await t.key("left");
  await t.advance(800);
  assert.equal(prefetches(t).length, 13, "a minute later a dwell warms again");

  // Answers that never come: two in flight, then nothing more until one is in.
  const hang = await tv({ answers: { ...recs(), ...Object.fromEntries(FILMS.map((f) => ["/api/entertainment/releases/movie/" + f.id, () => new Promise(() => {})])) } });
  await hang.advance(50);
  for (let i = 0; i < 6; i++) { await hang.key("right"); await hang.advance(800); }
  assert.equal(prefetches(hang).length, 2, "LIVE: two warm-ups in flight at most");
});

test("a Continue card warms its file at the point it continues from", async () => {
  const f = film(7, "Kept Film");
  const t = await home({ library: [f], answers: { "/api/playback": [{ media: f.files[0].media, position: 600, duration: 5657, played_at: 1,
    display: { title: "Kept Film", kind: "movie" } }], ...recs([]) } });
  assert.match(t.H.nav.current.getAttribute("aria-label"), /^Continue Kept Film/);
  await t.advance(800);
  const w = fileWarms(t);
  assert.equal(w.length, 1);
  assert.equal(w[0].path, "/api/media/7/warm");
  assert.equal(w[0].query, "at=597", "Play continues at 9:57 (CS.resumePoint): that is what is read into memory");
});

const MATRIX = { id: "tt0133093", title: "The Matrix", kind: "movie", year: "1999" };
async function titlePage({ rights }) {
  const t = await tv({ answers: { "/api/entertainment/title/movie/tt0133093": MATRIX,
    "/api/entertainment/releases/movie/tt0133093": { complete: true, sources: 1, choices: [], play_order: [], play_now: false } } });
  if (rights) t.storage.set("cs-tv:rights:viewer", "1");
  t.H.show("title", { entry: { title: MATRIX, lib: null, name: "The Matrix", year: "1999" } });
  await t.flush();
  return t;
}

test("a title page being read asks Get & play's lookup at once, keeps it alive, and lets it go when left unpressed", async () => {
  const t = await titlePage({ rights: true });
  assert.equal(greedy(t).length, 1, "the copy Play would take is started while the synopsis is read");
  assert.match(greedy(t)[0].query, /^play=true&wait=0$/);
  await t.advance(60000);
  assert.equal(greedy(t).length, 2, "re-asked every minute: the server's sheet warm lasts 90 s after an ask");
  await t.advance(11 * 60000);
  assert.ok(greedy(t).length <= 11, "and not for ever (KEEP_MAX)");
  await t.key("back");
  assert.equal(cancels(t).length, 1, "left without a press: its copy is cancelled");
});

test("before the rights answer the title page asks only the local index; a press keeps the warm (no cancel)", async () => {
  const t = await titlePage({ rights: false });
  assert.equal(greedy(t).length, 0, "nothing searched before the rights answer");
  assert.equal(prefetches(t).length, 1);
  await t.key("back");
  assert.equal(cancels(t).length, 0);

  const p = await titlePage({ rights: true });
  await p.key("ok"); // Get & play
  await p.advance(100);
  await p.key("back");
  await p.key("back");
  assert.equal(cancels(p).length, 0, "Get & play owns the copy now");
});

test("nothing warms in the player, signed out, or with the page hidden", async () => {
  const t = await home();
  t.H.setUser(null);
  await t.key("right");
  await t.advance(1000);
  assert.equal(prefetches(t).length, 0, "signed out");
  t.H.setUser("viewer");
  t.document.hidden = true;
  await t.key("right");
  await t.advance(1000);
  assert.equal(prefetches(t).length, 0, "the TV's page hidden");
  t.document.hidden = false;
  await t.key("right");
  await t.advance(1000);
  assert.equal(prefetches(t).length, 1);
});

// An episode the focus rests on (1 s): its file at its point when it's here, else the local index; with the episode
// here and the next one missing, the next one too (binge-ahead: the next episode is ready before the end).
const SHOW = { id: "tt8100001", title: "Mr Halfway", kind: "series", year: "2018",
  episodes: [1, 2, 3].map((n) => ({ season: 1, episode: n, title: "Ep " + n, released: "2018-09-0" + n })) };
const epFile = (id, n, position) => ({ season: 1, episodes: [n], position, duration: 1500, played_at: 0, hidden: false,
  media: { id, title: "Mr Halfway S01E0" + n, kind: "video", size: 1, mtime: 1, rel_path: "Mr Halfway/Season 01/Mr Halfway S01E0" + n + ".mkv" } });

test("an episode the focus rests on warms its file at its point, and the next episode not on the NAS", async () => {
  const group = { kind: "series", name: "Mr Halfway", year: "2018", title: SHOW, files: [epFile(21, 1, 0), epFile(22, 2, 400)] };
  const t = await tv({ library: [group], answers: { "/api/entertainment/title/series/tt8100001": SHOW,
    "/api/library/series/tt8100001/episodes": { episodes: SHOW.episodes } } });
  t.H.show("title", { entry: { title: SHOW, lib: group, name: "Mr Halfway", year: "2018" } });
  await t.flush();
  // The Magic Remote's pointer over the episodes (resume10.test.js): a quick pass over E1, then a rest on E2.
  const app = t.H.screens.title.el.parentNode;
  const point = (card, x) => { for (const name of ["mousemove", "mouseover"]) for (const fn of app.listeners.get(name) || []) fn({ target: card, clientX: x, clientY: 560 }); };
  const cards = [...t.H.screens.title.el.querySelectorAll(".ep")];
  assert.equal(cards.length, 3, "the rail lists S1 E1-E3");
  const opened = fileWarms(t).map((r) => r.path + "?" + r.query); // the page's own warm of the file Play opens on (before day 40 too)
  const byPointer = (id) => fileWarms(t).slice(opened.length).filter((r) => r.path === "/api/media/" + id + "/warm");
  point(cards[0], 150);
  assert.ok(t.H.nav.current === cards[0], "E1 has the focus");
  await t.advance(400);
  point(cards[1], 450);
  assert.ok(t.H.nav.current === cards[1], "E2 has the focus");
  assert.equal(byPointer(21).length, 0, "E1 passed over: not warmed");
  await t.advance(900);
  assert.equal(byPointer(22).length, 0, "an episode is a dwell of 1 s");
  await t.advance(200);
  assert.deepEqual(byPointer(22).map((r) => r.query), ["at=397"], "E2 at its point");
  assert.deepEqual(prefetches(t).map((r) => r.query), ["season=1&episode=3&wait=0&prefetch=true"], "S1 E3 is not here: asked for");
});

// The same in the real app (www/) in headless Chrome at 1920x1080 (edgefocus40.test.js's harness), driven by the
// remote's keys with real time: a pass warms nothing, a dwell warms that card, and 14 dwells in a row warm 12.
// Skipped without Chrome or Chromium. TV_WWW: another tree's www/ (the code before day 40, to see it fail there).
const path = require("node:path");
const { launch, chrome } = require("../../../tests/sheet_browser.js");
const WWW = path.resolve(process.env.TV_WWW || path.join(__dirname, "..", "www"));
const nap = (ms) => new Promise((r) => setTimeout(r, ms));

test("in Chrome: a pass over a card warms nothing, a dwell warms it, and dwells are capped at 12 a minute", { skip: !chrome() && "no Chrome or Chromium" }, async () => {
  const b = await launch({ viewport: { width: 1920, height: 1080 }, staticDir: WWW,
    answers: { ...recs(), ...Object.fromEntries(FILMS.map((f) => ["/api/entertainment/releases/movie/" + f.id,
      { complete: true, sources: 0, choices: [], play_order: [] }])) },
    storage: { "cs-tv:who": JSON.stringify({ user: "sbx-member", at: Date.now() }) } });
  try {
    await b.send("Page.navigate", { url: "http://clearstream.test/static/index.html" });
    await b.waitFor(() => document.querySelector(".screen.home.active .card"), { what: "Home with its catalog row" });
    await b.key("ArrowDown"); // with nothing on the NAS Home opens on its tabs: down to the row
    await b.waitFor(() => document.querySelector(".screen.active .card.is-focus"), { what: "the first card focused" });
    const warmed = () => b.requests.filter((r) => /\/releases\//.test(r.path) && /prefetch=true/.test(r.query)).map(idOf);
    const at = await b.evaluate(() => Number((document.querySelector(".screen.active .card.is-focus").textContent.match(/Catalog Film (\d+)/) || [])[1]));
    assert.ok(at >= 1, "a catalog card has the focus");
    await nap(250);
    await b.key("ArrowRight"); // the next one passed over in 0.25 s
    await nap(250);
    await b.key("ArrowRight");
    await nap(1100);
    assert.deepEqual(warmed(), [FILMS[at + 1].id], "only the card the focus rested on");
    for (let i = 0; i < 13; i++) { await b.key("ArrowRight"); await nap(850); }
    assert.equal(warmed().length, 12, "14 dwells in 12 s: 12 warm-ups, never a flood");
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});
