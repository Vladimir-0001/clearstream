// Day 18, apps team (clearstream-nas/docs/PLAY-NOW.md "Day 18: apps"). Item 4: Continue watching by `played_at`, as the
// web's continueCards (a show's point always beat its next-up entry, whatever the dates).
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
const library = () => [{ kind: "series", name: "Mr Halfway", year: "2018", title: SHOW, files: [file(23, 2, 3, 1500), file(15, 1, 5, 400)] }];
// The server's next-up entry (app/routers/playback.py NextUp).
const entry = (extra) => Object.assign({ title: SHOW, show: "Mr Halfway", season: 2, episode: 4, episode_title: "Hard Rain",
  state: "missing", progress: null, released: "2019-03-01", words: "Next: S2 E4 · Hard Rain", status_words: "Not on your NAS yet",
  after_media_id: 23, played_at: 1000, display: { title: "Mr Halfway", kind: "series", title_id: SHOW.id } }, extra);
const point = (id, playedAt, extra) => Object.assign({ media: media(id, 1, id), position: 300, duration: 1500, played_at: playedAt,
  display: { title: "Film " + id, kind: "movie" } }, extra);
const key = (r) => (r.next_up ? "next:" + r.title.id : r.media.id);

const home = (t) => t.H.screens.home.el;
const row = (t) => home(t).querySelectorAll("section.row").filter((r) => r.getAttribute("data-row") === "continue")[0];
const cards = (t) => (row(t) ? row(t).querySelectorAll(".card") : []);

// ----- item 4

test("item 4: a show's later finish beats its old part-watched point", () => {
  // S1 E5 left at 6:40 long ago (played_at 500); S2 E3 watched to the end later (1000), S2 E4 not on the NAS.
  const old = point(15, 500, { media: media(15, 1, 5), display: { title: "Mr Halfway", kind: "series", title_id: SHOW.id, subtitle: "S1 E5" } });
  const film = point(7, 900);
  const rows = CS.continueRows([film, old], [entry()]);
  assert.deepEqual(rows.map(key), ["next:" + SHOW.id, 7], "before day 18: [7, 15], the old point beat the newer finish");
});

test("item 4: the newer point still wins (the hand-off), and the order is the web's", () => {
  const handoff = point(24, 3000, { media: media(24, 2, 4), display: { title: "Mr Halfway", kind: "series", title_id: SHOW.id } });
  const larkspur = point(31, 2000, { display: { title: "Larkspur", kind: "series", title_id: "tt8100002" } });
  const rows = CS.continueRows([handoff, larkspur, point(7, 900)], [
    entry({ played_at: 2800 }),                                                                // older than the hand-off: out
    entry({ title: { id: "tt8100002", kind: "series", title: "Larkspur" }, after_media_id: 30, played_at: 2500 }), // newer: in
    entry({ title: { id: "tt9", kind: "series", title: "Z" }, after_media_id: 90, played_at: 950 }),
  ]);
  assert.deepEqual(rows.map(key), [24, "next:tt8100002", "next:tt9", 7]);
  // The web's rule, written out: both lists by played_at (newest first, ties in order), a show's first kept.
  const web = (data, ups) => {
    const have = new Set();
    return [...data, ...ups.filter((e) => e?.title?.id && e.after_media_id).map((e) => ({ ...e, next_up: true }))]
      .sort((a, b) => (b.played_at || 0) - (a.played_at || 0))
      .filter((p) => { const s = p.next_up ? p.title.id : p.display?.kind === "series" && p.display.title_id; return !s || (!have.has(s) && !!have.add(s)); });
  };
  const data = [handoff, larkspur, point(7, 900), point(8, 900)];
  const ups = [entry({ played_at: 900 }), entry({ title: { id: "tt8100002", kind: "series", title: "Larkspur" }, played_at: 1999 })];
  assert.deepEqual(CS.continueRows(data, ups).map(key), web(data, ups).map(key), "ties keep points first, as the web");
});

test("item 4: equal times keep the server's order on an engine whose sort isn't stable", () => {
  const many = [];
  for (let i = 0; i < 30; i++) many.push(point(100 + i, 1000));
  assert.deepEqual(CS.continueRows(many, [entry({ played_at: 1000, title: { id: "tt2", kind: "series", title: "Q" } })]).map(key),
    many.map((p) => p.media.id).concat(["next:tt2"]));
});

