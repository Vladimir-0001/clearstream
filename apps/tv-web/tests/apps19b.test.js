// Day 19, apps 2 team (clearstream-nas/docs/PLAY-NOW.md "Day 19: apps 2"). U19-9: the player's "0:06 ahead on this TV"
// was written at most once a second, and only when it changed (it counted up ~20 times a second); owner 12-25 took the
// words and their 1 s refresh away. U19-10: Hide's tile
// narrows away over 250 ms while the row closes up, with the focus already on its neighbour (the cards jumped 448 px).
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { tv, film, reply } = require("./tv_harness.js");

// ----- U19-9

const SEGS = 400; // 4 s each: far more than 8 s of fetching brings
const VOD = "#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXT-X-TARGETDURATION:4\n" + Array.from({ length: SEGS }, (_, i) =>
  `#EXT-X-MAP:URI="init${i}.mp4?playback_token=t"\n#EXTINF:4.000000,\nseg${i}.m4s?playback_token=t\n`).join("") + "#EXT-X-ENDLIST\n";
const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" });

// Since 12-25 the corner and its 1 s refresh are gone (only trouble is worth words).
// Nothing is written beside the clock while the feed fetches fast, and no film starts a 1 s timer of its own (cheap TVs
// paid for one each second); the one 1 s timer is linkWatch's, set once when the player first starts.
const perSecond = (t) => t.timers.filter((x) => x.every === 1000).map((x) => x.fn.name || "anonymous").join(",");

test("U19-9, owner 12-25: nothing beside the clock while the feed fetches fast, and no 1 s refresh for it", async () => {
  const t = await tv({ library: [film(1)], info: { duration: SEGS * 4, mode: "remux" }, session: vod, playlist: () => ({ status: 200, body: VOD }) });
  Object.assign(t.H.cache, { store: new t.ctx.CS.MemoryStore(1e9), budget: 1e9 });
  // A fast link: every fragment arrives 50 ms after its ask (rb-tv: the feed's onChange ~20 times a second).
  t.ctx.CS.xhrFetch = () => new Promise((resolve) => t.ctx.setTimeout(() => resolve({ status: 200, data: { byteLength: 100, slice() { return this; } } }), 50));
  await t.open(1, { startAt: 0 });
  await t.answer();
  await t.manifest();
  await t.plays(1);
  await t.key("pause"); // paused: the OSD stays up
  if (!t.H.screens.player.el.classList.contains("osd-on")) await t.key("info");
  assert.ok(t.H.screens.player.el.classList.contains("osd-on"));
  await t.advance(8000);
  assert.ok(t.H.screens.player.el.querySelector(".osd-status") === null, "no corner");
  const text = String(t.H.screens.player.el.textContent);
  assert.doesNotMatch(text, /ahead on this TV|on this TV/, text);
  assert.equal(perSecond(t), "linkWatch", "no 1 s timer of the player's own");
});

test("U19-9 guard, owner 12-25: the OSD coming up writes nothing, and no film leaves a 1 s timer behind", async () => {
  const t = await tv({ library: [film(1), film(2, "Second Film")], info: { duration: SEGS * 4, mode: "remux" }, session: vod,
    playlist: () => ({ status: 200, body: VOD }) });
  Object.assign(t.H.cache, { store: new t.ctx.CS.MemoryStore(1e9), budget: 1e9 });
  t.ctx.CS.xhrFetch = () => new Promise(() => {}); // nothing arrives: nothing ahead
  for (const id of [1, 2]) {
    await t.open(id, { startAt: 0 });
    await t.answer();
    await t.manifest();
    await t.plays(1);
    await t.key("pause");
    if (!t.H.screens.player.el.classList.contains("osd-on")) await t.key("info");
    assert.ok(t.H.screens.player.el.querySelector(".osd-status") === null, `film ${id}: no corner`);
    assert.doesNotMatch(String(t.H.screens.player.el.textContent), /ahead on this TV/, `film ${id}`);
    assert.equal(perSecond(t), "linkWatch", `film ${id}: no 1 s timer of its own`);
    await t.key("back");
  }
});

// ----- U19-10

const n2 = (x) => String(x).padStart(2, "0");
const media = (id, season, episode) => ({ id, title: "Mr Halfway S" + n2(season) + "E" + n2(episode), kind: "video", size: 1,
  mtime: 1, rel_path: "Mr Halfway (2018)/Season " + n2(season) + "/Mr Halfway S" + n2(season) + "E" + n2(episode) + ".mkv" });
