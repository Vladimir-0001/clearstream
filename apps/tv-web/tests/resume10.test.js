// Day 10, show-resume team (clearstream-nas/docs/EPISODES.md "Day 10: resuming a show"): the day-10 user team's TV
// title page of Mr Halfway, at 1280x720 with the Magic Remote's pointer.
// - U10-4: after S2 E1 was watched to 0:43 (S1 E3, S2 E2 and S2 E3 to the end before), Play offered "S1 · E1" (the
//   library's `resume`, empty because 0:43 was a "peek", else the first file). Now the web sheet's rule (CS.showTarget).
// - The "S1 · E1" in the Play button was grey on teal; the focus started on the E1 card under the still pointer,
//   which scrolled the show's name off the top.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { tv } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const SHOW = { id: "tt8100001", title: "Mr Halfway", kind: "series", year: "2018" };
const NOW = Date.parse("2026-11-22T19:20:00Z");
const catalog = [];
for (let s = 1; s <= 3; s++) for (let e = 1; e <= 6; e++) catalog.push({ season: s, episode: e, title: "Episode " + e, released: "2018-09-25" });
// A library file as /api/library sends it: the viewer's point and when it was played (seconds).
function ep(id, season, episode, position, duration, playedAt, hidden) {
  const n = (x) => String(x).padStart(2, "0");
  return { season, episodes: [episode], position, duration, played_at: playedAt || 0, hidden: !!hidden,
    media: { id, title: "Mr Halfway S" + n(season) + "E" + n(episode), kind: "video", rel_path: "Mr Halfway (2018)/Season " + n(season) + "/Mr Halfway S" + n(season) + "E" + n(episode) + ".mkv", size: 1 } };
}
// The user team's sandbox: S1 episodes of 20 s, S2 episodes of 3 minutes; S2 E1 played last, to 0:43.
const files = () => [ep(11, 1, 1, 0, 20), ep(12, 1, 2, 0, 20), ep(13, 1, 3, 20, 20, 1000),
  ep(21, 2, 1, 43, 180, 1100), ep(22, 2, 2, 180, 180, 900), ep(23, 2, 3, 180, 180, 950)];
const pick = (list, listed) => {
  const r = CS.showTarget(list, listed === undefined ? catalog : listed, NOW);
  return r && { season: r.season, episode: r.episode, media: r.file ? r.file.media.id : null, resume: r.resume };
};

// ----- U10-4: the rule

test("U10-4: the episode played last, part-watched (0:43 of 3:00), is resumed", () => {
  assert.deepEqual(pick(files()), { season: 2, episode: 1, media: 21, resume: true });
});
test("U10-4: the episode played last watched to the end: the next one, here or not", () => {
  const list = files().filter((f) => f.media.id !== 21);
  list[4] = ep(23, 2, 3, 180, 180, 1050); // S2 E3 to the end, after S1 E3
  assert.deepEqual(pick(list), { season: 2, episode: 4, media: null, resume: false }, "S2 E4 isn't on this NAS");
  list.push(ep(24, 2, 4, 0, 180));
  assert.deepEqual(pick(list), { season: 2, episode: 4, media: 24, resume: false });
});
test("a peek, a hidden part-watched episode and a special don't count; the whole show watched starts over", () => {
  const list = files();
  list[3] = ep(21, 2, 1, 9, 180, 1100); // 9 s of 3:00: a peek (#309: under RESUME_FROM, 10 s)
  list.push(ep(31, 0, 1, 300, 1500, 1200), ep(24, 2, 4, 1000, 1500, 1150, true)); // a special, a hidden S2 E4
  assert.deepEqual(pick(list), { season: 1, episode: 4, media: null, resume: false }, "S1 E3, finished, decides");
  assert.deepEqual(pick([ep(11, 1, 1, 9, 1500, 100)]), { season: 1, episode: 1, media: 11, resume: false }, "9 s of 25 min");
  const all = catalog.map((c, i) => ep(100 + i, c.season, c.episode, 180, 180, 10 + i));
  assert.deepEqual(pick(all), { season: 1, episode: 1, media: 100, resume: false });
});
test("#309: from 10 s in, the episode played last is where Play goes, as on the web (was 2 minutes or 10 %)", () => {
  // S1 E3 watched to the end, then a minute of S2 E1 (25 minutes): Play offered the episode after S1 E3.
  const list = files().filter((f) => f.media.id !== 21);
  list.push(ep(21, 2, 1, 60, 1500, 1100));
  assert.deepEqual(pick(list), { season: 2, episode: 1, media: 21, resume: true }, "a minute in");
  list[list.length - 1] = ep(21, 2, 1, 10, 1500, 1100);
  assert.deepEqual(pick(list), { season: 2, episode: 1, media: 21, resume: true }, "exactly 10 s in");
  list[list.length - 1] = ep(21, 2, 1, 9.5, 1500, 1100);
  assert.deepEqual(pick(list), { season: 1, episode: 4, media: null, resume: false }, "9.5 s is still a peek");
});
test("a show the catalog doesn't know: the files on disk stand in for its list", () => {
  assert.deepEqual(pick([ep(11, 1, 1, 20, 20, 5), ep(12, 1, 2, 0, 20), ep(13, 1, 3, 0, 20)], []),
    { season: 1, episode: 2, media: 12, resume: false });
  assert.equal(CS.showTarget([], [], NOW), null);
});

