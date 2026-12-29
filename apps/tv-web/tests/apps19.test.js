// Day 19, apps team (clearstream-nas/docs/PLAY-NOW.md "Day 19: apps"). Item 2: a Home redraw keeps the Hidden tile,
// its Undo and its focus. Item 3: Up next and the end's save at the server's credits (GET /api/media/ID/credits), with
// day 18's last 25 s when the server has none.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, reply, series } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const SHOW = { id: "tt8100001", title: "Mr Halfway", kind: "series", year: "2018", backdrop: "b.jpg", episodes: [] };
const n2 = (x) => String(x).padStart(2, "0");
const media = (id, season, episode) => ({ id, title: "Mr Halfway S" + n2(season) + "E" + n2(episode), kind: "video", size: 1,
  mtime: 1, rel_path: "Mr Halfway (2018)/Season " + n2(season) + "/Mr Halfway S" + n2(season) + "E" + n2(episode) + ".mkv" });
const file = (id, season, episode, position) => ({ season, episodes: [episode], position: position || 0, duration: 1500, played_at: 0,
  hidden: false, media: media(id, season, episode) });
const library = () => [{ kind: "series", name: "Mr Halfway", year: "2018", title: SHOW, files: [file(23, 2, 3, 1500), file(15, 1, 5, 400)] }];
const point = (id, playedAt, extra) => Object.assign({ media: media(id, 1, id), position: 300, duration: 1500, played_at: playedAt,
  display: { title: "Film " + id, kind: "movie" } }, extra);
const larkspur = () => point(31, 2000, { media: Object.assign(media(31, 2, 2), { title: "Larkspur S02E02" }), display: { title: "Larkspur", kind: "series", title_id: "tt8100002", subtitle: "S2 E2" } });

const home = (t) => t.H.screens.home.el;
const cards = (t) => {
  const row = home(t).querySelectorAll("section.row").filter((r) => r.getAttribute("data-row") === "continue")[0];
  return row ? row.querySelectorAll(".card") : [];
};
const labels = (t) => cards(t).map((c) => c.getAttribute("aria-label"));
const deletes = (t) => t.requests.filter((r) => r.method !== "GET" && /^\/api\/playback\/\d+(\/restore)?$/.test(r.path)).map((r) => r.method + " " + r.path);
const plays = (t, id) => t.requests.filter((r) => r.path === "/api/media/" + id + "/playback-info").length;
const HIDDEN_LARKSPUR = "Hidden Larkspur from Continue watching. OK: Undo";
const FILM7 = "Continue Film 7";

async function homeWith() {
  const state = { points: [larkspur(), point(7, 900), point(8, 800)] };
  const t = await tv({ library: library(), answers: { "/api/playback": () => state.points, "/api/playback/next-up": [],
    "/api/playback/31/restore": reply(204, null) } });
  t.state = state;
  return t;
}
// Info on the focused Larkspur card, then Hide (the menu's second item); the server then lists the rest.
async function hideLarkspur(t) {
  assert.equal(t.H.nav.current.getAttribute("aria-label"), "Continue Larkspur");
  await t.key("info");
  await t.key("right");
  await t.key("ok");
  t.state.points = [point(7, 900), point(8, 800)];
  assert.deepEqual(labels(t), [HIDDEN_LARKSPUR, FILM7, "Continue Film 8"]);
  assert.equal(t.H.nav.current.getAttribute("aria-label"), HIDDEN_LARKSPUR);
}
const redraw = async (t) => { t.H.screens.home.load(false); await t.flush(); }; // a Home refresh (back to Home, the 60 s one)

// ----- item 2

test("item 2: a Home refresh after a Hide keeps the Hidden tile in its place, with the focus (before: dropped, focus moved)", async () => {
  const t = await homeWith();
  await hideLarkspur(t);
  await t.advance(1000);
  await redraw(t);
  assert.deepEqual(labels(t), [HIDDEN_LARKSPUR, FILM7, "Continue Film 8"], "before: the tile went and Film 7 led the row");
  assert.equal(t.H.nav.current.getAttribute("aria-label"), HIDDEN_LARKSPUR, "the focus stays on Undo");
  await t.key("ok"); // Undo, from the redrawn tile
  assert.deepEqual(deletes(t), ["DELETE /api/playback/31", "POST /api/playback/31/restore"]);
  assert.deepEqual(labels(t), ["Continue Larkspur", FILM7, "Continue Film 8"]);
  assert.equal(t.H.nav.current.getAttribute("aria-label"), "Continue Larkspur", "the restored card has the focus");
});