test("item 4 on Home: the next-up card replaces the old point and plays nothing", async () => {
  const old = point(15, 500, { media: media(15, 1, 5), display: { title: "Mr Halfway", kind: "series", title_id: SHOW.id, subtitle: "S1 E5" } });
  const t = await tv({ library: library(), answers: { "/api/playback": [old], "/api/playback/next-up": [entry()] } });
  assert.deepEqual(cards(t).map((c) => c.getAttribute("aria-label")), ["Mr Halfway, Next: S2 E4 · Hard Rain · Not on your NAS yet"]);
});

// ----- item 3: the end once the Up next card is due (the web player's watchPoint at the credits)

const { series } = require("./tv_harness.js");
const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" });
// Plays episode 11 (of a 3-episode season: 12 is its next) to `at` of `duration`, then Back; the last save's body.
async function closedAt(at, duration, extra = {}) {
  const t = await tv(Object.assign({ library: [series(11, 3)], info: { duration, mode: "remux" }, session: vod }, extra));
  await t.open(11, { startAt: 0 });
  await t.answer();
  await t.manifest();
  await t.plays(at);
  await t.key("back");
  await t.advance(100);
  const saves = t.saves().filter((r) => r.path === "/api/playback/11");
  return { t, body: saves[saves.length - 1].body };
}

test("item 3: a close in the Up next card saves the episode's end", async () => {
  const { t, body } = await closedAt(1285, 1300);
  assert.match(t.H.screens.player.el.querySelector(".upnext").textContent, /Up next/, "the card was up");
  assert.deepEqual([body.position, body.duration], [1300, 1300], "before day 18: 1285 (98.8 %), left for the server to move");
  assert.equal(CS.resumePoint({ position: body.position, duration: body.duration }), 0, "finished: Play starts over / moves on");
});

test("item 3 guards: before the card, before 85 %, and with no next episode the point is as watched", async () => {
  assert.equal((await closedAt(1260, 1300)).body.position, 1260, "40 s left: no card yet");
  assert.equal((await closedAt(600, 1300)).body.position, 600, "the hand-off point mid-episode");
  // A 100 s episode: the card is due at 75 s, but 80 s is under the 85 % floor (the server's).
  assert.equal((await closedAt(80, 100)).body.position, 80);
  assert.equal((await closedAt(90, 100)).body.position, 100, "past the floor, in the card's time");
  // The last episode (no next): no card, as before; the server's own rule decides.
  const last = await tv({ library: [series(11, 1)], info: { duration: 1300, mode: "remux" }, session: vod });
  await last.open(11, { startAt: 0 }); await last.answer(); await last.manifest(); await last.plays(1285);
  await last.key("back"); await last.advance(100);
  assert.equal(last.saves().filter((r) => r.path === "/api/playback/11").pop().body.position, 1285);
  assert.deepEqual([CS.watchPoint(1290, 1300, true), CS.watchPoint(1290, 1300, false), CS.watchPoint(1400, 1300, false)], [1300, 1290, 1300]);
});

// ----- item 2: the title page's honest "airs on…" main button (the web's U17-10)

function ep(id, season, episode, position, playedAt) {
  return { season, episodes: [episode], position: position || 0, duration: 1500, played_at: playedAt || 0, hidden: false, media: media(id, season, episode) };
}
// S1 E1-E3 and S2 E1-E4 watched to the end, S2 E4 last; S2 E5 listed, not aired (or no date: `released` "").
const watched = (s1e1) => [s1e1 || ep(11, 1, 1, 1500, 100), ep(12, 1, 2, 1500, 110), ep(13, 1, 3, 1500, 120),
  ep(21, 2, 1, 1500, 200), ep(22, 2, 2, 1500, 210), ep(23, 2, 3, 1500, 220), ep(24, 2, 4, 1500, 230)];
