// Day 41, episodes team round 4 (apps/tv-web/README.md "Day 41: round 4"): one session generation (lib.gen). The desk's
// re-check of #625 round 3 found A's held answers, timers and queued writes landing in bee's session. The matrix below
// holds each ask (or timer) of A's in turn, ends A's session, signs bee in on a busy server (every ask 429), then
// releases it: nothing of A's is drawn, no write goes out with bee's CSRF token, and nothing of A's plays.
// Rendered through the app's own screens (tv_harness), never source regexes. Each test fails on bc7e8ce2.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, reply } = require("./tv_harness.js");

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
const continueCards = (t) => t.H.screens.home.el.querySelectorAll(".card").filter((c) => /^Continue/.test(c.getAttribute("aria-label")));
const subs = (t) => continueCards(t).map((c) => c.querySelector(".sub").textContent);
const buttons = (t) => t.H.screens.title.el.querySelector(".t-actions").children.map((b) => b.textContent);
const aRow = (id, episode, position) => ({ media: ep(id, episode).media, position, duration: DURATION, played_at: START / 1000 - 60, display: display(id, episode) });
const BEE_PATHS = ["/api/playback", "/api/entertainment/watchlist", "/api/library", "/api/playback/next-up", "/api/entertainment/recommendations"];
const RECS = { personalized: true, for_you: [SHOW], explore: [] };
const PLAYER = { session: vod, position: 0, info: { duration: DURATION, mode: "remux" } };
const token = (r) => r.headers["X-CSRF-Token"];
const startOf = (r) => +((/start=([\d.]+)/.exec(r.query) || [])[1] || 0);

async function titlePage(t) {
  const lib = t.H.lib.items[0];
  t.H.show("title", { entry: { title: SHOW, lib, name: lib.name, year: lib.year } });
  await t.flush(); await t.flush();
}
// A's session ends (a Continue ask answers 401; nobody else linked: the sign-in form), and bee signs in on a busy
// server: every one of bee's asks 429 (`extra`: more of bee's answers).
async function aEndsBeeSignsIn(t, answers, extra) {
  answers["/api/playback"] = reply(401, { detail: "Authentication required" });
  t.H.screens.home.load(false);
  await t.flush(); await t.advance(100);
  assert.equal(t.screen(), "signin");
  answers["/api/auth/login"] = { authenticated: true, username: "bee", csrf_token: "csrf-bee" };
  for (const p of BEE_PATHS) answers[p] = busy;
  Object.assign(answers, extra || {});
  const form = t.H.screens.signin;
  form.values.user = "bee"; form.values.password = "pw";
  form.submit();
  await t.flush(); await t.advance(100);
  assert.equal(t.screen(), "home");
  assert.equal(t.H.user(), "bee");
}
// What bee's TV shows and sends once A's held thing lands (`mark`: the requests before bee signed in).
function noneOfA(t, mark, sessions, where) {
  const writes = t.requests.slice(mark).filter((r) => r.method !== "GET" && !r.path.startsWith("/api/auth/") && token(r) === "csrf-bee");
  assert.deepEqual(writes.map((r) => `${r.method} ${r.path}`), [], `${where}: A's write went out with bee's CSRF token`);
  assert.deepEqual(t.sessions.slice(sessions).map((r) => r.path), [], `${where}: A's episode played for bee`);
  assert.notEqual(t.screen(), "player", `${where}: bee is in a player`);
  const screen = t.H.screens[t.screen()].el.textContent;
  assert.doesNotMatch(screen, /VIP|S2 E\d/, `${where}: A's title on bee's ${t.screen()}: ${screen.slice(0, 160)}`);
  const modal = t.document.body.querySelector(".modal");
  assert.ok(!modal, `${where}: a box of A's is open for bee: ${modal && modal.textContent}`);
}
// One ask held: the first request `when` matches; `held.release()` answers it as the server would have.
function hold(answers, path, when) {
  const real = answers[path];
  const h = { hits: 0, release: null };
  const gate = new Promise((r) => { h.release = r; });
  answers[path] = (req) => {
    const own = (v) => (typeof v === "function" ? v(req) : v);
    if (h.hits || (when && !when(req))) return own(real);
    h.hits += 1;
    return gate.then(() => own(real));
  };
  return h;
}
// The matrix: flow.run takes A to the held ask; bee signs in; the ask lands; flow.then is what bee does next.
async function matrix(flow) {
  for (const [path, when] of flow.holds) {
    const where = `${flow.name} / ${path}${when ? " (" + when.name + ")" : ""}`;
    const answers = flow.answers();
    const t = await tv(Object.assign({ library: flow.library(), answers }, flow.options || {}));
    const h = hold(answers, path, when); // after the TV's own first load
    await flow.run(t, answers);
    assert.equal(h.hits, 1, `${where}: A's ask went out and is held (else this cell checks nothing)`);
    const mark = t.requests.length, sessions = t.sessions.length;
    await aEndsBeeSignsIn(t, answers, flow.bee);
    if (flow.switched) await flow.switched(t); // what bee does before A's answer lands
    h.release();
    await t.flush(); await t.flush();
    if (flow.then) await flow.then(t);
    await t.advance(70000);
    noneOfA(t, mark, sessions, where);
  }
}
const PUT = (r) => r.method === "PUT";
const POST = (r) => r.method === "POST";
const GET = (r) => r.method === "GET";