test("item 2: the redrawn tile stays until a press leaves it, then folds, the focus on its neighbour (#300 r2: no 6 s timer)", async () => {
  const t = await homeWith();
  await hideLarkspur(t);
  await t.advance(3000);
  await redraw(t);
  const s = t.H.screens.home;
  s.render(s.resumeRows, s.watchlist, { for_you: [], explore: [] }); // recommendations arriving: a second redraw
  assert.deepEqual(labels(t), [HIDDEN_LARKSPUR, FILM7, "Continue Film 8"]);
  await t.advance(3100); // 6.1 s after the Hide, whatever the redraws: still there (#300 r2)
  assert.deepEqual(labels(t), [HIDDEN_LARKSPUR, FILM7, "Continue Film 8"]);
  assert.equal(t.H.nav.current.getAttribute("aria-label"), HIDDEN_LARKSPUR);
  await t.key("right");
  await t.advance(300);
  assert.deepEqual(labels(t), [FILM7, "Continue Film 8"]);
  assert.equal(t.H.nav.current.getAttribute("aria-label"), FILM7);
  await t.advance(10000);
  await redraw(t);
  assert.deepEqual(labels(t), [FILM7, "Continue Film 8"], "a folded tile never comes back");
});

test("item 2: a refresh asked before the Hide (still listing Larkspur) shows the tile, not the card", async () => {
  const t = await homeWith();
  await hideLarkspur(t);
  t.state.points = [larkspur(), point(7, 900), point(8, 800)]; // an answer from before the DELETE
  await redraw(t);
  assert.deepEqual(labels(t), [HIDDEN_LARKSPUR, FILM7, "Continue Film 8"]);
});

test("item 2 guard: with the focus elsewhere, a redraw keeps the tile and leaves the focus where it is", async () => {
  const t = await homeWith();
  await hideLarkspur(t);
  t.H.nav.current = cards(t)[1]; // the remote moved on to Film 7 (the harness has no layout for arrows on Home)
  assert.equal(t.H.nav.current.getAttribute("aria-label"), FILM7);
  await redraw(t);
  assert.deepEqual(labels(t), [HIDDEN_LARKSPUR, FILM7, "Continue Film 8"]);
  assert.equal(t.H.nav.current.getAttribute("aria-label"), FILM7);
  await t.tap("ok"); // Continue watching still plays at once (the family's path)
  assert.equal(t.screen(), "player");
  assert.equal(plays(t, 7), 1);
});

// ----- item 3

const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" });
// Episode 11 of a 3-episode season (12 is next), 1300 s long; the server's credits answer for it.
async function episode(credits) {
  const answers = credits === undefined ? {} : { "/api/media/11/credits": credits };
  const t = await tv({ library: [series(11, 3)], info: { duration: 1300, mode: "remux" }, session: vod, answers });
  await t.open(11, { startAt: 0 });
  await t.answer();
  await t.manifest();
  return t;
}
const creditAsks = (t) => t.asked(/\/api\/media\/11\/credits$/).length;
async function closeAt(t, at) {
  await t.advance(1100); // the checkpoint's 1 s
  await t.plays(at);
  await t.key("back");
  await t.advance(100);
  if (t.screen() === "player") { await t.key("back"); await t.advance(100); } // the first Back put the Up next card away
  return t.saves().filter((r) => r.path === "/api/playback/11").pop().body;
}

test("item 3: Up next comes at the server's credits, and a close there saves the end (before: 25 s before the end only)", async () => {
  const t = await episode({ start: 1180, duration: 1300 });
  await t.plays(600);
  assert.equal(creditAsks(t), 0, "not asked mid-episode (the NAS samples the file's end on the first ask)");
  await t.plays(1100); // 200 s left: asked now
  assert.equal(creditAsks(t), 1);
  assert.equal(t.upnext(), "", "before the credits: no card");
  await t.plays(1190);
  assert.match(t.upnext(), /Up next/, "before day 19: no card at 110 s left");
  const body = await closeAt(t, 1195);
  assert.deepEqual([body.position, body.duration], [1300, 1300], "watched: the show's Play moves on");
  assert.equal(creditAsks(t), 1, "asked once");
});

