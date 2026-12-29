// Day 41, episodes team round 2 (apps/tv-web/README.md "Day 41: round 2"): the desk's review of #625 found each of
// these with a repro at 35354f58. Rendered through the app's own screens (tv_harness), never source regexes.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, reply } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const START = 1_700_000_000_000; // tv_harness's clock
const SHOW = { id: "tt7000041", title: "VIP", kind: "series", year: "2024" };
const n2 = (x) => String(x).padStart(2, "0");
const DURATION = 2700;
function ep(id, episode, position, playedAt, season) {
  return { season: season || 2, episodes: [episode], position: position || 0, duration: DURATION, played_at: playedAt || 0, hidden: false,
    media: { id, title: "VIP S0" + (season || 2) + "E" + n2(episode), kind: "video", size: 1, mtime: 1, rel_path: "VIP (2024)/Season 0" + (season || 2) + "/VIP S0" + (season || 2) + "E" + n2(episode) + ".mkv" } };
}
const show = (files) => ({ kind: "series", name: "VIP", year: "2024", title: SHOW, files });
const display = (id, episode) => ({ kind: "series", title: "VIP", title_id: SHOW.id, subtitle: "S2 · E" + episode + " · Part " + episode, next: null });
const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: +((/start=([\d.]+)/.exec(r.query) || [])[1] || 0), timeline: "vod" });
const busy = () => reply(429, { detail: "Too many requests" });
const buttons = (t) => t.H.screens.title.el.querySelector(".t-actions").children.map((b) => b.textContent);
const continueCards = (t) => t.H.screens.home.el.querySelectorAll(".card").filter((c) => /^Continue/.test(c.getAttribute("aria-label")));
const rowIds = (t) => t.H.screens.home.el.querySelectorAll("section.row").map((s) => s.getAttribute("data-row"));

async function titlePage(t) {
  const lib = t.H.lib.items[0];
  t.H.show("title", { entry: { title: SHOW, lib, name: lib.name, year: lib.year } });
  await t.flush(); await t.flush();
}
async function watchThenBack(t, id, at, during) {
  await t.open(id);
  await t.answer();
  await t.manifest();
  await t.plays(at);
  await t.advance(1500);
  if (during) await during();
  await t.key("back");
  await t.flush(); await t.flush();
}

test("P1: viewer A's session ends (401), viewer B signs in on a busy server: B never sees A's Continue row or My List", async () => {
  const aRow = { media: ep(42, 2).media, position: 315, duration: DURATION, played_at: START / 1000 - 60, display: display(42, 2) };
  const answers = { "/api/playback": [aRow], "/api/entertainment/watchlist": [SHOW] };
  const t = await tv({ library: [show([ep(41, 1), ep(42, 2, 315, START / 1000 - 60), ep(43, 3)])], answers });
  assert.equal(t.screen(), "home");
  assert.equal(continueCards(t).length, 1, "A's Continue row");
  assert.ok(rowIds(t).includes("mylist"));
  // A's session ends: the next ask answers 401 (nobody else linked on this TV: the sign-in form).
  answers["/api/playback"] = reply(401, { detail: "Authentication required" });
  t.H.screens.home.load(false);
  await t.flush(); await t.advance(100);
  assert.equal(t.screen(), "signin");
  // B signs in; the server is busy and every one of B's asks answers 429.
  answers["/api/auth/login"] = { authenticated: true, username: "bee", csrf_token: "csrf-bee" };
  for (const p of ["/api/playback", "/api/entertainment/watchlist", "/api/library", "/api/playback/next-up", "/api/entertainment/recommendations"]) answers[p] = busy;
  const form = t.H.screens.signin;
  form.values.user = "bee"; form.values.password = "pw";
  form.submit();
  await t.flush(); await t.advance(100);
  assert.equal(t.screen(), "home");
  assert.equal(t.H.user(), "bee");
  assert.equal(continueCards(t).length, 0, "was A's S2 E2 at 5:15: " + continueCards(t).map((c) => c.getAttribute("aria-label")).join(" | "));
  assert.ok(!rowIds(t).includes("mylist"), "was A's My List: " + rowIds(t).join(" "));
  assert.equal(t.H.player.left, null, "A's just-watched point is gone");
});