const listing = (released, s2e5) => [[1, 1], [1, 2], [1, 3], [2, 1], [2, 2], [2, 3], [2, 4]].map(([s, e]) =>
  ({ season: s, episode: e, title: "Episode " + e, released: "2018-09-25", status: "ready", media_ids: [s * 10 + e] }))
  .concat([Object.assign({ season: 2, episode: 5, title: "Episode 5", released, status: "upcoming", media_ids: [] }, s2e5)]);
const showGroup = (files) => ({ kind: "series", name: "Mr Halfway", year: "2018", title: SHOW, files, resume: null });
const tpage = (t) => t.H.screens.title.el;
const buttons = (t) => tpage(t).querySelector(".t-actions").children.map((b) => b.textContent);
const tnote = (t) => tpage(t).querySelector(".t-note").textContent;
async function titlePage(files, released, extra = {}, s2e5) {
  const t = await tv({ library: [showGroup(files)], info: { duration: 1500, mode: "remux" }, answers: Object.assign({
    "/api/library/series/tt8100001/episodes": { episodes: listing(released, s2e5) }, "/api/entertainment/title/series/tt8100001": SHOW }, extra) });
  const lib = t.H.lib.items[0];
  t.H.show("title", { entry: { title: SHOW, lib, name: lib.name, year: lib.year } });
  await t.flush();
  await t.flush();
  return t;
}
const hlsAsks = (t) => t.requests.filter((r) => /\/hls$/.test(r.path)).map((r) => r.path + "?" + (/start=[\d.]+/.exec(r.query) || [""])[0]);

test("item 2: the next episode airs later: the main button says when, plays nothing; Start over is beside it", async () => {
  const t = await titlePage(watched(), "2099-03-04");
  assert.deepEqual(buttons(t), ["S2 E5 airs Mar 4, 2099", "Start over", "My List"], "before day 18: [PlayS1 E1, My List]");
  const main = tpage(t).querySelector(".t-actions").children[0];
  assert.equal(main.getAttribute("data-primary"), "upcoming");
  assert.ok(main.classList.contains("disabled"), "dimmed");
  assert.equal(tnote(t), "S2 E5 hasn’t aired yet: it airs on Mar 4, 2099. Start over plays the show again from S1 E1.");
  assert.equal(t.H.nav.current, main, "the first focus is on the button that plays nothing");
  await t.key("ok"); // a stray OK
  assert.equal(t.screen(), "title");
  assert.deepEqual(hlsAsks(t), [], "nothing started");
  await t.key("right");
  await t.key("ok"); // the deliberate press
  assert.equal(t.screen(), "player");
  assert.deepEqual(hlsAsks(t), ["/api/media/11/hls?start=0.00"], "S1 E1 from its start");
});

test("item 2: the server says S2 E5 is upcoming (no catalog date): its word, its date", async () => {
  const shown = { kind: "series", title: "Mr Halfway", season: 2, episode: 4, next: null,
    next_status: { season: 2, episode: 5, title: "Episode 5", state: "upcoming", media_id: null, progress: null, released: "2023-11-15" } };
  const t = await titlePage(watched(), "", { "/api/media/24/display": shown });
  // The harness's clock is 2023-11-14 (UTC).
  assert.deepEqual(buttons(t), ["S2 E5 airs tomorrow", "Start over", "My List"], "before day 18: [Next: S2 E5not aired yet, My List]");
  assert.equal(tnote(t), "S2 E5 hasn’t aired yet: it airs tomorrow. Start over plays the show again from S1 E1.");
});

test("item 2: S1 E1 part-watched: Resume S1 E1 beside it; S1 E1 not on this TV: that press says so", async () => {
  const t = await titlePage(watched(ep(11, 1, 1, 400, 90)), "2099-03-04",
    { "/api/playback/11": { position: 400, duration: 1500, updated_at: 90, server_time: 1700000000 } });
  assert.deepEqual(buttons(t), ["S2 E5 airs Mar 4, 2099", "ResumeS1 E1", "My List"]);
  assert.equal(tnote(t), "S2 E5 hasn’t aired yet: it airs on Mar 4, 2099. Resume plays S1 E1 from 6:40.");
  const gone = await titlePage(watched().slice(1), "2099-03-04");
  assert.deepEqual(buttons(gone), ["S2 E5 airs Mar 4, 2099", "Start over", "My List"]);
  await gone.key("right");
  await gone.key("ok");
  assert.equal(gone.screen(), "title");
  assert.deepEqual(hlsAsks(gone), [], "nothing to play here");
  assert.match(tnote(gone), /S1 E1 isn’t in your library yet\./);
});