test("item 3 guards: no credits, an older server, or implausible credits: no card over the story, the real end moves on; mid-episode saves as watched", async () => {
  for (const [credits, why] of [[{ start: null, duration: 1300 }, "none found"], [reply(404, { detail: "Not Found" }), "no route (404)"],
    [{ start: 1000, duration: 1300 }, "300 s left is under the 85 % floor"], [{ start: 1295, duration: 1300 }, "5 s left"]]) {
    const t = await episode(credits);
    await t.plays(1100);
    await t.plays(1200);
    assert.equal(t.upnext(), "", why + ": no card at 100 s left");
    assert.equal((await closeAt(t, 1200)).position, 1200, why);
  }
  const t = await episode({ start: 1180, duration: 1300 });
  assert.equal((await closeAt(t, 600)).position, 600, "the hand-off point mid-episode is the point watched");
  // 12-23 (docs/EPISODES.md): without credits found the card never covers the story (before: day 18's last 25 s,
  // over the last minute of a show whose credits run over colour); the episode's real end moves on.
  const late = await episode({ start: null });
  await late.plays(1290);
  assert.equal(late.upnext(), "", "no card 10 s before the end without credits found");
  late.video().ended = true;
  late.video().emit("ended");
  await late.flush();
  assert.equal(late.sessions.length, 2, "the real end plays the next episode");
});

// Day 51 (owner P0, clearstream-nas/docs/CREDITS.md "A scene after the credits"): credits that do not run to the end
// come as {start: null, credits}: no card or countdown over the scene, the real end moves on, and a close past the
// credits' start still saves the episode as watched.
test("day 51: a scene after the credits gets no card, the real end moves on, a close in the scene counts as watched", async () => {
  const answer = { start: null, credits: 1180, duration: 1300, guess: 1180 };
  const t = await episode(answer);
  await t.plays(1100);
  assert.equal(creditAsks(t), 1);
  await t.plays(1250);
  assert.equal(t.upnext(), "", "no card over the scene");
  assert.deepEqual((await closeAt(t, 1250)).position, 1300, "watched: past the credits' start");
  assert.equal(creditAsks(t), 1, "a guess is an answer: asked once");
  const end = await episode(answer);
  await end.plays(1290);
  assert.equal(end.upnext(), "", "no card 10 s before the end either");
  end.video().ended = true;
  end.video().emit("ended");
  await end.flush();
  assert.equal(end.sessions.length, 2, "the real end plays the next episode");
});

// #846 round 2 (docs/EPISODES.md "12-23: no card over the story"): with no credits found the end moves on only at
// "ended". An encoder session with no ENDLIST (or a duration past the stream) sends none: the TV sat on the last frame
// with the spinner. A picture stalled in the last max(10 s, 2 %) for 2.5 s at the same spot is the end now.
async function stallAt(t, at) {
  await t.plays(at);
  Object.assign(t.video(), { readyState: 2 }); // nothing more to play: "waiting", no "ended"
  t.video().emit("waiting");
  await t.flush();
}
test("#846 r2: no credits, the picture stalls 3 s before the end and no 'ended' follows: the next episode plays", async () => {
  const t = await episode({ start: null });
  await stallAt(t, 1297);
  await t.advance(2000);
  assert.equal(t.sessions.length, 1, "not before 2.5 s");
  await t.advance(1000);
  assert.equal(t.sessions.length, 2, "before: the last frame and the spinner, for good");
});

test("#846 r2: a late rebuffer that recovers plays the story to its end, which moves on once", async () => {
  const t = await episode({ start: null });
  await stallAt(t, 1292);
  await t.advance(1500);
  await t.plays(1293); // the fragment landed: the picture moves again
  await t.advance(3000);
  assert.equal(t.sessions.length, 1, "a rebuffer that recovers is no end");
  await t.plays(1299);
  t.video().ended = true;
  t.video().emit("ended");
  await t.flush();
  assert.equal(t.sessions.length, 2, "the real end moves on");
});

test("#846 r2: a pause or a seek during the stall is no end", async () => {
  const paused = await episode({ start: null });
  await stallAt(paused, 1297);
  paused.video().paused = true;
  paused.video().emit("pause");
  await paused.advance(5000);
  assert.equal(paused.sessions.length, 1, "paused");
  const sought = await episode({ start: null });
  await stallAt(sought, 1297);
  sought.video().seeking = true;
  sought.video().emit("seeking");
  await sought.advance(5000);
  assert.equal(sought.sessions.length, 1, "seeking");
});

