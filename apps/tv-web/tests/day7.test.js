// Day 7, apps team (clearstream-nas/docs/PLAY-NOW.md "Day 7: apps").
// 1. A pause from outside the app (a webOS overlay, the system's media keys) while the film plays is the viewer's, as
//    the remote's is: day 6 kept only the remote's, so a reload after such a pause (a restarted server) played.
// 2. The damage card reports its spot to library health (POST /diagnostic, event "damaged"), as the web player does,
//    so the title page warns before Play on every screen of the household.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const ENDED = { "x-clearstream-ended": "encoder" };
const ended = { status: 404, getResponseHeader: (k) => (k.toLowerCase() === "x-clearstream-ended" ? "encoder" : null) };
const modal = (t) => t.document.body.querySelector(".modal");

async function playing(options = {}, at = 40) {
  const t = await tv({ library: [film(1)], ...options });
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(at);
  return t;
}
// The restarted server: the session is gone, hls.js gives up on it (no header: a lost connection).
async function restart(t) {
  t.client().raise({ fatal: true, type: t.Hls.ErrorTypes.NETWORK_ERROR, details: "fragLoadError" });
  await t.flush();
  assert.equal(t.note(), "Reconnecting…");
  await t.advance(1000);
}

test("an overlay pauses the element: a restart after it stays paused, ready at the spot", async () => {
  const t = await playing();
  const v = t.video();
  v.pause(); // not through the app: the TV's overlay (webOS Home, settings) paused the element
  assert.equal(v.paused, true);
  const plays = v.plays;
  await restart(t);
  assert.equal(t.sessions.length, 2);
  assert.match(t.sessions[1].query, /^start=40\.00&audio=0/);
  v.currentTime = 0;
  await t.manifest();
  assert.equal(v.plays, plays, "no play() of its own");
  assert.equal(v.paused, true);
  assert.equal(t.note(), "Ready. Paused at 0:40.");
  assert.equal(t.spinner(), false);
  await t.advance(20000);
  assert.equal(v.paused, true, "still paused 20 s later");
  await t.key("playpause");
  assert.equal(v.paused, false, "the remote's Play plays it");
});

test("the system resumes the element after its overlay: a restart then plays on", async () => {
  const t = await playing();
  const v = t.video();
  v.pause();
  v.play(); // the overlay closed and the TV played the element again, not the app
  const plays = v.plays;
  await restart(t);
  await t.manifest();
  assert.equal(v.plays, plays + 1, "the new session plays");
});

test("guards: the app's own pauses are no viewer's (a reload while playing plays; the download limit)", async () => {
  const t = await playing();
  const v = t.video();
  const plays = v.plays;
  await restart(t); // load() pauses the playing element itself
  await t.manifest();
  assert.equal(v.plays, plays + 1, "a playing film reconnects playing");
  await t.plays(0);
  await restart(t); // and again: the first reload left nothing behind
  await t.manifest();
  assert.equal(v.plays, plays + 2);

  const u = await playing({ info: { downloading: { playable_seconds: 120 } } }, 30);
  const w = u.video();
  w.currentTime = 119;
  w.emit("timeupdate"); // the download limit: the app pauses
  await u.flush();
  assert.equal(w.paused, true);
  assert.match(u.note(), /^Still downloading/);
  const before = w.plays;
  await restart(u);
  await u.manifest();
  assert.equal(w.plays, before + 1, "not the viewer's pause: the reload plays");
});

test("a real browser drops the load's own \"pause\" event: the next outside pause still counts", async () => {
  const t = await playing();
  const v = t.video();
  const pause = v.pause;
  v.pause = function () { this.paused = true; }; // Chrome: hls.js's detach (media load) cancels the queued event
  await restart(t);
  v.pause = pause;
  await t.manifest();
  await t.plays(0);
  v.pause(); // the overlay, after the reload
  await restart(t);
  await t.manifest();
  assert.equal(v.paused, true, "the viewer's pause, though the load's own pause never fired its event");
  assert.equal(t.note(), "Ready. Paused at 0:40.");
});

