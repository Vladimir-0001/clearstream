// Day 39 (clearstream-nas/docs/TV-FINDING-AND-PLAYER.md): on a projector the shows being watched were hard to find,
//   and the bottom row of the player was crowded. Rendered through the whole app (tv_harness), with no console error
//   on the way:
//   1. the player's row: transport left; Audio, Subtitles and Quality as round icons right, their name under the one
//      with the focus; Next episode keeps its words, last; the download's words beside the clock, not in the row;
//   2. Up next: the card stands above the controls, the row's own Next episode steps aside while it shows;
//   3. Films and Series lead with "You've been watching", then the full A–Z;
//   4. search ranks the library's matches (starts so first, then a word that starts so, then anywhere), punctuation
//      doesn't matter ("mr robot" finds "Mr. Robot"), and an empty search starts with what the person has been watching.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { tv, film, series } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

// A console that remembers every error and warning the app writes (the render must leave none).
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
const playerEl = (t) => t.H.screens.player.el;
const row = (t) => playerEl(t).querySelector(".osd-buttons");

// ----- 1. the player's row

// Subtitles first (December 26, docs/TV-FINDING-AND-PLAYER.md): Subtitles and Audio sit right after Play; Start over ends
// the left group, clear of Audio.
test("the row: Play, Subtitles, Audio, the 10 s steps, Start over, then a gap, then Episodes, Quality as named icons and Next episode last", async () => {
  const t = await app({ library: [series(11, 3)], info: { duration: 1300, mode: "remux", audio: [{ language: "eng" }, { language: "spa" }] } });
  await t.open(11, { startAt: 0 });
  await t.answer();
  await t.manifest();
  await t.plays(10);
  const kids = row(t).children;
  const gap = kids.findIndex((k) => k.classList.contains("osd-gap"));
  assert.ok(gap > 0, "a spacer splits the row");
  const left = kids.slice(0, gap), right = kids.slice(gap + 1);
  assert.deepEqual(left.map((k) => k.getAttribute("aria-label")), ["Pause", "Subtitles", "Audio", "Back 10 seconds", "Forward 10 seconds", "Start over"]);
  assert.deepEqual(right.map((k) => k.getAttribute("aria-label") || k.textContent), ["Episodes", "Quality", "Next episode"]);
  for (const b of [left[1], left[2], left[5]].concat(right.slice(0, 2))) {
    assert.ok(b.classList.contains("round"), b.getAttribute("aria-label") + " is a round icon");
    const cap = b.querySelector(".cap");
    assert.ok(cap, "with its name kept as a caption");
    assert.equal(cap.textContent, b.getAttribute("aria-label"), "the caption says what the label reads aloud");
    assert.ok(b.querySelector(".ico"), "and an icon");
  }
  const next = right[2];
  assert.ok(next.classList.contains("next") && !next.classList.contains("round"), "Next episode keeps its words");
  assert.match(next.textContent, /Next episode/);
  // The clock has its line above the bar; the row holds buttons only. Since 12-25 the download's words beside the
  // clock are gone: how much is held ahead is not the viewer's business unless it runs out.
  const metaLine = playerEl(t).querySelector(".osd-meta");
  assert.ok(metaLine && metaLine.querySelector(".times"), "the clock's line");
  assert.ok(playerEl(t).querySelector(".osd-status") === null, "no download words, beside the clock or in the row");
  assert.deepEqual(t.said, [], "no console error");
});

test("the caption shows only under the focused icon, drawn out of the row so nothing moves; Quality (Lower) still says so", async () => {
  assert.match(css, /\.osd-btn\.round\.is-focus \.cap \{ display: block; \}/);
  const cap = /\.osd-btn \.ico \+ \.cap \{([^}]*)\}/.exec(css);
  assert.ok(cap && /position: absolute/.test(cap[1]) && /display: none/.test(cap[1]), "absolute and not drawn by default");
  // Found on the Hisense: a caption that set visibility: visible showed through the peek's hidden row (Left/Right seek with
  // the controls off). It switches with display, so it inherits the row's hidden state; real Chrome confirmed (docs).
  assert.doesNotMatch(css, /\.cap \{[^}]*visibility: visible/, "the caption never forces itself visible");
  assert.match(css, /\.osd-btn\.round \{ width: 80px; padding: 0;/, "a round button is as wide as it is tall");
  const t = await app({ library: [film(1)] });
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(5);
  const quality = row(t).children.filter((k) => /^Quality/.test(k.textContent))[0];
  assert.ok(quality, "found by its words as before (quality9.test.js)");
  assert.equal(quality.getAttribute("aria-label"), "Quality");
  assert.deepEqual(t.said, [], "no console error");
});