const point = (id, playedAt, extra) => Object.assign({ media: media(id, 1, id), position: 300, duration: 1500, played_at: playedAt,
  display: { title: "Film " + id, kind: "movie" } }, extra);
const larkspur = () => point(31, 2000, { media: Object.assign(media(31, 2, 2), { title: "Larkspur S02E02" }), display: { title: "Larkspur", kind: "series", title_id: "tt8100002", subtitle: "S2 E2" } });
const row = (t) => t.H.screens.home.el.querySelectorAll("section.row").filter((r) => r.getAttribute("data-row") === "continue")[0];
const cards = (t) => (row(t) ? row(t).querySelectorAll(".card") : []);
const labels = (t) => cards(t).map((c) => c.getAttribute("aria-label"));
const rail = (t) => row(t).querySelector(".rail");
const HIDDEN_LARKSPUR = "Hidden Larkspur from Continue watching. OK: Undo";

async function hidden() {
  const state = { points: [larkspur(), point(7, 900), point(8, 800)] };
  const t = await tv({ answers: { "/api/playback": () => state.points, "/api/playback/next-up": [], "/api/playback/31/restore": reply(204, null) } });
  assert.equal(t.H.nav.current.getAttribute("aria-label"), "Continue Larkspur");
  await t.key("info");
  await t.key("right");
  await t.key("ok"); // Hide
  state.points = [point(7, 900), point(8, 800)];
  assert.deepEqual(labels(t), [HIDDEN_LARKSPUR, "Continue Film 7", "Continue Film 8"]);
  return t;
}

test("U19-10: the tile narrows away with the focus on its neighbour, then leaves (before: gone in one frame)", async () => {
  const t = await hidden();
  const tile = cards(t)[0], transform = rail(t).style.transform;
  await t.key("right"); // #300 r2: the press that leaves the tile, not a 6 s timer
  assert.deepEqual(labels(t), [HIDDEN_LARKSPUR, "Continue Film 7", "Continue Film 8"], "before: the tile was still a card until it went, then gone at once");
  assert.ok(tile.classList.contains("folding"), "it narrows (tv.css .folding)");
  assert.ok(!tile.classList.contains("f") && !tile.classList.contains("is-focus"), "no longer a card the remote or the rail counts");
  assert.equal(t.H.nav.current.getAttribute("aria-label"), "Continue Film 7", "the focus is on its neighbour already");
  assert.equal(rail(t).style.transform, transform, "the row doesn't move: Film 7 takes the tile's place as it narrows");
  await t.advance(300); // CONTINUE_FOLD_MS on
  assert.deepEqual(labels(t), ["Continue Film 7", "Continue Film 8"]);
  assert.equal(t.H.nav.current.getAttribute("aria-label"), "Continue Film 7");
  assert.equal(rail(t).style.transform, transform);
  await t.key("ok");
  assert.equal(t.screen(), "player", "OK plays the neighbour (the favourite path from Continue watching)");
});

test("U19-10 guard: Undo still works until the fold starts (#300 r2: a minute on, with no press)", async () => {
  const t = await hidden();
  await t.advance(60000);
  await t.key("ok"); // Undo
  assert.ok(t.requests.some((r) => r.method === "POST" && r.path === "/api/playback/31/restore"));
});

test("U19-10: tv.css narrows the folding tile in CONTINUE_FOLD_MS, and not at all with reduced motion", () => {
  const css = fs.readFileSync(path.join(__dirname, "..", "www", "css", "tv.css"), "utf8");
  const app = fs.readFileSync(path.join(__dirname, "..", "www", "js", "app.js"), "utf8");
  const ms = Number(/const CONTINUE_FOLD_MS = (\d+);/.exec(app)[1]);
  const rule = /\n\.card\.hidden-tile\.folding \{([^}]*)\}/.exec(css);
  assert.ok(rule, ".card.hidden-tile.folding");
  assert.match(rule[1], /width: 0;/);
  assert.match(rule[1], /margin-right: 0;/);
  const width = /transition:[^;]*\bwidth (\.\d+|\d+(\.\d+)?)s/.exec(rule[1]);
  assert.ok(width, "the width moves");
  assert.equal(Math.round(Number(width[1]) * 1000), ms, "the CSS ends when app.js takes the tile out");
  assert.match(css, /@media \(prefers-reduced-motion: reduce\) \{ \.card\.hidden-tile\.folding \{ transition: none; \} \}/);
});
