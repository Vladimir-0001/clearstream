// Day 17 apps 2 (clearstream-nas/docs/PLAY-NOW.md "Day 17: apps 2"): the server's day-17 Library `resume` for a show after
// a finish is the next episode at 0:00 with `up_next` (docs/EPISODES.md "Day 17: the Library's resume names the next
// episode"). S1 E1-E3 of Mr Halfway watched to the end (E3 last), S1 E4 still downloading to this account (id 14).
// - Item 1: the TV page picks with CS.showTarget, not the resume, so the words stayed, but only by asking /display; when
//   that ask failed the page said "Next: S1 E4 · downloading" and played nothing, while the resume plays now.
// - Item 2: the page names the episode from `up_next` itself ("Play S1 E4"): no /display.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const SHOW = { id: "tt8100001", title: "Mr Halfway", kind: "series", year: "2018" };
const n2 = (x) => String(x).padStart(2, "0");
function ep(id, season, episode, position, duration, playedAt) {
  return { season, episodes: [episode], position: position || 0, duration: duration || 180, played_at: playedAt || 0, hidden: false,
    media: { id, title: "Mr Halfway S" + n2(season) + "E" + n2(episode), kind: "video", size: 1,
      rel_path: "Mr Halfway (2018)/Season " + n2(season) + "/Mr Halfway S" + n2(season) + "E" + n2(episode) + ".mkv" } };
}
const files = () => [ep(11, 1, 1, 180, 180, 1000), ep(12, 1, 2, 180, 180, 1100), ep(13, 1, 3, 180, 180, 1200), ep(21, 2, 1)];
const listed = (s, e, status, ids) => ({ season: s, episode: e, title: "Episode " + e, released: "2018-09-25", status, media_ids: ids || [] });
const catalog = (e4) => [listed(1, 1, "ready", [11]), listed(1, 2, "ready", [12]), listed(1, 3, "ready", [13]), listed(1, 4, e4),
  listed(2, 1, "ready", [21])];
// The server's resume (library.py resume_target: a `downloading` entry, with Continue watching's card's up_next).
const upNext = (state, progress) => ({ season: 1, episode: 4, state, progress: progress == null ? null : progress, released: "2018-09-25",
  episode_title: "Episode 4", words: "Next: S1 E4 · Episode 4", status_words: state === "downloading" ? "Still downloading: 40% so far" : "" });
const resume = (state, progress) => Object.assign(ep(14, 1, 4, 0, 180, 1200), { progress: progress, up_next: upNext(state, progress) });
const group = (r) => ({ kind: "series", name: "Mr Halfway", year: "2018", title: SHOW, files: files(), resume: r || null });
const page = (t) => t.H.screens.title.el;
const buttons = (t) => page(t).querySelector(".t-actions").children.map((b) => b.textContent);
const note = (t) => page(t).querySelector(".t-note").textContent;
async function title(t) {
  const lib = t.H.lib.items[0];
  t.H.show("title", { entry: { title: SHOW, lib, name: lib.name, year: lib.year } });
  await t.flush();
  await t.flush();
}
const answers = (e4, extra) => Object.assign({ "/api/library/series/tt8100001/episodes": { episodes: catalog(e4) },
  "/api/entertainment/title/series/tt8100001": SHOW }, extra);
const hls = (t) => t.requests.filter((r) => /\/hls$/.test(r.path)).map((r) => r.path);

test("item 1: S1 E4 still downloading as the library's resume: Play S1 E4, its words, and it plays", async () => {
  // No /display answer at all (a timeout, a busy NAS): day 17 morning said "Next: S1 E4 · downloading" and played nothing.
  const t = await tv({ library: [group(resume("downloading", 0.4))], answers: answers("downloading") });
  await title(t);
  assert.deepEqual(buttons(t), ["PlayS1 E4", "My List"]);
  assert.equal(note(t), "S1 E4 is still downloading to your library (40 %). You can watch what has downloaded so far.");
  await t.key("ok");
  assert.deepEqual(hls(t), ["/api/media/14/hls"], "the resume's own file, never S2 E1");
});