test("matrix: A's Home load, each ask held past A's session: bee's Home shows none of A's rows", async () => {
  await matrix({
    name: "home",
    library: () => [show([ep(41, 1), ep(42, 2, 315, START / 1000 - 60), ep(43, 3)])],
    answers: () => ({ "/api/playback": [aRow(42, 2, 315)], "/api/entertainment/watchlist": [SHOW], "/api/playback/next-up": [],
      "/api/entertainment/recommendations": RECS }),
    holds: [["/api/playback"], ["/api/entertainment/watchlist"], ["/api/playback/next-up"], ["/api/entertainment/recommendations"]],
    run: async (t) => { t.H.screens.home.load(true); await t.flush(); },
  });
});

test("matrix: A's recommendations refresh (a timer) set before A's session ended asks nothing in bee's", async () => {
  const answers = { "/api/playback": [aRow(42, 2, 315)], "/api/entertainment/recommendations": RECS };
  const t = await tv({ library: [show([ep(42, 2, 315, START / 1000 - 60)])], answers });
  await t.advance(30000); // A's first load set its refresh for 60 s after it
  await aEndsBeeSignsIn(t, answers);
  const mark = t.requests.length;
  await t.advance(40000); // A's refresh is due; bee's own is 60 s after bee's first load
  const asked = t.requests.slice(mark).filter((r) => r.path === "/api/entertainment/recommendations");
  assert.deepEqual(asked.map((r) => r.at), [], "A's refresh timer asked in bee's session");
  noneOfA(t, mark, t.sessions.length, "recs timer");
});

test("matrix: A watches, a save is held (the periodic one, the close's), A's session ends, bee signs in: no save goes out with bee's token", async () => {
  await matrix({
    name: "player saves",
    library: () => [show([ep(41, 1), ep(42, 2), ep(43, 3)])],
    options: PLAYER,
    answers: () => ({ "/api/media/42/display": display(42, 2),
      "/api/playback/42": (r) => (r.method === "PUT" ? reply(204, null) : { position: 0, duration: DURATION, updated_at: 0, server_time: START / 1000 }) }),
    holds: [["/api/playback/42", PUT]],
    run: async (t) => {
      await t.open(42, { startAt: 0 });
      await t.answer();
      await t.manifest();
      await t.plays(250);
      await t.advance(16000); // the periodic save at 4:10, held
      await t.plays(275);
      await t.advance(1500);
      await t.key("back"); // the close's save of 4:35 waits behind it
      await t.flush(); await t.flush();
    },
  });
});

test("matrix: Play pressed on A's loading title page, each of its asks held past A's session: bee never plays A's episode", async () => {
  const pt = (r) => ({ position: 600, duration: DURATION, updated_at: START / 1000 - 30, server_time: START / 1000 });
  await matrix({
    name: "title Play",
    library: () => [show([ep(41, 1), ep(42, 2, 600, START / 1000 - 60), ep(43, 3)])],
    options: PLAYER,
    answers: () => ({ "/api/media/42/display": display(42, 2), "/api/playback/42": (r) => (r.method === "PUT" ? reply(204, null) : pt(r)),
      "/api/entertainment/watchlist": [] }),
    bee: { "/api/playback/42": busy },
    holds: [["/api/playback/42", GET], ["/api/entertainment/watchlist"]],
    run: async (t) => {
      const lib = t.H.lib.items[0];
      t.H.show("title", { entry: { title: SHOW, lib, name: lib.name, year: lib.year } });
      await t.flush();
      t.H.nav.current = t.H.screens.title.el.querySelector(".t-actions").children[0];
      assert.match(t.H.nav.current.textContent, /Loading/, "Play is still loading: " + t.H.nav.current.textContent);
      await t.key("ok"); // queued until the page's asks answer
      await t.flush();
    },
  });
});

