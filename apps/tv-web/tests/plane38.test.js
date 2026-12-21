// Day 38 (clearstream-nas/apps/android/README.md "Day 38: the native video plane"; docs/STREAMING.md "Day 38"): on
// an Android TV whose WebView can't hardware-decode 1080p (its decoder reports 544 px at its widest width) but whose
// own player can, the page plays through the shell's player drawn under a see-through page. The page's <video>
// element stays the player's element: the shell's reports drive its fields and events.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const { tv, film, series, reply } = require("./tv_harness.js");

const CS = (() => {
  const ctx = { console, Promise, JSON, Math, Object, Array, Error, Map, Set, isFinite, Number, String };
  ctx.window = ctx; ctx.self = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "www", "js", "core.js"), "utf8"), ctx);
  return ctx.CS;
})();

function shell(caps) {
  const calls = [];
  const rec = (name) => (...args) => { calls.push([name, ...args]); };
  return {
    calls,
    last: (name) => calls.filter((c) => c[0] === name).pop(),
    ClearstreamShell: {
      exit() {}, changeServer() {},
      planeCaps: () => JSON.stringify(caps),
      planeLoad: rec("load"), planePlay: rec("play"), planePause: rec("pause"), planeSeek: rec("seek"), planeStop: rec("stop"),
    },
  };
}
async function android(caps, extra = {}) {
  const b = shell(caps);
  const t = await tv({ library: [film(1)], search: "?launcher=android", globals: { ClearstreamShell: b.ClearstreamShell }, position: 600, ...extra });
  return { t, b };
}
// The shell's report, as TvShellActivity's NativePlane sends it (the newest command's number unless told).
function report(t, b, fields) {
  const c = b.calls.length ? Math.max(...b.calls.map((x) => x[x.length - 1])) : 0;
  t.ctx.__csPlane(JSON.stringify(Object.assign({ c, ev: [], t: 0, d: 5657, p: false, e: false, r: 4, b: 30, err: 0 }, fields)));
  return t.flush();
}
const nativePlane = (t) => t.document.documentElement.classList.contains("native-plane");

test("planeWanted: the shell's player where the WebView's decoder stops short of 1080p and the TV's own reaches it", () => {
  assert.equal(CS.planeWanted({ web: 544, hw: 2160 }, "auto"), true, "the Nebula P1i: 544 in the WebView, 4K natively");
  assert.equal(CS.planeWanted({ web: 2160, hw: 2160 }, "auto"), false, "the WebView already hardware-decodes 1080p");
  assert.equal(CS.planeWanted({ web: 1088, hw: 1080 }, "auto"), false);
  assert.equal(CS.planeWanted({ web: 544, hw: 720 }, "auto"), false, "no 1080p hardware anywhere: nothing to gain");
  assert.equal(CS.planeWanted({ web: 544, hw: 2160 }, "off"), false, "the viewer's Off");
  assert.equal(CS.planeWanted({ web: 2160, hw: 2160 }, "on"), true, "the viewer's On");
  assert.equal(CS.planeWanted({ web: 2160, hw: 0 }, "on"), false, "no player to use");
  assert.equal(CS.planeWanted(null, "on"), false, "an older APK says nothing");
});

test("plane: the film loads in the shell's player, the page goes see-through, and its reports play the element", async () => {
  const { t, b } = await android({ web: 544, hw: 2160 });
  await t.open(1); await t.answer();
  assert.equal(t.clients.length, 0, "no hls.js: the WebView decodes nothing");
  const load = b.last("load");
  assert.ok(load, "the playlist goes to the shell's player");
  assert.match(load[1], /^\/api\/media\/hls\/s0\/index\.m3u8$/);
  assert.equal(t.video().src, load[1]);
  assert.ok(nativePlane(t), "the page is see-through over the picture");
  assert.equal(t.video().attrs.src, undefined, "the element itself gets no source");
  await report(t, b, { ev: ["loadedmetadata"], p: true, r: 1 });
  assert.ok(b.last("play"), "loadedmetadata: the app plays");
  assert.equal(t.video().paused, false);
  await report(t, b, { ev: ["loadeddata", "canplay", "playing", "timeupdate"], t: 0.5 });
  assert.equal(t.spinner(), false, "playing: no spinner");
  assert.equal(t.ctx.CS.playingNow(t.video()), true, "the heartbeat and the screen-on check see it playing");
  await report(t, b, { ev: ["waiting"], r: 2 });
  assert.equal(t.spinner(), true, "waiting: the spinner");
  assert.equal(t.ctx.CS.playingNow(t.video()), false);
});

test("plane: a seek the shell hasn't run yet keeps its spot; an older report's time and pause don't count", async () => {
  const { t, b } = await android({ web: 544, hw: 2160 });
  await t.open(1); await t.answer();
  await report(t, b, { ev: ["loadedmetadata"], p: true, r: 1 });
  await report(t, b, { ev: ["playing"], t: 10 });
  const before = b.calls.length;
  t.video().currentTime = 300;
  const seek = b.last("seek");
  assert.equal(seek[1], 300);
  assert.equal(t.video().seeking, true);
  // A report the shell sent before it heard of the seek.
  t.ctx.__csPlane(JSON.stringify({ c: seek[2] - 1, ev: ["timeupdate", "seeked"], t: 10.25, d: 5657, p: false, e: false, r: 4, b: 30, err: 0 }));
  await t.flush();
  assert.equal(t.video().currentTime, 300, "still where the viewer moved it");
  assert.equal(t.video().seeking, true, "the old seek's seeked is not this one's");
  await report(t, b, { ev: ["seeked", "playing"], t: 300 });
  assert.equal(t.video().seeking, false);
  assert.ok(b.calls.length > before);
});