test("item 2 guards: an aired next episode plays, one in progress resumes, the whole show watched is a rewatch", async () => {
  // S2 E5 aired and on the NAS (its date tomorrow in the catalog: a time zone): Play S2 E5.
  const here = await titlePage(watched().concat([ep(25, 2, 5)]), "2023-11-15");
  assert.deepEqual(buttons(here), ["PlayS2 E5", "My List"]);
  // S2 E4 in progress (the hand-off): Resume, as before.
  const part = watched();
  part[6] = ep(24, 2, 4, 300, 230);
  const going = await titlePage(part, "2099-03-04", { "/api/playback/24": { position: 300, duration: 1500, updated_at: 230, server_time: 1700000000 } });
  assert.deepEqual(buttons(going), ["ResumeS2 E4 · 5:00", "Start over", "My List"]);
  // No S2 E5 listed at all: the show is watched, Play S1 E1 (a rewatch), as the web.
  const t = await tv({ library: [showGroup(watched())], answers: { "/api/library/series/tt8100001/episodes": { episodes: listing("x").slice(0, 7) },
    "/api/entertainment/title/series/tt8100001": SHOW } });
  t.H.show("title", { entry: { title: SHOW, lib: t.H.lib.items[0], name: "Mr Halfway", year: "2018" } });
  await t.flush(); await t.flush();
  assert.deepEqual(buttons(t), ["PlayS1 E1", "My List"]);
});

test("item 2: the words, by date", () => {
  const now = Date.UTC(2026, 10, 24, 12);
  const w = (released) => CS.airsWords({ season: 2, episode: 5, released }, now);
  assert.deepEqual(w("2026-11-24"), { label: "S2 E5 airs today", said: "S2 E5 hasn’t aired yet: it airs today." });
  assert.equal(w("2026-11-25").label, "S2 E5 airs tomorrow");
  assert.equal(w("2026-11-27").label, "S2 E5 airs in 3 days");
  assert.equal(w("2027-01-02").label, "S2 E5 airs Jan 2, 2027");
  assert.equal(w("").label, "S2 E5 hasn’t aired yet");
  assert.equal(w("2026-11-01").label, "S2 E5 hasn’t aired yet", "a date gone by, the server still says upcoming: no date");
});

// ----- item 1: Hide on the TV (Info, or OK held), with Undo

const { reply } = require("./tv_harness.js");
const larkspur = () => point(31, 2000, { media: Object.assign(media(31, 2, 2), { title: "Larkspur S02E02" }), display: { title: "Larkspur", kind: "series", title_id: "tt8100002", subtitle: "S2 E2" } });
const appEl = (t) => t.H.screens.home.el.parentNode;
const modalButtons = (t) => (appEl(t).querySelector(".modal") ? appEl(t).querySelector(".modal").querySelectorAll(".btn").map((b) => b.textContent) : null);
const toastText = (t) => (appEl(t).querySelector(".toast") ? appEl(t).querySelector(".toast").textContent : "");
const deletes = (t) => t.requests.filter((r) => r.method !== "GET" && /^\/api\/playback\/\d+(\/restore)?$/.test(r.path)).map((r) => r.method + " " + r.path);
const plays = (t, id) => t.requests.filter((r) => r.path === "/api/media/" + id + "/playback-info").length;
const labels = (t) => cards(t).map((c) => c.getAttribute("aria-label"));
async function homeWith(extra = {}) {
  return tv({ library: library(), answers: Object.assign({ "/api/playback": [larkspur(), point(7, 900)], "/api/playback/next-up": [entry({ played_at: 950 })],
    "/api/playback/31/restore": reply(204, null), "/api/playback/23/restore": reply(204, null) }, extra) });
}

