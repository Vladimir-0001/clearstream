// Day 47 (clearstream-nas/docs/STREAMING.md "Day 47: engine restart mid-play"): the download engine restarted under a
// playing film, the NAS closed the stream early, the MediaSource ended and hls.js refused the next append
// ("bufferAppendError … MediaSource readyState: ended", not fatal). hls.js settles that BEFORE the app's listener (its
// onErrorOut, registered as hls.js is made): recoverMediaError detaches the element and attaches it again, so the app
// hears the error on an element already paused at 0:00 (no "pause" event), then `emptied` and the seek back to the spot
// (real Chrome: clearstream-nas/tests/d47_ended_browser.cjs). In Chrome the web player then sat on a still picture until
// Play (2 of 3 runs); the TV has the same hls.js and listener shape. The fake hls.js has no MediaSource: the element's
// pause at 0:00 and its `emptied` stand for the re-attach, in that order.
// A  playing: after the re-attach it plays on by itself, nothing loaded again, no words
// B  it won't play: within 3 s "Loading this part again…", then a session at the spot
// C  the viewer paused before the error: stays paused, nothing loaded
// D  the viewer pauses right after the re-attach: stays paused, nothing loaded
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
  await t.plays(SPOT);
  await t.advance(1000);
  return t;
}
// hls.js's recoverMediaError before the listener (the element paused at 0:00, no "pause" event), then the error, then
// `emptied` and the element back at the spot, ready.
async function ended(t) {
  const v = t.video();
  Object.assign(v, { paused: true, readyState: 0, currentTime: 0 });
  t.client().raise(ENDED(t));
  await t.flush();
  v.emit("emptied");
  await t.flush();
  Object.assign(v, { readyState: 4, currentTime: SPOT });
  ["loadedmetadata", "seeking", "seeked", "canplay"].forEach((e) => v.emit(e));
  await t.flush();
}

test("A. the stream ended under a playing film: after hls.js re-attaches it, it plays on by itself (before: a still picture)", async () => {
  const t = await playing();
  await ended(t);
  await t.advance(4000);
  assert.equal(t.video().paused, false, "it plays on");
  assert.equal(t.sessions.length, 1, "nothing loaded again");
  assert.doesNotMatch(t.note(), /Loading this part again|can’t be played/, `no words: ${t.note()}`);
});

test("B. the re-attached element won't play: within 3 s \"Loading this part again…\", then a session at the spot", async () => {
  const t = await playing();
  t.video().play = () => Promise.resolve(); // it takes nothing: stays paused
  await ended(t);
  await t.advance(3100, { answer: false });
  assert.equal(t.note(), "Loading this part again…");
  await t.advance(2000, { answer: false });
  assert.equal(t.sessions.length, 2, "one session again");
  assert.match(t.sessions[1].query, /^start=40\.00/, "at the spot");
});

test("C. the viewer paused before the error: it stays paused, nothing loaded, no words", async () => {
  const t = await playing();
  await t.key("pause");
  assert.equal(t.video().paused, true);
  await ended(t);
  await t.advance(6000);
  assert.equal(t.video().paused, true, "still paused");
  assert.equal(t.sessions.length, 1, "nothing loaded");
  assert.doesNotMatch(t.note(), /Loading this part again/);
});

test("D. the viewer pauses right after the re-attach: it stays paused, nothing loaded", async () => {
  const t = await playing();
  await ended(t);
  assert.equal(t.video().paused, false, "it played on");
  await t.advance(1000);
  await t.key("pause");
  await t.advance(6000);
  assert.equal(t.video().paused, true, "still paused");
  assert.equal(t.sessions.length, 1, "nothing loaded");
});
