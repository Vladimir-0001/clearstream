// Day 41, episodes team round 5 (apps/tv-web/README.md "Day 41: round 5"): a request belongs to the session it was
// asked in, its failures too. The desk's re-check of #625 round 4 found the paths round 4 left open: a body read that
// fails (res.json()/res.text() reject) after bee signs in ran A's error path in bee's session (A's queued save PUT
// with bee's token, A's queued Play opened under bee), a people lookup held at a 401 never settled (no screen), and
// two warm-ups in flight at the switch kept both of bee's slots (and a switch in Get & play's poll delay let go of A's
// copy as bee: getplay27's privacy test). Rendered through the app's own screens (tv_harness). Each fails on b658b375.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, reply } = require("./tv_harness.js");

const START = 1_700_000_000_000; // tv_harness's clock
const SHOW = { id: "tt7000041", title: "VIP", kind: "series", year: "2024" };
const DURATION = 2700;
const n2 = (x) => String(x).padStart(2, "0");
function ep(id, episode, position, playedAt) {
  return { season: 2, episodes: [episode], position: position || 0, duration: DURATION, played_at: playedAt || 0, hidden: false,
    media: { id, title: "VIP S02E" + n2(episode), kind: "video", size: 1, mtime: 1, rel_path: "VIP (2024)/Season 02/VIP S02E" + n2(episode) + ".mkv" } };
}
const show = (files) => ({ kind: "series", name: "VIP", year: "2024", title: SHOW, files });
const display = (id, episode) => ({ kind: "series", title: "VIP", title_id: SHOW.id, subtitle: "S2 · E" + episode + " · Part " + episode, next: null });
const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: +((/start=([\d.]+)/.exec(r.query) || [])[1] || 0), timeline: "vod" });
const PLAYER = { session: vod, position: 0, info: { duration: DURATION, mode: "remux" } };
const busy = () => reply(429, { detail: "Too many requests" });
const BEE_PATHS = ["/api/playback", "/api/entertainment/watchlist", "/api/library", "/api/playback/next-up", "/api/entertainment/recommendations"];
const token = (r) => r.headers["X-CSRF-Token"];

// A's session ends (a Continue ask answers 401; nobody else linked: the sign-in form), and bee signs in on a busy
// server (`extra`: bee's own answers).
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
function noneOfA(t, mark, sessions, where) {
  const sent = t.requests.slice(mark).filter((r) => !r.path.startsWith("/api/auth/"));
  const writes = sent.filter((r) => r.method !== "GET" && token(r) === "csrf-bee");
  assert.deepEqual(writes.map((r) => `${r.method} ${r.path}`), [], `${where}: A's write went out with bee's CSRF token`);
  assert.deepEqual(t.sessions.slice(sessions).map((r) => r.path + "?" + r.query), [], `${where}: A's episode played for bee`);
  assert.notEqual(t.screen(), "player", `${where}: bee is in a player`);
  const screen = t.H.screens[t.screen()].el.textContent;
  assert.doesNotMatch(screen, /VIP|S2 E\d/, `${where}: A's title on bee's ${t.screen()}: ${screen.slice(0, 160)}`);
}
// One ask of A's whose body can't be read (a 200's json(), an error's text() reject, as a cut connection does).
// "late": the whole answer comes after bee signed in; "cut": its head came in A's session, the body read fails in bee's.
function holdBroken(answers, path, when, mode) {
  const real = answers[path];
  const h = { hits: 0, release: null };
  const gate = new Promise((r) => { h.release = r; });
  answers[path] = (req) => {
    const own = (v) => (typeof v === "function" ? v(req) : v);
    if (h.hits || (when && !when(req))) return own(real);
    h.hits += 1;
    const v = own(real), status = v && v.__reply ? v.status : 200;
    const cut = reply(status === 204 ? 500 : status, { detail: "x" }, {}, mode === "cut" ? gate : true);
    return mode === "cut" ? cut : gate.then(() => cut);
  };
  return h;
}
async function matrix(flow) {
  for (const mode of ["late", "cut"]) for (const [path, when] of flow.holds) {
    const where = `${flow.name} / ${mode} / ${path}${when ? " (" + when.name + ")" : ""}`;
    const answers = flow.answers();
    const t = await tv(Object.assign({ library: flow.library(), answers }, flow.options || {}));
    const h = holdBroken(answers, path, when, mode);
    await flow.run(t, answers);
    assert.equal(h.hits, 1, `${where}: A's ask went out (else this cell checks nothing)`);
    const mark = t.requests.length, sessions = t.sessions.length;
    await aEndsBeeSignsIn(t, answers, flow.bee);
    h.release();
    await t.flush(); await t.flush();
    await t.advance(70000);
    noneOfA(t, mark, sessions, where);
  }
}
const PUT = (r) => r.method === "PUT";
const GET = (r) => r.method === "GET";