test("item 2: the page names the episode from up_next without asking /display", async () => {
  const t = await tv({ library: [group(resume("downloading", 0.4))], answers: answers("downloading") });
  await title(t);
  assert.equal(t.asked(/\/display$/).length, 0, "the library already carries the server's word");
  assert.deepEqual(t.requests.filter((r) => /\/warm$/.test(r.path)).map((r) => r.path), ["/api/media/14/warm"]);
  // Finished meanwhile (the page's list a minute old): Play S1 E4, nothing to say.
  const done = await tv({ library: [group(resume("ready"))], answers: answers("downloading") });
  await title(done);
  assert.deepEqual(buttons(done), ["PlayS1 E4", "My List"]);
  assert.equal(note(done), "");
});

test("guard: another account's download (no resume) still asks /display and says it plays once finished", async () => {
  const shown = { kind: "series", title: "Mr Halfway", season: 1, episode: 3, next: null,
    next_status: { season: 1, episode: 4, title: "Episode 4", state: "downloading", media_id: null, progress: 0.4, released: "2018-09-25" } };
  const t = await tv({ library: [group(null)], answers: answers("downloading", { "/api/media/13/display": shown }) });
  await title(t);
  assert.equal(t.asked(/\/display$/).length, 1);
  assert.deepEqual(buttons(t), ["Next: S1 E4downloading · 40 %", "My List"]);
  assert.equal(note(t), "S1 E4 is on its way to your library (40 %). It plays on this TV once it has finished.");
});

test("rule: up_next speaks only for the episode the page is up to, and /display's word wins when it is there", () => {
  const list = files();
  const target = CS.showTarget(list, catalog("downloading"));
  assert.deepEqual([target.season, target.episode], [1, 4]);
  const w = CS.waitingTarget(target, catalog("downloading"), list, null, resume("downloading", 0.4));
  assert.deepEqual([w.state, w.file.media.id, w.file.position, w.progress], ["downloading", 14, 0, 0.4]);
  // Another episode's up_next (a stale list): nothing from it.
  const other = Object.assign(resume("downloading", 0.4), { up_next: Object.assign(upNext("downloading", 0.4), { episode: 5 }) });
  assert.equal(CS.upNextStatus(target, other), null);
  assert.equal(CS.waitingTarget(target, catalog("downloading"), list, null, other).file, null);
  // An older server (no up_next), or a target with a file of its own: null.
  assert.equal(CS.upNextStatus(target, ep(14, 1, 4)), null);
  assert.equal(CS.upNextStatus(Object.assign({}, target, { file: list[0] }), resume("ready")), null);
  // /display, when asked, is the fresher word.
  const fresher = { next_status: { season: 1, episode: 4, state: "downloading", media_id: 14, progress: 0.7 } };
  assert.equal(CS.waitingTarget(target, catalog("downloading"), list, fresher, resume("downloading", 0.4)).progress, 0.7);
});

test("regression: the hand-off's part-watched episode still resumes; the 0:00 resume doesn't take over", async () => {
  // S2 E1 played to 0:43 on another screen after S1 E3: the server's resume is that point (no up_next).
  const part = files().map((f) => (f.media.id === 21 ? ep(21, 2, 1, 43, 180, 1300) : f));
  const lib = Object.assign(group(null), { files: part, resume: part[3] });
  const t = await tv({ library: [lib], answers: answers("downloading", {
    "/api/playback/21": { position: 43, duration: 180, updated_at: 1300, server_time: 1301 } }), info: { duration: 180 } });
  await title(t);
  assert.deepEqual(buttons(t), ["ResumeS2 E1 · 0:43", "Start over", "My List"]);
  assert.equal(t.asked(/\/display$/).length, 0);
  await t.key("ok");
  assert.deepEqual(hls(t), ["/api/media/21/hls"]);
});
