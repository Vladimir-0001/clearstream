// Bugfinder (12-28, the Another copy team on the Hisense; docs/notes/tv/dialog-keeps-the-remote.md): an
// episode that couldn't play -> "Your copy won't play" -> Get another copy opened the title page with the first-use
// rights dialog over it, but the title page put its own focus (Resume) under the dialog. OK pressed Resume instead of
// "I have the right: Get & play": the bad copy played again, nothing was looked up, and the dialog stayed drawn over
// the player. Every Get & play that starts in the player (Get another copy, "isn't on the server" Get & play, the
// next-episode gap) changes the page and opens the dialog in the same moment. Live since at least dd595eab5.
// Now a dialog keeps the remote: a focus asked for under it only changes where Back returns to (focus), and a page
// change closes it (activateScreen), so no dialog outlives its page into a player.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film, series, reply } = require("./tv_harness.js");

const HASH = "d".repeat(40);
const FRESH = { id: 902, title: "Sandbox Test Film (fresh)", kind: "video", rel_path: "Sandbox Test Film", size: 2e9 };
const REL = { title: "Sandbox.Test.Film.1080p", provider: "local", torrent_url: null, magnet_url: "magnet:?xt=urn:btih:" + HASH,
  availability: { level: "good" }, quality: { resolution: 1080 }, member_label: "Full HD 1080p" };
const CANT = { mode: "unreadable", reason: "x", still_downloading: false, duration: null, audio: [], video: null, convertible: false };
const GET = {
  "/api/entertainment/releases/movie/tt0000001": { complete: true, sources: 1, choices: [], play_order: [REL], play_now: true },
  "/api/torrents/from-result": { info_hash: HASH, joined: false },
  "/api/entertainment/availability/movie/tt0000001": { downloads: [{ hash: HASH, phase: "downloading", label: "Downloading",
    progress: 0.1, dlspeed: 1, stream: { media: FRESH, ready: true, fraction: 0.1, opening: 100 } }], local: [] },
  [`/api/torrents/${HASH}/resume`]: reply(204, null),
  "/api/playback/902": (r) => (r.method === "PUT" ? reply(204, null) : { position: 0, duration: 5400, updated_at: 0 }),
};
const RIGHTS = "Before your first new title";
const modal = (t) => t.document.body.querySelector(".modal");
const heading = (t) => (modal(t) ? modal(t).querySelector("h2").textContent : "");
const cur = (t) => (t.H.nav.current ? t.H.nav.current.textContent : "");
const inModal = (t) => !!(modal(t) && t.H.nav.current && modal(t).contains(t.H.nav.current));
const looked = (t) => t.requests.filter((r) => /\/api\/torrents\/from-result/.test(r.path)).length;
const sessionsFor = (t, id) => t.sessions.filter((r) => r.path.indexOf("/api/media/" + id + "/") === 0).length;
async function settle(t, n = 8) { for (let i = 0; i < n; i++) await t.flush(); }

// The reported path: a copy that won't play, Get another copy, the rights question (never answered on this TV).
async function anotherCopy() {
  const t = await tv({ library: [film()], position: 600, media: [FRESH.id], info: { duration: 5400 },
    answers: { "/api/media/1/playback-info": CANT, ...GET } });
  await t.open(1);
  await t.answer();
  await settle(t, 4);
  assert.equal(heading(t), "Your copy won’t play");
  await t.key("ok"); // Get another copy
  await settle(t);
  return t;
}

test("Get another copy: the rights dialog has the remote, and OK is its Get & play (before: Resume underneath)", async () => {
  const t = await anotherCopy();
  assert.equal(t.screen(), "title");
  assert.equal(heading(t), RIGHTS);
  assert.ok(inModal(t), "the focus is in the dialog (before: on the page's " + cur(t) + ")");
  assert.equal(cur(t), "Cancel", "#325: it opens on the safe choice");
  await t.key("left");
  assert.equal(cur(t), "I have the right: Get & play");
  const before = sessionsFor(t, 1);
  await t.key("ok");
  await settle(t);
  assert.equal(looked(t), 1, "the fresh copy is looked up (before: nothing)");
  assert.equal(sessionsFor(t, 1), before, "the copy that won't play isn't played again");
  assert.notEqual(heading(t), RIGHTS, "the dialog is gone");
  assert.equal(t.storage.get("cs-tv:rights:viewer"), "1", "the answer is kept");
});

