// U6-1 (day 6 user team; clearstream-nas/docs/PLAY-NOW.md "Day 6: a paused film stays paused after a restart"): the
// viewer paused, the server restarted, and the TV said "Reconnecting…", started a new session at the spot and played
// on by itself (20 s later `paused: False` at t 212.7). Every new session of a viewing now keeps the viewer's pause:
// a reconnect, its encoder stopping, another screen, the TV's own player; the note then says it is ready and paused.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film } = require("./tv_harness.js");

const ended = { status: 404, getResponseHeader: (k) => (k.toLowerCase() === "x-clearstream-ended" ? "encoder" : null) };
const stopped = { status: 404, getResponseHeader: (k) => (k.toLowerCase() === "x-clearstream-stopped" ? "account" : null) };
const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" });

async function pausedAt(options = {}, at = 40) {
  const t = await tv({ library: [film(1)], ...options });
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(at);
  await t.key("pause");
  assert.equal(t.video().paused, true, "the viewer paused");
  return t;
}
// The restarted server: the session is gone, hls.js gives up on it (no header: a lost connection).
async function restart(t) {
  t.client().raise({ fatal: true, type: t.Hls.ErrorTypes.NETWORK_ERROR, details: "fragLoadError" });
  await t.flush();
  assert.equal(t.note(), "Reconnecting…");
  await t.advance(1000);
}

test("U6-1: paused, the server restarts: the new session is ready at the spot and stays paused", async () => {
  const t = await pausedAt();
  const v = t.video();
  const plays = v.plays;
  await restart(t);
  assert.equal(t.sessions.length, 2);
  assert.match(t.sessions[1].query, /^start=40\.00&audio=0/, "where it was paused");
  v.currentTime = 0; // the new session's element (event timeline: it starts at its own 0)
  await t.manifest();
  assert.equal(v.plays, plays, "no play() of its own");
  assert.equal(v.paused, true);
  assert.equal(t.spinner(), false, "nothing looks stuck");
  assert.equal(t.note(), "Ready. Paused at 0:40.", "no Reconnecting… once it has reconnected");
  await t.advance(20000);
  assert.equal(v.paused, true, "still paused 20 s later");
  assert.equal(t.sessions.length, 2, "and not counted as stalled: no more starts");
  await t.key("playpause");
  assert.equal(v.paused, false, "the viewer's Play plays it");
  await t.plays(0);
  assert.equal(t.note(), "");
});

test("U6-1, as the sandbox run: native VOD timeline; a Back before hls.js reaches the spot keeps the point", async () => {
  const t = await pausedAt({ session: vod, position: 200 }, 197.93);
  const v = t.video();
  const plays = v.plays;
  await restart(t);
  assert.match(t.sessions[1].query, /^start=197\.93&audio=0&native_vod=true/);
  v.currentTime = 0; // hls.js seeks to its startPosition a little after the manifest
  await t.manifest();
  assert.equal(v.plays, plays);
  assert.equal(t.note(), "Ready. Paused at 3:17.");
  await t.key("back");
  const points = t.saves().map((r) => r.body.position);
  assert.ok(points.length && points.every((p) => p > 197), `never 0:00: ${points}`);
});

test("U6-1: once hls.js is at the spot, its point is saved again", async () => {
  const t = await pausedAt({ session: vod, position: 200 }, 197.93);
  const v = t.video();
  await restart(t);
  v.currentTime = 0;
  await t.manifest();
  v.currentTime = 197.93;
  v.emit("seeked");
  await t.flush();
  await t.advance(20000);
  assert.equal(v.paused, true);
  await t.key("back");
  assert.equal(t.screen(), "home");
  assert.ok(t.saves().every((r) => r.body.position > 197));
});

