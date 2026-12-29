// #380 (a TV in the house, 12-28): OK on the card of an episode that isn't here yet. Nothing on the card changed (the
// wait's words went to the note under the main button, above the episodes), so it was pressed 4 times in 8 s, and
// each press threw the first one's copy away and asked again. Now the card says it is getting the episode at once,
// with the wait's own words and sign, and says why when nothing was found; OK on it again starts nothing again.
// Elements are compared with ===, never assert.equal: a failing assert.equal prints the fake DOM's whole tree.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, reply, series } = require("./tv_harness.js");

const SHOW = { id: "tt8100001", title: "Sandbox Show", kind: "series", year: "2018" };
const catalog = [1, 2, 3, 4].map((e) => ({ season: 1, episode: e, title: "Episode " + e, released: "2018-09-25" }));
const file = (id, e) => ({ season: 1, episodes: [e], position: 0, duration: 1500, played_at: 0, hidden: false,
  media: { id, title: "Sandbox Show S01E0" + e, kind: "video", rel_path: "Sandbox Show (2018)/Season 01/Sandbox Show S01E0" + e + ".mkv", size: 1 } });
const show = () => ({ kind: "series", name: "Sandbox Show", year: "2018", title: SHOW, files: [file(11, 1), file(12, 2)] });
const HASH = (n) => String(n).repeat(40);
const rel = (n) => ({ title: "Sandbox.Show.S01E0" + n, provider: "local", torrent_url: null, magnet_url: "magnet:?xt=urn:btih:" + HASH(n),
  availability: { level: "good" }, quality: { resolution: 1080 }, member_label: "Full HD 1080p" });