test("Get another copy, then Back: the dialog closes, the focus is back on the page, nothing is looked up or played", async () => {
  const t = await anotherCopy();
  const before = sessionsFor(t, 1);
  await t.key("back");
  await settle(t);
  assert.ok(!modal(t), "closed");
  assert.equal(t.screen(), "title");
  assert.ok(t.H.screens.title.el.contains(t.H.nav.current), "the focus is on the title page: " + cur(t));
  assert.equal(looked(t), 0);
  assert.equal(sessionsFor(t, 1), before);
  await t.key("ok"); // now the page's own button, as it says
  await settle(t);
  assert.ok(!modal(t) || heading(t) !== RIGHTS);
});

test("Down and Up inside the rights dialog stay in it; Cancel does what it says", async () => {
  const t = await anotherCopy();
  assert.equal(cur(t), "Cancel");
  await t.key("left");
  await t.key("right");
  assert.equal(cur(t), "Cancel");
  await t.key("down");
  await t.key("up");
  assert.ok(inModal(t), "still in the dialog: " + cur(t));
  await t.key("ok"); // Cancel
  await settle(t);
  assert.ok(!modal(t));
  assert.equal(looked(t), 0);
  assert.equal(t.screen(), "title");
});

test("a file gone from the server: Get & play -> the rights dialog has the remote, OK looks it up", async () => {
  const GONE = () => Object.assign(new Error("File is missing; try re-indexing"), { status: 404 });
  const firstGone = (r, i) => (i === 0 ? GONE() : { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`,
    start: +/start=([\d.]+)/.exec(r.query)[1], timeline: "event" });
  const t = await tv({ library: [film()], position: 600, media: [FRESH.id], session: firstGone, info: { duration: 5400 }, answers: { ...GET } });
  await t.open(1);
  await t.answer();
  await settle(t, 4);
  assert.match(heading(t), /^This isn’t on the server right now/);
  await t.key("ok"); // Get & play
  await settle(t);
  assert.equal(heading(t), RIGHTS);
  assert.ok(inModal(t), "the focus is in the dialog (before: " + cur(t) + ")");
  await t.key("left"); // from Cancel to the accept
  await t.key("ok");
  await settle(t);
  assert.equal(looked(t), 1);
});

function vip() {
  const ep = (e) => ({ season: 2, episodes: [e], media: { id: 20 + e, title: `VIP S02E0${e}`, kind: "video", rel_path: `VIP/Season 02/VIP S02E0${e}.mkv`, size: 1 } });
  return { kind: "series", name: "VIP", title: { id: "tt0000002", title: "VIP" }, files: [ep(1), ep(2), ep(3), ep(7)] };
}
const display = { title: "VIP", subtitle: "S2 · E3", kind: "series", title_id: "tt0000002", season: 2, episode: 3,
  next: { media_id: 27, season: 2, episode: 7, last: 7, title: "VIP", subtitle: "S2 · E7", episode_title: "Seventh" },
  next_status: { season: 2, episode: 4, title: "Fourth", state: "missing", media_id: null, progress: null } };
const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" });

test("the player's next-episode Get & play (a gap): the rights dialog has the remote", async () => {
  const t = await tv({ library: [vip()], info: { duration: 1300, mode: "remux" }, session: vod, answers: { "/api/media/23/display": display } });
  await t.open(23, { startAt: 0 });
  await t.answer();
  await t.manifest();
  await t.plays(1280);
  const get = t.H.screens.player.el.querySelector(".upnext").querySelectorAll(".btn").find((b) => /Get & play/.test(b.textContent));
  assert.ok(get, "Up next's Get & play");
  t.H.nav.current = get; // as the remote's press lands on it
  await t.key("ok");
  await settle(t);
  assert.equal(t.screen(), "title");
  assert.equal(heading(t), RIGHTS);
  assert.ok(inModal(t), "the focus is in the dialog (before: " + cur(t) + ")");
  assert.equal(cur(t), "Cancel");
});

test("guard: a first Get & play pressed on a title page already shown asks with the focus in the dialog (as before)", async () => {
  const t = await tv({ library: [], answers: { ...GET } });
  const title = { id: "tt0000001", title: "Sandbox Test Film", kind: "movie", year: 2001 };
  t.H.show("title", { entry: { title, lib: null, name: title.title } });
  await settle(t);
  await t.key("ok");
  await settle(t);
  assert.equal(heading(t), RIGHTS);
  assert.ok(inModal(t));
  await t.key("left"); // from Cancel to the accept
  await t.key("ok");
  await settle(t);
  assert.equal(looked(t), 1);
});

test("any dialog: a page asking for the focus under it changes only where Back returns to", async () => {
  const t = await tv({ library: [film()] });
  const lib = t.H.lib.items[0];
  t.H.show("title", { entry: { title: lib.title, lib, name: lib.name, year: lib.year } });
  await settle(t);
  t.H.openModal("A question", "", [{ label: "Yes", primary: true, run: () => {} }, { label: "No", run: () => {} }]);
  assert.equal(cur(t), "Yes");
  const under = t.H.screens.title.el.querySelector(".t-actions").querySelector(".f");
  t.H.focus(under); // a late answer redrawing the page under the dialog
  assert.equal(cur(t), "Yes", "the dialog keeps the remote (before: the page's button took it)");
  assert.ok(inModal(t));
  await t.key("back");
  assert.ok(!modal(t));
  assert.ok(t.H.nav.current === under, "Back returns to what the page asked for");
});

test("any dialog: a page change closes it, so none is drawn over the player", async () => {
  const t = await tv({ library: [film()] });
  const lib = t.H.lib.items[0];
  t.H.show("title", { entry: { title: lib.title, lib, name: lib.name, year: lib.year } });
  await settle(t);
  t.H.openModal("A question", "", [{ label: "Yes", primary: true, run: () => {} }]);
  assert.ok(modal(t));
  await t.open(1); // the player opens (the TV's home row, a timer: anything but the dialog's own button)
  assert.equal(t.screen(), "player");
  assert.ok(!modal(t), "no dialog over the player (before: it stayed drawn, with the keys)");
  assert.ok(!t.H.nav.current || t.H.screens.player.el.contains(t.H.nav.current), "the keys are the player's");
});

test("any dialog: one opened by the new page as it shows stays (a page change only closes the old page's)", async () => {
  const t = await anotherCopy(); // the rights dialog is opened by Get another copy right after the title page shows
  assert.equal(heading(t), RIGHTS);
});

test("any dialog: a page redrawn empty under it leaves the dialog's button lit, and Back returns to the page's place", async () => {
  const t = await tv({ library: [film()] });
  const lib = t.H.lib.items[0];
  t.H.show("title", { entry: { title: lib.title, lib, name: lib.name, year: lib.year } });
  await settle(t);
  const before = t.H.nav.current;
  t.H.openModal("A question", "", [{ label: "Yes", primary: true, run: () => {} }, { label: "No", run: () => {} }]);
  const yes = t.H.nav.current;
  t.H.focus(null); // a redraw with nothing to focus under the dialog
  assert.ok(t.H.nav.current === yes, "the dialog keeps the remote (before: focus(null) cleared it)");
  assert.ok(yes.classList.contains("is-focus"), "its button stays lit");
  await t.key("back");
  assert.ok(!modal(t));
  assert.ok(t.H.nav.current === before, "Back returns to the page's own place, not nothing");
});

test("any dialog: a page change saves the page's own place for Back, not the dialog's button", async () => {
  const t = await tv({ library: [film()] });
  const lib = t.H.lib.items[0];
  t.H.show("title", { entry: { title: lib.title, lib, name: lib.name, year: lib.year } });
  await settle(t);
  const second = t.H.screens.title.el.querySelectorAll(".f")[1];
  assert.equal(second.textContent, "My List");
  t.H.focus(second);
  t.H.openModal("A question", "", [{ label: "Yes", primary: true, run: () => {} }]);
  t.H.show("search", {}); // another page, with the dialog open
  await settle(t);
  assert.ok(!modal(t));
  await t.key("back");
  await settle(t);
  assert.equal(t.screen(), "title");
  assert.equal(cur(t), "My List", "Back lands on the button the page had (the page redraws it; before: Play, its first)");
});
