// Day 27, feature team: Get & play from the TV (clearstream-nas/docs/GET-AND-PLAY.md "Day 27: Get & play on the TV";
// ROADMAP item 3, slice 1). Before today the TV's title page of a film not on the NAS had only My List and "Download it
// from Clearstream on your phone or computer"; a missing next episode was "Next: S2 E4 · not downloaded", which played
// nothing. Now it is the phone's Get & play: the same rights question, the server's Recommended copy, the add, the
// server's words while it waits, and the player on the file still downloading. Driven by remote keys only.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, reply } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const MATRIX = { id: "tt0133093", title: "The Matrix", kind: "movie", year: "1999", backdrop: "/art/matrix.jpg" };
const HASH_A = "a".repeat(40), HASH_B = "b".repeat(40);
const rel = (title, hash, level = "good") => ({ title, provider: "local", torrent_url: null, magnet_url: "magnet:?xt=urn:btih:" + hash,
  availability: { level }, quality: { resolution: 1080 }, member_label: "Full HD 1080p" });
// The release lookup's `order=true` answer (app/routers/entertainment.py play_order): complete, two copies in Play's order.
const RELEASES = { complete: true, sources: 2, choices: [], play_order: [rel("Matrix.1999.1080p.A", HASH_A), rel("Matrix.1999.1080p.B", HASH_B)], play_now: true };
const FILM = { id: 900, title: "The Matrix (1999)", kind: "video", rel_path: "The Matrix (1999)", size: 2e9 };
// An availability row for `hash`, as watch.availability gives a member (label: #153's words; stream.opening: day 27).
const row = (hash, extra = {}) => ({ hash, phase: "stalled", label: "Waiting for sources", progress: 0, dlspeed: 0,
  stream: { media: FILM, ready: false, fraction: 0, opening: 12 }, ...extra });

