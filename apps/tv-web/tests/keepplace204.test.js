// #204 (clearstream-nas/docs/STREAMING.md "Day 47: the place through an engine restart"). The proof run of Dec 26: the
// download engine left under a playing copy that was still downloading; hls.js's recoverMediaError emptied the element
// (0:00, readyState 0) and the web page saved 0:00 over the film's place (the NAS kept it, 204). The TV has the same
// hls.js and save shape: a pause on the emptied element forces a save, and now() read the element's 0:00.
// A  emptied under a playing film: nothing below the place is saved; the re-attached element goes back to the place
// B  a re-attach that reads 0:00 while ready (length unknown): still nothing below the place
// C  Start over (the player's button) during the hold: 0:00 is saved, the viewer's choice
// D  the element won't play again: the reload starts at the place, never at 0:00
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film } = require("./tv_harness.js");

const SPOT = 40;
const ENDED = (t) => ({ fatal: false, type: t.Hls.ErrorTypes.MEDIA_ERROR, details: "bufferAppendError", sourceBufferName: "video",
  error: new Error("video SourceBuffer error. MediaSource readyState: ended"), frag: { start: SPOT + 4, duration: 4 },
  errorAction: { action: 5, flags: 0, resolved: true } });

async function playing() {
  const t = await tv({ library: [film(1)] });
  await t.open(1);
  await t.answer();
  await t.manifest();
  t.video().duration = 5400;
  await t.plays(SPOT);
  await t.advance(1000);
  return t;
}
// recoverMediaError: detached and attached again (paused at 0:00, readyState 0, length unknown), the error, `emptied`,
// then the ticks the proof saw before the PUT: a timeupdate and a pause on the emptied element, and 6 s of clock.
async function emptied(t, { pause = true } = {}) {
  const v = Object.assign(t.video(), { paused: true, readyState: 0, currentTime: 0, duration: NaN });
  t.client().raise(ENDED(t));
  await t.flush();
  v.emit("emptied"); v.emit("timeupdate");
  if (pause) v.emit("pause"); // a pause forces a save at once (the hardest case); Chrome's load algorithm sends none
  await t.flush();
  await t.advance(6000, { answer: false });
}
const positions = (t, from) => t.saves().slice(from).map((r) => r.body.position);
const below = (t, from) => positions(t, from).filter((p) => p < SPOT - 1);
function button(t, name) {
  let root = t.video();
  while (root.parentNode) root = root.parentNode;
  return root.querySelectorAll(".osd-btn").find((b) => b.getAttribute("aria-label") === name);
}

test("A. emptied under a playing film: nothing below the place is saved, and the re-attached element goes back there (before: 0:00 saved)", async () => {
  const t = await playing();
  const from = t.saves().length;
  await emptied(t);
  assert.deepEqual(below(t, from), [], `no save below the place while emptied: ${positions(t, from)}`);
  const v = t.video();
  Object.assign(v, { readyState: 4, duration: 5400, currentTime: 0 });
  v.emit("loadedmetadata");
  await t.flush();
  assert.ok(Math.abs(v.currentTime - SPOT) <= 1, `sent back to the place: ${v.currentTime}`);
  v.paused = false; v.emit("playing");
  for (let s = SPOT + 1; s <= SPOT + 8; s++) { v.currentTime = s; v.emit("timeupdate"); await t.advance(1000, { answer: false }); }
  v.paused = true; v.emit("pause"); await t.flush();
  assert.deepEqual(below(t, from), [], `still nothing below: ${positions(t, from)}`);
  assert.ok(positions(t, from).some((p) => p >= SPOT + 5), `saves go on from the place: ${positions(t, from)}`);
});

test("B. a re-attach that reads 0:00 while ready: nothing below the place is saved until playback is back there", async () => {
  const t = await playing();
  const from = t.saves().length;
  await emptied(t);
  const v = t.video();
  Object.assign(v, { readyState: 4, currentTime: 0 }); // its length not known yet: no seek back from loadedmetadata
  v.emit("loadedmetadata"); v.paused = false; v.emit("playing");
  for (let s = 1; s <= 8; s++) { v.currentTime = s; v.emit("timeupdate"); await t.advance(1000, { answer: false }); }
  v.paused = true; v.emit("pause"); await t.flush(); await t.advance(6000, { answer: false });
  assert.deepEqual(below(t, from), [], `no save below the place: ${positions(t, from)}`);
});

test("C. Start over during the hold: 0:00 is saved", async () => {
  const t = await playing();
  await emptied(t);
  const v = t.video();
  Object.assign(v, { readyState: 4, duration: 5400, currentTime: 0 });
  v.emit("loadedmetadata"); await t.flush();
  const from = t.saves().length;
  const restart = button(t, "Start over");
  assert.ok(restart && restart._activate, "the player has its Start over button");
  restart._activate();
  await t.flush();
  v.emit("seeked"); v.emit("timeupdate"); v.paused = true; v.emit("pause");
  await t.flush(); await t.advance(1000, { answer: false });
  const last = t.saves().pop();
  assert.ok(last && last.body.position < 1, `0:00 is the saved point: ${positions(t, from)}`);
});

test("D. the element won't play again: the reload starts at the place, never at 0:00", async () => {
  const t = await playing();
  t.video().play = () => Promise.resolve(); // it takes nothing: stays paused
  const from = t.saves().length;
  await emptied(t, { pause: false });
  const v = t.video(); // re-attached at 0:00, ready; the app sends it to the place, but it won't play
  Object.assign(v, { readyState: 4, duration: 5400, currentTime: 0 });
  ["loadedmetadata", "seeking", "seeked", "canplay"].forEach((e) => v.emit(e));
  await t.flush();
  await t.advance(8000, { answer: false });
  assert.ok(t.sessions.length >= 2, "it loads again");
  for (const s of t.sessions.slice(1)) assert.match(s.query, /^start=(39|40|41)\./, `a load at the place: ${s.query}`);
  assert.deepEqual(below(t, from), [], `no save below the place: ${positions(t, from)}`);
});