test("#846 r2: the stall's end and a late 'ended' are one end (the card was put away to watch the credits)", async () => {
  const t = await episode({ start: 1180, duration: 1300 });
  await t.plays(1100);
  await t.plays(1190);
  assert.match(t.upnext(), /Up next/);
  await t.key("back"); // put the card away: watch the credits
  await t.advance(100);
  assert.equal(t.upnext(), "");
  await stallAt(t, 1297);
  await t.advance(2000);
  const before = t.saves().filter((r) => r.body.position === 1300).length;
  await t.advance(1000);
  assert.equal(t.sessions.length, 1, "the card was put away: no move on");
  assert.equal(t.saves().filter((r) => r.body.position === 1300).length, before + 1, "the stall is the end: watched (the credits' end)");
  const saved = t.saves().length;
  t.video().ended = true;
  t.video().emit("ended");
  await t.flush();
  assert.equal(t.saves().length, saved, "the late 'ended' isn't a second end (no second save)");
});

// #846 round 3 (desk): 2.5 s held anywhere in the tail (up to a minute of a 50-minute episode) cut a 3 s rebuffer at an
// encoder's live edge short. Earlier than the last 10 s the picture must stay still 15 s.
async function lasting(duration, credits) {
  const answers = credits === undefined ? {} : { "/api/media/11/credits": credits };
  const t = await tv({ library: [series(11, 3)], info: { duration, mode: "remux" }, session: vod, answers });
  await t.open(11, { startAt: 0 });
  await t.answer();
  await t.manifest();
  return t;
}
for (const [duration, at, credits, label] of [[1300, 1280, { start: null }, "d-20, no credits"],
  [3000, 2945, { start: null }, "d-55, no credits"], [3000, 2945, undefined, "d-55, the credits ask unanswered"]]) {
  test(`#846 r3: a 3 s rebuffer early in the tail (${label}) is no end; the story plays on`, async () => {
    const t = await lasting(duration, credits);
    await stallAt(t, at);
    await t.advance(3000);
    assert.equal(t.sessions.length, 1, "r2: moved on after 2.5 s and cut the rest of the episode");
    await t.plays(at + 1); // the segment landed
    await t.advance(20000);
    assert.equal(t.sessions.length, 1, "it recovered: no end");
  });
}

test("#846 r3: a picture still stuck 15 s at d-20, with no 'ended', moves on once", async () => {
  const t = await episode({ start: null });
  await stallAt(t, 1280);
  for (let i = 0; i < 5; i++) { t.video().emit("waiting"); await t.advance(2000); } // repeats keep the first clock
  await t.advance(4000);
  assert.equal(t.sessions.length, 1, "not before 15 s");
  await t.advance(1000);
  assert.equal(t.sessions.length, 2, "a dead stream early in the tail still ends");
  t.video().ended = true;
  t.video().emit("ended");
  await t.flush();
  assert.equal(t.sessions.length, 2, "never twice");
});

test("#846 r2: no credits asked while the duration is still unknown", async () => {
  const t = await tv({ library: [series(11, 3)], info: { duration: 0, mode: "remux" }, session: vod, answers: { "/api/media/11/credits": { start: 1180 } } });
  await t.open(11, { startAt: 0 });
  await t.answer();
  await t.manifest();
  t.video().duration = NaN;
  await t.plays(5);
  assert.equal(creditAsks(t), 0, "before: asked on the first timeupdate (0 - 5 < 300)");
});

test("item 3: the rules (CS.upNextDue, CS.watchPoint) with and without credits", () => {
  assert.deepEqual([CS.upNextDue(1179, 1300, 1180), CS.upNextDue(1180, 1300, 1180), CS.upNextDue(1280, 1300, null)], [false, true, true]);
  assert.equal(CS.watchPoint(1190, 1300, true, 1180), 1300);
  assert.equal(CS.watchPoint(1190, 1300, false, 1180), 1190, "no next episode: as watched");
  assert.equal(CS.watchPoint(1190, 1300, true, null), 1190, "no credits: day 18's 25 s");
  assert.equal(CS.creditsUsable(100, 90), false, "a 100 s episode never uses credits (the web's 120 s)");
});

