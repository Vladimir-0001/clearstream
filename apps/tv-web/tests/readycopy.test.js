// Get & play's wait (core.js getPlayRun) on a copy that is already complete when a poll first sees it
// (docs/notes/tv/ready-copy-plays.md). Its availability row says phase "ready", label "Downloaded", and has no stream
// row any more; the file is in the library (`media_ids`, and `local` once indexed). Before, the title page said
// "Downloaded." with Cancel as its one button and nothing played until Back.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film, reply } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const HASH = "e".repeat(40);
const OLD = { id: 1, title: "Sandbox Test Film", kind: "video", rel_path: "Sandbox Test Film/Sandbox Test Film.mp4", size: 1 };
const FRESH = { id: 902, title: "Sandbox Test Film (fresh)", kind: "video", rel_path: "Sandbox.Test.Film.1080p/f.mkv", size: 2e9 };
const REL = { title: "Sandbox.Test.Film.1080p", provider: "local", torrent_url: null, magnet_url: "magnet:?xt=urn:btih:" + HASH,
  availability: { level: "good" }, quality: { resolution: 1080 }, member_label: "Full HD 1080p" };
const CANT = { mode: "unreadable", reason: "x", still_downloading: false, duration: null, audio: [], video: null, convertible: false };
const READY = { hash: HASH, phase: "ready", label: "Downloaded", progress: 1, dlspeed: 0, stream: null, media_ids: [FRESH.id] };
const listed = (...m) => m.map((media) => ({ media, season: null, episodes: [] }));
const modal = (t) => t.document.body.querySelector(".modal");
const heading = (t) => (modal(t) ? modal(t).querySelector("h2").textContent : "");
const note = (t) => t.H.screens.title.el.querySelector(".t-note").textContent;
const sessionsFor = (t, id) => t.sessions.filter((r) => r.path.indexOf("/api/media/" + id + "/") === 0).length;
async function settle(t, n = 8) { for (let i = 0; i < n; i++) await t.flush(); }

// A film whose copy won't play, Get another copy pressed, the rights already answered on this TV. `local`: the
// availability answers' library lists in turn (the last one stays). `more`: extra answers.
async function anotherCopy({ local = [listed(OLD, FRESH)], more = {} } = {}) {
  let polled = 0;
  const t = await tv({ library: [film()], position: 600, media: [FRESH.id], info: { duration: 5400 },
    answers: {
      "/api/media/1/playback-info": CANT,
      "/api/entertainment/releases/movie/tt0000001": { complete: true, sources: 1, choices: [], play_order: [REL], play_now: true },
      "/api/torrents/from-result": { info_hash: HASH, joined: false },
      "/api/entertainment/availability/movie/tt0000001": () => ({ downloads: [READY], local: local[Math.min(polled++, local.length - 1)] }),
      [`/api/torrents/${HASH}/cancel`]: reply(204, null), [`/api/torrents/${HASH}/keep`]: reply(204, null),
      "/api/playback/902": (r) => (r.method === "PUT" ? reply(204, null) : { position: 0, duration: 5400, updated_at: 0 }),
      ...more,
    } });
  t.storage.set("cs-tv:rights:viewer", "1");
  await t.open(1);
  await t.answer();
  await settle(t, 4);
  assert.equal(heading(t), "Your copy won’t play");
  await t.key("ok"); // Get another copy
  await settle(t);
  return t;
}

test("a copy complete at the first poll plays by itself: the library's file it names, not the one that won't play", async () => {
  const t = await anotherCopy();
  await t.advance(1200);
  await settle(t);
  assert.equal(t.screen(), "player", "the fresh copy plays (before: the title page said \"" + note(t) + "\" and waited)");
  assert.ok(sessionsFor(t, FRESH.id) >= 1, "the fresh file is asked for");
  assert.equal(t.requests.filter((r) => r.path === `/api/torrents/${HASH}/cancel`).length, 0, "the finished copy is kept");
});