test("U6-1: its encoder stopped while paused: a new start there, still paused, and no damage card", async () => {
  const t = await pausedAt();
  const v = t.video();
  const plays = v.plays;
  v.ranges = [[30, 40.2]]; // paused where what it holds runs out
  t.client().fire(t.Hls.Events.LEVEL_LOADED, { details: { live: true, edge: 41, fragments: [] } });
  t.client().raise({ fatal: true, type: t.Hls.ErrorTypes.NETWORK_ERROR, details: "levelLoadError", networkDetails: ended });
  await t.flush();
  assert.equal(t.sessions.length, 2);
  assert.equal(t.note(), "Your library stopped preparing the film at 0:41. Starting it again…");
  await t.answer();
  v.currentTime = 0;
  v.ranges = [];
  await t.manifest();
  assert.equal(v.plays, plays);
  assert.equal(v.paused, true);
  assert.equal(t.note(), "Ready. Paused at 0:40.");
  await t.advance(60000);
  assert.equal(t.document.body.querySelector(".modal"), null, "a pause is no damage");
  assert.equal(t.sessions.length, 2);
});

test("U6-1: its encoder stopped with a minute held while paused: nothing happens until the viewer plays", async () => {
  const t = await pausedAt();
  const v = t.video();
  v.ranges = [[30, 100]];
  t.client().raise({ fatal: true, type: t.Hls.ErrorTypes.NETWORK_ERROR, details: "levelLoadError", networkDetails: ended });
  await t.flush();
  await t.advance(60000);
  assert.equal(t.sessions.length, 1, "what is held is still there to play");
  assert.equal(t.note(), "");
  assert.equal(v.paused, true);
});

test("U6-1: another screen took the session while paused: the new start stays paused", async () => {
  const t = await pausedAt();
  const v = t.video();
  const plays = v.plays;
  t.client().raise({ fatal: false, type: t.Hls.ErrorTypes.NETWORK_ERROR, networkDetails: stopped });
  await t.flush();
  await t.answer();
  v.currentTime = 0;
  await t.manifest();
  assert.equal(v.plays, plays);
  assert.equal(v.paused, true);
  assert.equal(t.spinner(), false);
});

test("U6-1: the TV's own player, paused, reconnects paused", async () => {
  const t = await tv({ library: [film(1)], mse: false });
  t.document.nativeHls = true;
  await t.open(1);
  await t.answer();
  const v = t.video();
  v.emit("loadedmetadata");
  await t.flush();
  await t.plays(40);
  await t.key("ok"); // the OSD is hidden: OK pauses
  assert.equal(v.paused, true);
  const plays = v.plays;
  v.error = { code: 2 };
  v.emit("error");
  await t.flush();
  await t.advance(1000);
  assert.equal(t.sessions.length, 2);
  v.error = null;
  v.emit("loadedmetadata");
  await t.flush();
  assert.equal(v.plays, plays);
  assert.equal(v.paused, true);
  assert.equal(t.note(), "Ready. Paused at 0:40.");
});

// The sandbox run of this fix: a "waiting" just before the viewer paused kept the spinner turning over a paused film
// with 2:36 held, as if it were stuck.
test("U6-1: a paused film shows no spinner; a picture that moves again ends a waiting one", async () => {
  const t = await tv({ library: [film(1)] });
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(40);
  const v = t.video();
  v.emit("waiting");
  await t.flush();
  assert.equal(t.spinner(), true, "waiting for data");
  v.currentTime = 40.3;
  v.emit("timeupdate"); // it moves on, and no "playing" came
  await t.flush();
  assert.equal(t.spinner(), false);
  v.emit("waiting");
  await t.key("pause");
  assert.equal(t.spinner(), false, "paused: nothing to wait for");
});

test("not paused: a reconnect still plays on by itself", async () => {
  const t = await tv({ library: [film(1)] });
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(40);
  await t.key("pause");
  await t.key("play"); // paused and played again: the viewer's last word is Play
  const plays = t.video().plays;
  await restart(t);
  await t.manifest();
  assert.equal(t.video().plays, plays + 1);
});