const SHOW_PATHS = ["/api/library", "/api/entertainment/watchlist", "/api/library/series/" + SHOW.id + "/episodes", "/api/entertainment/title/series/" + SHOW.id];
const resumeAsk = (t, position, playedAt, ahead) => (r) => (r.method === "PUT" ? reply(204, null)
  : { position, duration: DURATION, updated_at: playedAt, server_time: t.now() / 1000 + (ahead || 0) });

test("P2: Back from S2 E1 at 10:19 on a busy server, then Resume: the player starts at 10:16, not 0:00", async () => {
  const answers = { "/api/media/41/display": display(41, 1) };
  const t = await tv({ library: [show([ep(41, 1, 300, START / 1000 - 3600), ep(42, 2), ep(43, 3)])], answers, session: vod,
    position: 300, info: { duration: DURATION, mode: "remux" } });
  await titlePage(t);
  await watchThenBack(t, 41, 619, async () => {
    await t.advance(61000);
    for (const p of SHOW_PATHS) answers[p] = busy;
    answers["/api/playback/41"] = (r) => (r.method === "PUT" ? reply(204, null) : busy()); // the PUT lands; every GET is 429
  });
  const point = t.saves().at(-1).body.position;
  assert.equal(buttons(t)[0], "ResumeS2 E1 · " + CS.fmtTime(point));
  t.H.nav.current = t.H.screens.title.el.querySelector(".t-actions").children[0];
  await t.key("ok");
  await t.flush();
  const start = +(/start=([\d.]+)/.exec(t.sessions.at(-1).query) || [])[1];
  assert.ok(Math.abs(start - (point - 3)) < 1, "the page said " + CS.fmtTime(point) + "; the player asked start=" + start);
});

test("P2: the title page never goes back to an older point: 10:00 from the phone, then a 429, still says 10:00", async () => {
  const answers = { "/api/media/42/display": display(42, 2) };
  const t = await tv({ library: [show([ep(41, 1, 2700, START / 1000 - 7200), ep(42, 2), ep(43, 3)])], answers, session: vod,
    position: 0, info: { duration: DURATION, mode: "remux" } });
  answers["/api/playback/42"] = resumeAsk(t, 0, START / 1000 - 7200);
  await titlePage(t);
  await watchThenBack(t, 42, 315);
  assert.match(buttons(t)[0], /^ResumeS2 E2 · 5:1/);
  // The phone carries on to 10:00; this page's next refresh hears it.
  answers["/api/playback/42"] = resumeAsk(t, 600, t.now() / 1000 + 20);
  await t.advance(30000);
  t.H.screens.title.refresh(true);
  await t.flush(); await t.flush();
  assert.equal(buttons(t)[0], "ResumeS2 E2 · 10:00");
  answers["/api/playback/42"] = busy;
  t.H.screens.title.refresh(true);
  await t.flush(); await t.flush();
  assert.equal(buttons(t)[0], "ResumeS2 E2 · 10:00", "was the close's 5:15 again: " + buttons(t).join(" | "));
});

test("P2: a TV clock 5 minutes behind the server keeps Resume after a failed refresh", async () => {
  const answers = { "/api/media/41/display": display(41, 1) };
  const t = await tv({ library: [show([ep(41, 1, 300, START / 1000 - 3600), ep(42, 2), ep(43, 3)])], answers, session: vod,
    position: 300, info: { duration: DURATION, mode: "remux" } });
  answers["/api/playback/41"] = resumeAsk(t, 300, START / 1000 - 3600 + 300, 300); // the server's clock is 300 s ahead
  await titlePage(t);
  await watchThenBack(t, 41, 619, async () => {
    for (const p of SHOW_PATHS) answers[p] = busy;
    answers["/api/playback/41"] = (r) => (r.method === "PUT" ? reply(204, null) : busy());
  });
  const point = t.saves().at(-1).body.position;
  assert.equal(buttons(t)[0], "ResumeS2 E1 · " + CS.fmtTime(point), "lost the point: " + buttons(t).join(" | "));
});