test("plane: a pause from the shell (the TV's own media key) is the viewer's; ended is the film's end", async () => {
  const { t, b } = await android({ web: 544, hw: 2160 });
  await t.open(1); await t.answer();
  await report(t, b, { ev: ["loadedmetadata"], p: true, r: 1 });
  await report(t, b, { ev: ["playing"], t: 60 });
  let pauses = 0, ends = 0, endedAtPause = null;
  t.video().addEventListener("pause", () => { pauses += 1; endedAtPause = t.video().ended; });
  t.video().addEventListener("ended", () => { ends += 1; });
  await report(t, b, { t: 61, p: true });
  assert.equal(pauses, 1, "paused in the shell: the element says pause");
  assert.equal(t.video().paused, true);
  t.video().play();
  await report(t, b, { ev: ["timeupdate", "ended"], t: 5657, p: true, e: true });
  assert.equal(ends, 1);
  assert.equal(endedAtPause, true, "as the element: ended already reads true at its pause");
  assert.equal(pauses, 2, "the end pauses it, as the element does");
});

test("plane: Back stops the shell's player and the page is opaque again", async () => {
  const { t, b } = await android({ web: 544, hw: 2160 });
  await t.open(1); await t.answer();
  await report(t, b, { ev: ["loadedmetadata"], p: true, r: 1 });
  await t.key(27, { key: "Escape" }); await t.keyup(27);
  assert.equal(t.screen(), "home");
  assert.ok(b.last("stop"), "the shell's player is released");
  assert.equal(nativePlane(t), false);
  const stale = b.calls.length;
  await report(t, b, { ev: ["playing"], t: 99, c: 1 });
  assert.equal(b.calls.length, stale, "a report from before the stop changes nothing");
});

test("plane: a WebView that hardware-decodes 1080p, an older APK, or the viewer's Off keep hls.js", async () => {
  for (const [caps, pref] of [[{ web: 2160, hw: 2160 }, null], [null, null], [{ web: 544, hw: 2160 }, "off"]]) {
    const b = shell(caps);
    if (!caps) delete b.ClearstreamShell.planeCaps;
    const t = await tv({ library: [film(1)], search: "?launcher=android", globals: { ClearstreamShell: b.ClearstreamShell }, position: 600 });
    if (pref) t.storage.set("cs-tv:plane", pref);
    await t.open(1); await t.answer();
    assert.equal(b.last("load"), undefined, JSON.stringify(caps) + " " + pref);
    assert.equal(t.clients.length, 1, "hls.js plays it");
    assert.equal(nativePlane(t), false);
  }
});

const track = { id: "fen", language: "en", forced: false };
const captions = (subtitle, position = 0) => ({
  "/api/playback/1": { position, duration: 5657, tracks: { subtitle } },
  "/api/media/1/subtitles": [track],
  "/api/media/1/subtitles/fen.vtt": "WEBVTT\n\n00:00:10.100 --> 00:00:10.200\nFirst\n\n00:00:10.300 --> 00:00:10.900\nNext",
});
const words = (t) => t.H.screens.player.el.querySelector(".subs").textContent;

test("TV draws the saved track's nudge in film time for both signs, including a paused seek", async () => {
  for (const shift of [0.5, -0.5]) {
    const t = await tv({ library: [film(1)], answers: captions({ ...track, shift }, 11) });
    await t.open(1); await t.answer(); await t.manifest(); await t.plays(2.15 - shift);
    assert.equal(words(t), "First", "event session starts at 8 s, shift " + shift);
    const v = t.video();
    v.pause(); v.currentTime = 2.4 - shift; v.emit("seeked");
    assert.equal(words(t), "Next");
  }
});

test("saved -1 s on a fetched track delays the rendered cue a full second on the Android TV plane", async () => {
  for (const shift of [0, -1]) {
    const { t, b } = await android({ web: 544, hw: 2160 }, { position: 0, answers: captions({ ...track, shift }) });
    await t.open(1); await t.answer();
    await report(t, b, { ev: ["loadedmetadata"], p: true, r: 1 });
    await report(t, b, { ev: ["playing", "timeupdate"], t: 10.15 });
    assert.equal(words(t), shift ? "" : "First");
    await report(t, b, { ev: ["timeupdate"], t: 11.15 });
    assert.equal(words(t), shift ? "First" : "");
    await report(t, b, { ev: ["timeupdate"], t: 11.25 });
    assert.equal(words(t), "");
    assert.equal(t.asked(/playback\/1\/tracks/).length, 0, "restoring a pick never rewrites it");
  }
});

test("TV does not carry the nudge to a language fallback or turn Off back on", async () => {
  for (const pick of [{ ...track, id: "e0", shift: 0.5 }, "off"]) {
    const t = await tv({ library: [film(1)], answers: captions(pick) });
    await t.open(1); await t.answer(); await t.manifest(); await t.plays(10.15);
    assert.equal(words(t), pick === "off" ? "" : "First");
    assert.equal(t.requests.some(r => r.path.endsWith(".vtt")), pick !== "off");
  }
});

test("TV draws and clears between timeupdates using the moving HTML clock", async () => {
  const t = await tv({ library: [film(1)], answers: captions(track) });
  await t.open(1); await t.answer(); await t.manifest(); await t.plays(10);
  t.video().currentTime = 10.12;
  await t.advance(120);
  assert.equal(words(t), "First");
  t.video().currentTime = 10.22;
  await t.advance(100);
  assert.equal(words(t), "");
});