// The show's page with E1 and E2 here, E3 and E4 not; the rights question answered. `found`: the releases answer for
// an episode (a copy each by default, nothing of it arriving yet, so no press ends inside a test).
async function page({ found, gate } = {}) {
  const torrents = {};
  for (const n of [3, 4]) for (const v of ["cancel", "keep", "resume"]) torrents[`/api/torrents/${HASH(n)}/${v}`] = reply(204, null);
  const t = await tv({ library: [show()], info: { duration: 1500 }, answers: {
    "/api/library/series/tt8100001/episodes": async () => { if (gate && gate.p) await gate.p; return { episodes: catalog }; },
    "/api/entertainment/title/series/tt8100001": SHOW,
    "/api/entertainment/releases/series/tt8100001": (r) => {
      const ep = +(/episode=(\d+)/.exec(r.query) || [])[1];
      return found ? found(ep) : { complete: true, sources: 1, choices: [], play_now: true, play_order: [rel(ep)] };
    },
    "/api/torrents/from-result": (r) => ({ info_hash: HASH(+/S01E0(\d)/.exec(r.body.title)[1]), joined: false }),
    "/api/entertainment/availability/series/tt8100001": (r) => ({ local: [], downloads: (/hashes=([^&]*)/.exec(r.query) || [])[1].split(",")
      .map((hash) => ({ hash, phase: "downloading", label: "Waiting for sources", progress: 0, dlspeed: 0,
        stream: { ready: false, fraction: 0, opening: 0, held: false } })) }),
    ...torrents } });
  t.storage.set("cs-tv:rights:viewer", "1");
  const lib = t.H.lib.items[0];
  t.H.show("title", { entry: { title: SHOW, lib, name: lib.name, year: lib.year } });
  for (let i = 0; i < 4; i++) await t.flush();
  return t;
}
const cards = (t) => t.H.screens.title.el.querySelectorAll(".ep");
const card = (t, n) => cards(t)[n - 1];
const where = (el) => (el.querySelector(".where") || { textContent: "" }).textContent;
const lookups = (t, ep) => t.requests.filter((r) => /\/releases\//.test(r.path) && /order=true/.test(r.query || "") && r.query.includes("episode=" + ep));
const adds = (t) => t.requests.filter((r) => /from-result$/.test(r.path));
const letGo = (t) => t.requests.filter((r) => /\/torrents\/[0-9a-f]+\/(cancel|keep)$/.test(r.path));

test("#380: OK on an episode that isn't here: its own card says it's getting it at once, with the wait's words and sign", async () => {
  let open;
  const held = new Promise((resolve) => { open = resolve; }); // the sources' answer, as a real lookup takes 1.5-25 s
  const t = await page({ found: async (ep) => { await held; return { complete: true, sources: 1, choices: [], play_now: true, play_order: [rel(ep)] }; } });
  assert.equal(where(card(t, 3)), "Get & play");
  t.H.focus(card(t, 3));
  await t.key("ok");
  const c = card(t, 3);
  assert.ok(c.classList.contains("getting"), "before: the card stayed as it was");
  assert.equal(where(c), "Asking your sources for a copy…", "the wait's first words, on the card itself");
  assert.ok(c.querySelector(".where").querySelector(".wait"), "and its moving sign");
  assert.ok(t.H.nav.current === c, "the focus stays on the card pressed");
  assert.ok(!card(t, 4).classList.contains("getting"));
  open();
  await t.advance(3000); // the download is asked for: the card says the server's words for it, as the note does
  assert.match(where(card(t, 3)), /^Waiting for sources/);
  assert.equal(where(card(t, 3)), t.H.screens.title.el.querySelector(".t-note").querySelector(".said").textContent);
  assert.ok(card(t, 3).querySelector(".wait"), "the sign stays while the words change");
});

test("#380: OK 4 times in 8 s on the episode being fetched: one lookup, one copy, nothing let go or started again", async () => {
  const t = await page();
  t.H.focus(card(t, 3));
  for (let i = 0; i < 4; i++) {
    await t.key("ok");
    await t.advance(2000);
    assert.ok(t.H.nav.current === card(t, 3), "the focus stays on the card pressed");
  }
  assert.equal(lookups(t, 3).length, 1, "before: every press asked the sources again (4)");
  assert.equal(adds(t).length, 1, "before: every press added the copy again (4)");
  assert.equal(letGo(t).length, 0, "before: every press let the copy before it go");
  assert.ok(card(t, 3).classList.contains("getting"), "still getting it");
  assert.ok(t.H.screens.title.gp, "the first press goes on");
});

test("#380: OK on another episode while one is fetched switches to that one, as before", async () => {
  const t = await page();
  t.H.focus(card(t, 3));
  await t.key("ok");
  await t.advance(2000);
  t.H.focus(card(t, 4));
  await t.key("ok");
  assert.ok(card(t, 4).classList.contains("getting"));
  assert.ok(!card(t, 3).classList.contains("getting"));
  assert.equal(where(card(t, 3)), "Get & play");
  await t.advance(2000);
  assert.equal(lookups(t, 4).length, 1);
  assert.deepEqual(letGo(t).map((r) => r.path), [`/api/torrents/${HASH(3)}/cancel`], "E3's copy, which nothing of had come, is cancelled");
});

test("#380: nothing found: the card says why in the wait's words; OK on it again asks again", async () => {
  const t = await page({ found: () => ({ complete: true, sources: 1, choices: [], play_now: false, play_order: [] }) });
  t.H.focus(card(t, 3));
  await t.key("ok");
  await t.advance(2000);
  assert.ok(!t.H.screens.title.gp, "the press ended");
  const c = card(t, 3);
  assert.equal(where(c), "No copy found right now. Try again later.", "before: the card said Get & play again");
  assert.ok(c.querySelector(".where").classList.contains("missed"));
  assert.ok(!c.classList.contains("getting"));
  assert.equal(where(card(t, 4)), "Get & play", "only the episode pressed");
  await t.key("ok");
  assert.equal(lookups(t, 3).length, 2, "a new press (answered at once here, so it has already ended again)");
});

test("#380: Back during the card's wait cancels it; the card says Get & play again", async () => {
  const t = await page();
  t.H.focus(card(t, 3));
  await t.key("ok");
  await t.advance(2000);
  await t.key("back");
  assert.equal(t.screen(), "title");
  assert.ok(!t.H.screens.title.gp);
  assert.equal(where(card(t, 3)), "Get & play");
  assert.deepEqual(letGo(t).map((r) => r.path), [`/api/torrents/${HASH(3)}/cancel`]);
});

// The same silence elsewhere: the Go back card (#110) asks for a file not on this TV's list before the player opens.
test("#380: the Go back card asking for its file shows the wait sign, and OK again asks nothing more", async () => {
  const s = series(11, 3, "Sandbox Show");
  let open;
  const held = new Promise((resolve) => { open = resolve; });
  const row = { media: s.files[2].media, position: 300, duration: 1500, played_at: 1_700_000_000 - 6000,
    display: { title: "Sandbox Show", subtitle: "S1 E3", kind: "series", title_id: "tt0000002" },
    fell_asleep: { media_id: 99, position: 560, ago: 7230, season: 1, episode: 2 } };
  const t = await tv({ library: [s], answers: { "/api/playback": [row], "/api/playback/fell-asleep": {},
    "/api/media/99": async () => { await held; return { id: 99, title: "Sandbox Show S01E02", kind: "video", rel_path: "x.mkv", size: 1 }; } } });
  const back = t.H.screens.home.el.querySelectorAll(".card").filter((c) => c.classList.contains("go-back"))[0];
  t.H.focus(back);
  for (let i = 0; i < 3; i++) { await t.key("ok"); await t.advance(500); }
  assert.equal(t.requests.filter((r) => r.path === "/api/media/99").length, 1, "before: each OK asked again");
  assert.ok(back.querySelector(".sub").querySelector(".wait"), "before: nothing on the card while it was asked");
  open();
  await t.flush();
  assert.equal(t.screen(), "player");
  assert.ok(!back.querySelector(".sub").querySelector(".wait"), "the sign goes with the answer");
});

// The main button turns into Cancel under the focus: a remote's quick double press cancelled the press just made, and
// a third started it again. Cancel ignores OK for TAKE_HOLD_MS after the press, as after "try 1080p" (#1195 r1).
test("#380: a quick second OK on Get & play doesn't cancel it; a later one on Cancel does", async () => {
  const FILM = { id: "tt0000380", title: "Sample Film", kind: "movie", year: "2020" };
  const t = await tv({ answers: { "/api/entertainment/title/movie/tt0000380": FILM,
    "/api/entertainment/releases/movie/tt0000380": { complete: true, sources: 1, choices: [], play_now: true, play_order: [rel(5)] },
    "/api/torrents/from-result": { info_hash: HASH(5), joined: false },
    [`/api/torrents/${HASH(5)}/cancel`]: reply(204, null),
    "/api/entertainment/availability/movie/tt0000380": { local: [], downloads: [] } } });
  t.storage.set("cs-tv:rights:viewer", "1");
  t.H.show("title", { entry: { title: FILM, lib: null, name: FILM.title, year: FILM.year } });
  for (let i = 0; i < 4; i++) await t.flush();
  const main = () => t.H.screens.title.el.querySelector(".btn.primary").textContent;
  assert.match(main(), /Get & play/);
  await t.key("ok");
  assert.equal(main(), "Cancel");
  await t.advance(400);
  await t.key("ok");
  assert.ok(t.H.screens.title.gp, "before: the second OK cancelled the press");
  assert.equal(main(), "Cancel");
  await t.advance(1500);
  await t.key("ok");
  assert.ok(!t.H.screens.title.gp, "Cancel still cancels");
  assert.match(main(), /Get & play/);
  assert.equal(adds(t).length, 1, "one copy added");
});

// r1: the hold is only for the button that turned into Cancel under the focus. OK on an episode's card leaves the focus
// on the card; Up and Left to Cancel, then OK at 900 ms, was ignored and the episode kept downloading. Likewise a
// Cancel the focus left and came back to is a deliberate press. (The fake DOM has no layout: Up from the cards doesn't
// reach the buttons, so the arrival is a focus; the leaving is a real key, as the hold ends on `_off`.)
const nav = (t) => t.H.nav.current;
async function film() {
  const FILM = { id: "tt0000380", title: "Sample Film", kind: "movie", year: "2020" };
  const t = await tv({ answers: { "/api/entertainment/title/movie/tt0000380": FILM,
    "/api/entertainment/releases/movie/tt0000380": { complete: true, sources: 1, choices: [], play_now: true, play_order: [rel(5)] },
    "/api/torrents/from-result": { info_hash: HASH(5), joined: false },
    [`/api/torrents/${HASH(5)}/cancel`]: reply(204, null),
    "/api/entertainment/availability/movie/tt0000380": { local: [], downloads: [] } } });
  t.storage.set("cs-tv:rights:viewer", "1");
  t.H.show("title", { entry: { title: FILM, lib: null, name: FILM.title, year: FILM.year } });
  for (let i = 0; i < 4; i++) await t.flush();
  return t;
}

test("#380 r1: Cancel reached from the episode's card cancels at once", async () => {
  const t = await page();
  t.H.focus(card(t, 3));
  await t.key("ok");
  assert.ok(t.H.screens.title.gp, "the press started");
  assert.ok(nav(t) === card(t, 3), "the focus stayed on the card");
  await t.advance(300);
  t.H.focus(t.H.screens.title.cancelBtn);
  await t.advance(600);
  await t.key("ok");
  assert.ok(!t.H.screens.title.gp, "before: Cancel ignored OK and the episode kept downloading");
  assert.equal(letGo(t).length, 1, "its copy let go");
});

test("#380 r1: a Cancel the focus left and came back to cancels at once", async () => {
  const t = await film();
  await t.key("ok");
  assert.ok(nav(t) === t.H.screens.title.cancelBtn, "Cancel came under the focus");
  await t.advance(300);
  for (const k of ["right", "down", "left", "up"]) { await t.key(k); if (nav(t) !== t.H.screens.title.cancelBtn) break; }
  assert.ok(nav(t) !== t.H.screens.title.cancelBtn, "a key took the focus off Cancel");
  t.H.focus(t.H.screens.title.cancelBtn);
  await t.advance(300);
  await t.key("ok");
  assert.ok(!t.H.screens.title.gp, "before: the hold still ignored it");
});

// r2: a Play pressed while the page loads is kept and acted on when the show's list arrives (R10-1). A Get & play on an
// episode pressed meanwhile made the main button Cancel, and the kept Play pressed it: the copy was cancelled with no
// press. (Reopened from Search, the title's own list draws the cards before the library's list arrives.)
test("#380 r2: a Play kept while the page loaded never presses the Cancel an episode's press put there", async () => {
  const gate = { p: null };
  const t = await page({ gate });
  const lib = t.H.lib.items[0], entry = () => ({ title: Object.assign({}, SHOW, { episodes: catalog }), lib, name: lib.name, year: lib.year });
  t.H.back(); await t.flush();
  let open;
  gate.p = new Promise((resolve) => { open = resolve; });
  t.H.show("title", { entry: entry() });
  for (let i = 0; i < 4; i++) await t.flush();
  const s = t.H.screens.title;
  assert.ok(!s.ready && cards(t).length === 4, "the page is loading, its cards drawn");
  t.H.focus(s.el.querySelector(".btn.primary"));
  await t.key("ok"); // Play, kept
  t.H.focus(card(t, 3));
  await t.key("ok"); // E3's Get & play
  assert.ok(s.gp, "E3's press started");
  await t.advance(400);
  open();
  for (let i = 0; i < 4; i++) await t.flush();
  assert.ok(s.ready, "the list arrived");
  assert.equal(letGo(t).length, 0, "before: the kept Play pressed Cancel and E3's copy was let go");
  assert.ok(s.gp, "E3 still being got");
});

// r2 nit: the Magic Remote's pointer moves the focus without a key (no `_off`): Cancel left for My List and come back
// to, then clicked at 900 ms, was ignored. The hold now ends on any arrival from another button.
test("#380 r2: Cancel the pointer came back to cancels at once", async () => {
  const t = await film();
  await t.key("ok");
  const s = t.H.screens.title, cancel = s.cancelBtn;
  assert.ok(nav(t) === cancel, "Cancel came under the focus");
  const other = Array.from(s.el.querySelectorAll(".f")).filter((x) => x !== cancel)[0];
  assert.ok(other, "another button to point at");
  await t.advance(300);
  t.H.focus(other); // the pointer's mouseover focuses directly (no move, no _off)
  t.H.focus(cancel);
  await t.advance(600);
  await t.key("ok");
  assert.ok(!s.gp, "before: the hold still ignored it");
});