// ----- the title page

// S2 E3 watched to the end last, S2 E4 not downloaded.
const s2e3Last = () => files().filter((f) => f.media.id !== 21).map((f) => (f.media.id === 23 ? ep(23, 2, 3, 180, 180, 1050) : f));
const group = (list) => ({ kind: "series", name: "Mr Halfway", year: "2018", title: SHOW, files: list });
const buttons = (t) => t.H.screens.title.el.querySelector(".t-actions").children.map((b) => b.textContent);
async function title(t) {
  const lib = t.H.lib.items[0];
  t.H.show("title", { entry: { title: SHOW, lib, name: lib.name, year: lib.year } });
  await t.flush();
}
const answers = { "/api/library/series/tt8100001/episodes": { episodes: catalog }, "/api/entertainment/title/series/tt8100001": SHOW,
  "/api/playback/21": { position: 43, duration: 180, updated_at: 1100, server_time: 1101 } };

test("U10-4: the title page resumes S2 · E1 from where it was left, and Play opens it there", async () => {
  const t = await tv({ library: [group(files())], answers, info: { duration: 180 } });
  await title(t);
  // Was ["PlayS1 · E1", "My List"].
  assert.deepEqual(buttons(t), ["ResumeS2 E1 · 0:43", "Start over", "My List"]); // day 11 (U11-5): the web's form
  const page = t.H.screens.title.el;
  assert.equal(page.querySelector(".chip.current").textContent, "Season 2", "the episodes open on its season");
  await t.key("ok");
  assert.match(t.requests.filter((r) => /\/hls$/.test(r.path)).at(-1).path, /\/api\/media\/21\/hls$/);
});

test("U10-4: the next episode not on this NAS: the main button names it and plays nothing", async () => {
  const t = await tv({ library: [group(s2e3Last())], answers });
  await title(t);
  // Day 27: its Get & play (getplay27.test.js), which asks the rights question first; nothing plays from a guess.
  assert.deepEqual(buttons(t), ["Get & playS2 E4", "My List"]); // day 14: "S2 E4"; day 27: was "Next: S2 E4not downloaded"
  const how = "S2 E4 isn’t in your library yet. Get & play plays it while it downloads, as soon as its opening is in.";
  assert.equal(t.H.screens.title.el.querySelector(".t-note").textContent, how);
  await t.key("ok");
  assert.equal(t.requests.filter((r) => /\/hls$/.test(r.path)).length, 0, "nothing plays");
  assert.match(t.document.body.querySelector(".modal").textContent, /^Before your first new title/);
});

test("the focus starts on the main button, and a still pointer over an episode card doesn't take it", async () => {
  const t = await tv({ library: [group(files())], answers, info: { duration: 180 } });
  const app = t.H.screens.title.el.parentNode;
  const fireMouse = (name, target, x, y) => { for (const fn of app.listeners.get(name) || []) fn({ target, clientX: x, clientY: y }); };
  // The Magic Remote clicked the show's card on Home at (142, 559) and stays there.
  fireMouse("mousemove", app, 142, 559);
  fireMouse("mousedown", app, 142, 559);
  await title(t);
  const main = t.H.screens.title.el.querySelector(".t-actions").children[0];
  // (Compared by identity: a failing assert.equal would print two whole fake DOM trees, which takes minutes.)
  const focused = () => (t.H.nav.current === main ? "main button" : t.H.nav.current === card ? "E1 card" : "elsewhere");
  const card = t.H.screens.title.el.querySelector(".ep");
  assert.equal(focused(), "main button");
  fireMouse("mouseover", card, 142, 559); // the page drawn under the pointer: the browser says it is over E1
  fireMouse("mousemove", card, 142, 559);
  assert.equal(focused(), "main button", "was the E1 card, which scrolled the name off the top");
  fireMouse("mousemove", card, 150, 560); // the pointer moves: it leads again
  fireMouse("mouseover", card, 150, 560);
  assert.equal(focused(), "E1 card");
});

test("the episode in the teal Play button is in the button's own dark ink", () => {
  const css = fs.readFileSync(path.join(__dirname, "..", "www", "css", "tv.css"), "utf8");
  assert.match(css, /\.btn\.primary \.sub \{ color: #06221f;/);
  // Focused (white), the focus colour still wins: it is the more specific rule.
  assert.match(css, /\.btn\.f\.is-focus \.sub, \.setting\.f\.is-focus \.sub \{ color: #3a3a46; \}/);
});
