// 12-26 (clearstream-nas/docs/TV-FINDING-AND-PLAYER.md, "Subtitles stay readable over the peek"): on the Nebula, ◀/▶
//   with the controls off shows the bar alone (the "peek"). The words stayed at 80 px from the bottom, under the
//   peek's 92 % black, and all but vanished for the peek's 2.5 s; a two- or three-line cue also ran into the bar. Now
//   the words lift to where the open controls put them (330 px), and nothing in the row moves. Rendered through the
//   whole app (tv_harness) and pressed, with no console error.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { tv, film } = require("./tv_harness.js");

const css = fs.readFileSync(path.join(__dirname, "..", "www", "css", "tv.css"), "utf8");

async function app(options) {
  const said = [];
  const c = Object.assign({}, console, { error: (...a) => said.push(a.join(" ")), warn: (...a) => said.push(a.join(" ")) });
  const t = await tv(Object.assign({}, options, { globals: { console: c } }));
  t.said = said;
  return t;
}
const playerEl = (t) => t.H.screens.player.el;

test("◀/▶ with the controls off peeks the bar alone, and tv.css lifts the words above it", async () => {
  const t = await app({ library: [film(1)] });
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(60);
  await t.advance(6000); // the controls hide after 5 s of playing
  const p = playerEl(t);
  assert.equal(p.classList.contains("osd-on"), false, "the controls are off");
  await t.tap("right");
  assert.equal(p.classList.contains("osd-peek"), true, "▶ shows the bar (the peek)");
  assert.equal(p.classList.contains("osd-on"), false, "and only the bar: the row stays hidden");
  assert.ok(p.querySelector(".subs"), "the subtitle layer is drawn");
  // What tv.css does with that class (the harness draws no CSS; real Chrome and the Nebula are in the docs).
  assert.ok(/\.player\.osd-on \.subs, \.player\.osd-peek \.subs \{ bottom: 330px; \}/.test(css),
    "the peek lifts the words exactly as the open controls do, above the 330 px bar");
  assert.ok(/\.player\.osd-peek:not\(\.osd-on\) \.osd-buttons \{ visibility: hidden; \}/.test(css),
    "the row keeps its place, hidden: no button moves");
  assert.ok(/\.subs \{[^}]*transition: bottom \.2s;/.test(css), "the lift glides, as it does for the controls");
  await t.advance(8000);
  assert.equal(p.classList.contains("osd-peek"), false, "after 2.5 s the bar goes and the words come back down");
  assert.deepEqual(t.said, [], "no console error");
});