test("P2: hide the just-watched episode, let Undo expire, refresh to an empty list: the card stays gone", async () => {
  const answers = { "/api/playback": [], "/api/media/42/display": display(42, 2) };
  const t = await tv({ library: [show([ep(41, 1), ep(42, 2), ep(43, 3)])], answers, session: vod, position: 0,
    info: { duration: DURATION, mode: "remux" } });
  await watchThenBack(t, 42, 315, async () => { answers["/api/playback"] = busy; });
  assert.equal(t.screen(), "home");
  const card = continueCards(t)[0];
  assert.ok(card, "the episode just watched is on Continue");
  answers["/api/playback/42"] = (r) => (r.method === "DELETE" ? reply(204, null) : { position: 315, duration: DURATION, updated_at: t.now() / 1000 });
  t.H.screens.home.hide(card);
  await t.flush();
  await t.advance(7000); // Undo left unused (#300 r2: the tile waits for a press; it is no Continue card)
  answers["/api/playback"] = [];
  t.H.screens.home.load(false);
  await t.flush(); await t.flush();
  assert.equal(continueCards(t).length, 0, "the hidden card came back: " + continueCards(t).map((c) => c.getAttribute("aria-label")).join(" | "));
});

test("P2: finishing S2 E2 while a stale answer still lists S2 E1: Continue doesn't offer E1", async () => {
  const e1Row = { media: ep(41, 1).media, position: 626, duration: DURATION, played_at: START / 1000 - 600, display: display(41, 1) };
  const answers = { "/api/playback": [e1Row], "/api/media/42/display": display(42, 2) };
  const t = await tv({ library: [show([ep(41, 1, 626, START / 1000 - 600), ep(42, 2), ep(43, 3)])], answers, session: vod,
    position: 0, info: { duration: DURATION, mode: "remux" } });
  assert.match(continueCards(t)[0].querySelector(".sub").textContent, /^S2 E1 /);
  await watchThenBack(t, 42, 2600);
  assert.equal(t.screen(), "home");
  const subs = continueCards(t).map((c) => c.querySelector(".sub").textContent);
  assert.ok(!subs.some((s) => /^S2 E1 /.test(s)), "E1 (watched before E2) is back on Continue: " + subs.join(" | "));
});