test("TV interpolates only one native report interval and leaves the resume clock alone", async () => {
  const { t, b } = await android({ web: 544, hw: 2160 }, { position: 0, answers: captions(track) });
  await t.open(1); await t.answer();
  await report(t, b, { ev: ["loadedmetadata"], p: true, r: 1 });
  const play = () => report(t, b, { ev: ["playing", "timeupdate"], t: 10 });
  await play();
  await t.advance(120);
  assert.equal(words(t), "First");
  assert.equal(t.video().currentTime, 10);
  await t.advance(300);
  assert.equal(words(t), "", "missing tick cannot advance into Next");
  for (const stop of [{ ev: ["waiting"], r: 2 }, { p: true }]) {
    await play();
    await report(t, b, { t: 10, ...stop });
    await t.advance(120);
    assert.equal(words(t), "", "frozen while waiting or paused");
  }
});

test("reselecting the same track preserves its shift, switching Off cancels the next cue", async () => {
  const t = await tv({ library: [film(1)], answers: captions({ ...track, shift: 0.5 }) });
  await t.open(1); await t.answer(); await t.manifest(); await t.plays(9.65);
  const pick = async (index) => {
    await choose(t, "Subtitles", index);
    return t.asked(/playback\/1\/tracks/).at(-1).body.subtitle;
  };
  assert.equal((await pick(1)).shift, 0.5);
  assert.equal(words(t), "First");
  assert.equal(await pick(0), "off");
  t.video().currentTime = 9.9;
  await t.advance(250);
  assert.equal(words(t), "");
  assert.equal((await pick(1)).shift, 0, "a new selection after Off starts in sync");
});

function choose(t, label, index) {
  const el = t.H.screens.player.el;
  el.querySelectorAll(".osd-btn").find(b => b.getAttribute("aria-label") === label)._activate();
  el.querySelectorAll(".menu-item")[index]._activate();
  return t.flush();
}

test("an explicit Off follows Next even when the next episode has a saved track", async () => {
  const answers = { ...captions(track), "/api/playback/2": { tracks: { subtitle: { ...track, id: "e0", shift: 0.5 } } },
    "/api/media/2/subtitles": [track], "/api/media/2/subtitles/fen.vtt": captions(track)["/api/media/1/subtitles/fen.vtt"] };
  const t = await tv({ library: [series(1, 2)], answers, info: { duration: 1300 } });
  await t.open(1); await t.answer(); await t.manifest(); await t.plays(10.15);
  assert.equal(words(t), "First");
  await choose(t, "Subtitles", 0);
  await t.plays(1280);
  assert.ok(t.upnext().includes("Up next"));
  await t.key("ok"); await t.answer(); await t.manifest(); await t.plays(10.15);
  assert.equal(t.sessions.at(-1).path, "/api/media/2/hls");
  assert.equal(t.asked(/media\/2\/subtitles\/fen/).length, 0);
  assert.equal(words(t), "");
  await choose(t, "Subtitles", 1);
  assert.equal(t.asked(/playback\/2\/tracks/).at(-1).body.subtitle.shift, 0, "same language, different id");
  assert.equal(words(t), "First");
});

async function nativeCaptions(at) {
  const { t, b } = await android({ web: 544, hw: 2160 }, { position: 0, answers: captions(track) });
  await t.open(1); await t.answer();
  await report(t, b, { ev: ["loadedmetadata"], p: true, r: 1 });
  await report(t, b, { ev: ["playing", "timeupdate"], t: at });
  return { t, b };
}

test("a silent native pause confirmation redraws the actual paused frame", async () => {
  const { t, b } = await nativeCaptions(10);
  await t.advance(150);
  assert.equal(words(t), "First");
  await t.key("pause");
  assert.equal(words(t), "First", "keep the interpolated line until the shell confirms the frame");
  await report(t, b, { t: 10.14, ev: ["timeupdate"], c: b.last("pause").at(-1) - 1 });
  assert.equal(words(t), "First", "an older tick cannot redraw the held frame");
  await report(t, b, { t: 10.15, p: true });
  await t.advance(1000);
  assert.equal(t.video().currentTime, 10.15);
  assert.equal(words(t), "First");
  await report(t, b, { t: 10.35, p: true });
  assert.equal(words(t), "Next", "a silent correction can also change the paused cue");
});

for (const late of ["error", "success"]) {
  test("a stale " + late + " after Off and reselecting the same track cannot replace the current cue", async () => {
    const path = "/api/media/1/subtitles/fen.vtt";
    const answers = captions(track);
    let finish;
    const pending = new Promise(resolve => { finish = resolve; });
    answers[path] = () => pending;
    const t = await tv({ library: [film(1)], answers });
    await t.open(1); await t.answer(); await t.manifest(); await t.plays(10.15);
    assert.equal(t.asked(/fen.vtt/).length, 1);
    await choose(t, "Subtitles", 0);
    answers[path] = "WEBVTT\n\n00:00:10.100 --> 00:00:15.000\nNew";
    await choose(t, "Subtitles", 1);
    assert.equal(words(t), "New");
    finish(late === "error" ? reply(500, "") : captions(track)[path]);
    await t.flush();
    assert.equal(words(t), "New");
    t.video().currentTime = 17;
    t.video().emit("timeupdate");
    assert.equal(words(t), "");
  });
}

