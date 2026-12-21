// Day 41, episodes team round 3 (apps/tv-web/README.md "Day 41: round 3"): the desk's review of #625 round 2 found each
// of these with a repro at 0ce41628. Rendered through the app's own screens (tv_harness), never source regexes.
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
const held = () => new Promise(() => {});
const buttons = (t) => t.H.screens.title.el.querySelector(".t-actions").children.map((b) => b.textContent);
const continueCards = (t) => t.H.screens.home.el.querySelectorAll(".card").filter((c) => /^Continue/.test(c.getAttribute("aria-label")));
const subs = (t) => continueCards(t).map((c) => c.querySelector(".sub").textContent);
const rowIds = (t) => t.H.screens.home.el.querySelectorAll("section.row").map((s) => s.getAttribute("data-row"));
const aRow = (id, episode, position) => ({ media: ep(id, episode).media, position, duration: DURATION, played_at: START / 1000 - 60, display: display(id, episode) });
const BEE_PATHS = ["/api/playback", "/api/entertainment/watchlist", "/api/library", "/api/playback/next-up", "/api/entertainment/recommendations"];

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
// A's session ends (the next Continue ask answers 401: nobody else linked, so the sign-in form), and bee signs in on a
// busy server (every one of bee's asks 429).
async function aEndsBeeSignsIn(t, answers) {
  answers["/api/playback"] = reply(401, { detail: "Authentication required" });
  t.H.screens.home.load(false);
  await t.flush(); await t.advance(100);
  assert.equal(t.screen(), "signin");
  answers["/api/auth/login"] = { authenticated: true, username: "bee", csrf_token: "csrf-bee" };
  for (const p of BEE_PATHS) answers[p] = busy;
  const form = t.H.screens.signin;
  form.values.user = "bee"; form.values.password = "pw";
  form.submit();
  await t.flush(); await t.advance(100);
  assert.equal(t.screen(), "home");
  assert.equal(t.H.user(), "bee");
}

test("P1: A hides a card and presses Undo; the restore is held past A's session; bee signs in; the restore lands: bee's Continue stays empty", async () => {
  const answers = { "/api/playback": [aRow(42, 2, 315)], "/api/entertainment/watchlist": [] };
  const t = await tv({ library: [show([ep(41, 1), ep(42, 2, 315, START / 1000 - 60), ep(43, 3)])], answers });
  assert.equal(continueCards(t).length, 1, "A's Continue card");
  let release;
  answers["/api/playback/42"] = (r) => (r.method === "DELETE" ? reply(204, null) : busy());
  answers["/api/playback/42/restore"] = () => new Promise((resolve) => { release = () => resolve(reply(204, null)); });
  t.H.screens.home.hide(continueCards(t)[0]);
  await t.flush();
  const tile = t.H.screens.home.el.querySelector(".hidden-tile");
  assert.ok(tile, "the Undo tile");
  tile._activate(); // OK: Undo; the server holds the answer
  await t.flush();
  assert.ok(release, "the restore was asked");
  await aEndsBeeSignsIn(t, answers);
  release();
  await t.flush(); await t.flush();
  assert.equal(continueCards(t).length, 0, "A's card is in bee's Continue: " + subs(t).join(" | "));
});

test("P1: A's session ends while this TV's people lookup is held: A's Continue and My List leave the screen at once", async () => {
  const answers = { "/api/playback": [aRow(42, 2, 315)], "/api/entertainment/watchlist": [SHOW] };
  const t = await tv({ library: [show([ep(41, 1), ep(42, 2, 315, START / 1000 - 60), ep(43, 3)])], answers });
  assert.equal(continueCards(t).length, 1);
  assert.ok(rowIds(t).includes("mylist"));
  answers["/api/auth/tv/people"] = held; // Who's watching? is still being asked
  answers["/api/playback"] = reply(401, { detail: "Authentication required" });
  t.H.screens.home.load(false);
  await t.flush(); await t.advance(100);
  assert.equal(continueCards(t).length, 0, "A's Continue is still on screen: " + subs(t).join(" | "));
  assert.ok(!rowIds(t).includes("mylist"), "A's My List is still on screen: " + rowIds(t).join(" "));
});

