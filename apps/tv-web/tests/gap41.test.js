// Day 41, episodes team (apps/tv-web/README.md "Day 41: a missing next episode").
// The user team (beta, VIP): S2 E4-E6 are not in the library, S2 E7 is. S2 E3 played to its end on the TV and S2 E7
// started on its own, with no word: the TV took /display's `next` (the next finished file on the NAS, which skips gaps)
// and its own library guess, and never read `next_status` (the real next episode: S2 E4, missing). The end now offers
// S2 E4 (its Get & play), and skipping ahead to S2 E7 is a button the viewer presses, never a countdown.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, series } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" });
const nextBtn = (t) => t.H.screens.player.el.querySelector(".osd-buttons").children.find((b) => /Next episode|S2 E4/.test(b.textContent));

function vip() {
  const ep = (e) => ({ season: 2, episodes: [e], media: { id: 20 + e, title: `VIP S02E0${e}`, kind: "video", rel_path: `VIP/Season 02/VIP S02E0${e}.mkv`, size: 1 } });
  return { kind: "series", name: "VIP", title: { id: "tt0000002", title: "VIP" }, files: [ep(1), ep(2), ep(3), ep(7)] };
}
const E7 = { media_id: 27, season: 2, episode: 7, last: 7, title: "VIP", subtitle: "S2 · E7 · Seventh", episode_title: "Seventh" };
const display = (status) => ({ title: "VIP", subtitle: "S2 · E3", kind: "series", title_id: "tt0000002", season: 2, episode: 3,
  next: E7, next_status: { season: 2, episode: 4, title: "Fourth Witch", state: "missing", media_id: null, progress: null, ...status } });