test("the end card never retains a delayed final cue", async () => {
  const answers = captions({ ...track, shift: -0.5 });
  answers["/api/media/1/subtitles/fen.vtt"] = "WEBVTT\n\n00:21:39.400 --> 00:21:39.900\nEnd";
  const t = await tv({ library: [series(1, 2)], info: { duration: 1300 }, answers });
  await t.open(1); await t.answer(); await t.manifest(); await t.plays(1299.95);
  assert.equal(words(t), "End");
  assert.ok(t.upnext().includes("Up next"));
  await t.key("back");
  Object.assign(t.video(), { ended: true, paused: true, currentTime: 1300 });
  t.video().emit("timeupdate"); t.video().emit("ended");
  await t.flush();
  assert.equal(t.screen(), "player");
  assert.equal(words(t), "");
});

test("paused Android event-HLS reload redraws without waiting for a tick", async () => {
  const { t, b } = await nativeCaptions(10.15);
  await t.key("pause");
  assert.equal(words(t), "First");
  await choose(t, "Audio", 1);
  await t.answer();
  assert.equal(t.sessions.length, 2);
  await report(t, b, { ev: ["loadedmetadata"], p: true, r: 1 });
  await report(t, b, { ev: ["loadeddata", "canplay"], p: true });
  assert.ok(t.video().paused);
  assert.equal(words(t), "First");
});

test("automatic Next carries Off without overwriting later files and a new choice ends it", async () => {
  const answers = captions(track);
  for (const id of [2, 3]) {
    answers["/api/playback/" + id] = { tracks: { subtitle: { ...track, shift: id === 2 ? 0.5 : 0 } } };
    answers["/api/media/" + id + "/subtitles"] = [track];
    answers["/api/media/" + id + "/subtitles/fen.vtt"] = answers["/api/media/1/subtitles/fen.vtt"];
  }
  const t = await tv({ library: [series(1, 3)], answers, info: { duration: 1300 } });
  await t.open(1); await t.answer(); await t.manifest(); await t.plays(10.15);
  await choose(t, "Subtitles", 0);
  for (const id of [2, 3]) {
    await t.plays(1280); await t.advance(10500);
    await t.answer(); await t.manifest(); await t.plays(id === 2 ? 9.65 : 10.15);
    assert.equal(t.sessions.at(-1).path, "/api/media/" + id + "/hls");
    assert.equal(words(t), id === 2 ? "" : "First");
    if (id === 2) {
      assert.equal(t.asked(/playback\/2\/tracks/).length, 0);
      await choose(t, "Subtitles", 1);
      const put = t.asked(/playback\/2\/tracks/).at(-1);
      assert.equal(put.method, "PUT");
      assert.equal(put.body.subtitle.id, "fen");
      assert.equal(put.body.subtitle.shift, 0.5);
      assert.equal(words(t), "First", "restored +0.5 s on the first manual selection at 9.650");
    }
  }
});

test("a late VTT cannot redraw over the end card", async () => {
  const answers = captions({ ...track, shift: -0.5 });
  let finish;
  const delayed = new Promise(resolve => { finish = resolve; });
  answers["/api/media/1/subtitles/fen.vtt"] = () => delayed;
  const t = await tv({ library: [series(1, 2)], info: { duration: 1300 }, answers });
  await t.open(1); await t.answer(); await t.manifest(); await t.plays(1299.95);
  await t.key("back");
  Object.assign(t.video(), { ended: true, paused: true, currentTime: 1300 });
  t.video().emit("ended");
  finish("WEBVTT\n\n00:21:39.400 --> 00:21:39.900\nEnd");
  await t.flush();
  assert.equal(t.screen(), "player");
  assert.equal(words(t), "");
});

test("a current VTT failure leaves an empty overlay and Off selected", async () => {
  const answers = captions(track);
  const t = await tv({ library: [film(1)], answers });
  await t.open(1); await t.answer(); await t.manifest(); await t.plays(10.15);
  assert.equal(words(t), "First");
  answers["/api/media/1/subtitles/fen.vtt"] = reply(500, "");
  await choose(t, "Subtitles", 1);
  t.video().currentTime = 10.35;
  await t.advance(250);
  assert.equal(words(t), "");
  const el = t.H.screens.player.el;
  el.querySelectorAll(".osd-btn").find(b => b.getAttribute("aria-label") === "Subtitles")._activate();
  assert.equal(el.querySelector(".menu-item").textContent, "✓Off");
});

test("Off also crosses Get & play for a missing next episode", async () => {
  const show = series(1, 1);
  const answers = { ...captions(track),
    "/api/media/1/display": { title: show.name, kind: "series", title_id: show.title.id, season: 1, episode: 1,
      next: null, next_status: { season: 1, episode: 2, state: "missing", media_id: null } },
    "/api/playback/2": { tracks: { subtitle: track } }, "/api/media/2/subtitles": [track],
    "/api/media/2/subtitles/fen.vtt": captions(track)["/api/media/1/subtitles/fen.vtt"],
  };
  const t = await tv({ library: [show], media: [2], answers, info: { duration: 1300 } });
  // Skip only the download. Use the real Get & play prompt, player and next episode.
  t.ctx.CS.getPlayRun = async () => ({ id: 2, kind: "video", title: "Next" });
  await t.open(1); await t.answer(); await t.manifest(); await t.plays(10.15);
  await choose(t, "Subtitles", 0);
  await t.plays(1280);
  const buttons = t.H.screens.player.el.querySelector(".upnext").querySelectorAll(".btn");
  buttons.find(b => b.textContent.includes("Get & play"))._activate();
  await t.flush();
  const confirm = t.document.body.querySelector(".modal").querySelector(".btn");
  assert.equal(confirm.textContent, "I have the right: Get & play");
  confirm._activate();
  await t.flush(); await t.answer(); await t.manifest(); await t.plays(10.15);
  assert.equal(t.sessions.at(-1).path, "/api/media/2/hls");
  assert.equal(words(t), "");
});

