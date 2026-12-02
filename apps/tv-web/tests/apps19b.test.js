// Day 19, apps 2 team (clearstream-nas/docs/PLAY-NOW.md "Day 19: apps 2"). U19-9: the player's "0:06 ahead on this TV"
// is written at most once a second, and only when it changes (it counted up ~20 times a second). U19-10: Hide's tile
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

test("U19-9: the corner's 'ahead on this TV' is written at most once a second while the feed fetches fast (before: every fetch)", async () => {
  const t = await tv({ library: [film(1)], info: { duration: SEGS * 4, mode: "remux" }, session: vod, playlist: () => ({ status: 200, body: VOD }) });
  Object.assign(t.H.cache, { store: new t.ctx.CS.MemoryStore(1e9), budget: 1e9 });
  // A fast link: every fragment arrives 50 ms after its ask (rb-tv: the feed's onChange ~20 times a second).
  t.ctx.CS.xhrFetch = () => new Promise((resolve) => t.ctx.setTimeout(() => resolve({ status: 200, data: { byteLength: 100, slice() { return this; } } }), 50));
  await t.open(1, { startAt: 0 });
  await t.answer();
  await t.manifest();
  await t.plays(1);
  await t.key("pause"); // paused: the OSD stays up, with its corner
  if (!t.H.screens.player.el.classList.contains("osd-on")) await t.key("info");
  assert.ok(t.H.screens.player.el.classList.contains("osd-on"));
  const corner = t.H.screens.player.el.querySelector(".osd-status");
  const writes = [];
  const append = corner.appendChild.bind(corner);
  corner.appendChild = (n) => { writes.push({ at: t.now(), text: n.textContent }); return append(n); };
  await t.advance(8000);
  assert.ok(writes.length >= 5, `it still moves: ${writes.length} writes`);
  assert.ok(writes.length <= 9, `at most once a second over 8 s: ${writes.length} writes (rb-tv: 96)`);
  for (let i = 1; i < writes.length; i++) {
    assert.ok(writes[i].at - writes[i - 1].at >= 1000, `writes ${i - 1} and ${i} ${writes[i].at - writes[i - 1].at} ms apart`);
    assert.notEqual(writes[i].text, writes[i - 1].text, "only when the words change");
  }
  assert.match(corner.textContent, /^\d+:\d\d ahead on this TV$|^Whole film on this TV$/);
});

test("U19-9 guard: the OSD coming up writes the corner at once, and the refresh comes back for the next film", async () => {
  const t = await tv({ library: [film(1), film(2, "Second Film")], info: { duration: SEGS * 4, mode: "remux" }, session: vod,
    playlist: () => ({ status: 200, body: VOD }) });
  Object.assign(t.H.cache, { store: new t.ctx.CS.MemoryStore(1e9), budget: 1e9 });
  t.ctx.CS.xhrFetch = () => new Promise(() => {}); // nothing arrives: the words never change by themselves
  const corner = () => t.H.screens.player.el.querySelector(".osd-status").textContent;
  for (const id of [1, 2]) {
    await t.open(id, { startAt: 0 });
    await t.answer();
    await t.manifest();
    await t.plays(1);
    await t.key("pause");
    if (!t.H.screens.player.el.classList.contains("osd-on")) await t.key("info");
    assert.equal(corner(), "0:00 ahead on this TV", `film ${id}: written when the OSD came up`);
    // Film 2's refresh too (before, teardown left statusTimer set, so `statusTimer ||` never started it again).
    assert.equal(t.timers.filter((x) => x.every === 1000 && /renderStatus/.test(String(x.fn))).length, 1, `film ${id}: the 1 s corner refresh runs`);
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

test("U19-10: at the Undo's end the tile narrows away with the focus on its neighbour, then leaves (before: gone in one frame)", async () => {
  const t = await hidden();
  const tile = cards(t)[0], transform = rail(t).style.transform;
  await t.advance(5800);
  assert.deepEqual(labels(t), [HIDDEN_LARKSPUR, "Continue Film 7", "Continue Film 8"], "before: the tile was still a card until 6 s, then gone at once");
  assert.ok(tile.classList.contains("folding"), "it narrows (tv.css .folding)");
  assert.ok(!tile.classList.contains("f") && !tile.classList.contains("is-focus"), "no longer a card the remote or the rail counts");
  assert.equal(t.H.nav.current.getAttribute("aria-label"), "Continue Film 7", "the focus is on its neighbour already");
  assert.equal(rail(t).style.transform, transform, "the row doesn't move: Film 7 takes the tile's place as it narrows");
  await t.advance(200); // 6.0 s after the Hide, as before
  assert.deepEqual(labels(t), ["Continue Film 7", "Continue Film 8"]);
  assert.equal(t.H.nav.current.getAttribute("aria-label"), "Continue Film 7");
  assert.equal(rail(t).style.transform, transform);
  await t.key("ok");
  assert.equal(t.screen(), "player", "OK plays the neighbour (the favourite path from Continue watching)");
});

test("U19-10 guard: Undo still works until the fold starts", async () => {
  const t = await hidden();
  await t.advance(5700);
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