test("P1: A's save is held and its answer can't be read after bee signs in: A's queued save never goes out as bee", async () => {
  await matrix({
    name: "player saves",
    library: () => [show([ep(41, 1), ep(42, 2), ep(43, 3)])],
    options: PLAYER,
    answers: () => ({ "/api/media/42/display": display(42, 2),
      "/api/playback/42": (r) => (r.method === "PUT" ? reply(204, null) : { position: 0, duration: DURATION, updated_at: 0, server_time: START / 1000 }) }),
    holds: [["/api/playback/42", PUT]],
    run: async (t) => {
      await t.open(42, { startAt: 0 });
      await t.answer(); await t.manifest(); await t.plays(250);
      await t.advance(16000); // the periodic save at 4:10, held
      await t.plays(275); await t.advance(1500);
      await t.key("back"); // the close's save of 4:35 waits behind it
      await t.flush(); await t.flush();
    },
  });
});

test("P1: Play pressed on A's loading title page, its point ask's answer can't be read after bee signs in: nothing of A's plays or warms", async () => {
  const pt = () => ({ position: 600, duration: DURATION, updated_at: START / 1000 - 30, server_time: START / 1000 });
  await matrix({
    name: "title Play",
    library: () => [show([ep(41, 1), ep(42, 2, 600, START / 1000 - 60), ep(43, 3)])],
    options: PLAYER,
    answers: () => ({ "/api/media/42/display": display(42, 2), "/api/playback/42": (r) => (r.method === "PUT" ? reply(204, null) : pt()),
      "/api/entertainment/watchlist": [], "/api/media/42/warm": reply(204, null) }),
    bee: { "/api/playback/42": busy },
    holds: [["/api/playback/42", GET], ["/api/entertainment/watchlist"]],
    run: async (t) => {
      const lib = t.H.lib.items[0];
      t.H.show("title", { entry: { title: SHOW, lib, name: lib.name, year: lib.year } });
      await t.flush();
      t.H.nav.current = t.H.screens.title.el.querySelector(".t-actions").children[0];
      assert.match(t.H.nav.current.textContent, /Loading/);
      await t.key("ok"); // queued until the page's asks answer
      await t.flush();
    },
  });
});

test("P2: a 401 while this TV's people lookup is held: the TV still asks who's watching (here: the sign-in), not a Home with nobody", async () => {
  const answers = { "/api/playback": [], "/api/auth/tv/people": { people: [] } };
  const t = await tv({ library: [show([ep(42, 2)])], answers });
  let held = 0;
  answers["/api/auth/tv/people"] = () => (held++ ? { people: [] } : new Promise(() => {})); // the first never answers
  t.H.askWho(); // Switch person, say
  await t.flush();
  assert.equal(held, 1, "the lookup is out");
  answers["/api/playback"] = reply(401, { detail: "Authentication required" });
  t.H.screens.home.load(false);
  await t.flush(); await t.advance(1000);
  assert.equal(t.H.user(), "", "the session ended");
  assert.equal(t.screen(), "signin", "the TV sat on " + t.screen() + " with nobody signed in");
});

test("P2: two warm-ups of A's in flight at the switch: bee's dwells still warm", async () => {
  const movie = (i) => ({ id: "tt10000" + n2(i), title: "Catalog Film " + i, kind: "movie", year: "2020" });
  const FILMS = Array.from({ length: 12 }, (_, i) => movie(i + 1));
  const recs = { personalized: true, for_you: FILMS, explore: [] };
  const releases = Object.fromEntries(FILMS.map((f) => ["/api/entertainment/releases/movie/" + f.id, () => new Promise(() => {})]));
  const answers = { "/api/entertainment/recommendations": recs, ...releases };
  const t = await tv({ answers });
  await t.advance(50);
  const prefetches = () => t.requests.filter((r) => /\/releases\//.test(r.path) && /prefetch=true/.test(r.query));
  for (let i = 0; i < 3; i++) { await t.key("right"); await t.advance(800); }
  assert.equal(prefetches().length, 2, "A's two warm-ups are in flight (LIVE)");
  const answered = Object.fromEntries(FILMS.map((f) => ["/api/entertainment/releases/movie/" + f.id, { complete: true, sources: 0, choices: [], play_order: [] }]));
  await aEndsBeeSignsIn(t, answers, { "/api/entertainment/recommendations": recs, ...answered });
  await t.advance(70000);
  const mark = prefetches().length;
  t.H.nav.current = t.H.screens.home.el.querySelectorAll(".card").find((c) => c._entry && c._entry.title && c._entry.title.id === FILMS[5].id);
  assert.ok(t.H.nav.current, "bee's Home has the catalog cards");
  for (let i = 0; i < 3; i++) { await t.key("right"); await t.advance(800); }
  assert.ok(prefetches().length > mark, "bee's dwells warmed nothing: A's two in flight kept both slots");
});