for (const source of ["server", "TV"]) {
  test("Next preserves Off restored from the " + source + " even without a list on the first file", async () => {
    const answers = { ...captions(source === "server" ? "off" : null), "/api/media/1/subtitles": [],
      "/api/playback/2": { tracks: { subtitle: { ...track, shift: 0.5 } } },
      "/api/media/2/subtitles": [track], "/api/media/2/subtitles/fen.vtt": captions(track)["/api/media/1/subtitles/fen.vtt"] };
    const t = await tv({ library: [series(1, 2)], answers, info: { duration: 1300 } });
    if (source === "TV") t.storage.set("cs-tv:audio:viewer:sandbox show:subs", "off");
    await t.open(1); await t.answer(); await t.manifest(); await t.plays(1280);
    await t.key("ok"); await t.answer(); await t.manifest(); await t.plays(9.65);
    assert.equal(t.sessions.at(-1).path, "/api/media/2/hls");
    assert.equal(t.asked(/media\/2\/subtitles\/fen/).length, 0);
    assert.equal(words(t), "");
    assert.equal(t.asked(/playback\/2\/tracks/).length, 0);
    await choose(t, "Subtitles", 0);
    await choose(t, "Subtitles", 1);
    assert.equal(t.asked(/playback\/2\/tracks/).at(-1).body.subtitle.shift, 0, "explicit Off on this file resets the shift");
    assert.equal(words(t), "");
  });
}

test("TV warns only when an uncertain track actually draws its first line", async () => {
  for (const pick of ["off", track, { ...track, shift: -1 }]) {
    const answers = captions(pick);
    const uncertain = pick !== track;
    answers["/api/media/1/subtitles"] = [{ ...track, warning: uncertain && "Subtitles may appear too early or too late." }];
    const t = await tv({ library: [film(1)], answers });
    const notice = () => t.H.screens.player.el.querySelector(".player-note").textContent || "";
    await t.open(1); await t.answer(); await t.manifest(); await t.plays(9);
    assert.equal(notice(), "");
    await t.plays(pick.shift ? 11.15 : 10.15);
    assert.equal(words(t), pick === "off" ? "" : "First");
    assert.equal(notice(), pick.shift ? "Subtitles may appear too early or too late." : "");
    assert.equal(t.asked(/playback\/1\/tracks/).length, 0);
    await t.advance(4100);
    await t.plays(pick.shift ? 11.4 : 10.4);
    assert.ok(t.H.screens.player.el.querySelector(".player-note").classList.contains("hidden"));
  }
});

function openSubs(t) {
  const el = t.H.screens.player.el;
  el.querySelectorAll(".osd-btn").find(b => b.getAttribute("aria-label") === "Subtitles")._activate();
  return el.querySelectorAll(".menu-item");
}

test("TV timing stepper moves the paused line, saves half seconds and resets with OK", async () => {
  const answers = captions(track);
  answers["/api/media/1/subtitles"] = [{ ...track, label: "English (may appear too early or too late)", warning: "Subtitles may appear too early or too late." }];
  const t = await tv({ library: [film(1)], answers });
  await t.open(1); await t.answer(); await t.manifest(); await t.plays(10.15);
  t.video().pause();
  const rows = openSubs(t);
  assert.ok(rows[1].textContent.includes("✓English (may appear too early or too late)"));
  assert.ok(rows[2].textContent.includes("Earlier"));
  layoutRows(rows); await t.tap("down");
  assert.ok(t.H.nav.current === rows[2]);
  for (const [key, shift, line] of [["left", 0.5, "Next"], ["right", 0, "First"], ["right", -0.5, ""], ["ok", 0, "First"]]) {
    await t.tap(key);
    assert.equal(words(t), line);
    const saved = t.asked(/playback\/1\/tracks/).at(-1).body.subtitle;
    assert.equal(saved.id, "fen");
    assert.equal(saved.shift, shift);
  }
  assert.equal(t.asked(/fen.vtt/).length, 1);
});

test("TV prefers confirmed full captions on resume without transferring the old shift or changing Off", async () => {
  for (const pick of ["off", { ...track, shift: 1 }]) {
    const answers = captions(pick);
    answers["/api/media/1/subtitles"] = [{ ...track, prefer: "e1" }, { ...track, id: "e0", label: "Signs & Songs" },
      { ...track, id: "e1", label: "English" }];
    answers["/api/media/1/subtitles/e1.vtt"] = answers["/api/media/1/subtitles/fen.vtt"];
    const t = await tv({ library: [film(1)], answers });
    await t.open(1); await t.answer(); await t.manifest(); await t.plays(10.15);
    assert.equal(words(t), pick === "off" ? "" : "First");
    assert.equal(t.asked(/fen.vtt/).length, 0);
    assert.equal(t.asked(/playback\/1\/tracks/).length, 0);
    assert.equal(t.asked(/e0.vtt/).length, 0);
    assert.ok(openSubs(t)[pick === "off" ? 0 : 3].textContent.includes("✓"));
  }
});

test("reopening a later file respects the show's Off over an older per-file pick", async () => {
  const t = await tv({ library: [series(1, 2)], answers: captions(track) });
  t.storage.set("cs-tv:audio:viewer:sandbox show:subs", "off");
  await t.open(1); await t.answer(); await t.manifest(); await t.plays(10.15);
  assert.equal(words(t), "");
  assert.equal(t.asked(/fen.vtt/).length, 0);
  assert.equal(t.asked(/playback\/1\/tracks/).length, 0);
});

