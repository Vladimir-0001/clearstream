// Still only in cinemas (clearstream-nas/docs/GET-AND-PLAY.md "Still only in cinemas"): a film weeks out of the
// cinema, with no digital date anywhere, has its WEB/BluRay-labelled copies pushed down by the server. The TV's
// Get & play starts none of them by itself: it says the server's words, and the button becomes "Get & play anyway";
// one press of that starts the first pushed-down copy.
// Step limits and string/count asserts only (getplay168.test.js: a failing assert on a fake DOM element can OOM).
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv } = require("./tv_harness.js");

const FILM_T = { id: "tt0000001", title: "A Film", kind: "movie", year: "2026" };
const HASH = "d".repeat(40);
const rel = (title, hash) => ({ title, provider: "local", torrent_url: null, magnet_url: "magnet:?xt=urn:btih:" + hash,
  availability: { level: "good" }, quality: { resolution: 1080, source: "web" }, cinema: true, anyway: true,
  manual_only: "Still only in cinemas. These copies are probably fake or filmed off a screen." });
const WORDS = "Still only in cinemas. These copies are probably fake or filmed off a screen.";
const MEDIA = { id: 901, title: "A Film (2026)", kind: "video", rel_path: "A Film (2026)", size: 2e9 };

async function open(releases) {
  const t = await tv({
    media: [MEDIA.id], info: { duration: 6000, downloading: { fraction: 0.05, playable_seconds: 300 } },
    answers: {
      "/api/entertainment/title/movie/tt0000001": FILM_T,
      "/api/entertainment/releases/movie/tt0000001": releases,
      "/api/torrents/from-result": { joined: false, info_hash: HASH },
      "/api/entertainment/availability/movie/tt0000001": { downloads: [{ hash: HASH, phase: "downloading", label: "Downloading",
        progress: 0.01, dlspeed: 4e6, stream: { media: MEDIA, ready: true, fraction: 0.01, opening: 100 } }], local: [], fakes: [] },
    },
  });
  t.storage.set("cs-tv:rights:viewer", "1");
  t.H.show("title", { entry: { title: FILM_T, lib: null, name: "A Film", year: "2026" } });
  await t.flush();
  return t;
}
const page = (t) => t.H.screens.title.el;
const note = (t) => page(t).querySelector(".t-note").textContent;
const first = (t) => page(t).querySelector(".t-actions").children[0].textContent;
const adds = (t) => t.requests.filter((r) => /from-result$/.test(r.path)).map((r) => r.body.title);
async function settle(t) { for (let n = 0; n < 6; n++) await t.advance(1100); }

const CINEMA = { complete: true, sources: 2, choices: [], play_now: true, play_order: [],
  play_anyway: [rel("Film.2026.1080p.WEB-DL", HASH)], cinema: { title: "Still only in cinemas", note: "These copies are probably fake or filmed off a screen.", anyway: true } };

test("still only in cinemas: Get & play starts no copy by itself, says why, and offers one press anyway", async () => {
  const t = await open(CINEMA);
  assert.equal(first(t), "Get & play");
  await t.key("ok");
  await settle(t);
  assert.equal(adds(t).length, 0, "a pushed-down copy was started without asking");
  assert.equal(note(t), WORDS);
  assert.equal(first(t), "Get & play anyway");
  await t.key("ok");
  await settle(t);
  assert.deepEqual(adds(t), ["Film.2026.1080p.WEB-DL"], "one press anyway starts the pushed-down copy");
  assert.equal(t.screen(), "player");
});

test("no cinema answer: the button and the press are today's", async () => {
  const t = await open({ complete: true, sources: 2, choices: [], play_now: true, play_order: [rel("Film.2026.1080p.WEB-DL", HASH)] });
  await t.key("ok");
  await settle(t);
  assert.deepEqual(adds(t), ["Film.2026.1080p.WEB-DL"]);
  assert.equal(t.screen(), "player");
});
