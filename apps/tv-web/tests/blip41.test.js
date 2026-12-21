// Day 41 (README "Day 41: a lost session picks itself up", the network blip): on beta, one ERR_NETWORK_CHANGED on Get
// & play's first release lookup (`wait=1.5`) ended the press with "Can’t reach the Clearstream server." and nothing
// asked again; the user had to press Get & play again. A single dropped connection now retries quietly, the wait's own
// words kept; only a second drop in a row says api's words. The whole TV app runs here (tests/tv_harness.js).
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv } = require("./tv_harness.js");

const MATRIX = { id: "tt0133093", title: "The Matrix", kind: "movie", year: "1999" };
const HASH = "a".repeat(40);
const FILM = { id: 900, title: "The Matrix (1999)", kind: "video", rel_path: "The Matrix (1999)", size: 2e9 };
const REL = { title: "Matrix.1999.1080p", provider: "local", torrent_url: null, magnet_url: "magnet:?xt=urn:btih:" + HASH,
  availability: { level: "good" }, quality: { resolution: 1080 }, member_label: "Full HD 1080p" };
const RELEASES = { complete: true, sources: 1, choices: [], play_order: [REL], play_now: true };
const READY = { hash: HASH, phase: "downloading", label: "Downloading", progress: 0.05, dlspeed: 1,
  stream: { media: FILM, ready: true, fraction: 0.05, opening: 100 } };
const WAITING = { ...READY, stream: { media: FILM, ready: false, fraction: 0.01, opening: 12 } };
const UNREACHABLE = "Can’t reach the Static server.";
const drop = () => { throw new TypeError("Failed to fetch"); }; // what fetch does on net::ERR_NETWORK_CHANGED