test("core: which element pauses are the viewer's", () => {
  assert.equal(CS.outsidePause({ own: false, started: true, ended: false, error: null }), true, "an overlay");
  assert.equal(CS.outsidePause({ own: true, started: true, ended: false, error: null }), false, "the app's own");
  assert.equal(CS.outsidePause({ own: false, started: true, ended: true, error: null }), false, "the film's end");
  assert.equal(CS.outsidePause({ own: false, started: false, ended: false, error: null }), false, "before the picture");
  assert.equal(CS.outsidePause({ own: false, started: true, ended: false, error: { code: 3 } }), false, "a failed element");
});

// ---------- the damage card reports to library health

// The encoder of the current load stops (its live playlist listed to `listed` s of film), as encoder.test.js.
async function stops(t, listed) {
  const start = +/start=([\d.]+)/.exec(t.sessions[t.sessions.length - 1].query)[1];
  t.client().fire(t.Hls.Events.LEVEL_LOADED, { details: { live: true, edge: listed - start, fragments: [] } });
  t.client().raise({ fatal: true, type: t.Hls.ErrorTypes.NETWORK_ERROR, details: "levelLoadError", networkDetails: ended });
  await t.flush();
}
const reports = (t) => t.asked(/\/api\/media\/1\/diagnostic$/).map((r) => r.body).filter((b) => b.event === "damaged");

test("the damage card (two stops) reports its spot once, with the encoder as the trigger", async () => {
  const t = await playing();
  await stops(t, 51);
  await t.answer();
  await t.manifest();
  await t.plays(0);
  assert.deepEqual(reports(t), [], "one stop is no damage");
  await stops(t, 53.6);
  assert.ok(modal(t));
  const [r] = reports(t);
  assert.equal(reports(t).length, 1);
  assert.deepEqual({ damaged_at: r.damaged_at, trigger: r.trigger, reason: r.reason, engine: r.engine, native: r.native },
    { damaged_at: 53, trigger: "encoder", reason: "encoder_twice", engine: "mse", native: false }, "the card's 0:53");
  assert.equal(typeof r.agent, "string");
  assert.ok(r.agent.startsWith("Clearstream TV "));
  // Back and Play the same film again: the same spot, a new viewing, a new report (the server merges near spots).
  await t.key("right");
  await t.key("ok");
  assert.equal(reports(t).length, 1, "Back sends nothing");
});

test("a start again the NAS can't convert (422) reports the spot as refused", async () => {
  const t = await tv({ library: [film(1)], position: 300,
    playlist: (_url, i) => (i === 0 ? { status: 404, headers: ENDED } : { status: 200 }),
    session: (r, i) => (i === 1 ? Object.assign(new Error("This file couldn’t be converted."), { status: 422 })
      : { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: +/start=([\d.]+)/.exec(r.query)[1], timeline: "event" }) });
  await t.open(1);
  await t.answer();
  await t.answer();
  assert.ok(modal(t));
  const got = reports(t);
  assert.equal(got.length, 1);
  assert.equal(got[0].damaged_at, 297);
  assert.equal(got[0].reason, "encoder_refused");
  assert.equal(got[0].trigger, "encoder");
});

test("core: the report's body is what the server's PlaybackDiagnostic accepts", () => {
  assert.deepEqual(CS.damageReport(53.9, false, { mode: "transcode" }),
    { mode: "transcode", event: "damaged", damaged_at: 53, trigger: "encoder", reason: "encoder_twice" });
  assert.equal(CS.damageReport(51, true).reason, "encoder_refused");
  assert.equal(CS.damageReport(NaN, false), null);
  assert.equal(CS.damageReport(-1, false), null);
  assert.equal(CS.damageReport(null, false), null);
  // The server bounds these (app/routers/media.py PlaybackDiagnostic): trigger 16, reason 40 characters.
  assert.ok("encoder".length <= 16 && "encoder_refused".length <= 40);
});
