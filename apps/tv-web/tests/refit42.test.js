// Bug #3 (clearstream-nas/docs/SUBTITLE-LIVE-FIT.md): a found track the NAS is still fitting to the soundtrack comes
// with "X-Subtitle-Timing: fitting V". The TV asks for it again every 30 s; a new V replaces the lines, and a nudge
// made before the fit keeps the line where the viewer put it. Off, another track, Next and leaving the player end the
// asks, so a late fit never lands in the wrong track or episode.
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

const stamp = (s) => new Date(s * 1000).toISOString().slice(11, 23);
// Five lines, "Line 1" at 10 s, "Line 2" at 20 s … each 5 s long, all moved `by` seconds.
const vtt = (by = 0) => "WEBVTT\n\n" + [1, 2, 3, 4, 5].map((i) =>
  `${stamp(10 * i + by)} --> ${stamp(10 * i + by + 5)}\nLine ${i}`).join("\n\n");
const cues = (by) => [1, 2, 3, 4, 5].map((i) => ({ start: 10 * i + by, end: 10 * i + by + 5, text: "Line " + i }));

test("CS.refitShift: only a nudge moves, by the median move near the playhead, in half seconds within ±30", () => {
  assert.equal(CS.refitShift(cues(0), cues(2), 12, 0), 0, "no nudge: nothing to keep");
  assert.equal(CS.refitShift(cues(0), cues(2), 12, 1), 3, "the fit moved the lines 2 s later");
  assert.equal(CS.refitShift(cues(0), cues(-1.3), 12, -0.5), -2, "rounded to half a second");
  assert.equal(CS.refitShift(cues(0), cues(40), 12, 1), 30, "never past 30 s");
  const one = [{ start: 10, end: 15, text: "Only" }];
  assert.equal(CS.refitShift(one, [{ start: 12, end: 17, text: "Only" }], 12, 1), 1, "one match is not enough");
  const moved = cues(2); moved[1].start += 20; // one odd line doesn't decide it
  assert.equal(CS.refitShift(cues(0), moved, 30, 1), 3);
  const twice = cues(0).map((c) => ({ ...c, text: "Same" }));
  assert.equal(CS.refitShift(twice, cues(2), 12, 1), 1, "a line said twice nearby can't be matched");
  assert.equal(CS.refitShift(cues(0), cues(2), 900, 1), 1, "nothing within 3 minutes of the playhead");
});

const track = { id: "fen", language: "en", forced: false, label: "English" };
const french = { id: "e1", language: "fr", forced: false, label: "French" };
// The server's answers: a found track whose file is fitting (v1) until `fit.done`, then settled (v2), 2 s later.
function server(subtitle = track, library = 1) {
  const fit = { done: false, by: 2 };
  const file = () => fit.done ? reply(200, vtt(fit.by), { "X-Subtitle-Timing": "settled v2" })
    : reply(200, vtt(0), { "X-Subtitle-Timing": "fitting v1" });
  const answers = {};
  for (let id = 1; id <= library; id++) {
    answers[`/api/playback/${id}`] = { position: 0, duration: 1300, tracks: { subtitle } };
    answers[`/api/media/${id}/subtitles`] = [track, french];
    answers[`/api/media/${id}/subtitles/fen.vtt`] = file;
    answers[`/api/media/${id}/subtitles/e1.vtt`] = "WEBVTT\n\n00:00:10.000 --> 00:00:15.000\nLigne";
  }
  return { fit, answers };
}
const words = (t) => t.H.screens.player.el.querySelector(".subs").textContent;
const asks = (t) => t.asked(/subtitles\/fen\.vtt/).length;
const saves = (t) => t.asked(/playback\/1\/tracks/).map((r) => r.body.subtitle);
function rows(t) {
  const el = t.H.screens.player.el;
  el.querySelectorAll(".osd-btn").find((b) => b.getAttribute("aria-label") === "Subtitles")._activate();
  const list = el.querySelectorAll(".menu-item");
  list.forEach((row, i) => {
    Object.defineProperty(row, "offsetTop", { value: 75 * (i + 1) });
    row.getBoundingClientRect = () => ({ left: 0, top: row.offsetTop - (row.parentNode.scrollTop || 0), width: 300, height: 75 });
  });
  return list;
}
function pick(t, word) {
  const row = rows(t).find((r) => r.textContent.includes(word));
  assert.ok(row, "a menu row with " + word);
  row._activate();
  return t.flush();
}
// Down from the picked track to the timing row, then nudge.
async function nudge(t, ...keys) {
  rows(t);
  for (let i = 0; i < 5 && !t.H.nav.current.textContent.includes("Earlier"); i++) await t.tap("down");
  assert.ok(t.H.nav.current.textContent.includes("Earlier"));
  for (const key of keys) await t.tap(key);
  await t.key("back");
}
async function start(t, at = 11) {
  await t.open(1); await t.answer(); await t.manifest(); await t.plays(at);
  t.video().pause();
  await t.flush();
}
const show = (t, at) => { const v = t.video(); v.currentTime = at; v.emit("seeked"); return t.flush(); };