// `drops`: per path, how many of its asks (from the first) drop before it answers.
async function press(drops) {
  const n = {}, said = [];
  const once = (path, answer) => (req) => ((n[path] = (n[path] || 0) + 1) <= (drops[path] || 0) ? drop() : answer(req));
  let polled = 0;
  const t = await tv({
    media: [FILM.id], info: { duration: 8160, downloading: { fraction: 0.05, playable_seconds: 300 } },
    answers: {
      "/api/entertainment/title/movie/tt0133093": MATRIX,
      // Day 40's page warm-ups (no order=true) always answer: only Get & play's own lookups drop.
      "/api/entertainment/releases/movie/tt0133093": (r) => (/order=true/.test(r.query) ? once("releases", () => RELEASES)(r) : { complete: true, choices: [] }),
      "/api/torrents/from-result": once("add", () => ({ info_hash: HASH, joined: false })),
      "/api/entertainment/availability/movie/tt0133093": once("availability", () => ({ downloads: [polled++ ? READY : WAITING], local: [] })),
    },
  });
  t.storage.set("cs-tv:rights:viewer", "1");
  t.H.show("title", { entry: { title: MATRIX, lib: null, name: "The Matrix", year: "1999" } });
  await t.flush();
  const note = () => t.H.screens.title.el.querySelector(".t-note").textContent;
  const watch = async (ms) => { for (let i = 0; i < ms / 100; i++) { await t.advance(100); if (t.screen() === "title") said.push(note()); } };
  await t.key("ok");
  said.push(note());
  return { t, said, watch, looked: () => t.requests.filter((r) => /\/releases\//.test(r.path) && /order=true/.test(r.query)) };
}

test("one dropped release lookup is asked again quietly: no error words, and the film plays", async () => {
  const { t, said, watch, looked } = await press({ releases: 1 });
  await watch(6000);
  assert.equal(t.screen(), "player", "was: the press ended on the error, Get & play to press again");
  assert.equal(looked().length, 2, "asked again once");
  assert.ok(!said.includes(UNREACHABLE), "a single blip says nothing: " + JSON.stringify([...new Set(said)]));
  assert.equal(said[0], "Asking your sources for a copy…");
});

test("one dropped add and one dropped availability poll are asked again quietly too", async () => {
  const { t, said, watch } = await press({ add: 1, availability: 1 });
  await watch(8000);
  assert.equal(t.screen(), "player");
  assert.equal(t.requests.filter((r) => /from-result$/.test(r.path)).length, 2, "the same copy asked again, not the next");
  assert.ok(!said.includes(UNREACHABLE), JSON.stringify([...new Set(said)]));
});

test("a connection that stays down says so after the second drop, keeps asking, and plays once it is back", async () => {
  const { t, said, watch, looked } = await press({ releases: 3 });
  await watch(900);
  assert.ok(!said.includes(UNREACHABLE), "not after the first (asked again 1 s later)");
  await watch(1000);
  assert.ok(said.includes(UNREACHABLE), "the second in a row: api's own words");
  await watch(6000);
  assert.equal(looked().length, 4);
  assert.equal(t.screen(), "player");
});

test("a lookup that drops past its 25 s end gives up with the words, Get & play to press again", async () => {
  const { t, watch } = await press({ releases: 1000 });
  await watch(30000);
  assert.equal(t.screen(), "title");
  const buttons = t.H.screens.title.el.querySelector(".t-actions").children.map((b) => b.textContent);
  assert.equal(buttons[0], "Get & play");
  assert.equal(t.H.screens.title.el.querySelector(".t-note").textContent, UNREACHABLE);
  const n = t.requests.filter((r) => /\/releases\//.test(r.path) && /order=true/.test(r.query)).length;
  await t.advance(10000);
  assert.equal(t.requests.filter((r) => /\/releases\//.test(r.path) && /order=true/.test(r.query)).length, n, "nothing asked after it gave up");
});

// Review (#624, desk P1): the quiet ask-again waited its 1 s and then asked whatever happened meanwhile. Back 500 ms
// after a dropped add still POSTed /from-result, and its answer's copy was then cancelled; a dropped lookup or poll was
// asked again too (a person switched in that second would have had it asked under their account). After each wait the
// press must still be alive (and before its end) or nothing more is asked.
for (const [path, asked] of [["releases", (t) => t.requests.filter((r) => /\/releases\//.test(r.path) && /order=true/.test(r.query)).length],
  ["add", (t) => t.requests.filter((r) => /from-result$/.test(r.path)).length],
  ["availability", (t) => t.requests.filter((r) => /\/availability\//.test(r.path)).length]]) {
  test(`Back during the quiet wait after a dropped ${path}: nothing is asked again`, async () => {
    const { t } = await press({ [path]: 1 });
    const before = asked(t), cancels = () => t.requests.filter((r) => /\/(cancel|keep)$/.test(r.path)).map((r) => r.path);
    assert.equal(before, 1, "the dropped ask");
    await t.advance(500);
    await t.key("back");
    await t.advance(5000);
    assert.equal(asked(t), 1, `asked again after Back: ${asked(t)}`);
    // Only the copy this press really added is let go (once, as Back always did); a dropped add added none.
    assert.deepEqual(cancels(), path === "availability" ? ["/api/torrents/" + HASH + "/cancel"] : []);
    assert.notEqual(t.screen(), "player");
  });
}

// Review (#624 round 2, desk P3): a dropped availability poll, then Back: the poll's catch still said api's words after
// its quiet wait (the press already gone), and the title page kept them. Another title opened inside that second showed
// "Can’t reach the Clearstream server." under its own buttons. A press that is gone says nothing.
test("Back after a dropped availability poll, then another title: its details carry no stale connection error", async () => {
  const { t } = await press({ availability: 1 });
  const INCEPTION = { id: "tt1375666", title: "Inception", kind: "movie", year: "2010" };
  await t.advance(500);
  await t.key("back");
  t.H.show("title", { entry: { title: INCEPTION, lib: null, name: "Inception", year: "2010" } });
  await t.flush();
  await t.advance(5000);
  const page = t.H.screens.title;
  assert.equal(page.entry.title.id, INCEPTION.id);
  page.render(); // its next render (a refresh, a focus move) shows what the page holds
  assert.notEqual(page.said, UNREACHABLE, "the gone press's words were kept for the next title");
  assert.notEqual(page.el.querySelector(".t-note").textContent, UNREACHABLE);
  assert.equal(t.requests.filter((r) => /\/availability\//.test(r.path)).length, 1, "nothing asked after Back");
});