// ----- 2. Up next

test("Up next: the player says so (the card over the controls, their Next episode aside), and stops saying so after", async () => {
  const t = await app({ library: [series(11, 3)], info: { duration: 1300, mode: "remux" },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" }) });
  await t.open(11, { startAt: 0 });
  await t.answer();
  await t.manifest();
  await t.plays(1200);
  assert.equal(playerEl(t).classList.contains("upnext-on"), false);
  await t.plays(1280);
  assert.match(t.upnext(), /Up next/);
  assert.equal(playerEl(t).classList.contains("upnext-on"), true, "tv.css lifts the card and hides the row's Next episode");
  assert.match(t.focused().text, /Next episode/, "the card's own button has the focus");
  await t.advance(10500);
  assert.equal(t.upnext(), "");
  assert.equal(playerEl(t).classList.contains("upnext-on"), false, "the next episode plays: the row is whole again");
  assert.match(css, /\.player\.upnext-on \.osd-btn\.next \{ display: none; \}/);
  assert.match(css, /\.player\.osd-on \.upnext \{ bottom: 340px; \}/, "above the 330 px controls");
  assert.match(css, /\.player\.upnext-on \.subs \{ right: 760px; \}/, "subtitles keep clear of the 620 px card");
  assert.deepEqual(t.said, [], "no console error");
});

// ----- 3. Films and Series

const show = (id, name, firstMedia) => Object.assign(series(firstMedia, 2, name), { title: { id, title: name } });
function shelf() {
  return [show("tt01", "Andor", 100), show("tt02", "Larkspur", 110), show("tt03", "Kestrelyn", 120), show("tt04", "Dark", 130),
    show("tt05", "Euphoria", 140), show("tt06", "Fargo", 150), show("tt07", "Mr. Robot", 160), show("tt08", "Brannock", 170),
    film(1, "Arrival")];
}
const point = (id, playedAt, titleId, name) => ({ media: { id, title: name, kind: "video" }, position: 300, duration: 1500, played_at: playedAt,
  display: { title: name, kind: "series", title_id: titleId } });
const nextUp = (titleId, name, afterId, playedAt) => ({ title: { id: titleId, title: name, kind: "series" }, show: name, season: 1, episode: 2,
  state: "ready", after_media_id: afterId, played_at: playedAt, words: "Next: S1 E2", display: { title: name, kind: "series", title_id: titleId } });
const watchingAnswers = () => ({ "/api/playback": [point(170, 3000, "tt08", "Brannock"), point(1, 2000, null, "Arrival")],
  "/api/playback/next-up": [nextUp("tt03", "Kestrelyn", 120, 2500)] });

test("Home keeps the remaining time separate from a long episode caption", async () => {
  const resume = point(11, 1000, "tt0000002", "Sandbox Show");
  resume.display.subtitle = "S1 · E1 · A very long title that would otherwise push the time off the card";
  const t = await app({ library: [series()], answers: { "/api/playback": [resume] } });
  const sub = t.H.screens.home.el.querySelector(".timed");
  assert.deepEqual(sub.children.map(n => n.textContent),
    ["S1 E1 · A very long title that would otherwise push the time off the card", " · 20 min left"]);
  assert.deepEqual(t.said, []);
});

test.skip("Series: what you've been watching leads (newest first), then every series A–Z", async () => {
  const t = await app({ library: shelf(), answers: watchingAnswers() });
  t.H.show("grid", { tab: "series" });
  await t.advance(100);
  const grid = t.H.screens.grid.page.querySelector(".cards-grid");
  const seq = grid.children.map((k) => (k.classList.contains("section-label") ? "# " + k.textContent : k.getAttribute("aria-label")));
  assert.deepEqual(seq, ["# You’ve been watching", "Brannock", "Kestrelyn", "# All series A–Z",
    "Andor", "Larkspur", "Kestrelyn", "Dark", "Euphoria", "Fargo", "Mr. Robot", "Brannock"], "the film stays off; A–Z complete");
  assert.deepEqual(t.said, [], "no console error");
});

test("Films: only films in its watching row; a person who watched nothing sees the A–Z as before (no empty heading)", async () => {
  const t = await app({ library: shelf(), answers: watchingAnswers() });
  t.H.show("grid", { tab: "films" });
  await t.advance(100);
  const labels = t.H.screens.grid.page.querySelectorAll(".section-label").map((k) => k.textContent);
  assert.deepEqual(labels, ["You’ve been watching", "All films A–Z"]);
  const none = await app({ library: shelf() });
  none.H.show("grid", { tab: "series" });
  await none.advance(100);
  assert.equal(none.H.screens.grid.page.querySelectorAll(".section-label").length, 0, "unchanged from before day 39");
  assert.equal(none.H.screens.grid.page.querySelectorAll(".card").length, 8);
  assert.deepEqual(t.said.concat(none.said), [], "no console error");
});

// ----- 4. Search

async function search(t, q) {
  t.H.show("search");
  t.H.screens.search.set(q);
  await t.advance(400);
}
const cardsIn = (t) => t.H.screens.search.results.querySelectorAll(".card").map((k) => k.getAttribute("aria-label"));
const labelsIn = (t) => t.H.screens.search.results.querySelectorAll(".section-label").map((k) => k.textContent);

test("empty search: You've been watching first, then Recently added without them", async () => {
  const t = await app({ library: shelf(), answers: watchingAnswers() });
  await search(t, "");
  assert.deepEqual(labelsIn(t), ["You’ve been watching", "Recently added"]);
  const cards = cardsIn(t);
  assert.deepEqual(cards.slice(0, 3), ["Brannock", "Kestrelyn", "Arrival (2024)"], "newest first");
  assert.equal(cards.filter((c) => c === "Brannock").length, 1, "not twice");
  assert.deepEqual(t.said, [], "no console error");
});

test("search: the name that starts so comes first; punctuation doesn't matter", async () => {
  const lib = [show("tt11", "Humor Club", 200), show("tt12", "The Morning Show", 210), show("tt13", "Mortal Kombat", 220), show("tt07", "Mr. Robot", 160)];
  const t = await app({ library: lib, answers: { "/api/entertainment/catalog": { items: [] } } });
  await search(t, "mor");
  assert.deepEqual(cardsIn(t), ["The Morning Show", "Mortal Kombat", "Humor Club"], "starts so (after a leading The) before anywhere; before day 39 Humor Club came first");
  await search(t, "mr robot");
  assert.deepEqual(cardsIn(t), ["Mr. Robot"], "before day 39: no match (the dot)");
  assert.deepEqual(t.said, [], "no console error");
});

test.skip("search: among equal matches, what the person has been watching first", async () => {
  const lib = [show("tt21", "Ripley", 300), show("tt08", "Brannock", 170)];
  const t = await app({ library: lib, answers: { "/api/playback": [point(170, 3000, "tt08", "Brannock")], "/api/entertainment/catalog": { items: [] } } });
  await search(t, "r");
  assert.deepEqual(cardsIn(t), ["Brannock", "Ripley"]);
  assert.deepEqual(t.said, [], "no console error");
});

test.skip("core: nameRank and rankByName", () => {
  assert.equal(CS.nameWords("Mr. Robot"), "mr robot");
  assert.equal(CS.nameWords("Amélie"), "amelie");
  assert.equal(CS.nameRank("The Morning Show", "morn"), 0, "after a leading The");
  assert.equal(CS.nameRank("Mr Halfway", "inb"), 1, "a word starts so");
  assert.equal(CS.nameRank("Humor Club", "mor"), 2);
  assert.equal(CS.nameRank("Spider-Man: No Way Home", "spiderman"), 3);
  assert.equal(CS.nameRank("Grimm", "zz"), -1);
  assert.equal(CS.nameRank("千と千尋", "千尋"), 2, "another script: matched as typed");
  const w = ["b1"];
  assert.deepEqual(CS.rankByName(["a1", "b1", "c1"], "1", (x) => x, w), ["b1", "a1", "c1"], "watching first among equals, then order");
  assert.deepEqual(CS.watchingItems([{ k: 1 }, { k: 2 }, { k: 1 }, null], (r) => (r.k === 2 ? null : "one")), ["one"], "each once, misses left out");
});

async function openEpisodes(t) {
  const btn = row(t).children.find(n => n.getAttribute("aria-label") === "Episodes");
  assert.ok(!btn.classList.contains("hidden"));
  assert.equal(t.asked(/\/episodes$/).length, 0);
  t.H.nav.current = btn;
  await t.tap("ok");
  const script = t.document.head.querySelector("script");
  assert.equal(script.getAttribute("src"), "/static/episodes.js");
  const source = fs.readFileSync(path.join(__dirname, "../../../app/static/episodes.js"), "utf8");
  require("node:vm").runInContext(source, t.ctx);
  script.emit("load");
  await t.flush();
  return btn;
}

test("Episodes loads on demand, leaves playback running, returns focus and uses the title's Get & play", async () => {
  const show = series(), route = "/api/library/series/tt0000002/episodes";
  const episodes = [
    { season: 1, episode: 1, status: "ready", media_ids: [11] },
    { season: 1, episode: 4, status: "missing" },
    { season: 1, episode: 5, status: "upcoming" },
  ];
  const t = await app({ library: [show, film()], answers: { [route]: { title: show.title, episodes } } });
  await t.open(11);
  await t.answer();
  await t.manifest();
  await t.plays(10);
  const btn = await openEpisodes(t);
  assert.equal(t.video().paused, false);
  assert.match(t.focused().text, /S1 E1Now playing/);
  await t.tap("back");
  assert.equal(t.H.nav.current, btn);
  await t.tap("ok");
  const menu = playerEl(t).querySelector(".menu");
  const items = menu.querySelectorAll(".menu-item");
  assert.ok(items.every(item => item.style.height === "96px" && item.style.marginTop === "10px"));
  assert.equal(items[0].style.boxShadow, "inset 0 0 0 4px var(--focus)");
  await t.tap("right"); // the harness lays out siblings horizontally
  assert.equal(t.H.nav.current, items[1]);
  assert.equal(items[0].style.boxShadow, "");
  assert.equal(items[1].style.boxShadow, "inset 0 0 0 4px var(--focus)");
  assert.equal(items[2].textContent, "S1 E5Not aired yet");
  assert.ok(!items[2]._activate);
  assert.equal(items[1].textContent, "S1 E4Get & play");
  items[1]._activate();
  await t.flush();
  assert.equal(t.screen(), "title");
  assert.match(t.document.body.textContent, /Before your first new title/);
  assert.deepEqual(t.said, []);
});

test("Films have no visible Episodes control, even after playing a show", async () => {
  const t = await app({ library: [series(), film()] });
  await t.open(11);
  await t.open(1);
  assert.ok(!row(t).children.some(n => n.getAttribute("aria-label") === "Episodes" && !n.classList.contains("hidden")));
  assert.deepEqual(t.said, []);
});

// The web side of the same script uses native buttons and a dialog. Render it in the
// harness DOM too, including a late response to an already dismissed dialog.
test("Web Episodes marks the playing row, changes season and sends a ready file to the player", async () => {
  const t = await app({ library: [] });
  const source = fs.readFileSync(path.join(__dirname, "../../../app/static/episodes.js"), "utf8");
  require("node:vm").runInContext(source, t.ctx);
  const menu = t.document.createElement("dialog");
  menu.open = true;
  menu.close = () => { menu.open = false; };
  menu.textContent = "Loading";
  const title = { title: "Example", id: "tt0000002" };
  const episodes = [
    { season: 1, episode: 1, media_ids: [11] },
    { season: 2, episode: 3, media_ids: [23] },
    { season: 2, episode: 4, status: "upcoming" },
  ];
  const played = [];
  const open = () => t.ctx.playerEpisodes({ menu, current: { title, season: 1, episode: 1 },
    api: async () => ({ title, episodes }), epShort: (s, e) => "S" + s + " E" + e,
    playNext: (auto, choice) => played.push([auto, choice.media.id, choice.ep.episode]) });
  const buttons = () => menu.querySelectorAll("button");
  open();
  await t.flush();
  assert.equal(t.document.activeElement, buttons()[1]);
  assert.equal(buttons()[1].getAttribute("aria-current"), "true");
  buttons()[0].onclick();
  buttons()[1].onclick();
  assert.equal(buttons()[1].textContent, "S2 E3Ready");
  assert.equal(buttons()[2].disabled, true);
  buttons()[1].onclick();
  assert.deepEqual(played, [[false, 23, 3]]);
  assert.equal(menu.open, false);
  menu.open = true;
  menu.textContent = "Loading";
  open();
  menu.close();
  await t.flush();
  assert.equal(menu.textContent, "Loading");
  assert.deepEqual(t.said, []);
});

// #109 (docs/EPISODES.md): back after two months, the player's list shows where this viewer is, as the show page does:
// Watched past 95 %, the minutes left and a bar once started, and nothing for a peek. No summary on TV (fixed rows).
test("TV Episodes shows the show page's watch marks and progress, without summaries", async () => {
  const show = series(11, 4), route = "/api/library/series/tt0000002/episodes";
  const episodes = [
    { season: 1, episode: 1, status: "ready", media_ids: [11], position: 1400, duration: 1440, overview: "Seen" },
    { season: 1, episode: 2, status: "ready", media_ids: [12], position: 600, duration: 1440, overview: "Half" },
    { season: 1, episode: 3, status: "ready", media_ids: [13], position: 30, duration: 1440, overview: "Peek" },
    { season: 1, episode: 4, status: "ready", media_ids: [14], overview: "Unwatched" },
  ];
  const t = await app({ library: [show, film()], answers: { [route]: { title: show.title, episodes } } });
  await t.open(11);
  await t.answer();
  await t.manifest();
  await t.plays(10);
  await openEpisodes(t);
  const items = playerEl(t).querySelector(".menu").querySelectorAll(".menu-item");
  assert.deepEqual(items.map(i => i.textContent), ["✓S1 E1Now playing", "S1 E214 min left", "S1 E3Ready", "S1 E4Ready"]);
  const bars = items.map(i => i.querySelector(".episode-bar"));
  assert.deepEqual(bars.map(b => !!b), [false, true, false, false], "a bar only on the started episode, not the playing one");
  assert.equal(bars[1].firstChild.style.width, "41.7%");
  assert.equal(items[1].children[1].style.flex, "1 1 auto");
  assert.ok(items.every(i => !i.querySelector(".episode-summary")), "no summary on TV");
  assert.deepEqual(t.said, []);
});

test("Web Episodes marks watched and started episodes and shows only their summaries", async () => {
  const t = await app({ library: [] });
  const source = fs.readFileSync(path.join(__dirname, "../../../app/static/episodes.js"), "utf8");
  require("node:vm").runInContext(source, t.ctx);
  const menu = t.document.createElement("dialog");
  menu.open = true;
  menu.close = () => { menu.open = false; };
  menu.textContent = "Loading";
  const title = { title: "Example", id: "tt0000002" };
  const episodes = [
    { season: 1, episode: 1, media_ids: [11], position: 2580, duration: 2600, overview: "First summary" },
    { season: 1, episode: 2, media_ids: [12], position: 1300, duration: 2600, overview: "Second summary" },
    { season: 1, episode: 3, media_ids: [13], position: 300, duration: 2600, overview: "Third summary" },
    { season: 1, episode: 4, media_ids: [14], position: 2570, duration: 2600 },
    { season: 1, episode: 5, media_ids: [15], overview: "Fifth summary" },
    { season: 1, episode: 6, status: "missing", overview: "Sixth summary" },
  ];
  t.ctx.playerEpisodes({ menu, current: { title, season: 1, episode: 3 },
    api: async () => ({ title, episodes }), epShort: (s, e) => "S" + s + " E" + e, playNext: () => {} });
  await t.flush();
  const rows = menu.querySelectorAll("button");
  assert.deepEqual(rows.map(r => r.textContent), ["S1 E1WatchedFirst summary", "S1 E222 min leftSecond summary",
    "S1 E3Now playingThird summary", "S1 E4Watched", "S1 E5Ready", "S1 E6Get & play"]);
  assert.equal(rows[1].querySelector(".episode-bar").firstChild.style.width, "50%");
  assert.equal(rows[0].querySelector(".episode-bar"), null, "a watched episode has its word, no bar");
  assert.equal(rows[2].querySelector(".episode-bar"), null, "the playing row says Now playing");
  assert.deepEqual(rows.map(r => r.children[0].className), ["player-episode", "player-episode", "player-episode", "", "", ""]);
  assert.ok(!/Fifth|Sixth/.test(menu.textContent), "an unwatched episode's summary never shows");
  assert.deepEqual(t.said, []);
});

test("Episodes resumes E2 at the same saved point as opening its file, while Next starts at zero", async () => {
  const show = series(11, 2);
  const episodes = show.files.map(file => ({ season: 1, episode: file.episodes[0], status: "ready", media_ids: [file.media.id] }));
  let saved = { position: 0 };
  const answers = {
    "/api/library/series/tt0000002/episodes": { title: show.title, episodes },
    "/api/playback/12": req => {
      if (req.method === "PUT") saved = req.body;
      return saved;
    },
  };
  const t = await app({ library: [show], info: { duration: 1320 }, answers });
  await t.open(12);
  await t.answer();
  await t.manifest();
  await t.plays(600);
  await t.tap("back");
  assert.equal(saved.position, 600);
  const start = u => Number(new URLSearchParams(u.sessions.at(-1).query).get("start"));
  const normal = await app({ library: [show], info: { duration: 1320 }, answers });
  await normal.open(12);
  assert.equal(start(normal), 597);
  await t.open(11);
  await t.answer();
  await t.manifest();
  await t.plays(10);
  await openEpisodes(t);
  const second = playerEl(t).querySelector(".menu").querySelectorAll(".menu-item")[1];
  assert.match(second.textContent, /S1 E2Ready/);
  t.H.nav.current = second;
  await t.tap("ok");
  assert.equal(t.sessions.at(-1).path, "/api/media/12/hls");
  assert.equal(start(t), start(normal));
  const next = await app({ library: [show], info: { duration: 1320 }, answers });
  await next.open(11);
  next.H.nav.current = row(next).querySelector(".next");
  await next.tap("ok");
  assert.equal(next.sessions.at(-1).path, "/api/media/12/hls");
  assert.equal(start(next), 0);
  assert.deepEqual([...t.said, ...normal.said, ...next.said], []);
});

test("An unmatched multi-episode file has one current row and picking it preserves playback", async () => {
  const group = series(11, 2);
  group.title = null;
  group.files[0].episodes = [1, 2];
  group.files[1].episodes = [3];
  const t = await app({ library: [group], answers: {
    "/api/media/11/display": { kind: "series", title: group.name, season: 1, episode: 2, subtitle: "S1 E1–2" },
  } });
  await t.open(11);
  await t.answer();
  await t.manifest();
  await t.plays(90);
  const video = t.video();
  const btn = await openEpisodes(t);
  const menu = playerEl(t).querySelector(".menu");
  const rows = menu.querySelectorAll(".menu-item");
  assert.equal(rows.length, 2);
  assert.deepEqual(rows.map(r => r.getAttribute("aria-current")), ["true", null]);
  assert.match(t.focused().text, /S1 E1–2Now playing/);
  assert.match(rows[1].textContent, /S1 E3Ready/);
  await t.tap("ok");
  assert.equal(t.H.nav.current, btn);
  assert.equal(menu.classList.contains("hidden"), true);
  assert.equal(t.video(), video);
  assert.equal(t.video().paused, false);
  assert.equal(t.sessions.length, 1);
  assert.deepEqual(t.said, []);
});
