// Bugfinder #273 (apps/tv-web/README.md "December 27: the check's words are the administrator's"): a real-life tester
// (68, on the TV) read "Library health: 3 decoding errors…" on the title page and "This copy has a problem: …" in the
// player, and thought her TV was broken. The rule, for every account on the TV, administrators too: a copy that plays
// shows nothing; a copy that can't play gets one short sentence, "Your copy won’t play", and Get another copy (the
// web's fresh copy). The check's own words stay in the web's Library health. Versions stays on the title page.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film, reply } = require("./tv_harness.js");

const HEALTH = { status: "bad", issues: [{ message: "3 decoding errors in the first minute" }] };
const TECH = /Library health|decoding|problem|listed|can be replaced|library check/i;
const HASH = "d".repeat(40);
const FRESH = { id: 902, title: "Sandbox Test Film (fresh)", kind: "video", rel_path: "Sandbox Test Film", size: 2e9 };
const REL = { title: "Sandbox.Test.Film.1080p", provider: "local", torrent_url: null, magnet_url: "magnet:?xt=urn:btih:" + HASH,
  availability: { level: "good" }, quality: { resolution: 1080 }, member_label: "Full HD 1080p" };
// The server's answers for a copy whose scan found nothing to start (app/routers/media.py, day 42) and for a start
// still arriving (day 27).
const CANT = { mode: "unreadable", reason: "This copy can’t be played. It’s listed in Library health, so it can be replaced.",
  still_downloading: false, duration: null, audio: [], video: null, convertible: false };
const ARRIVING = { mode: "unreadable", reason: "The start of this file is still downloading. Try again shortly.",
  still_downloading: true, duration: null, audio: [], video: null, convertible: false };
const GET = {
  "/api/entertainment/releases/movie/tt0000001": { complete: true, sources: 1, choices: [], play_order: [REL], play_now: true },
  "/api/torrents/from-result": { info_hash: HASH, joined: false },
  "/api/entertainment/availability/movie/tt0000001": { downloads: [{ hash: HASH, phase: "downloading", label: "Downloading",
    progress: 0.1, dlspeed: 1, stream: { media: FRESH, ready: true, fraction: 0.1, opening: 100 } }], local: [] },
  [`/api/torrents/${HASH}/resume`]: reply(204, null),
  "/api/playback/902": (r) => (r.method === "PUT" ? reply(204, null) : { position: 0, duration: 5400, updated_at: 0 }),
};
const modal = (t) => t.document.body.querySelector(".modal");
const modalButtons = (t) => modal(t).querySelector(".t-actions").children.map((b) => b.textContent);
const playerText = (t) => t.H.screens.player.el.textContent;
const fetched = (t) => t.requests.filter((r) => /\/api\/torrents\/from-result/.test(r.path)).length;

async function settle(t, n = 4) { for (let i = 0; i < n; i++) await t.flush(); }
async function player(answers = {}, more = {}) {
  const t = await tv({ library: [film()], position: 600, media: [FRESH.id], info: { duration: 5400 }, ...more,
    answers: { "/api/media/1/health": HEALTH, ...GET, ...answers } });
  t.storage.set("cs-tv:rights:viewer", "1");
  await t.open(1);
  await t.answer();
  await settle(t);
  return t;
}

test("title page: no Library health line for a damaged copy that plays; Versions stays", async () => {
  const two = film(1, "Sandbox Test Film", { files: [film().files[0], { media: { id: 2, title: "Sandbox Test Film", kind: "video",
    rel_path: "Sandbox Test Film/Sandbox Test Film 720p.mp4", size: 1 } }] });
  const t = await tv({ library: [two], answers: { "/api/media/1/health": HEALTH, "/api/media/2/health": HEALTH } });
  const lib = t.H.lib.items[0];
  t.H.show("title", { entry: { title: lib.title, lib, name: lib.name, year: lib.year } });
  await settle(t, 6);
  assert.ok(t.asked(/\/warm/).length, "the page got as far as warming Play's copy");
  const page = t.H.screens.title.el;
  assert.doesNotMatch(page.textContent, TECH, "no check words on the page: " + page.querySelector(".t-note").textContent);
  assert.doesNotMatch(page.querySelector(".t-note").className, /\b(bad|warn)\b/, "no red or amber line");
  const labels = page.querySelector(".t-actions").children.map((b) => b.textContent);
  assert.ok(labels.some((l) => /^Versions/.test(l)), "Versions, the one-press way to another copy, stays: " + labels.join(" | "));
});

