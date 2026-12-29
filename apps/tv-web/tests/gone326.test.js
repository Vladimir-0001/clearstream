// Bugfinder #326 (clearstream-nas/docs/TV-LAB.md "#326: a file that's gone isn't the next one you have"): the real-life
// tester's show page said "S1 E29, the next one you have", and Play then said it isn't on the server. The library list
// still named a file that had left the disk. The page now hears the server's 404 ("File is missing") on its warm, or on
// the player's start, and offers the next episode that is really here, or Get & play, instead of a dead end.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, reply } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const SHOW = { id: "tt8100001", title: "Mr Halfway", kind: "series", year: "2018" };
const n2 = (x) => String(x).padStart(2, "0");
function ep(id, season, episode, position, duration, playedAt) {
  return { season, episodes: [episode], position: position || 0, duration: duration || 180, played_at: playedAt || 0, hidden: false,
    media: { id, title: "Mr Halfway S" + n2(season) + "E" + n2(episode), kind: "video", size: 1,
      rel_path: "Mr Halfway (2018)/Season " + n2(season) + "/Mr Halfway S" + n2(season) + "E" + n2(episode) + ".mkv" } };
}
// S1 E1-E3 watched to the end; S1 E4 not here; S2 E1 (21) and S2 E2 (22) listed, never played.
const files = (more) => [ep(11, 1, 1, 180, 180, 1000), ep(12, 1, 2, 180, 180, 1100), ep(13, 1, 3, 180, 180, 1200), ep(21, 2, 1)].concat(more || []);
const listed = (s, e, status, ids) => ({ season: s, episode: e, title: "Episode " + e, released: "2018-09-25", status, media_ids: ids || [] });
const catalog = () => [listed(1, 1, "ready", [11]), listed(1, 2, "ready", [12]), listed(1, 3, "ready", [13]), listed(1, 4, "missing"),
  listed(2, 1, "ready", [21]), listed(2, 2, "ready", [22])];
const status = (state) => ({ season: 1, episode: 4, title: "Episode 4", state, media_id: null, progress: null, released: "2018-09-25" });
const NEXT = { media_id: 21, season: 2, episode: 1, last: 1, title: "Mr Halfway", subtitle: "S2 · E1 · Episode 1" };
const DISPLAY = { kind: "series", title: "Mr Halfway", season: 1, episode: 3, next: NEXT, next_status: status("missing") };
const GONE = () => reply(404, { detail: "File is missing; try re-indexing" });
const NOT_FOUND = () => reply(404, { detail: "Not Found" }); // a route an older server lacks

// ----- the rule (core)

test("#326 rule: a gone file is never the next one you have, nor the episode's own file", () => {
  const list = files([ep(22, 2, 2)]);
  const gone = (id) => id === 21;
  const group = { kind: "series", files: list, downloading: [ep(21, 2, 1)], resume: ep(21, 2, 1, 40) };
  const kept = CS.withoutGone(group, gone);
  assert.deepEqual(kept.files.map((f) => f.media.id), [11, 12, 13, 22]);
  assert.deepEqual([kept.downloading.length, kept.resume], [0, null]);
  assert.equal(CS.withoutGone(group, () => false), group, "nothing gone: the same group");
  const target = CS.showTarget(list, catalog());
  // Was: S2 E1, the library's next one, though the server had said it's gone.
  const w = CS.waitingTarget(target, catalog(), list, DISPLAY, null, gone);
  assert.deepEqual([w.state, w.instead.season, w.instead.episode, w.instead.file.media.id], ["missing", 2, 2, 22]);
  // The server's `next` alone named it (the list without it): no next one, so Get & play's words.
  const alone = CS.waitingTarget(target, catalog(), list.slice(0, 3), DISPLAY, null, gone);
  assert.equal(alone.instead, null);
  assert.match(CS.waitingWords(alone), /Get & play plays it/);
  // "Ready" by the server's word, but its file gone: the episode isn't here.
  const ready = CS.waitingTarget(target, catalog(), list.slice(0, 3), { next: null, next_status: Object.assign(status("ready"), { media_id: 21 }) }, null, gone);
  assert.equal(ready.file, null);
  assert.equal(ready.state, "missing");
});

// ----- the title page