test("a finished copy not listed yet: \"Checking your library…\", then it plays once the library lists it", async () => {
  const t = await anotherCopy({ local: [listed(OLD), listed(OLD), listed(OLD, FRESH)] });
  assert.equal(t.screen(), "title");
  assert.equal(note(t), "Checking your library…", "not \"Downloaded.\" with nothing happening");
  for (let i = 0; i < 3 && t.screen() !== "player"; i++) { await t.advance(1200); await settle(t); }
  assert.equal(t.screen(), "player");
  assert.ok(sessionsFor(t, FRESH.id) >= 1);
});

test("a finished copy the library never lists: kept, never swapped as stalled; the press ends in 60 s with words", async () => {
  // A second copy is on offer: a stalled copy would be swapped for it after PLAY_SWAP_AFTER; a finished one never is.
  const REL2 = { ...REL, title: "Sandbox.Test.Film.720p", magnet_url: "magnet:?xt=urn:btih:" + "f".repeat(40), member_label: "HD 720p" };
  const t = await anotherCopy({ local: [listed(OLD)], more: {
    "/api/entertainment/releases/movie/tt0000001": { complete: true, sources: 2, choices: [], play_order: [REL, REL2], play_now: true } } });
  for (let i = 0; i < 60 && t.H.screens.title.gp; i++) { await t.advance(1200); await settle(t, 3); }
  assert.ok(!t.H.screens.title.gp, "the wait ended");
  assert.equal(t.screen(), "title");
  assert.match(note(t), /^It’s downloaded, but your library doesn’t list it yet\. Try again in a minute\.$/);
  assert.equal(t.requests.filter((r) => r.path === `/api/torrents/${HASH}/cancel`).length, 0, "never cancelled");
  assert.equal(sessionsFor(t, FRESH.id), 0);
  assert.equal(t.requests.filter((r) => r.path === "/api/torrents/from-result").length, 1, "no other copy started");
});

test("the fresh copy can't play either: the player says so again and offers Get another copy without either", async () => {
  // No /display answer for the fresh file: the card names the title from the catalog Get & play played it for.
  const t = await anotherCopy({ more: { "/api/media/902/playback-info": CANT } });
  await t.advance(1200);
  await settle(t, 12);
  assert.equal(t.screen(), "player");
  assert.equal(heading(t), "Your copy won’t play", "the same card, for the fresh file");
  const before = t.requests.filter((r) => /\/releases\/movie\/tt0000001/.test(r.path) && /order=true/.test(r.query)).length;
  await t.key("ok"); // Get another copy, again
  await settle(t);
  const asks = t.requests.filter((r) => /\/releases\/movie\/tt0000001/.test(r.path) && /order=true/.test(r.query));
  assert.equal(asks.length, before + 1);
  const skip = new URLSearchParams(asks.at(-1).query).getAll("skip");
  assert.deepEqual(skip, [OLD.rel_path, FRESH.rel_path], "the lookup leaves both copies that won't play out");
});

// getPlayRun called by itself on the harness's virtual clock: `answers(path, n, at)` for each ask (n: that path's count
// so far, at: ms since the run began); the run's result once it ends, or after `laps` polls.
async function direct(answers, { title = { kind: "series", id: "tt1" }, target = null, laps = 120 } = {}) {
  const t = await tv({ library: [film()] });
  const count = {}, said = [], offers = [], t0 = t.now();
  const api = (p) => {
    const key = p.split("?")[0];
    count[key] = (count[key] || 0) + 1;
    const got = answers(key, count[key], t.now() - t0);
    return got === undefined ? Promise.reject(Object.assign(new Error("no answer for " + p), { status: 404 })) : Promise.resolve(got);
  };
  let done = false, media;
  const o = { api, title, target, alive: () => !done, say: (w) => said.push(w), onOffer: () => { if (o.offer) offers.push(t.now() - t0); } };
  t.ctx.CS.getPlayRun(o).then((m) => { media = m; done = true; });
  for (let i = 0; i < laps && !done; i++) await t.advance(1200);
  done = true;
  return { media, count, said, offers };
}