test("P2: S2 E1 at 10:26 is the show's Continue card; a 2 s peek at S2 E2, then Back: E1 is still the card", async () => {
  const e1 = aRow(41, 1, 626);
  e1.played_at = START / 1000 - 600;
  const answers = { "/api/playback": [e1], "/api/media/42/display": display(42, 2) };
  const t = await tv({ library: [show([ep(41, 1, 626, START / 1000 - 600), ep(42, 2), ep(43, 3)])], answers, session: vod,
    position: 0, info: { duration: DURATION, mode: "remux" } });
  assert.match(subs(t)[0], /^S2 E1 /);
  await watchThenBack(t, 42, 2);
  assert.equal(t.screen(), "home");
  assert.equal(continueCards(t).length, 1, "the show's only Continue card went: " + subs(t).join(" | "));
  assert.match(subs(t)[0], /^S2 E1 /);
});

// ----- the end of an episode (review41.test.js's helpers)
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

test("P2: an unattended Get & play on a busy NAS hits the ask cap: the download it started is let go (cancelled), not left running", async () => {
  const hash = "d".repeat(40);
  const release = { title: "VIP.S02E04.1080p", provider: "local", torrent_url: null, magnet_url: "magnet:?xt=urn:btih:" + hash,
    availability: { level: "good" }, quality: { resolution: 1080 }, member_label: "Full HD 1080p" };
  const t = await tv({ library: [show([ep(41, 1), ep(42, 2), ep(43, 3), ep(47, 7)])], session: vod, position: 0,
    info: { duration: DURATION, mode: "remux" }, answers: {
      "/api/media/43/display": () => gapDisplay(7),
      ["/api/entertainment/releases/series/" + SHOW.id]: { complete: true, sources: 1, choices: [], play_order: [release], play_now: true },
      "/api/torrents/from-result": { info_hash: hash, joined: false },
      ["/api/entertainment/availability/series/" + SHOW.id]: () => reply(429, { detail: "Too many requests" }, { "retry-after": "1" }),
      [`/api/torrents/${hash}/cancel`]: reply(204, null), [`/api/torrents/${hash}/keep`]: reply(204, null) } });
  t.storage.set("cs-tv:rights:viewer", "1");
  await endOf(t, 43);
  await ended(t); // nobody pressed: the countdown's Get & play of S2 E4
  assert.ok(lookups(t).length >= 1, "S2 E4's releases were asked for");
  await t.advance(30000);
  assert.equal(t.asked(/\/availability\//).length, CS.GET_MISS_MAX, "the asks in a row are capped");
  await t.key("back");
  await t.flush();
  const letGo = t.asked(new RegExp(`/api/torrents/${hash}/(cancel|keep)`)).filter((r) => r.method === "POST");
  assert.equal(letGo.length, 1, "the download this press started is still running, unwatched");
});

test("P2: the title page says Resume 10:00 and every GET is 429: Resume plays from 9:57, not from the older 5:12", async () => {
  const answers = { "/api/media/42/display": display(42, 2) };
  const t = await tv({ library: [show([ep(41, 1, 2700, START / 1000 - 7200), ep(42, 2), ep(43, 3)])], answers, session: vod,
    position: 0, info: { duration: DURATION, mode: "remux" } });
  answers["/api/playback/42"] = (r) => (r.method === "PUT" ? reply(204, null) : { position: 0, duration: DURATION, updated_at: START / 1000 - 7200, server_time: t.now() / 1000 });
  await titlePage(t);
  await watchThenBack(t, 42, 315);
  // The phone carries on to 10:00; this page's next refresh hears it. Then the NAS is busy.
  answers["/api/playback/42"] = (r) => (r.method === "PUT" ? reply(204, null) : { position: 600, duration: DURATION, updated_at: t.now() / 1000 + 20, server_time: t.now() / 1000 });
  await t.advance(30000);
  t.H.screens.title.refresh(true);
  await t.flush(); await t.flush();
  assert.equal(buttons(t)[0], "ResumeS2 E2 · 10:00");
  answers["/api/playback/42"] = (r) => (r.method === "PUT" ? reply(204, null) : busy());
  t.H.nav.current = t.H.screens.title.el.querySelector(".t-actions").children[0];
  await t.key("ok");
  await t.flush(); await t.flush();
  const start = +(/start=([\d.]+)/.exec(t.sessions.at(-1).query) || [])[1];
  assert.ok(Math.abs(start - 597) < 1, "the button said 10:00; the player asked start=" + start);
});

test("P2: S2 E4 listed but missing, the episode listing busy (429), the title's own listing here: the end of S2 E3 never opens S3 E1", async () => {
  const s3e1 = ep(51, 1, 0, 0, 3);
  const listing = [[2, 3], [2, 4], [3, 1]].map(([season, episode]) => ({ season, episode, title: "Ep " + episode, air_date: "2024-01-01" }));
  const t = await tv({ library: [show([ep(43, 3), s3e1])], session: vod, position: 0, info: { duration: DURATION, mode: "remux" },
    answers: { ["/api/library/series/" + SHOW.id + "/episodes"]: busy, ["/api/entertainment/title/series/" + SHOW.id]: { ...SHOW, episodes: listing },
      "/api/media/43/display": held } });
  await titlePage(t);
  assert.ok(!t.H.screens.title.inventory, "the episode listing didn't answer");
  await endOf(t, 43);
  assert.doesNotMatch(t.upnext(), /S3|E1/, "Up next offers S3 E1 past the missing S2 E4");
  await ended(t);
  assert.deepEqual(opened(t), [43], "the end played S3 E1 past S2 E4");
});

test("P2: two Home loads for one viewer overlap; the older (5:15) answers last: Continue keeps the newer 10:00 (35 min left)", async () => {
  const answers = { "/api/playback": [aRow(42, 2, 300)] };
  const t = await tv({ library: [show([ep(41, 1), ep(42, 2), ep(43, 3)])], answers });
  let older;
  answers["/api/playback"] = () => new Promise((resolve) => { older = () => resolve([aRow(42, 2, 315)]); });
  t.H.screens.home.load(false);
  await t.flush();
  answers["/api/playback"] = [aRow(42, 2, 600)];
  t.H.screens.home.load(false);
  await t.flush(); await t.flush();
  assert.match(subs(t)[0], / 35 min left/, "the newer answer: " + subs(t).join(" | "));
  older();
  await t.flush(); await t.flush();
  assert.match(subs(t)[0], / 35 min left/, "the older answer replaced the newer: " + subs(t).join(" | "));
});

test("P2: an ask A made is held; A's session ends and bee signs in; A's ask then answers 401: bee stays signed in", async () => {
  const answers = { "/api/playback": [aRow(42, 2, 315)], "/api/entertainment/watchlist": [] };
  const t = await tv({ library: [show([ep(41, 1), ep(42, 2, 315, START / 1000 - 60), ep(43, 3)])], answers });
  let late;
  answers["/api/entertainment/watchlist"] = () => new Promise((resolve) => { late = () => resolve(reply(401, { detail: "Authentication required" })); });
  t.H.screens.home.load(false); // A's My List ask, held
  await t.flush();
  assert.ok(late, "A's ask is out");
  await aEndsBeeSignsIn(t, answers);
  late();
  await t.flush(); await t.advance(100);
  assert.equal(t.screen(), "home", "bee was signed out by A's old answer");
  assert.equal(t.H.user(), "bee");
});