function layoutRows(rows) {
  rows.forEach((row, i) => {
    Object.defineProperty(row, "offsetTop", { value: 75 * (i + 1) });
    row.getBoundingClientRect = () => ({ left: 0, top: row.offsetTop - (row.parentNode.scrollTop || 0), width: 300, height: 75 });
  });
}

test("Down to timing keeps the row visible in a long TV menu", async () => {
  const answers = captions(track);
  answers["/api/media/1/subtitles"] = [track, ...Array.from({length: 7}, (_, i) => ({ ...track, id: "e" + i }))];
  const t = await tv({ library: [film(1)], answers });
  await t.open(1); await t.answer(); await t.manifest(); await t.plays(10.15);
  const rows = openSubs(t);
  layoutRows(rows);
  for (let i = 0; i < 8; i++) await t.tap("down");
  assert.ok(t.H.nav.current === rows[9], "focus reached timing");
  assert.ok(rows[9].getBoundingClientRect().top + 75 <= 640, "timing is inside the menu");
});

for (const opening of ["unknown", "launcher", "continue", "manual", "film"]) {
  test("delayed series identity and saved Off at open: " + opening, async () => {
    let identify;
    const pending = new Promise(resolve => { identify = resolve; });
    const answers = captions(track);
    answers["/api/media/1/display"] = () => pending;
    answers["/api/media/1/subtitles"] = [{ ...track, prefer: "e0" }, { ...track, id: "e0", label: "English" }];
    answers["/api/media/1/subtitles/e0.vtt"] = answers["/api/media/1/subtitles/fen.vtt"];
    const display = opening === "continue" ? { kind: "series", title: "Old", subtitle: "S1 E2" } : {};
    const media = film(1).files[0].media;
    answers["/api/playback"] = [{ media, display, position: 150, duration: 5657 }];
    const t = await tv({ media: [1], answers });
    t.storage.set("cs-tv:audio:viewer:sandbox show:subs", "off");
    if (opening === "launcher") {
      assert.equal(t.ctx.ClearstreamTv.play("1"), true);
      await t.flush();
    } else if (opening === "continue") await t.key("ok");
    else await t.open(1);
    assert.equal(t.screen(), "player");
    await t.answer(); await t.manifest(); await t.plays(10.15);
    assert.equal(words(t), "");
    await t.advance(1600);
    assert.equal(words(t), "");
    assert.equal(t.asked(/\.vtt/).length, 0);
    if (opening === "manual") await choose(t, "Subtitles", 2);
    identify(opening === "film" ? { kind: "movie", title: "Film", title_id: "tt8" } : realShow);
    await t.flush();
    await t.plays(10.15);
    const active = opening === "manual" || opening === "film";
    assert.equal(words(t), active ? "First" : "");
    assert.equal(t.asked(/e0.vtt/).length, Number(active));
    assert.equal(t.asked(/playback\/1\/tracks/).length, Number(opening === "manual"));
  });
}

const realKey = "cs-tv:audio:viewer:sandbox show:subs", staleKey = "cs-tv:audio:viewer:old:subs";
const realShow = { kind: "series", title: "Sandbox Show", title_id: "tt0000001" };
async function pendingShow({ stale = true, off = realKey, shift = 0, prefer = true } = {}) {
  let identify;
  const pending = new Promise(resolve => { identify = resolve; });
  const answers = captions({ ...track, shift });
  answers["/api/media/1/display"] = () => pending;
  if (prefer) {
    answers["/api/media/1/subtitles"] = [{ ...track, prefer: "e0" }, { ...track, id: "e0", label: "English" }];
    answers["/api/media/1/subtitles/e0.vtt"] = answers["/api/media/1/subtitles/fen.vtt"];
  }
  answers["/api/playback"] = [{ media: film(1).files[0].media, position: 150, duration: 5657,
    display: { kind: "series", title: "Old", subtitle: "S1 E2" } }];
  const t = await tv({ media: [1], answers });
  if (off) t.storage.set(off, "off");
  if (stale) await t.key("ok");
  else await t.open(1);
  assert.equal(t.screen(), "player");
  await t.answer(); await t.manifest(); await t.plays(10.15 - shift);
  return { t, identify };
}

for (const stale of [false, true]) {
  test("a 503 never authorizes automatic subtitles over Off, stale Continue " + stale, async () => {
    const { t, identify } = await pendingShow({ stale });
    assert.equal(words(t), "");
    identify(reply(503, { detail: "busy" }));
    await t.flush();
    assert.equal(words(t), "");
    assert.equal(t.asked(/\.vtt/).length, 0);
    await choose(t, "Subtitles", 1);
    assert.equal(words(t), "First");
    assert.equal(t.storage.get(realKey), "off");
    assert.equal(t.storage.has(staleKey), false);
  });
}

test("Off on the stale Continue name cannot veto a late real show", async () => {
  const { t, identify } = await pendingShow({ off: staleKey });
  assert.equal(words(t), "");
  identify(realShow);
  await t.flush();
  assert.equal(words(t), "First");
  assert.equal(t.asked(/e0.vtt/).length, 1);
  assert.equal(t.storage.get(staleKey), "off");
});

for (const off of [null, realKey]) {
  test("first manual saved ID retains its shift before identification, possible Off " + !!off, async () => {
    const { t, identify } = await pendingShow({ off, shift: .5, prefer: false, stale: false });
    await choose(t, "Subtitles", 1);
    const last = () => t.asked(/playback\/1\/tracks/).at(-1).body.subtitle;
    assert.equal(last().shift, .5);
    assert.equal(words(t), "First");
    identify(realShow);
    await t.flush();
    assert.equal(words(t), "First");
    await choose(t, "Subtitles", 0);
    await choose(t, "Subtitles", 1);
    assert.equal(last().shift, 0);
  });
}