test("player: a damaged copy that plays shows nothing about the check", async () => {
  const t = await player();
  await t.manifest();
  await t.plays(590);
  await settle(t);
  assert.equal(t.note(), "", "no note while it plays");
  assert.ok(!modal(t), "no card");
  assert.doesNotMatch(playerText(t), TECH);
});

test("a copy that can't play: one short sentence and Get another copy, focused; nothing fetched without the press", async () => {
  const t = await player({ "/api/media/1/playback-info": CANT });
  assert.ok(modal(t), "a card: " + playerText(t));
  assert.equal(modal(t).querySelector("h2").textContent, "Your copy won’t play");
  assert.ok(!modal(t).querySelector("p"), "one sentence, no more: " + modal(t).textContent);
  assert.deepEqual(modalButtons(t), ["Get another copy", "Back"]);
  assert.equal(t.H.nav.current.textContent, "Get another copy");
  assert.doesNotMatch(playerText(t) + modal(t).textContent, TECH);
  assert.equal(fetched(t), 0);
  await t.advance(30000);
  assert.equal(fetched(t), 0, "nor by waiting");
});

test("Get another copy: the web's fresh copy, played from the saved place", async () => {
  const t = await player({ "/api/media/1/playback-info": CANT });
  await t.key("ok");
  for (let i = 0; i < 6; i++) await t.advance(1200);
  assert.equal(fetched(t), 1, "one copy, on the press");
  const fresh = t.sessions.filter((r) => r.path.indexOf("/api/media/" + FRESH.id + "/") === 0);
  assert.ok(fresh.length, "the fresh copy plays: " + t.sessions.map((r) => r.path).join(" "));
  const at = +/start=([\d.]+)/.exec(fresh[0].query)[1];
  assert.ok(at > 500 && at <= 600, "from where the person was (10:00 saved): " + at);
});

// #280 (PR #1130): the lookup behind Get another copy leaves out the copy that won't play, by its library path.
test("Get another copy leaves the copy that won't play out of the lookup", async () => {
  const t = await player({ "/api/media/1/playback-info": CANT });
  await t.key("ok");
  for (let i = 0; i < 3; i++) await t.advance(1200);
  const asked = t.requests.filter((r) => r.path.indexOf("/api/entertainment/releases/") === 0);
  assert.ok(asked.length, "the press looks for another copy");
  const skip = "skip=" + encodeURIComponent(film().files[0].media.rel_path);
  for (const r of asked) assert.ok(("&" + r.query + "&").includes("&" + skip + "&"), "left out: " + r.query);
});

test("Back leaves the player; nothing fetched", async () => {
  const t = await player({ "/api/media/1/playback-info": CANT });
  await t.key("right");
  await t.key("ok");
  assert.ok(!modal(t));
  assert.notEqual(t.screen(), "player");
  assert.equal(fetched(t), 0);
});

test("no VPN: the sentence and Back only", async () => {
  const t = await player({ "/api/media/1/playback-info": CANT, "/api/system/status": { no_vpn: true } });
  assert.equal(modal(t).querySelector("h2").textContent, "Your copy won’t play");
  assert.match(modal(t).querySelector("p").textContent, /^Downloads are off until a VPN is set up\.$/);
  assert.deepEqual(modalButtons(t), ["Back"]);
});

test("a start still arriving keeps its own words, no card", async () => {
  const t = await player({ "/api/media/1/playback-info": ARRIVING });
  assert.ok(!modal(t));
  assert.equal(t.note(), ARRIVING.reason);
});