test("matrix: My List open while A's list is held; bee opens an empty My List, then A's lands: not in bee's grid", async () => {
  await matrix({
    name: "My List grid",
    library: () => [show([ep(42, 2)])],
    answers: () => ({ "/api/entertainment/watchlist": [SHOW] }),
    bee: { "/api/entertainment/watchlist": [] },
    holds: [["/api/entertainment/watchlist"]],
    run: async (t) => { t.H.show("grid", { tab: "mylist" }); await t.flush(); await t.flush(); },
    switched: async (t) => { t.H.show("grid", { tab: "mylist" }); await t.flush(); await t.flush(); },
  });
});

test("matrix: a Get & play add of A's held past A's session: nothing is let go (cancel/keep) with bee's token", async () => {
  const hash = "d".repeat(40);
  const release = { title: "VIP.S02E04.1080p", provider: "local", torrent_url: null, magnet_url: "magnet:?xt=urn:btih:" + hash,
    availability: { level: "good" }, quality: { resolution: 1080 }, member_label: "Full HD 1080p" };
  const nextOf = (episode) => ({ media_id: 40 + episode, season: 2, episode, last: episode, title: "VIP", subtitle: "S2 · E" + episode });
  await matrix({
    name: "Get & play add",
    library: () => [show([ep(41, 1), ep(42, 2), ep(43, 3), ep(47, 7)])],
    options: PLAYER,
    answers: () => ({
      "/api/media/43/display": () => ({ kind: "series", title: "VIP", title_id: SHOW.id, subtitle: "S2 · E3", season: 2, episode: 3, next: nextOf(7),
        next_status: { season: 2, episode: 4, title: "Fourth", state: "missing", media_id: null, progress: null } }),
      ["/api/entertainment/releases/series/" + SHOW.id]: { complete: true, sources: 1, choices: [], play_order: [release], play_now: true },
      "/api/torrents/from-result": { info_hash: hash, joined: false },
      ["/api/entertainment/availability/series/" + SHOW.id]: { downloads: [] },
      [`/api/torrents/${hash}/cancel`]: reply(204, null), [`/api/torrents/${hash}/keep`]: reply(204, null) }),
    holds: [["/api/torrents/from-result", POST]],
    run: async (t) => {
      t.storage.set("cs-tv:rights:viewer", "1");
      await t.open(43, { startAt: 0 });
      await t.answer();
      await t.manifest();
      await t.plays(DURATION - 20);
      const v = t.video();
      v.currentTime = DURATION; v.ended = true; v.paused = true;
      v.emit("ended"); // nobody pressed: the countdown's Get & play of S2 E4
      await t.flush(); await t.flush();
    },
  });
});

test("matrix: A's Continue card was just focused (its hero preview due in 180 ms) or held (Hold OK's box): bee sees none of it, OK opens nothing", async () => {
  for (const step of ["focus", "menu"]) {
    const answers = { "/api/playback": [aRow(42, 2, 315)], "/api/media/42/display": display(42, 2) };
    const t = await tv(Object.assign({ library: [show([ep(41, 1), ep(42, 2, 315, START / 1000 - 60), ep(43, 3)])], answers }, PLAYER));
    const card = continueCards(t)[0];
    assert.ok(card, "A's Continue card");
    if (step === "focus") card._onfocus();
    else t.H.screens.home.cardMenu(card);
    const mark = t.requests.length, sessions = t.sessions.length;
    await aEndsBeeSignsIn(t, answers, { "/api/playback/42": busy });
    await t.advance(5000);
    const hero = t.H.screens.home.el.querySelector(".hero").textContent;
    assert.doesNotMatch(hero, /VIP|S2 E2/, `${step}: bee's hero shows A's: ${hero}`);
    await t.key("ok");
    await t.flush(); await t.advance(1000);
    noneOfA(t, mark, sessions, step);
  }
});