for (const pick of [0, 1]) {
  test("manual choice persists to the real show only, row " + pick, async () => {
    const { t, identify } = await pendingShow({ off: pick ? realKey : null });
    await choose(t, "Subtitles", pick);
    const writes = () => t.asked(/playback\/1\/tracks/);
    assert.equal(writes().length, 1);
    assert.equal(writes()[0].body.subtitle.id || writes()[0].body.subtitle, pick ? "fen" : "off");
    assert.equal(t.storage.has(staleKey), false);
    identify(realShow);
    await t.flush();
    assert.equal(t.storage.get(realKey), pick ? JSON.stringify({ language: "en", forced: false }) : "off");
    assert.equal(writes().length, 1);
    assert.equal(words(t), pick ? "First" : "");
  });
}

test("another account's Off cannot delay the first cue even if identification fails", async () => {
  const { t, identify } = await pendingShow({ off: realKey.replace("viewer", "other"), stale: false });
  assert.equal(words(t), "First");
  identify(reply(503, {}));
  await t.flush();
  assert.equal(t.asked(/\.vtt/).length, 1);
});

test("a real switch resets the shift and only the last manual intent reaches the show", async () => {
  const { t, identify } = await pendingShow({ shift: .5 });
  await choose(t, "Subtitles", 1);
  const last = () => t.asked(/playback\/1\/tracks/).at(-1).body.subtitle;
  assert.equal(last().shift, .5);
  await choose(t, "Subtitles", 2);
  assert.equal(last().shift, 0);
  await choose(t, "Subtitles", 0);
  identify(realShow);
  await t.flush();
  assert.equal(t.storage.get(realKey), "off");
  assert.equal(t.storage.has(staleKey), false);
  assert.equal(words(t), "");
});

const fileShow = "cs-tv:audio:viewer:file name:subs";
const fullPick = JSON.stringify({ language: "en", forced: false });
const cueText = text => "WEBVTT\n\n00:00:10.000 --> 00:00:12.000\n" + text + "\n";

for (const manual of [false, true]) {
  test("unmatched library name cannot read or write show Off, manual " + manual, async () => {
    const group = { ...series(1, 2, "File Name"), title: null };
    let identify;
    const answers = captions(track);
    answers["/api/media/1/display"] = () => new Promise(r => { identify = r; });
    answers["/api/media/1/subtitles"] = [{ ...track, prefer: "e0" }, { ...track, id: "e0", label: "English" }];
    answers["/api/media/1/subtitles/e0.vtt"] = cueText("Dialogue");
    const t = await tv({ library: [group], answers });
    if (!manual) t.storage.set(realKey, "off");
    await t.open(1); await t.answer(); await t.manifest(); await t.plays(10.1);
    if (manual) await choose(t, "Subtitles", 0);
    assert.equal(words(t), "");
    assert.equal(t.storage.has(fileShow), false);
    identify(realShow);
    await t.flush(); await t.plays(10.2);
    assert.equal(words(t), "");
    assert.equal(t.storage.get(realKey), "off");
    assert.equal(t.asked(/playback\/1\/tracks/).length, Number(manual));
    if (!manual) assert.equal(t.asked(/\.vtt/).length, 0);
  });
}

async function signsFirst(stale, slow = false) {
  let identify, release;
  const answers = captions(null);
  answers["/api/media/1/display"] = () => new Promise(r => { identify = r; });
  answers["/api/media/1/subtitles"] = [
    { id: "e0", language: "en", label: "Signs", forced: true, auto: "same" },
    { id: "e1", language: "en", label: "English", forced: false, auto: "other" },
  ];
  answers["/api/media/1/subtitles/e0.vtt"] = slow ? () => new Promise(r => { release = r; }) : cueText("Signs");
  answers["/api/media/1/subtitles/e1.vtt"] = cueText("Dialogue");
  answers["/api/playback"] = [{ media: film(1).files[0].media, position: 150, duration: 5657,
    display: { kind: "series", title: "Old", subtitle: "S1 E2" } }];
  const t = await tv({ media: [1], answers, info: { language: "en" } });
  t.storage.set(realKey, fullPick);
  if (stale) await t.key("ok");
  else await t.open(1);
  await t.answer(); await t.manifest(); await t.plays(10.1);
  assert.equal(t.asked(/e0.vtt/).length, 1);
  if (!slow) assert.equal(words(t), "Signs");
  return { t, identify, release };
}

for (const stale of [false, true]) {
  test("full dialogue replaces provisional signs, stale Continue " + stale, async () => {
    const { t, identify } = await signsFirst(stale);
    identify(realShow);
    await t.flush();
    assert.equal(words(t), "Dialogue");
    assert.equal(t.asked(/e1.vtt/).length, 1);
    assert.equal(t.asked(/playback\/1\/tracks/).length, 0);
  });

  test("a later audio selection uses the confirmed show key, stale Continue " + stale, async () => {
    const { t, identify } = await signsFirst(stale);
    identify(realShow);
    await t.flush();
    await choose(t, "Audio", 1);
    assert.equal(t.asked(/playback\/1\/tracks/).at(-1).body.audio.language, "spa");
    assert.ok(t.storage.get(realKey.slice(0, -5)));
    assert.equal(t.storage.has(staleKey.slice(0, -5)), false);
  });
}