// #103 (no Up next card on a show without credits marks, docs/EPISODES.md "#103: the last 10 s"): with no credits
// found the card comes for the last 10 s only, its ring filled by the video's own time to the real end (a pause or a
// stall cuts nothing, no wall-clock countdown), Keep watching holds the end, and a scene after the credits gets none.
const tailFill = (t) => {
  const fill = t.H.screens.player.el.querySelector(".upnext").querySelector(".fill");
  return fill ? parseFloat(fill.style.width) : NaN;
};
const upButton = (t, re) => t.H.screens.player.el.querySelector(".upnext").querySelectorAll(".btn").find((b) => re.test(b.textContent));
test("#103: no credits found: Up next only in the last 10 s, filled by the video's time; the real end moves on, never before", async () => {
  for (const [answer, why] of [[{ start: null, duration: 1300, guess: 1222 }, "none found"],
    [{ start: 1000, duration: 1300 }, "implausible credits"]]) {
    const t = await episode(answer);
    await t.plays(1100);
    await t.plays(1289);
    assert.equal(t.upnext(), "", why + ": no card 11 s before the end (the owner's 'too early')");
    await t.plays(1291);
    assert.match(t.upnext(), /Up next/, why + ": the card in the last 10 s");
    assert.ok(upButton(t, /Keep watching/), why + ": Keep watching, not Watch credits");
    assert.ok(Math.abs(tailFill(t) - 10) < 0.01, why + ": the ring at 1 s of 10, got " + tailFill(t));
    await t.advance(15000, { answer: false });
    assert.equal(t.sessions.length, 1, why + ": no wall-clock countdown: 15 s on the same frame moves nothing");
    await t.plays(1295);
    assert.ok(Math.abs(tailFill(t) - 50) < 0.01, why + ": the ring follows the video, got " + tailFill(t));
    assert.equal(t.sessions.length, 1, why + ": still this episode before the end");
    Object.assign(t.video(), { currentTime: 1300, ended: true });
    t.video().emit("ended");
    await t.flush();
    assert.equal(t.sessions.length, 2, why + ": the real end plays the next episode");
  }
});

// The desk's #103 review: the tail card took the focus, so an OK in the last 10 s (meant to pause or bring up the
// controls) started the next episode at once. The tail is still the story: the card shows but never takes the focus.
test("#103: OK in the last 10 s pauses as ever, never starts the next episode; the real end still moves on", async () => {
  const t = await episode({ start: null, duration: 1300, guess: 1222 });
  await t.plays(1292);
  assert.match(t.upnext(), /Up next/, "the card in the last 10 s");
  const card = t.H.screens.player.el.querySelector(".upnext");
  assert.ok(!card.contains(t.H.nav.current), "the card doesn't take the focus (before: Play now held it)");
  await t.key("ok");
  assert.equal(t.sessions.length, 1, "OK never starts the next episode (before: it did, at once)");
  assert.equal(t.video().paused, true, "OK pauses, as anywhere else in the episode");
  await t.key("ok");
  assert.equal(t.video().paused, false, "and OK plays on");
  assert.equal(t.sessions.length, 1, "still this episode");
  Object.assign(t.video(), { currentTime: 1300, ended: true });
  t.video().emit("ended");
  await t.flush();
  assert.equal(t.sessions.length, 2, "the real end still plays the next episode");
});

test("#103: Keep watching holds the end; a scene after the credits and an unanswered ask get no card", async () => {
  const t = await episode({ start: null, duration: 1300, guess: 1222 });
  await t.plays(1292);
  const keep = upButton(t, /Keep watching/);
  assert.ok(keep, "the card in the last 10 s, with Keep watching");
  keep._activate();
  await t.flush();
  assert.equal(t.upnext(), "", "Keep watching takes the card away");
  await t.plays(1296);
  assert.equal(t.upnext(), "", "and it stays away");
  Object.assign(t.video(), { currentTime: 1300, ended: true });
  t.video().emit("ended");
  await t.flush();
  assert.equal(t.sessions.length, 1, "Keep watching: the end doesn't move on by itself");
  assert.ok(!t.H.screens.player.el.querySelector(".end-card").classList.contains("hidden"), "the end card with the choice");
  for (const [answer, why] of [[{ start: null, credits: 1180, duration: 1300, guess: 1180 }, "a scene after the credits (#92)"],
    [{ start: null }, "no verdict yet"]]) {
    const s = await episode(answer);
    await s.plays(1295);
    assert.equal(s.upnext(), "", why + ": no card 5 s before the end");
  }
});