// ----- the P2s
test("P2: an older Home load's 429 lands while a newer load waits: the newer 10:00 (35 min left) is drawn", async () => {
  const answers = { "/api/playback": [aRow(42, 2, 300)] };
  const t = await tv({ library: [show([ep(41, 1), ep(42, 2), ep(43, 3)])], answers });
  let older, list;
  answers["/api/playback"] = () => new Promise((resolve) => { older = () => resolve(busy()); });
  t.H.screens.home.load(false);
  await t.flush();
  answers["/api/playback"] = [aRow(42, 2, 600)];
  answers["/api/entertainment/watchlist"] = () => new Promise((resolve) => { list = () => resolve([]); });
  t.H.screens.home.load(false); // its list waits on My List
  await t.flush();
  older(); // the older load's Continue: 429
  await t.flush(); await t.flush();
  list();
  await t.flush(); await t.flush();
  assert.match(subs(t)[0], / 35 min left/, "the older load's 429 kept the old row: " + subs(t).join(" | "));
});

test("P2: an older Home load's recommendations answer after a newer load's: the newer ones stay", async () => {
  const fresh = { id: "tt7000099", title: "Fresh", kind: "movie", year: "2025" }, stale = { id: "tt7000098", title: "Stale", kind: "movie", year: "2020" };
  const answers = { "/api/playback": [], "/api/entertainment/recommendations": { personalized: true, for_you: [], explore: [] } };
  const t = await tv({ library: [show([ep(42, 2)])], answers });
  let older;
  answers["/api/entertainment/recommendations"] = () => new Promise((resolve) => { older = () => resolve({ personalized: true, for_you: [stale], explore: [] }); });
  t.H.screens.home.load(true);
  await t.flush();
  answers["/api/entertainment/recommendations"] = { personalized: true, for_you: [fresh], explore: [] };
  t.H.screens.home.load(true);
  await t.flush(); await t.flush();
  older();
  await t.flush(); await t.flush();
  const row = t.H.screens.home.el.querySelectorAll("section.row").find((r) => r.getAttribute("data-row") === "foryou");
  assert.ok(row, "the For you row");
  assert.match(row.textContent, /Fresh/);
  assert.doesNotMatch(row.textContent, /Stale/, "the older load's recommendations replaced the newer ones");
});

test("P2: A's ask is held; A's session ends and A signs in again (the same name); the old ask answers 401: A stays signed in", async () => {
  const answers = { "/api/playback": [aRow(42, 2, 315)], "/api/entertainment/watchlist": [] };
  const t = await tv({ library: [show([ep(42, 2, 315, START / 1000 - 60)])], answers });
  let late;
  answers["/api/entertainment/watchlist"] = () => new Promise((resolve) => { late = () => resolve(reply(401, { detail: "Authentication required" })); });
  t.H.screens.home.load(false);
  await t.flush();
  assert.ok(late, "A's ask is out");
  answers["/api/playback"] = reply(401, { detail: "Authentication required" });
  t.H.screens.home.load(false);
  await t.flush(); await t.advance(100);
  assert.equal(t.screen(), "signin");
  answers["/api/auth/login"] = { authenticated: true, username: "viewer", csrf_token: "csrf-again" };
  answers["/api/playback"] = []; answers["/api/entertainment/watchlist"] = [];
  const form = t.H.screens.signin;
  form.values.user = "viewer"; form.values.password = "pw";
  form.submit();
  await t.flush(); await t.advance(100);
  assert.equal(t.screen(), "home");
  late();
  await t.flush(); await t.advance(100);
  assert.equal(t.screen(), "home", "the old session's 401 signed the new one out");
  assert.equal(t.H.user(), "viewer");
});

test("P2: the title page says Resume 10:00 (the library's point) and both point asks are 429: the player starts at 9:57, not 0:00", async () => {
  const answers = { "/api/media/42/display": display(42, 2), "/api/playback/42": (r) => (r.method === "PUT" ? reply(204, null) : busy()) };
  const t = await tv(Object.assign({ library: [show([ep(41, 1), ep(42, 2, 600, START / 1000 - 60), ep(43, 3)])], answers }, PLAYER));
  await titlePage(t);
  assert.equal(buttons(t)[0], "ResumeS2 E2 · 10:00");
  t.H.nav.current = t.H.screens.title.el.querySelector(".t-actions").children[0];
  await t.key("ok");
  await t.flush(); await t.flush();
  assert.ok(t.sessions.length, "the player asked for a session");
  const start = startOf(t.sessions.at(-1));
  assert.ok(Math.abs(start - 597) < 1, "the button said 10:00; the player asked start=" + start);
});