test("a season pack: the asked episode's file plays, not another episode of the pack or the old copy", async () => {
  const E4_OLD = { id: 12, title: "S01E04", kind: "video", rel_path: "Show/Season 01/S01E04.mkv" };
  const E4 = { id: 13, title: "S01E04 new", kind: "video", rel_path: "Pack/S01E04.mkv" };
  const E5 = { id: 14, title: "S01E05 new", kind: "video", rel_path: "Pack/S01E05.mkv" };
  const answers = {
    "/api/entertainment/releases/series/tt1": { complete: true, sources: 1, choices: [], play_order: [REL], play_now: true },
    "/api/torrents/from-result": { info_hash: HASH, joined: false },
    "/api/entertainment/availability/series/tt1": { downloads: [{ ...READY, media_ids: [14, 13] }],
      local: [{ media: E4_OLD, season: 1, episodes: [4] }, { media: E5, season: 1, episodes: [5] }, { media: E4, season: 1, episodes: [4] }] },
  };
  const { media } = await direct((p) => answers[p], { target: { season: 1, episode: 4 }, laps: 10 });
  assert.ok(media && media.id === 13, "S1 E4's new file (got " + JSON.stringify(media) + ")");
});

const FILM_A = { id: 501, title: "A", kind: "video", rel_path: "A/a.mkv" };
const rel = (n) => ({ ...REL, title: "Sandbox.Test.Film." + n, magnet_url: "magnet:?xt=urn:btih:" + String(n).repeat(40) });
const slowRow = (hash) => ({ hash, phase: "downloading", label: "Downloading", progress: 0.1, dlspeed: 100 * 1024,
  stream: { ready: false, fraction: 0.01, opening: 0.1 } });
const readyRow = (hash) => ({ ...READY, hash, media_ids: [FILM_A.id] });
const listedAt = (at, from) => (at < from ? [] : [{ media: FILM_A, season: null, episodes: [] }]);
const film1 = { title: { kind: "movie", id: "tt0000001" } };
const others = (p) => (/^\/api\/torrents\/.+\/(cancel|keep|resume)$/.test(p) ? null : undefined);

// #1240 r1: a slow copy A, B started beside it; A then finishes (not listed yet) while B stays slow. A's ready row
// reads dlspeed 0, so B's turn took A for the slower of two slow copies and let it go for a third.
test("a finished copy is never let go as the slower of two slow copies: no third copy, and it plays once listed", async () => {
  const [A, B, C] = ["a", "b", "c"].map((x) => x.repeat(40));
  const run = await direct((p, n, at) => {
    if (p.startsWith("/api/entertainment/releases/")) return { complete: true, sources: 3, choices: [], play_order: [rel(1), rel(2), rel(3)], play_now: true };
    if (p === "/api/torrents/from-result") return { info_hash: [A, B, C][n - 1], joined: false };
    if (p.startsWith("/api/entertainment/availability/")) return { downloads: [at < 50000 ? slowRow(A) : readyRow(A), slowRow(B)], local: listedAt(at, 105000) };
    return others(p);
  }, { ...film1, laps: 150 });
  assert.equal(run.count["/api/torrents/from-result"], 2, "A, then B beside it: no third copy in A's place");
  assert.ok(run.media && run.media.id === FILM_A.id, "A's file plays (got " + JSON.stringify(run.media) + ")");
});

// #1240 r1: "Taking a while — try 720p" came up 45 s into a finished copy's wait for the library; taking it let that
// copy go.
test("a finished copy waiting for the library is never offered a quicker copy in its place", async () => {
  const run = await direct((p, n, at) => {
    if (p.startsWith("/api/entertainment/releases/")) return { complete: true, sources: 2, choices: [], play_order: [rel(1), rel(2)],
      play_quick: { title: rel(2).title, tier: "720p" }, play_now: true };
    if (p === "/api/torrents/from-result") return { info_hash: HASH, joined: false };
    if (p.startsWith("/api/entertainment/availability/")) return { downloads: [readyRow(HASH)], local: listedAt(at, 55000) };
    return others(p);
  }, { ...film1, laps: 80 });
  assert.deepEqual(run.offers, [], "no quicker copy offered");
  assert.ok(run.media && run.media.id === FILM_A.id, "the finished copy plays once listed (got " + JSON.stringify(run.media) + ")");
});