test("late provisional VTT cannot replace confirmed dialogue", async () => {
  const { t, identify, release } = await signsFirst(false, true);
  identify(realShow); await t.flush();
  release(cueText("Signs")); await t.flush();
  assert.equal(words(t), "Dialogue");
});

test("adjusting signs keeps that track through identification", async () => {
  const { t, identify } = await signsFirst(false);
  const rows = openSubs(t);
  layoutRows(rows);
  await t.tap("down"); await t.tap("down"); await t.tap("left");
  assert.equal(t.asked(/playback\/1\/tracks/).at(-1).body.subtitle.id, "e0");
  identify(realShow); await t.flush();
  assert.equal(t.asked(/e1.vtt/).length, 0);
  assert.equal(words(t), "Signs");
});

for (const recover of [true, false]) {
  test("identity retries are bounded and protect Off, recovery " + recover, async () => {
    const answers = captions(track);
    let calls = 0;
    answers["/api/media/1/display"] = () => ++calls === 2 && recover ? realShow : reply(503, {});
    answers["/api/media/1/subtitles/fen.vtt"] = cueText("Dialogue");
    const t = await tv({ media: [1], answers });
    t.storage.set(staleKey, "off");
    await t.open(1); await t.answer(); await t.manifest(); await t.plays(10.1);
    assert.equal(t.asked(/\.vtt/).length, 0);
    await t.advance(6500); await t.plays(10.2);
    assert.equal(words(t), recover ? "Dialogue" : "");
    if (!recover) {
      assert.match(t.document.body.textContent, /Open Subtitles to choose a track/);
      assert.equal(t.asked(/\.vtt/).length, 0);
    }
    await t.advance(12000);
    assert.equal(calls, recover ? 2 : 3);
    if (!recover) {
      await choose(t, "Subtitles", 1);
      assert.equal(words(t), "Dialogue");
    }
  });
}

for (const off of [realKey, staleKey]) {
  test("late TV metadata after the prompt respects Off on " + off, async () => {
    const { t, identify } = await pendingShow({ off });
    await t.advance(6500);
    assert.match(t.document.body.textContent, /Open Subtitles to choose a track/);
    assert.equal(t.asked(/\.vtt/).length, 0);
    identify(realShow);
    await t.flush();
    await t.plays(10.15);
    assert.equal(words(t), off === realKey ? "" : "First");
    assert.equal(t.asked(/\.vtt/).length, Number(off !== realKey));
  });
}

const guessed = { kind: "series", title: "Salt and Pepper", title_id: null };
const matched = { ...guessed, title: "Salt & Pepper", title_id: "tt7" };
const guessedKey = "cs-tv:audio:viewer:salt and pepper:subs";
const matchedKey = "cs-tv:audio:viewer:salt & pepper:subs";
async function racingDisplays(off) {
  const replies = [], answers = captions(track);
  answers["/api/media/1/display"] = () => new Promise(r => replies.push(r));
  answers["/api/media/1/subtitles/fen.vtt"] = cueText("Dialogue");
  const t = await tv({ library: [{ ...series(1, 2, guessed.title), title: null }], answers });
  t.storage.set(off, "off");
  await t.open(1); await t.answer(); await t.manifest(); await t.plays(10.1);
  await t.advance(2100);
  assert.equal(replies.length, 2);
  return { t, replies };
}
for (const originalFirst of [false, true]) {
  for (const manual of [false, true]) {
    test("filename cannot authorize captions or receive Off, original first " + originalFirst + ", manual " + manual, async () => {
      const { t, replies } = await racingDisplays(manual ? staleKey : matchedKey);
      replies[originalFirst ? 0 : 1](guessed);
      await t.flush();
      if (manual) await choose(t, "Subtitles", 0);
      assert.equal(t.storage.has(guessedKey), false, "filename received a show write");
      assert.equal(words(t), "", "filename was allowed to draw over Off");
      replies[originalFirst ? 1 : 0](matched);
      await t.flush(); await t.plays(10.2);
      assert.equal(t.storage.get(matchedKey), "off");
      assert.equal(words(t), "");
      assert.equal(t.asked(/\.vtt/).length, 0);
    });
  }
}
test("catalog first, late filename cannot take the show write", async () => {
  const { t, replies } = await racingDisplays(staleKey);
  replies[1](matched);
  await t.flush(); await t.plays(10.2);
  assert.equal(words(t), "Dialogue");
  replies[0](guessed);
  await t.flush();
  await choose(t, "Subtitles", 0);
  assert.equal(t.storage.has(guessedKey), false);
  assert.equal(t.storage.get(matchedKey), "off");
});

for (const source of ["Continue", "library", "file"]) {
  test("confirmed soundtrack at first HLS request, " + source, async () => {
    const group = series(1, 2), display = { ...realShow, title_id: group.title.id, subtitle: "S1 E1" };
    const answers = captions(null);
    answers["/api/playback"] = [{ media: group.files[0].media, position: 150, duration: 5657, display }];
    answers["/api/media/1/display"] = display;
    if (source === "file") answers["/api/playback/1"].tracks.audio = { language: "eng", title: "" };
    const t = await tv({ library: [group], answers });
    t.storage.set("cs-tv:audio:viewer:sandbox show", JSON.stringify({ language: "es", title: "" }));
    if (source === "library") await t.open(1);
    else await t.key("ok");
    assert.equal(t.screen(), "player");
    assert.match(t.sessions[0].query, source === "file" ? /&audio=0&/ : /&audio=1&/);
    await t.answer(); await t.manifest(); await t.plays(10.1);
    assert.equal(t.sessions.length, 1);
    assert.equal(t.asked(/playback\/1\/tracks/).length, 0);
  });
}