// A TV with The Matrix's catalog page and a fake server whose availability answers come from `rows` in turn (the last
// one stays). `adds`: the from-result answers in turn.
async function matrixPage({ rows = [[row(HASH_A)]], adds = [{ info_hash: HASH_A, joined: false }], releases = RELEASES, rights = false, extraAnswers = {}, ...more } = {}) {
  let polled = 0, added = 0;
  const t = await tv({
    media: [FILM.id], info: { duration: 8160, downloading: { fraction: 0.05, playable_seconds: 300 } },
    answers: {
      "/api/entertainment/title/movie/tt0133093": MATRIX,
      ...extraAnswers,
      "/api/entertainment/releases/movie/tt0133093": releases,
      "/api/torrents/from-result": () => { const a = adds[Math.min(added++, adds.length - 1)]; return a instanceof Error ? reply(a.status, { detail: a.message }) : a; },
      "/api/entertainment/availability/movie/tt0133093": () => ({ downloads: rows[Math.min(polled++, rows.length - 1)], local: [] }),
      [`/api/torrents/${HASH_A}/cancel`]: reply(204, null), [`/api/torrents/${HASH_A}/keep`]: reply(204, null),
      [`/api/torrents/${HASH_A}/resume`]: reply(204, null),
    },
    ...more,
  });
  if (rights) t.storage.set("cs-tv:rights:viewer", "1");
  t.H.show("title", { entry: { title: MATRIX, lib: null, name: "The Matrix", year: "1999" } });
  await t.flush();
  return t;
}
const page = (t) => t.H.screens.title.el;
const buttons = (t) => page(t).querySelector(".t-actions").children.map((b) => b.textContent);
const note = (t) => page(t).querySelector(".t-note").textContent;
const modal = (t) => t.document.body.querySelector(".modal");
const asked = (t, re) => t.requests.filter((r) => re.test(r.path));
// Get & play's own lookups (`order=true`). Day 40 (apps/tv-web/README.md "Day 40: TV warm-ups"): opening the page also
// warms: the local index only (prefetch=true) before the rights answer, the greedy play=true lookup after it.
const looked = (t) => asked(t, /\/releases\//).filter((r) => /order=true/.test(r.query));
const searched = (t) => asked(t, /\/releases\//).filter((r) => !/prefetch=true/.test(r.query));
// The remote's focus is on a visible element of the layer the keys move in (the page, or the rights question).
function focusShown(t, text) {
  const cur = t.H.nav.current;
  assert.ok(cur && cur.offsetParent && t.H.nav.layer.contains(cur), "the focus is visible, in the layer the keys move in");
  assert.ok(cur.classList.contains("is-focus"));
  if (text !== undefined) assert.equal(cur.textContent, text);
}

test("Get & play from the TV: the rights question, the Recommended copy, the server's words, then it plays while downloading", async () => {
  const t = await matrixPage({ rows: [[], [row(HASH_A)], [row(HASH_A, { phase: "downloading", label: "Downloading", stream: { media: FILM, ready: true, fraction: 0.05, opening: 100 } })]] });
  assert.deepEqual(buttons(t), ["Get & play", "My List"], "was [\"My List\"]: the TV couldn't get a title");
  assert.equal(note(t), "Not in your library yet. Get & play plays it while it downloads, as soon as its opening is in.");
  focusShown(t, "Get & play");
  await t.key("ok");
  // The phone's rights question. Bugfinder #325: the focus is in it, on Cancel (the safe choice); the accept is one
  // Left away, and OK on it is the attestation.
  assert.match(modal(t).textContent, /^Before your first new title.*Only play what you have the right to download\./);
  focusShown(t, "Cancel");
  await t.key("left");
  focusShown(t, "I have the right: Get & play");
  assert.equal(searched(t).length, 0, "nothing is looked up before the answer (the local index warm is not a search)");
  await t.key("ok");
  assert.equal(modal(t), null);
  assert.equal(t.storage.get("cs-tv:rights:viewer"), "1", "kept for this account on this TV");
  const look = looked(t)[0];
  assert.match(look.query, /play=true&order=true&wait=1\.5/);
  const add = asked(t, /from-result$/)[0];
  assert.deepEqual(add.body, { provider: "local", torrent_url: null, magnet_url: "magnet:?xt=urn:btih:" + HASH_A, title: "Matrix.1999.1080p.A", attest_rights: true, play: true },
    "the first of the server's Play order, the Recommended copy");
  assert.deepEqual(buttons(t), ["Cancel", "My List"]);
  focusShown(t, "Cancel");
  assert.equal(note(t), "Starting the download…", "qBittorrent hasn't listed the add yet (the web's words)");
  await t.advance(1100);
  assert.equal(note(t), "Waiting for sources · 12% of the opening.", "the server's label and its share of the opening");
  assert.match(asked(t, /\/availability\//).at(-1).query, new RegExp("hashes=" + HASH_A));
  await t.advance(1100);
  assert.equal(t.screen(), "player");
  assert.match(asked(t, /\/hls$/).at(-1).path, /^\/api\/media\/900\/hls$/, "the file still downloading plays (#161's path)");
  assert.equal(t.H.screens.player.el.querySelector("h1").textContent, "The Matrix", "the catalog's name, never the release's");
  // Back from the player: the title page, as after any film.
  await t.key("back");
  assert.equal(t.screen(), "title");
});

test("Back cancels the wait cleanly: its own copy is cancelled, nothing is asked again, and Get & play has the focus", async () => {
  const t = await matrixPage({ rights: true });
  await t.key("ok");
  assert.equal(modal(t), null, "asked once per account on this TV: not again");
  await t.advance(1100);
  assert.equal(note(t), "Waiting for sources · 12% of the opening.");
  const polls = asked(t, /\/availability\//).length;
  await t.key("back");
  assert.equal(t.screen(), "title", "Back ends the wait, not the page");
  assert.equal(asked(t, new RegExp(`/torrents/${HASH_A}/cancel$`)).length, 1, "nothing of it on the NAS: cancelled");
  assert.deepEqual(buttons(t), ["Get & play", "My List"]);
  focusShown(t, "Get & play");
  assert.equal(note(t), "Not in your library yet. Get & play plays it while it downloads, as soon as its opening is in.");
  await t.advance(10000);
  assert.equal(asked(t, /\/availability\//).length, polls, "no more asks after Back");
  // A second Back leaves the page.
  await t.key("back");
  assert.equal(t.screen(), "home");
});

test("Back on a copy with some of it on the NAS keeps it (paused, /keep), as the phone's close does", async () => {
  const t = await matrixPage({ rights: true, rows: [[row(HASH_A, { progress: 0.01, stream: { media: FILM, ready: false, fraction: 0.01, opening: 40 } })]] });
  await t.key("ok");
  await t.advance(1100);
  await t.key("back");
  assert.equal(asked(t, new RegExp(`/torrents/${HASH_A}/keep$`)).length, 1);
  assert.equal(asked(t, /\/cancel$/).length, 0);
});

test("the rights question: Back says no (nothing looked up or added); it is asked once per account on this TV", async () => {
  const t = await matrixPage();
  await t.key("ok");
  await t.key("back");
  assert.equal(modal(t), null);
  assert.equal(searched(t).length + asked(t, /from-result/).length, 0);
  focusShown(t, "Get & play");
  await t.key("ok");
  await t.key("left");
  await t.key("ok");
  assert.equal(asked(t, /from-result$/).length, 1);
  await t.key("back"); // cancel this wait
  await t.key("ok");
  assert.equal(modal(t), null, "the same person: not asked again");
  await t.key("back");
  t.H.setUser("sbx-member");
  await t.key("ok");
  assert.match(modal(t).textContent, /^Before your first new title/, "another person answers for themselves");
});

// Bugfinder #325 (docs/notes/tv/325-box-keeps-the-focus.md; the real-life tester, Dec 28): the rights
// question opened with the focus still on Get & play behind it, so OK went round twice. A page drawn again behind the
// box (a late answer: here a quiet refresh, as Back to the page or the VPN check does) put the focus on its first
// button. The box keeps it now, and the page's Get & play has it back when the box closes.
test("#325: the rights question keeps the remote's focus while the page is drawn again behind it; Cancel gives it back", async () => {
  const t = await matrixPage();
  await t.key("ok");
  focusShown(t, "Cancel");
  const was = t.H.screens.title.el.querySelector(".t-actions").firstChild;
  t.H.screens.title.render(); // a late answer redraws the page behind the box
  for (let i = 0; i < 3; i++) await t.flush();
  assert.notEqual(page(t).querySelector(".t-actions").firstChild, was, "the page was drawn again");
  focusShown(t, "Cancel"); // was "Get & play", on the page behind the box
  assert.equal(page(t).querySelectorAll(".is-focus").length, 0, "nothing on the page looks focused");
  await t.key("ok"); // Cancel
  assert.equal(modal(t), null);
  assert.equal(searched(t).length + asked(t, /from-result/).length, 0, "Cancel got nothing");
  focusShown(t, "Get & play"); // the redrawn page's, not the old detached one
  assert.equal(t.H.nav.current, page(t).querySelector(".t-actions").firstChild);
  await t.key("ok");
  assert.match(modal(t).textContent, /^Before your first new title/, "Cancel isn't an answer: asked again");
});

test("a copy the server calls an error is let go and the next one in Play's order is tried", async () => {
  const dead = row(HASH_A, { phase: "error", label: "Nobody is sharing this copy right now" });
  const t = await matrixPage({ rights: true, rows: [[dead], [dead], [row(HASH_B, { label: "Downloading", phase: "downloading" })]],
    adds: [{ info_hash: HASH_A, joined: false }, { info_hash: HASH_B, joined: false }] });
  await t.key("ok");
  await t.advance(1100);
  assert.equal(asked(t, new RegExp(`/torrents/${HASH_A}/cancel$`)).length, 1, "the dead copy, nothing of it here: cancelled");
  assert.deepEqual(asked(t, /from-result$/).map((r) => r.body.title), ["Matrix.1999.1080p.A", "Matrix.1999.1080p.B"]);
  await t.advance(2200);
  assert.equal(note(t), "Downloading · 12% of the opening.");
});

test("nothing to start: the server's words for the last refusal, or that no copy was found; Get & play is the next press", async () => {
  const refused = await matrixPage({ rights: true, adds: [Object.assign(new Error("This name is already in your downloads."), { status: 409 })] });
  await refused.key("ok");
  await refused.advance(100);
  assert.deepEqual(asked(refused, /from-result$/).length, 2, "both copies of the order tried");
  assert.equal(note(refused), "This name is already in your downloads.");
  assert.deepEqual(buttons(refused), ["Get & play", "My List"]);
  focusShown(refused, "Get & play");
  const none = await matrixPage({ rights: true, releases: { complete: true, sources: 2, choices: [], play_order: [], play_now: false } });
  await none.key("ok");
  await none.advance(100);
  assert.equal(note(none), "No copy found right now. Try again later.");
  assert.equal(asked(none, /from-result$/).length, 0);
});

test("the lookup waits for every source unless the server says its first copy may be taken now (play_now)", async () => {
  let n = 0;
  const t = await matrixPage({ rights: true, releases: (r) => (!/order=true/.test(r.query) ? RELEASES : ++n < 3 ? { complete: false, choices: [], play_order: [rel("Slow.4K", HASH_A)], play_now: false } : RELEASES) });
  await t.key("ok");
  await t.advance(100);
  assert.deepEqual(looked(t).map((r) => /wait=([\d.]+)/.exec(r.query)[1]), ["1.5", "4", "4"]);
  assert.equal(asked(t, /from-result$/)[0].body.title, "Matrix.1999.1080p.A");
});

async function showPage(releases) {
  const SHOW = { id: "tt8100001", title: "Mr Halfway", kind: "series", year: "2018",
    episodes: [{ season: 0, episode: 1, title: "Special" }, { season: 1, episode: 2, title: "Two" }, { season: 1, episode: 1, title: "One" }] };
  const t = await tv({ answers: { "/api/entertainment/title/series/tt8100001": SHOW, "/api/entertainment/releases/series/tt8100001": releases,
    "/api/torrents/from-result": { info_hash: HASH_A, joined: false }, "/api/entertainment/availability/series/tt8100001": { downloads: [row(HASH_A)] } } });
  t.storage.set("cs-tv:rights:viewer", "1");
  t.H.show("title", { entry: { title: { id: SHOW.id, title: SHOW.title, kind: "series" }, lib: null, name: SHOW.title } });
  await t.flush();
  return t;
}

test("a show not on the NAS: Get & play S1 E1 (its first episode in the catalog) asks for that episode", async () => {
  const t = await showPage(RELEASES);
  assert.deepEqual(buttons(t), ["Get & playS1 E1", "My List"]);
  await t.key("ok");
  assert.match(looked(t)[0].query, /^season=1&episode=1&play=true&order=true/);
});

test("a pack-only episode directs the viewer to Static on the phone without starting a download", async (ctx) => {
  const errors = ctx.mock.method(console, "error", () => {});
  const t = await showPage({ complete: true, play_order: [], packs: [{}] });
  await t.key("ok");
  assert.equal(note(t), "This episode is only in a pack. Choose it in Static on your phone.");
  assert.equal(asked(t, /from-result$/).length, 0);
  focusShown(t, "Get & playS1 E1");
  assert.equal(errors.mock.callCount(), 0);
});

test("privacy: another person picked on this TV ends the first one's wait (never a wait that goes on as someone else)", async () => {
  const t = await matrixPage({ rights: true });
  await t.key("ok");
  await t.advance(1100);
  const polls = asked(t, /\/availability\//).length;
  t.H.setUser("sbx-member");
  await t.advance(5000);
  assert.ok(asked(t, /\/availability\//).length <= polls + 1, "at most the ask already in flight");
  // Round 5 (#625 r4 review): never let go as the next person (their session and token); the copy stays the first one's.
  assert.equal(asked(t, new RegExp(`/torrents/${HASH_A}/(cancel|keep)$`)).length, 0, "nothing sent for the first person's copy");
});

test("core: the wait's words are the server's label and opening share; nothing to start says why", () => {
  assert.equal(CS.getPlayWords(null), "Starting the download…");
  assert.equal(CS.getPlayWords({ label: "Getting file details", stream: null }), "Getting file details.");
  assert.equal(CS.getPlayWords({ label: "Downloading", stream: { opening: 0 } }), "Downloading · 0% of the opening.");
  assert.equal(CS.getPlayWords({ label: "Downloading", stream: { opening: null } }), "Downloading.", "an opening not settled yet says no share");
  assert.equal(CS.noCopyWords({ packs: [{}] }), "This episode is only in a pack. Choose it in Static on your phone.");
  assert.equal(CS.noCopyWords({ errors: ["x"] }), "No copy found right now. Try again later.");
});

test("Review: Get & play again on a copy Back kept paused resumes it before its opening is in, and plays when it is", async () => {
  const paused = row(HASH_A, { phase: "paused", label: "Paused", progress: 0.02, stream: { media: FILM, ready: false, fraction: 0.02, opening: 40 } });
  const ready = row(HASH_A, { phase: "downloading", label: "Downloading", stream: { media: FILM, ready: true, fraction: 0.05, opening: 100 } });
  const t = await matrixPage({ rights: true, rows: [[paused], [ready]], adds: [{ info_hash: HASH_A, joined: true }] });
  await t.key("ok");
  await t.advance(1100);
  assert.ok(asked(t, new RegExp(`/torrents/${HASH_A}/resume$`)).length >= 1, "was 0: it waited on the paused copy for good");
  await t.advance(1100);
  assert.equal(t.screen(), "player");
});

test("day 28 P0: no number until the server knows the opening, then the server's, which never goes back", async () => {
  // The wait went from 1% to about 25%, then the film began (a share of the 24 MB stand-in before the probe). The
  // server now says null until then (partial.opening_share); a later lower share (the opening grew back when the
  // download slowed) is held at what the TV already said.
  const at = (opening) => row(HASH_A, { phase: "downloading", label: "Downloading", dlspeed: 1, stream: { media: FILM, ready: false, fraction: 0.01, opening } });
  const t = await matrixPage({ rights: true, rows: [[at(null)], [at(40)], [at(30)], [at(55)]] });
  await t.key("ok");
  const said = [note(t)];
  for (let i = 0; i < 3; i++) { await t.advance(1100); said.push(note(t)); }
  assert.deepEqual(said, ["Downloading.", "Downloading · 40% of the opening.", "Downloading · 40% of the opening.", "Downloading · 55% of the opening."]);
});

test("Review: a poll that misses the row never turns Back's pause of a copy with data into a cancel", async () => {
  const some = row(HASH_A, { progress: 0.01, stream: { media: FILM, ready: false, fraction: 0.01, opening: 40 } });
  const t = await matrixPage({ rights: true, rows: [[some], []] });
  await t.key("ok");
  await t.advance(1100);
  await t.advance(1100);
  await t.key("back");
  assert.equal(asked(t, new RegExp(`/torrents/${HASH_A}/keep$`)).length, 1);
  assert.equal(asked(t, new RegExp(`/torrents/${HASH_A}/cancel$`)).length, 0, "was 1: the copy and its data were deleted");
});

test("Get & play starts movie captions before a delayed display can lose the opening cue", async () => {
  let identify;
  const pending = new Promise(resolve => { identify = resolve; });
  const t = await matrixPage({ rights: true, rows: [[], [row(HASH_A)], [row(HASH_A, {
    phase: "downloading", stream: { media: FILM, ready: true, fraction: .05, opening: 100 },
  })]], extraAnswers: {
    "/api/media/900/display": () => pending,
    "/api/media/900/subtitles": [{ id: "e0", language: "en", label: "English", auto: "any" }],
    "/api/media/900/subtitles/e0.vtt": "WEBVTT\n\n00:00:10.000 --> 00:00:12.000\nFirst",
  } });
  await t.key("ok"); await t.advance(1100); await t.advance(1100);
  assert.equal(asked(t, /\/hls$/)[0].at, 2200);
  await t.answer(); await t.manifest(); await t.plays(10.1);
  assert.equal(t.H.screens.player.el.querySelector(".subs").textContent, "First");
  await t.plays(12.2);
  identify(MATRIX);
  await t.flush();
  assert.equal(asked(t, /e0.vtt/).length, 1);
});

// Owner bug, 25 December (docs/GET-AND-PLAY.md "December 25: a TV press is raced"): a TV press waited on a copy with
// one sharer and nothing arriving, for minutes, and pressing again joined the same copy. The server races a slow press copy
// (app/race.py: partners woken at 8 s with no first MiB, the winner standing in under the press's own hash), but it arms
// that race only from a Play wait's ask (`plan=true`, the web's refreshAvailability). The TV's wait never said so.
test("owner bug: the press's wait asks as a Play wait (plan=true), so the server can race a slow copy and swap in another", async () => {
  // The race's winner stands in under the press's hash (race.rewrite): the TV plays it as its own copy.
  const swapped = row(HASH_A, { phase: "downloading", label: "Switched to a faster copy",
    stream: { media: FILM, ready: true, fraction: 0.05, opening: 100 } });
  const t = await matrixPage({ rights: true, rows: [[row(HASH_A)], [row(HASH_A)], [swapped]] });
  await t.key("ok");
  await t.advance(3300);
  // Step limit (25 December: an earlier draft took this PC down). 3.3 s of a 1.1 s wait is a handful of asks, and
  // every assert below compares strings and counts only: node's assert renders a failing DOM element of this fake page,
  // getters and all, and that render alone grew past 30 GB.
  assert.ok(t.requests.length < 60, `the press made ${t.requests.length} asks in 3.3 s: a wait spun`);
  const waits = asked(t, /\/availability\//).filter((r) => new RegExp("hashes=" + HASH_A).test(r.query));
  assert.ok(waits.length >= 3, "the wait asked every 1.1 s");
  for (const w of waits) assert.match(w.query, /(^|&)plan=true(&|$)/, "was hashes= alone: no race armed for a TV press");
  assert.equal(t.screen(), "player", "the swapped-in copy plays as the press's own");
  await t.key("back");
  assert.equal(t.screen(), "title");
});