// ----- the end of an episode (the player's next/gap; apps/tv-web/README.md "Day 41: a missing next episode")
const opened = (t) => t.sessions.map((r) => +((r.path.match(/\/api\/media\/(\d+)\//) || [])[1]));
const lookups = (t) => t.asked(/\/releases\/series\//).filter((r) => /order=true/.test(r.query));
const nextOf = (episode) => ({ media_id: 40 + episode, season: 2, episode, last: episode, title: "VIP", subtitle: "S2 · E" + episode });
const gapDisplay = (skipTo) => ({ kind: "series", title: "VIP", title_id: SHOW.id, subtitle: "S2 · E3", season: 2, episode: 3,
  next: nextOf(skipTo), next_status: { season: 2, episode: 4, title: "Fourth", state: "missing", media_id: null, progress: null } });
async function endOf(t, id) {
  await t.open(id, { startAt: 0 });
  await t.answer();
  await t.manifest();
  await t.plays(DURATION - 20);
}
async function ended(t) {
  const v = t.video();
  v.currentTime = DURATION; v.ended = true; v.paused = true;
  v.emit("ended");
  await t.flush(); await t.flush();
}
const endButtons = (t) => t.H.screens.player.el.querySelector(".end-card").querySelectorAll(".btn");

test("P2: S2 E4 listed but missing, only S2 E3 and S3 E1 here, /display unanswered: the end of S2 E3 never plays S3 E1", async () => {
  const s3e1 = ep(51, 1, 0, 0, 3);
  const listing = [[2, 3], [2, 4], [3, 1]].map(([season, episode]) => ({ season, episode, title: "Ep " + episode, air_date: "2024-01-01" }));
  const t = await tv({ library: [show([ep(43, 3), s3e1])], session: vod, position: 0, info: { duration: DURATION, mode: "remux" },
    answers: { ["/api/library/series/" + SHOW.id + "/episodes"]: { episodes: listing }, ["/api/entertainment/title/series/" + SHOW.id]: SHOW,
      "/api/media/43/display": () => new Promise(() => {}) } });
  await titlePage(t);
  assert.ok(t.H.screens.title.inventory, "the title page has the show's listing");
  await endOf(t, 43);
  assert.doesNotMatch(t.upnext(), /S3|E1/, "Up next doesn't offer S3 E1 past the missing S2 E4");
  await ended(t);
  assert.deepEqual(opened(t), [43], "the end played S3 E1 past S2 E4");
});

test("P2: the end card's refresh moves Skip from S2 E7 to S2 E5: the button names the episode it opens", async () => {
  let skipTo = 7;
  const t = await tv({ library: [show([ep(41, 1), ep(42, 2), ep(43, 3), ep(45, 5), ep(47, 7)])], session: vod, position: 0,
    info: { duration: DURATION, mode: "remux" }, answers: { "/api/media/43/display": () => gapDisplay(skipTo) } });
  await endOf(t, 43);
  assert.match(t.upnext(), /Skip to S2 E7/);
  skipTo = 5; // S2 E7 went (deleted); the end's ask says S2 E5 is the next file now
  await ended(t);
  const skip = endButtons(t).find((b) => /Skip to/.test(b.textContent));
  assert.ok(skip, "the end card's Skip");
  const named = +/E(\d+)/.exec(skip.textContent)[1];
  skip._activate();
  await t.flush(); await t.answer();
  assert.equal(opened(t).at(-1), 40 + named, "the button said " + skip.textContent + " and opened " + opened(t).at(-1));
});

test("P2: Get & play on a busy NAS (availability 429, Retry-After 60), nobody pressing: a few asks in 2 minutes, not 61", async () => {
  const hash = "c".repeat(40);
  const release = { title: "VIP.S02E04.1080p", provider: "local", torrent_url: null, magnet_url: "magnet:?xt=urn:btih:" + hash,
    availability: { level: "good" }, quality: { resolution: 1080 }, member_label: "Full HD 1080p" };
  const t = await tv({ library: [show([ep(41, 1), ep(42, 2), ep(43, 3), ep(47, 7)])], session: vod, position: 0,
    info: { duration: DURATION, mode: "remux" }, answers: {
      "/api/media/43/display": () => gapDisplay(7),
      ["/api/entertainment/releases/series/" + SHOW.id]: { complete: true, sources: 1, choices: [], play_order: [release], play_now: true },
      "/api/torrents/from-result": { info_hash: hash, joined: false },
      ["/api/entertainment/availability/series/" + SHOW.id]: () => reply(429, { detail: "Too many requests" }, { "retry-after": "60" }),
      [`/api/torrents/${hash}/cancel`]: reply(204, null), [`/api/torrents/${hash}/keep`]: reply(204, null) } });
  t.storage.set("cs-tv:rights:viewer", "1");
  await endOf(t, 43);
  await ended(t); // nobody pressed: the countdown's Get & play of S2 E4
  assert.equal(t.screen(), "title");
  assert.ok(lookups(t).length >= 1, "S2 E4's releases were asked for");
  await t.advance(120000);
  const polls = t.asked(/\/availability\//).length;
  assert.ok(polls >= 1 && polls <= 4, polls + " availability asks in 120 s against Retry-After 60");
});

test("P3: an unchanged /display refresh during the Get & play countdown: the countdown still runs out", async () => {
  const t = await tv({ library: [show([ep(41, 1), ep(42, 2), ep(43, 3), ep(47, 7)])], session: vod, position: 0,
    info: { duration: DURATION, mode: "remux" }, answers: { "/api/media/43/display": () => gapDisplay(7),
      ["/api/entertainment/releases/series/" + SHOW.id]: () => new Promise(() => {}) } });
  t.storage.set("cs-tv:rights:viewer", "1");
  await t.open(43, { startAt: 0 });
  await t.answer();
  await t.manifest();
  await t.advance(31000); // the first ask is over 30 s old: the credits ask again
  await t.plays(DURATION - 20);
  assert.match(t.upnext(), /Get & play S2 E4/);
  assert.ok(t.asked(/\/api\/media\/43\/display/).length >= 2, "the gap was asked again while the card counted down");
  await t.advance(11000);
  assert.ok(lookups(t).length >= 1, "the countdown stopped: no Get & play of S2 E4 after 11 s");
});