test("item 1: Info on a Continue card opens its menu; Hide hides it, Undo brings it back", async () => {
  const t = await homeWith();
  assert.deepEqual(labels(t), ["Continue Larkspur", "Mr Halfway, Next: S2 E4 · Hard Rain · Not on your NAS yet", "Continue Film 7"]);
  await t.key("info");
  assert.deepEqual(modalButtons(t), ["Resume", "Hide from Continue watching", "Cancel"], "before day 18: no menu, nothing at all");
  assert.equal(t.focused().text, "Resume", "the card's own action first: a lost key release never hides");
  await t.key("right");
  await t.key("ok");
  assert.equal(modalButtons(t), null);
  assert.deepEqual(deletes(t), ["DELETE /api/playback/31"]);
  assert.equal(t.focused().text, "Hidden “Larkspur” from Continue watchingOK: Undo", "the tile has the focus");
  assert.equal(plays(t, 31), 0, "nothing played");
  await t.key("ok"); // Undo
  assert.deepEqual(deletes(t), ["DELETE /api/playback/31", "POST /api/playback/31/restore"]);
  assert.equal(labels(t)[0], "Continue Larkspur");
  assert.equal(t.H.nav.current.getAttribute("aria-label"), "Continue Larkspur", "the card is back, with the focus");
});

test("item 1: OK held opens the menu; a short OK still plays at once (the family's path)", async () => {
  const t = await homeWith();
  await t.tap("left"); // the TV shows it sends key releases (the first card: nowhere to go)
  t.H.screens.home.preview(cards(t)[0]._entry); // the hero, as the card's next focus draws it
  await t.advance(200);
  // Day 28 round 2 (docs/UI.md): the hero no longer says "Hold OK for more"; the held OK below still opens the menu.
  assert.doesNotMatch(t.H.screens.home.hero.meta.textContent, /Hold OK for more/);
  await t.key("ok");
  await t.advance(700); // held
  assert.deepEqual(modalButtons(t), ["Resume", "Hide from Continue watching", "Cancel"]);
  await t.keyup("ok");
  assert.equal(plays(t, 31), 0, "the hold's release plays nothing");
  await t.key("back"); // closes the menu
  assert.equal(modalButtons(t), null);
  assert.equal(t.H.nav.current.getAttribute("aria-label"), "Continue Larkspur");
  // A short press: OK and its release, well under the hold.
  await t.key("ok");
  await t.advance(120);
  await t.keyup("ok");
  assert.equal(t.screen(), "player", "Continue watching plays on a press, as before");
  assert.equal(plays(t, 31), 1);
});

test("item 1 guard: a TV that sends no key releases plays on the press, as before", async () => {
  const t = await homeWith();
  await t.advance(200);
  assert.doesNotMatch(t.H.screens.home.hero.meta.textContent, /Hold OK/, "no hint for a hold this TV can't tell");
  await t.key("ok");
  assert.equal(t.screen(), "player");
});

test("item 1: a next-up card hides the episode watched to the end; the tile folds at the press that leaves it (#300 r2)", async () => {
  const t = await homeWith();
  t.H.nav.current = cards(t)[1]; // the next-up card (the harness lays rows and the top bar out on one line)
  await t.key("info");
  assert.deepEqual(modalButtons(t), ["Go to title page", "Hide from Continue watching", "Cancel"]);
  await t.key("right");
  await t.key("ok");
  assert.deepEqual(deletes(t), ["DELETE /api/playback/23"], "after_media_id, as the web hides it");
  await t.key("right"); // #300 r2: no timer; the press that leaves the tile folds it
  await t.advance(300);
  assert.deepEqual(labels(t), ["Continue Larkspur", "Continue Film 7"]);
  assert.equal(t.H.nav.current.getAttribute("aria-label"), "Continue Film 7", "the focus moves on to the next card");
});

test("item 1: a Hide the server refused says so and changes nothing", async () => {
  const t = await homeWith({ "/api/playback/31": (r) => (r.method === "DELETE" ? reply(503, { detail: "The disk is busy" }) : undefined) });
  await t.key("info");
  await t.key("right");
  await t.key("ok");
  assert.match(toastText(t), /^Couldn’t hide it/);
  assert.equal(labels(t)[0], "Continue Larkspur", "the UI never says Hidden for a card the server kept");
  assert.ok(!cards(t).some((c) => c.classList.contains("hidden-tile")));
});
