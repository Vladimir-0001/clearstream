// Bugfinder #96 (apps/tv-web/README.md "Day 52: a file that isn't on the server"): Play on a title whose file is gone
// from the server ended in "File is missing; try re-indexing" on the TV, a dead end, where the web and the phone fetch a
// fresh copy (app/static/app.js freshCopy). Now the TV says in plain words that it isn't on the server right now and
// offers Get & play, the web's path, from where the person was. Nothing is fetched without the press. Without a VPN, or
// with no title to look up, one calm sentence and Back.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film, series, reply } = require("./tv_harness.js");

const GONE = () => Object.assign(new Error("File is missing; try re-indexing"), { status: 404 });
// The first session ask is refused as gone; later ones (the fresh copy) answer as the harness does.
const firstGone = (r, i) => (i === 0 ? GONE() : { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`,
  start: +/start=([\d.]+)/.exec(r.query)[1], timeline: "event" });
const HASH = "c".repeat(40);
const FRESH = { id: 901, title: "Sandbox Test Film (fresh)", kind: "video", rel_path: "Sandbox Test Film", size: 2e9 };
const REL = { title: "Sandbox.Test.Film.1080p", provider: "local", torrent_url: null, magnet_url: "magnet:?xt=urn:btih:" + HASH,
  availability: { level: "good" }, quality: { resolution: 1080 }, member_label: "Full HD 1080p" };
const modal = (t) => t.document.body.querySelector(".modal");
const words = (t) => modal(t).querySelector("p").textContent;
const modalButtons = (t) => modal(t).querySelector(".t-actions").children.map((b) => b.textContent);
const playerText = (t) => t.H.screens.player.el.textContent;
const fetched = (t) => t.requests.filter((r) => /\/api\/torrents\/from-result/.test(r.path)).length;

// A film the library lists whose file the server can't find any more; the place saved at 10:00.
async function gone(answers = {}, more = {}) {
  const t = await tv({ library: [film()], position: 600, media: [FRESH.id], session: firstGone,
    info: { duration: 5400 }, ...more,
    answers: {
      "/api/entertainment/releases/movie/tt0000001": { complete: true, sources: 1, choices: [], play_order: [REL], play_now: true },
      "/api/torrents/from-result": { info_hash: HASH, joined: false },
      "/api/entertainment/availability/movie/tt0000001": { downloads: [{ hash: HASH, phase: "downloading", label: "Downloading",
        progress: 0.1, dlspeed: 1, stream: { media: FRESH, ready: true, fraction: 0.1, opening: 100 } }], local: [] },
      [`/api/torrents/${HASH}/resume`]: reply(204, null),
      ...answers,
    } });
  t.storage.set("cs-tv:rights:viewer", "1");
  await t.open(1);
  await t.answer();
  for (let i = 0; i < 3; i++) await t.flush();
  return t;
}

test("a file gone from the server: plain words and Get & play, not \"File is missing\"; nothing fetched yet", async () => {
  const t = await gone();
  assert.ok(modal(t), "a card, not only a note: " + playerText(t));
  assert.doesNotMatch(playerText(t) + modal(t).textContent, /File is missing|re-index/);
  assert.match(modal(t).textContent, /^This isn’t on the server right now/);
  assert.match(modal(t).textContent, /Sandbox Test Film isn’t on the server right now\./);
  assert.deepEqual(modalButtons(t), ["Get & play", "Back"]);
  assert.equal(t.H.nav.current.textContent, "Get & play", "the remote's focus is on Get & play");
  assert.equal(fetched(t), 0, "no download starts without the press");
  await t.advance(30000);
  assert.equal(fetched(t), 0, "nor by waiting");
});

test("Get & play: the web's path for the same title, and the fresh copy plays from where the person was", async () => {
  // The fresh copy has no saved place of its own (a new media id), so only the handed-over start puts it there.
  const t = await gone({ "/api/playback/901": (r) => (r.method === "PUT" ? reply(204, null) : { position: 0, duration: 5400, updated_at: 0 }) });
  const first = +/start=([\d.]+)/.exec(t.sessions[0].query)[1];
  assert.ok(first > 500, "the first start was the saved place: " + first);
  await t.key("ok");
  for (let i = 0; i < 6; i++) await t.advance(1200);
  assert.ok(t.requests.some((r) => /\/api\/entertainment\/releases\/movie\/tt0000001/.test(r.path) && /play=true/.test(r.query)), "Play's lookup");
  assert.equal(fetched(t), 1, "one copy, on the press");
  const fresh = t.sessions.filter((r) => r.path.indexOf("/api/media/" + FRESH.id + "/") === 0);
  assert.ok(fresh.length, "the fresh copy's player asked for a session: " + t.sessions.map((r) => r.path).join(" "));
  assert.equal(+/start=([\d.]+)/.exec(fresh[0].query)[1], first, "from the same place");
});

test("Back leaves: no dead end and nothing fetched", async () => {
  const t = await gone();
  await t.key("right");
  assert.equal(t.H.nav.current.textContent, "Back");
  await t.key("ok");
  assert.ok(!modal(t));
  assert.notEqual(t.screen(), "player");
  assert.equal(fetched(t), 0);
});

test("no VPN: one calm sentence and Back, no Get & play", async () => {
  const t = await gone({ "/api/system/status": { no_vpn: true } });
  assert.match(words(t), /^Sandbox Test Film isn’t on the server right now\. Downloads are off until a VPN is set up\.$/);
  assert.deepEqual(modalButtons(t), ["Back"]);
  await t.key("ok");
  assert.notEqual(t.screen(), "player");
  assert.equal(fetched(t), 0);
});

test("the sign-in VPN check never answered: the card asks again and says no VPN in place of Get & play", async () => {
  let asks = 0;
  const t = await gone({ "/api/system/status": () => (asks++ === 0 ? reply(500, { detail: "down" }) : { no_vpn: true }) });
  for (let i = 0; i < 3; i++) await t.flush();
  assert.ok(asks >= 2, "asked again at the card: " + asks);
  assert.match(words(t), /Downloads are off until a VPN is set up\.$/);
  assert.deepEqual(modalButtons(t), ["Back"]);
  assert.equal(fetched(t), 0);
});

test("an episode: Get & play asks for that episode of the show", async () => {
  const t = await tv({ library: [series()], position: 300, session: firstGone, info: { duration: 1300 },
    answers: { "/api/entertainment/releases/series/tt0000002": { complete: true, sources: 0, choices: [], play_order: [] } } });
  t.storage.set("cs-tv:rights:viewer", "1");
  await t.open(12);
  await t.answer();
  for (let i = 0; i < 3; i++) await t.flush();
  assert.match(modal(t).textContent, /Sandbox Show S1 E2 isn’t on the server right now\./);
  await t.key("ok");
  for (let i = 0; i < 4; i++) await t.advance(1200);
  const asked = t.requests.filter((r) => /\/releases\/series\/tt0000002/.test(r.path) && /order=true/.test(r.query));
  assert.ok(asked.length && /season=1&episode=2/.test(asked[0].query), asked.map((r) => r.query).join(" | "));
  assert.equal(t.screen(), "title", "nothing found is said on the title page, Back from there");
});

test("no title to look up: one calm sentence and Back", async () => {
  const t = await tv({ position: 0, media: [77], session: firstGone });
  await t.open(77);
  await t.answer();
  for (let i = 0; i < 3; i++) await t.flush();
  assert.match(words(t), /isn’t on the server right now\. It may have been moved or removed\.$/);
  assert.deepEqual(modalButtons(t), ["Back"]);
});