test("P2: Resume through a 429 with a point heard 2 min ago: the next save is stamped now, not 2 min back", async () => {
  const answers = { "/api/media/42/display": display(42, 2) };
  const t = await tv(Object.assign({ library: [show([ep(41, 1), ep(42, 2, 600, START / 1000 - 60), ep(43, 3)])], answers }, PLAYER));
  answers["/api/playback/42"] = (r) => (r.method === "PUT" ? reply(204, null) : { position: 600, duration: DURATION, updated_at: t.now() / 1000 - 5, server_time: t.now() / 1000 });
  await titlePage(t);
  assert.equal(buttons(t)[0], "ResumeS2 E2 · 10:00");
  await t.advance(120000); // the page sits for two minutes; then the NAS is busy
  answers["/api/playback/42"] = (r) => (r.method === "PUT" ? reply(204, null) : busy());
  t.H.nav.current = t.H.screens.title.el.querySelector(".t-actions").children[0];
  const mark = t.requests.length;
  await t.key("ok");
  await t.flush(); await t.flush();
  await t.answer();
  await t.manifest();
  await t.plays(640);
  await t.advance(16000);
  await t.key("back");
  await t.flush(); await t.flush();
  const saves = t.requests.slice(mark).filter((r) => r.method === "PUT" && r.path === "/api/playback/42");
  assert.ok(saves.length, "a save went out");
  for (const r of saves) {
    const off = r.body.observed_at - (START + r.at) / 1000; // `at`: ms since the harness's START
    assert.ok(Math.abs(off) < 20, `a save sent at ${Math.round(r.at / 1000)} s says observed_at ${Math.round(off)} s from then`);
  }
});

// ----- round 3's, kept (both held in round 3's probes; no test pinned them)
test("kept: Hide then Undo a card of the episode just left; Continue is asked again (the list predates the Undo): the card stays", async () => {
  const answers = { "/api/playback": [], "/api/media/42/display": display(42, 2) };
  const t = await tv(Object.assign({ library: [show([ep(41, 1), ep(42, 2), ep(43, 3)])], answers }, PLAYER));
  answers["/api/playback/42"] = (r) => (r.method === "PUT" || r.method === "DELETE" ? reply(204, null) : { position: 0, duration: DURATION, updated_at: 0, server_time: t.now() / 1000 });
  answers["/api/playback/42/restore"] = reply(204, null);
  await t.open(42, { startAt: 0 });
  await t.answer(); await t.manifest(); await t.plays(315); await t.advance(1500);
  await t.key("back");
  await t.flush(); await t.flush();
  assert.equal(continueCards(t).length, 1, "the episode just left is in Continue");
  t.H.screens.home.hide(continueCards(t)[0]);
  await t.flush();
  t.H.screens.home.el.querySelector(".hidden-tile")._activate(); // Undo
  await t.flush(); await t.flush();
  t.H.screens.home.load(false); // a list without it (asked before the Undo landed)
  await t.flush(); await t.flush();
  assert.equal(continueCards(t).length, 1, "the restored card went again: " + subs(t).join(" | "));
});

test("kept: the sign-in form opened from A's Home (no session end): bee signs in on a busy server and sees none of A's rows", async () => {
  const answers = { "/api/playback": [aRow(42, 2, 315)], "/api/entertainment/watchlist": [SHOW] };
  const t = await tv({ library: [show([ep(41, 1), ep(42, 2, 315, START / 1000 - 60), ep(43, 3)])], answers });
  assert.equal(continueCards(t).length, 1, "A's Continue card");
  t.H.show("signin", {}, { reset: true });
  await t.flush();
  answers["/api/auth/login"] = { authenticated: true, username: "bee", csrf_token: "csrf-bee" };
  for (const p of BEE_PATHS) answers[p] = busy;
  const form = t.H.screens.signin;
  form.values.user = "bee"; form.values.password = "pw";
  form.submit();
  await t.flush(); await t.advance(100);
  assert.equal(t.H.user(), "bee");
  noneOfA(t, t.requests.length, t.sessions.length, "heldFor");
});
