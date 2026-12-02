// Day 17, apps team (clearstream-nas/docs/PLAY-NOW.md "Day 17: apps", item 1): Home shows GET /api/playback/next-up
// (docs/EPISODES.md "Day 16: the next episode in Continue watching"). S2 E3 of Mr Halfway watched to the end, S2 E4 not
// on the NAS: the web shows "Next: S2 E4 · Not on your NAS yet"; the TV showed nothing, so the viewer had to find the show.
// Now the TV's Continue watching has that card. OK opens the title page (which names S2 E4 and says where to get it); the
// card plays nothing, and the hero says how the episode gets here (the TV doesn't download, D15-7).
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const SHOW = { id: "tt8100001", title: "Mr Halfway", kind: "series", year: "2018", backdrop: "b.jpg", episodes: [] };
const n2 = (x) => String(x).padStart(2, "0");
const media = (id, season, episode) => ({ id, title: "Mr Halfway S" + n2(season) + "E" + n2(episode), kind: "video", size: 1,
  mtime: 1, rel_path: "Mr Halfway (2018)/Season " + n2(season) + "/Mr Halfway S" + n2(season) + "E" + n2(episode) + ".mkv" });
const file = (id, season, episode, position) => ({ season, episodes: [episode], position: position || 0, duration: 1500, played_at: 0,
  hidden: false, media: media(id, season, episode) });
const library = () => [{ kind: "series", name: "Mr Halfway", year: "2018", title: SHOW, files: [file(23, 2, 3, 1500)] }];
// The server's next-up entry (app/routers/playback.py NextUp).
const entry = (extra) => Object.assign({ title: SHOW, show: "Mr Halfway", season: 2, episode: 4, episode_title: "Hard Rain",
  state: "missing", progress: null, released: "2019-03-01", words: "Next: S2 E4 · Hard Rain", status_words: "Not on your NAS yet",
  after_media_id: 23, played_at: 1000, display: { title: "Mr Halfway", kind: "series", title_id: SHOW.id } }, extra);
const point = (id, playedAt, extra) => Object.assign({ media: media(id, 1, id), position: 300, duration: 1500, played_at: playedAt,
  display: { title: "Film " + id, kind: "movie" } }, extra);

const home = (t) => t.H.screens.home.el;
const row = (t) => home(t).querySelectorAll("section.row").filter((r) => r.getAttribute("data-row") === "continue")[0];
const cards = (t) => (row(t) ? row(t).querySelectorAll(".card") : []);
const nextCard = (t) => home(t).querySelector(".card.next-up");

test("owner P0 on the TV: a missing next episode is a card that says so", async () => {
  const t = await tv({ library: library(), answers: { "/api/playback/next-up": [entry()] } });
  const card = nextCard(t);
  assert.ok(card, "before day 17 the TV had no card: Continue watching was empty");
  assert.equal(card.querySelector(".sub").textContent, "Next: S2 E4 · Hard Rain · Not on your NAS yet");
  assert.equal(card.querySelector(".progress"), null, "nothing of it was watched: no bar");
  assert.equal(card.getAttribute("aria-label"), "Mr Halfway, Next: S2 E4 · Hard Rain · Not on your NAS yet");
  // The hero says where to get it, in place of the show's description.
  await t.advance(300);
  assert.equal(t.H.screens.home.hero.desc.textContent,
    "Not on your NAS yet. Get & play it from its page."); // day 27: the TV's own Get & play
  assert.match(t.H.screens.home.hero.meta.textContent, /Next: S2 E4 · Hard Rain/);
});

test("OK on a next-up card opens the show's title page and plays nothing", async () => {
  const t = await tv({ library: library(), answers: { "/api/playback/next-up": [entry()],
    "/api/library/series/tt8100001/episodes": { episodes: [] }, "/api/entertainment/title/series/tt8100001": SHOW } });
  assert.equal(t.focused().class.split(" ").includes("next-up"), true, "the row's first card has the focus");
  await t.key("ok");
  assert.equal(t.screen(), "title");
  assert.equal(t.H.screens.title.entry.title.id, SHOW.id);
  assert.equal(t.asked(/\/hls\?/).length, 0, "no session asked");
});

test("the words say only what is happening", () => {
  assert.equal(CS.nextUpNote(entry({ state: "upcoming", status_words: "Airs Mar 4, 2099" })), "Airs Mar 4, 2099");
  assert.equal(CS.nextUpNote(entry({ state: "unknown", status_words: "Air date unknown" })), "Air date unknown");
  assert.equal(CS.nextUpNote(entry({ state: "downloading", status_words: "Still downloading: 40% so far" })),
    "Still downloading: 40% so far. It plays on this TV once it has finished.");
  assert.equal(CS.nextUpNote(entry({ status_words: "" })), "Get & play it from its page.");
});

test("order by finish, one card per show, entries with no page left out", () => {
  const film = point(7, 900), larkspur = point(31, 2000, { display: { title: "Larkspur", kind: "series", title_id: "tt8100002" } });
  const rows = CS.continueRows([larkspur, film], [
    entry(),                                                       // finished at 1000: between Larkspur and the film
    entry({ title: { id: "tt8100002", kind: "series", title: "Larkspur" }, played_at: 1500 }), // Larkspur has its own card
    entry({ title: null, played_at: 3000 }),                       // no catalog title: no page to open
    entry({ title: { id: "tt1", kind: "series", title: "X" }, after_media_id: 0 }),
  ]);
  assert.deepEqual(rows.map((r) => (r.next_up ? "next:" + r.title.id : r.media.id)), [31, "next:tt8100001", 7]);
  assert.deepEqual(CS.continueRows([film], null).map((r) => r.media.id), [7], "an older server: no next-up list");
});

test("an older server without the route leaves the row as it was", async () => {
  const t = await tv({ library: library(), answers: { "/api/playback": [point(7, 900)] } }); // next-up answers 404
  assert.deepEqual(cards(t).map((c) => c.getAttribute("aria-label")), ["Continue Film 7"]);
});

// ----- the family's path: the cards that play are as they were

test("regression: a point from another screen and day 16's 0:00 card play, and the show isn't listed twice", async () => {
  // S2 E4 played to 5:00 on the laptop (the hand-off): its card resumes there; a next-up entry for the same show is left
  // out. Day 16's 0:00 card for an episode on the NAS still plays at once.
  const handoff = point(24, 3000, { media: media(24, 2, 4), display: { title: "Mr Halfway", kind: "series", title_id: SHOW.id, subtitle: "S2 E4" } });
  const zero = point(44, 2500, { position: 0, display: { title: "Larkspur", kind: "series", title_id: "tt8100002", subtitle: "S2 E4" },
    up_next: { season: 2, episode: 4, state: "ready", words: "Next: S2 E4 · Naranja", status_words: "" } });
  const t = await tv({ library: library(), answers: { "/api/playback": [handoff, zero], "/api/playback/next-up": [entry({ played_at: 2800 })] } });
  assert.deepEqual(cards(t).map((c) => c.getAttribute("aria-label")), ["Continue Mr Halfway", "Continue Larkspur"]);
  assert.equal(cards(t)[0].querySelector(".sub").textContent, "S2 E4 · 20 min left");
  assert.equal(cards(t)[1].querySelector(".sub").textContent, "Next: S2 E4 · Naranja");
  await t.key("ok");
  assert.equal(t.screen(), "player", "a point plays at once");
});
