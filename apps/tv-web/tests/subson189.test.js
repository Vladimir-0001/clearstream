// #189 (docs/TV-FINDING-AND-PLAYER.md "Subtitles say they are on"): on the TV, a hard-of-hearing viewer picked
// Subtitles, the menu closed, and nothing said they were on. Now the viewer's own pick is said for 3 s in the player's
// small top-left note once the track has really loaded, and the Subtitles button stays lit (the Quality (Lower) ring)
// with "Subtitles on" under it while a track shows. Automatic picks say nothing, and which track is on never changes.
// Primitive asserts only: never assert on a fake-DOM element.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film, reply } = require("./tv_harness.js");

const track = { id: "fen", language: "en", forced: false, label: "English" };
const VTT = "WEBVTT\n\n00:00:10.100 --> 00:00:10.200\nFirst\n\n00:00:10.300 --> 00:00:10.900\nNext";
const server = (subtitle, vtt = VTT) => ({
  "/api/playback/1": { position: 0, duration: 5657, tracks: subtitle === undefined ? {} : { subtitle } },
  "/api/media/1/subtitles": [track],
  "/api/media/1/subtitles/fen.vtt": vtt,
});
const btn = (t) => t.H.screens.player.el.querySelectorAll(".osd-btn").find((b) => b.getAttribute("aria-label") === "Subtitles");
const lit = (t) => btn(t).classList.contains("on");
const cap = (t) => btn(t).querySelector(".cap").textContent;
const menuShown = (t) => {
  const m = t.H.screens.player.el.querySelector(".menu");
  return !!m && !m.classList.contains("hidden");
};
async function choose(t, index) {
  btn(t)._activate();
  t.H.screens.player.el.querySelectorAll(".menu-item")[index]._activate();
  await t.flush();
}
async function playing(answers) {
  const t = await tv({ library: [film(1)], answers });
  await t.open(1); await t.answer(); await t.manifest(); await t.plays(5);
  return t;
}

test("walked moment: she picks English, the menu closes, and the TV says subtitles are on, briefly", async () => {
  const t = await playing(server("off"));
  assert.equal(lit(t), false);
  assert.equal(cap(t), "Subtitles");
  await choose(t, 1);
  assert.equal(menuShown(t), false, "the menu closes as before");
  assert.equal(t.note(), "Subtitles on: English");
  assert.equal(lit(t), true, "the button stays lit while they are on");
  assert.equal(cap(t), "Subtitles on");
  assert.equal(btn(t).getAttribute("aria-label"), "Subtitles", "the name the remote's reach and tests know is kept");
  assert.equal(t.asked(/playback\/1\/tracks/).at(-1).body.subtitle.id, "fen", "her pick is kept as before");
  await t.advance(3100);
  assert.equal(t.note(), "", "gone after 3 s: the picture is covered only briefly");
  assert.equal(lit(t), true);
});

test("Off says so and the button goes back to plain", async () => {
  const t = await playing(server("off"));
  await choose(t, 1);
  await t.advance(3100);
  await choose(t, 0);
  assert.equal(t.note(), "Subtitles off");
  assert.equal(lit(t), false);
  assert.equal(cap(t), "Subtitles");
  assert.equal(t.asked(/playback\/1\/tracks/).at(-1).body.subtitle, "off");
});

test("a track the TV turned on by itself is lit but not announced, and stays on", async () => {
  const t = await playing(server({ ...track, shift: 0 }));
  assert.equal(t.note(), "", "nothing said for an automatic pick");
  assert.equal(lit(t), true);
  assert.equal(cap(t), "Subtitles on");
  assert.equal(t.asked(/subtitles\/fen\.vtt/).length, 1, "the same track loads as before");
});

test("a track that can't be read never says on: the usual error and a plain button", async () => {
  const t = await playing(server("off", reply(404, { detail: "No English subtitles were found" })));
  await choose(t, 1);
  assert.notEqual(t.note(), "Subtitles on: English");
  assert.equal(lit(t), false);
  assert.equal(cap(t), "Subtitles");
});

test("a track's own warning, shown as its first line plays, is never covered by the confirmation", async () => {
  const WARN = "These subtitles may be out of sync";
  const t = await playing(server("off", reply(200, VTT, { "X-Subtitle-Warning": WARN })));
  await t.plays(10.15);
  await choose(t, 1);
  assert.equal(t.note(), WARN, "the warning says more than 'on'");
  assert.equal(lit(t), true);
});
