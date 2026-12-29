// #309 (UI team, 12-28): a title or an episode that isn't here said "Not downloaded" on the TV while OK on it does a
// Get & play. An episode's line now says "Get & play" (the player's Episodes list's word), and anything not here says
// "Not in your library" where no VPN was ever set up and nothing can fetch it (docs/NEWCOMER-TEST.md, finding 3).
// Otherwise a title gets no pill: on a title page the main button says "Get & play", and on Home OK on a card opens
// its page, not Get & play (desk review r1), so Home's hero doesn't promise it.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv } = require("./tv_harness.js");

const FILM = { id: "tt1375666", kind: "movie", title: "Inception", year: "2010" };
const SHOW = { id: "tt8100001", title: "Mr Halfway", kind: "series", year: "2018" };
const catalog = [1, 2, 3].map((e) => ({ season: 1, episode: e, title: "Episode " + e, released: "2018-09-25" }));
const file = (id, e) => ({ season: 1, episodes: [e], position: 0, duration: 1500, played_at: 0, hidden: false,
  media: { id, title: "Mr Halfway S01E0" + e, kind: "video", rel_path: "Mr Halfway (2018)/Season 01/Mr Halfway S01E0" + e + ".mkv", size: 1 } });
const show = () => ({ kind: "series", name: "Mr Halfway", year: "2018", title: SHOW, files: [file(11, 1), file(12, 2)] });
const status = (off) => ({ "/api/system/status": { no_vpn: off } });
const page = (t) => t.H.screens.title.el;
const pills = (el) => el.querySelectorAll(".pill").map((p) => p.textContent);
async function open(t, title, lib) {
  t.H.show("title", { entry: { title, lib: lib || null, name: title.title, year: title.year } });
  for (let i = 0; i < 4; i++) await t.flush();
}

test("#309: a film that isn't here: no pill beside its Get & play button; with no VPN, 'Not in your library'", async () => {
  const answers = { [`/api/entertainment/title/movie/${FILM.id}`]: FILM };
  const on = await tv({ answers: Object.assign({}, answers, status(false)) });
  await open(on, FILM);
  assert.deepEqual(pills(page(on)), [], "the button says Get & play; no 'Not downloaded' above it");
  const off = await tv({ answers: Object.assign({}, answers, status(true)) });
  await open(off, FILM);
  assert.deepEqual(pills(page(off)), ["Not in your library"]);
});

test("#309: Home's hero over a title that isn't here has no pill (OK opens its page), or 'Not in your library' with no VPN", async () => {
  for (const [off, want] of [[false, []], [true, ["Not in your library"]]]) {
    const t = await tv({ answers: Object.assign({ [`/api/entertainment/title/movie/${FILM.id}`]: FILM }, status(off)) });
    await open(t, FILM); // the title page asks /api/system/status
    t.H.show("home");
    await t.flush();
    const home = t.H.screens.home;
    home.preview({ title: FILM, name: FILM.title, year: FILM.year });
    await t.advance(2000);
    assert.deepEqual(pills(home.hero.meta), want, `no VPN: ${off}`);
  }
});

test("#309: a show's episode that isn't here says Get & play under its name, or 'Not in your library' with no VPN", async () => {
  for (const [off, word] of [[false, "Get & play"], [true, "Not in your library"]]) {
    const t = await tv({ library: [show()], answers: Object.assign({ "/api/library/series/tt8100001/episodes": { episodes: catalog },
      "/api/entertainment/title/series/tt8100001": SHOW }, status(off)), info: { duration: 1500 } });
    const lib = t.H.lib.items[0];
    t.H.show("title", { entry: { title: SHOW, lib, name: lib.name, year: lib.year } });
    for (let i = 0; i < 4; i++) await t.flush();
    const where = page(t).querySelectorAll(".ep").map((c) => (c.querySelector(".where") || { textContent: "" }).textContent);
    assert.equal(where.length, 3, where.join(" | "));
    assert.equal(where[2], word, `S1 E3, not here (no VPN: ${off})`);
    assert.ok(where.every((w) => !/Not downloaded/.test(w)), where.join(" | "));
  }
});