const group = (list) => ({ kind: "series", name: "Mr Halfway", year: "2018", title: SHOW, files: list });
const buttons = (t) => t.H.screens.title.el.querySelector(".t-actions").children.map((b) => b.textContent);
const note = (t) => t.H.screens.title.el.querySelector(".t-note").textContent;
const warms = (t) => t.requests.filter((r) => /\/warm$/.test(r.path)).map((r) => r.path);
const hls = (t) => t.requests.filter((r) => /\/hls$/.test(r.path)).map((r) => r.path);
async function title(t) {
  const lib = t.H.lib.items[0];
  t.H.show("title", { entry: { title: SHOW, lib, name: lib.name, year: lib.year } });
  for (let i = 0; i < 4; i++) await t.flush();
}
const answers = (more) => Object.assign({ "/api/library/series/tt8100001/episodes": { episodes: catalog() },
  "/api/entertainment/title/series/tt8100001": SHOW, "/api/media/13/display": DISPLAY }, more);

test("#326: the warm says S2 E1 is gone: the page offers S2 E2, the next one really here, before any press", async () => {
  const t = await tv({ library: [group(files([ep(22, 2, 2)]))], media: [21, 22], answers: answers({ "/api/media/21/warm": GONE }) });
  await title(t);
  // Was: "Play S2 E1", and OK ended in "isn't on the server".
  assert.deepEqual(buttons(t), ["PlayS2 E2", "My List"]);
  assert.equal(note(t), "S1 E4 isn’t in your library yet, so Play starts S2 E2, the next one you have.");
  assert.deepEqual(warms(t), ["/api/media/21/warm"], "the redraw asks nothing again");
  await t.key("ok");
  assert.match(hls(t).at(-1), /\/api\/media\/22\/hls$/);
});

test("#326: the warm says the only next one is gone: Get & play S1 E4 (no VPN: the words, nothing to press)", async () => {
  for (const off of [false, true]) {
    const t = await tv({ library: [group(files())], media: [21], answers: answers(Object.assign({ "/api/media/21/warm": GONE },
      off ? { "/api/system/status": { no_vpn: true } } : {})) });
    await title(t);
    const b = buttons(t);
    assert.doesNotMatch(b.join(" | "), /S2 E1/, "never the gone one: " + b.join(" | "));
    if (off) assert.doesNotMatch(b.join(" | "), /Get & play/);
    else assert.match(b[0], /^Get & play/);
    assert.match(note(t), /^S1 E4 isn’t in your library yet\./);
  }
});

test("#326: a plain 404 on the warm (a route an older server lacks) says nothing about the file", async () => {
  const t = await tv({ library: [group(files([ep(22, 2, 2)]))], media: [21, 22], answers: answers({ "/api/media/21/warm": NOT_FOUND }) });
  await title(t);
  assert.deepEqual(buttons(t), ["PlayS2 E1", "My List"]);
});

test("#326: the player hears it's gone (the warm didn't): Back finds the page without it", async () => {
  const t = await tv({ library: [group(files([ep(22, 2, 2)]))], media: [21, 22], answers: answers(),
    session: (r, i) => (i === 0 ? Object.assign(new Error("File is missing; try re-indexing"), { status: 404 }) : { session: `s${i}`,
      playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "event" }) });
  await title(t);
  assert.deepEqual(buttons(t), ["PlayS2 E1", "My List"]);
  await t.key("ok");
  await t.answer();
  for (let i = 0; i < 3; i++) await t.flush();
  const box = t.document.body.querySelector(".modal");
  assert.ok(box, "#96's card");
  assert.match(box.textContent, /isn’t on the server right now/);
  await t.key("back");
  for (let i = 0; i < 4; i++) await t.flush();
  assert.equal(t.screen(), "title");
  assert.deepEqual(buttons(t), ["PlayS2 E2", "My List"]);
});

test("#326 r2: the player's 404 \"Media not found\" (a file still arriving) isn't gone: Back still offers it", async () => {
  // media.py answers "Media not found" for a file still on disk while another account's download of it stalls.
  const t = await tv({ library: [group(files([ep(22, 2, 2)]))], media: [21, 22], answers: answers(),
    session: (r, i) => (i === 0 ? Object.assign(new Error("Media not found"), { status: 404 }) : { session: `s${i}`,
      playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "event" }) });
  await title(t);
  assert.deepEqual(buttons(t), ["PlayS2 E1", "My List"]);
  await t.key("ok");
  await t.answer();
  for (let i = 0; i < 3; i++) await t.flush();
  assert.ok(t.document.body.querySelector(".modal"), "#96's card");
  await t.key("back");
  for (let i = 0; i < 4; i++) await t.flush();
  assert.equal(t.screen(), "title");
  // Was (r1): "Play S2 E2", a real unwatched episode skipped for half an hour.
  assert.deepEqual(buttons(t), ["PlayS2 E1", "My List"]);
});