test("a fitting track is asked again every 30 s; a new version replaces the lines and settled ends the asks", async () => {
  const { fit, answers } = server();
  const t = await tv({ library: [film(1)], answers });
  await start(t, 11);
  assert.equal(words(t), "Line 1");
  assert.equal(asks(t), 1);
  await t.advance(30000);
  assert.equal(asks(t), 2, "still fitting: asked again, same lines");
  assert.equal(words(t), "Line 1");
  fit.done = true;
  await t.advance(30000);
  assert.equal(asks(t), 3);
  await show(t, 11);
  assert.equal(words(t), "", "the fitted Line 1 starts at 12 s");
  await show(t, 12.5);
  assert.equal(words(t), "Line 1");
  assert.deepEqual(saves(t), [], "no nudge: nothing saved");
  await t.advance(120000);
  assert.equal(asks(t), 3, "settled: no more asks");
});

test("a nudge made before the fit lands is moved with the fit, saved, and keeps the same line on screen", async () => {
  const { fit, answers } = server();
  const t = await tv({ library: [film(1)], answers });
  await start(t, 11);
  await nudge(t, "left", "left");
  assert.equal(saves(t).at(-1).shift, 1, "the viewer's nudge: 1 s earlier");
  fit.done = true;
  await t.advance(30000);
  assert.equal(saves(t).at(-1).shift, 3, "1 s nudge + the fit's 2 s");
  assert.equal(saves(t).at(-1).id, "fen");
  await show(t, 11);
  assert.equal(words(t), "Line 1", "the line the viewer lined up stays");
  await show(t, 19.5);
  assert.equal(words(t), "Line 2");
});

test("a nudge made after the fit landed is the viewer's own and is left alone", async () => {
  const { fit, answers } = server();
  const t = await tv({ library: [film(1)], answers });
  await start(t, 13);
  fit.done = true;
  await t.advance(30000);
  await nudge(t, "left");
  assert.equal(saves(t).at(-1).shift, 0.5);
  await t.advance(120000);
  assert.equal(saves(t).at(-1).shift, 0.5);
  assert.equal(asks(t), 2);
});

for (const [how, leave] of [
  ["Off", (t) => pick(t, "Off")],
  ["another track", (t) => pick(t, "French")],
  ["leaving the player", (t) => t.key("back").then(() => t.key("back"))],
]) {
  test(how + " mid-fit: no more asks and no late swap", async () => {
    const { fit, answers } = server();
    const t = await tv({ library: [film(1)], answers });
    await start(t, 11);
    await t.advance(15000);
    await leave(t);
    const before = asks(t), saved = saves(t).length;
    fit.done = true;
    await t.advance(120000);
    assert.equal(asks(t), before, "nothing asked after " + how);
    assert.equal(saves(t).length, saved, "nothing saved after " + how);
    if (how === "another track") assert.equal(words(t), "Ligne");
    if (how === "Off") assert.equal(words(t), "");
  });
}

test("Next mid-fit: the fit of the first episode never lands in the second", async () => {
  const { fit, answers } = server(track, 2);
  answers["/api/media/2/subtitles/fen.vtt"] = reply(200, vtt(0), { "X-Subtitle-Timing": "settled v9" });
  const t = await tv({ library: [series(1, 2)], answers, info: { duration: 1300 } });
  await t.open(1); await t.answer(); await t.manifest(); await t.plays(11);
  await t.plays(1280);
  assert.ok(t.upnext().includes("Up next"));
  await t.key("ok"); await t.answer(); await t.manifest(); await t.plays(11);
  assert.equal(t.sessions.at(-1).path, "/api/media/2/hls");
  const first = t.asked(/media\/1\/subtitles\/fen/).length;
  fit.done = true;
  await t.advance(120000);
  assert.equal(t.asked(/media\/1\/subtitles\/fen/).length, first, "episode 1's track is not asked again");
  assert.equal(t.asked(/media\/2\/subtitles\/fen/).length, 1, "episode 2 is settled: asked once");
  assert.equal(words(t), "Line 1");
});

test("settled on the first answer, or an older server with no header: asked once", async () => {
  for (const timing of ["settled v1", null]) {
    const answers = server().answers;
    answers["/api/media/1/subtitles/fen.vtt"] = reply(200, vtt(0), timing ? { "X-Subtitle-Timing": timing } : {});
    const t = await tv({ library: [film(1)], answers });
    await start(t, 11);
    await t.advance(120000);
    assert.equal(asks(t), 1, String(timing));
    assert.equal(words(t), "Line 1");
  }
});