const opened = (t) => t.sessions.map((r) => (r.path.match(/\/api\/media\/(\d+)\//) || [])[1]);
const looked = (t) => t.asked(/\/releases\//).filter((r) => /order=true/.test(r.query));

async function atEnd(answers = {}, opts = {}) {
  const t = await tv({ library: [vip()], info: { duration: 1300, mode: "remux" }, session: vod,
    answers: { "/api/media/23/display": display(), ...answers }, ...opts });
  return t;
}

test("the library's own guess never offers S2 E7 for S2 E3 (E4 is not in the library)", async () => {
  const t = await atEnd({ "/api/media/23/display": () => new Promise(() => {}) }); // /display not answered yet
  await t.open(23, { startAt: 0 });
  await t.answer();
  await t.manifest();
  await t.plays(1280);
  assert.doesNotMatch(t.upnext(), /E7|Seventh/, "Up next does not offer the episode after the gap");
  t.video().ended = true;
  t.video().emit("ended");
  await t.flush();
  assert.deepEqual(opened(t), ["23"], "the end plays nothing after the gap");
});

test("S2 E4 missing: Up next names S2 E4 with its Get & play, the countdown never jumps to S2 E7, nor does the end", async () => {
  const t = await atEnd();
  await t.open(23, { startAt: 0 });
  await t.answer();
  await t.manifest();
  await t.plays(1280);
  const card = t.upnext();
  assert.match(card, /S2 E4/, "Up next names the real next episode");
  assert.match(card, /Fourth Witch/);
  assert.match(card, /isn.t in your library/);
  assert.match(card, /Get & play/);
  assert.match(card, /Skip to S2 E7/, "skipping ahead is a visible choice");
  await t.advance(15000);
  assert.deepEqual(opened(t), ["23"], "no countdown plays S2 E7 (or anything: no rights answer on this TV)");
  t.video().ended = true;
  t.video().emit("ended");
  await t.flush();
  assert.deepEqual(opened(t), ["23"], "the end does not start S2 E7");
  assert.equal(t.screen(), "player", "the end card stays, with the choice");
  assert.match(t.H.screens.player.el.textContent, /S2 E4/);
});

test("Skip to S2 E7 is pressed, then it plays", async () => {
  const t = await atEnd();
  await t.open(23, { startAt: 0 });
  await t.answer();
  await t.manifest();
  await t.plays(1280);
  const skip = t.H.screens.player.el.querySelector(".upnext").querySelectorAll(".btn").find((b) => /Skip to S2 E7/.test(b.textContent));
  assert.ok(skip, "the Skip button");
  skip._activate();
  await t.flush();
  await t.answer();
  assert.deepEqual(opened(t), ["23", "27"], "the pressed Skip plays S2 E7");
});

test("Get & play S2 E4 from the end card: the show's page asks for S2 E4's releases", async () => {
  const t = await atEnd();
  t.storage.set("cs-tv:rights:viewer", "1");
  await t.open(23, { startAt: 0 });
  await t.answer();
  await t.manifest();
  await t.plays(1280);
  // Round 2 (review): the end card's own button, not Up next's. Watch credits, then the end: the card with the choice.
  const credits = t.H.screens.player.el.querySelector(".upnext").querySelectorAll(".btn").find((b) => /Watch credits/.test(b.textContent));
  credits._activate();
  await t.flush();
  Object.assign(t.video(), { currentTime: 1300, ended: true });
  t.video().emit("ended");
  await t.flush();
  assert.equal(looked(t).length, 0, "the end didn't start a Get & play by itself after Watch credits");
  const card = t.H.screens.player.el.querySelector(".end-card");
  assert.ok(!card.classList.contains("hidden"), "the end card");
  const get = card.querySelectorAll(".btn").find((b) => /Get & play S2 E4/.test(b.textContent));
  assert.ok(get, "the end card's Get & play button");
  get._activate();
  await t.flush();
  const look = looked(t).filter((r) => /\/releases\/series\/tt0000002/.test(r.path));
  assert.ok(look.length >= 1, "S2 E4's releases are asked for");
  assert.match(look[look.length - 1].query, /season=2&episode=4/);
  assert.equal(t.screen(), "title", "the show's page, with the Get & play's progress");
  assert.deepEqual(opened(t), ["23"], "S2 E7 never played");
});

test("the Next button and key with a gap show the choice, not S2 E7", async () => {
  const t = await atEnd();
  await t.open(23, { startAt: 0 });
  await t.answer();
  await t.manifest();
  await t.plays(300);
  await t.key("next");
  assert.deepEqual(opened(t), ["23"], "Next does not jump the gap");
  assert.match(t.upnext(), /S2 E4/, "it shows the choice instead");
});

test("S2 E4 downloaded since (ready, with its id): Up next plays S2 E4, not S2 E7", async () => {
  const t = await atEnd({ "/api/media/23/display": display({ state: "ready", media_id: 24 }) }, { media: [24] });
  await t.open(23, { startAt: 0 });
  await t.answer();
  await t.manifest();
  await t.plays(1280);
  assert.match(t.upnext(), /S2 E4/);
  t.video().ended = true;
  t.video().emit("ended");
  await t.flush();
  await t.answer();
  assert.deepEqual(opened(t), ["23", "24"], "the end plays S2 E4");
});

test("core: nextOrGap reads next_status; nextInOrder never jumps a gap", () => {
  const byMedia = null;
  const g = CS.nextOrGap(display(), 23, byMedia);
  assert.equal(g.next, null);
  assert.equal(g.gap.season, 2);
  assert.equal(g.gap.episode, 4);
  assert.equal(g.gap.state, "missing");
  assert.equal(g.gap.fetch, true);
  assert.equal(g.gap.skip.file.media.id, 27);
  const ready = CS.nextOrGap(display({ state: "ready", media_id: 27, episode: 7, season: 2, title: "Seventh" }), 23, byMedia);
  assert.equal(ready.next.file.media.id, 27, "ready and matching: the server's next");
  assert.equal(ready.gap, null);
  const old = CS.nextOrGap({ title: "VIP", next: E7 }, 23, byMedia);
  assert.equal(old.next.file.media.id, 27, "an older server without next_status: as before");
  const files = vip().files;
  assert.equal(CS.nextInOrder(files, 23), null, "E3 → E7 is not next in order");
  assert.equal(CS.nextInOrder(files, 22).file.media.id, 23);
  assert.match(CS.gapWords(g.gap), /S2 E4 isn.t in your library yet/);
  assert.match(CS.gapWords({ season: 2, episode: 4, state: "downloading", progress: 0.42 }), /42 %/);
});

test("after two episodes: a ready episode waits at the credits and the end until OK", async () => {
  const t = await atEnd({ "/api/media/23/display": display({ state: "ready", media_id: 24 }) }, { media: [24] });
  await t.open(23, { startAt: 0, unattended: 1 });
  await t.answer();
  await t.manifest();
  await t.plays(1280);
  assert.match(t.upnext(), /Still watching\?/);
  await t.advance(11000);
  Object.assign(t.video(), { currentTime: 1300, ended: true });
  t.video().emit("ended");
  await t.flush();
  assert.deepEqual(opened(t), ["23"]);
  assert.match(t.H.screens.player.el.querySelector(".end-card").textContent, /Still watching\?/);
  assert.match(t.focused().text, /Next episode/);
  await t.tap("ok");
  await t.answer();
  assert.deepEqual(opened(t), ["23", "24"]);
});

test("after two episodes: no automatic Get & play, even with rights remembered", async () => {
  const t = await atEnd();
  await t.open(23, { startAt: 0, unattended: 1 });
  await t.answer();
  await t.manifest();
  t.storage.set("cs-tv:rights:viewer", "1");
  await t.plays(1280);
  await t.advance(11000);
  assert.match(t.upnext(), /Still watching\?/);
  Object.assign(t.video(), { currentTime: 1300, ended: true });
  t.video().emit("ended");
  await t.flush();
  assert.equal(looked(t).length, 0);
  assert.deepEqual(opened(t), ["23"]);
});

async function finishEpisode(t) {
  await t.answer();
  await t.manifest();
  await t.plays(1280);
  await t.advance(11000);
}

test("two full episodes even if the first lasts over an hour, then OK starts another pair", async () => {
  const t = await tv({ library: [series(11, 5)], info: { duration: 1300, mode: "remux" }, session: vod });
  await t.open(11, { startAt: 0 });
  t.ctx.Date.now = () => t.now() + 3700000;
  await finishEpisode(t);
  assert.deepEqual(opened(t), ["11", "12"]);
  await finishEpisode(t);
  assert.match(t.upnext(), /Still watching\?/);
  assert.deepEqual(opened(t), ["11", "12"]);
  await t.tap("ok");
  await finishEpisode(t);
  await finishEpisode(t);
  assert.deepEqual(opened(t), ["11", "12", "13", "14"]);
  assert.match(t.upnext(), /Still watching\?/);
});

test("a resumed episode or one with a remote press leaves two full episodes to play", async () => {
  for (const resume of [true, false]) {
    const t = await tv({ library: [series(11, 4)], info: { duration: 1300, mode: "remux" }, session: vod });
    await t.open(11, { startAt: resume ? 600 : 0 });
    await t.answer();
    await t.manifest();
    await t.plays(700);
    if (!resume) await t.tap("down");
    await t.plays(1280);
    await t.advance(11000);
    await finishEpisode(t);
    await finishEpisode(t);
    assert.deepEqual(opened(t), ["11", "12", "13"]);
    assert.match(t.upnext(), /Still watching\?/);
  }
});

test("a direct end without a credits tick still stops before the third episode", async () => {
  const t = await tv({ library: [series(11, 3)], info: { duration: 1300, mode: "remux" }, session: vod });
  await t.open(11, { startAt: 0 });
  for (let i = 0; i < 2; i++) {
    await t.answer();
    await t.manifest();
    await t.plays(500);
    Object.assign(t.video(), { currentTime: 1300, ended: true });
    t.video().emit("ended");
    await t.flush();
  }
  assert.deepEqual(opened(t), ["11", "12"]);
  assert.match(t.H.screens.player.el.querySelector(".end-card").textContent, /Still watching\?/);
});
