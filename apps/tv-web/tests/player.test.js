// The TV app's player, run whole through tests/tv_harness.js (day 5): what the viewer sees and what the app asks
// the server, from pressing a card to Back, through dropped connections, a busy server, another screen taking the
// session, a download still in progress and the next episode.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film, series, reply } = require("./tv_harness.js");

const stopped = { status: 404, getResponseHeader: (k) => (k.toLowerCase() === "x-clearstream-stopped" ? "account" : null) };

async function playing(options = {}, at = 0) {
  const t = await tv({ library: [film(1)], ...options });
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(at);
  return t;
}

test("a film resumes at its saved point: one session ask, hls.js on its playlist, the start reported", async () => {
  const t = await tv({ library: [film(1)], position: 600 });
  assert.equal(t.screen(), "home");
  await t.open(1);
  assert.equal(t.screen(), "player");
  assert.equal(t.title(), "Sandbox Test Film");
  assert.ok(t.spinner(), "the spinner shows while the session is prepared");
  assert.deepEqual(t.sessions.map((r) => r.query), ["start=597.00&audio=0&native_vod=true&keep=1"], "3 s before the point");
  await t.answer();
  assert.equal(t.client().source, "/api/media/hls/s0/index.m3u8");
  assert.equal(t.asked(/index\.m3u8$/).length, 1, "the playlist is checked once before hls.js gets it");
  await t.manifest();
  assert.equal(t.video().plays, 1);
  await t.plays(0);
  assert.equal(t.spinner(), false);
  const [start] = t.asked(/\/api\/media\/1\/diagnostic$/);
  assert.equal(start.body.event, "start");
  assert.equal(start.body.position, 597, "event timeline: the session's start plus the element's time");
  assert.equal(start.body.engine, "mse");
  assert.match(start.body.agent, /^Clearstream TV 0\.1\.0 \(webos\)/);
});

test("Back closes the player: the point is saved, the session ended, Home again", async () => {
  const t = await playing({ position: 600 }, 30);
  await t.key("back");
  assert.equal(t.screen(), "home");
  assert.deepEqual(t.saves().map((r) => r.body.position), [627], "sent once (day 5: it was sent three times)");
  assert.equal(t.asked(/^\/api\/media\/hls\/s0$/).filter((r) => r.method === "DELETE").length, 1);
  assert.equal(t.client().destroyed, true);
});

test("a dropped connection says Reconnecting…, starts again where it was, and backs off", async () => {
  const t = await playing({}, 40);
  const waits = [];
  for (let i = 0; i < 4; i++) {
    const asked = t.sessions.length;
    t.client().raise({ fatal: true, type: t.Hls.ErrorTypes.NETWORK_ERROR, details: "fragLoadError" });
    await t.flush();
    assert.equal(t.note(), "Reconnecting…");
    const from = t.now();
    while (t.sessions.length === asked) await t.advance(250, { answer: false });
    waits.push(t.now() - from);
    assert.match(t.sessions.at(-1).query, /^start=40\.00&audio=0/, "from where the picture was");
    await t.answer();
    await t.manifest();
    await t.plays(0);
    assert.equal(t.note(), "", "gone by the time the picture plays");
  }
  assert.deepEqual(waits, [1000, 1000, 2000, 4000]);
});

test("another screen took the session: one new start at once, however many 404s, and no Reconnecting…", async () => {
  const t = await playing({}, 12);
  const hls = t.client();
  for (let i = 0; i < 3; i++) hls.raise({ fatal: false, type: t.Hls.ErrorTypes.NETWORK_ERROR, networkDetails: stopped });
  await t.flush();
  assert.equal(t.sessions.length, 2, "one restart for the load, not one per 404");
  assert.match(t.sessions[1].query, /^start=12\.00/);
  assert.equal(t.note(), "");
  assert.equal(t.asked(/^\/api\/media\/hls\/s0$/).length, 0, "a stopped session isn't deleted again");
});

test("a busy server (503) says so and tries again until a session starts", async () => {
  const busy = Object.assign(new Error("busy"), { status: 503 });
  const t = await tv({ library: [film(1)], session: (r, i) => (i < 2 ? busy : { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "event" }) });
  await t.open(1);
  await t.answer();
  assert.equal(t.note(), "The server is busy with other films. Starting in a moment…");
  await t.advance(1000);
  assert.equal(t.sessions.length, 2);
  assert.ok(t.spinner(), "still preparing");
  assert.equal(t.note(), "The server is busy with other films. Starting in a moment…", "and still saying so");
  await t.advance(1000);
  assert.equal(t.sessions.length, 3);
  await t.manifest();
  await t.plays(0);
  assert.equal(t.note(), "");
});

test("a refusal (409) on the first ask shows the server's words and is not retried", async () => {
  const refused = Object.assign(new Error("Your account is already playing on 2 other screens."), { status: 409 });
  const t = await tv({ library: [film(1)], session: () => refused });
  await t.open(1);
  await t.answer();
  assert.equal(t.note(), "Your account is already playing on 2 other screens.");
  assert.equal(t.spinner(), false);
  await t.advance(60000);
  assert.equal(t.sessions.length, 1);
});

// Found with this harness on day 5 and fixed by the apps team: recover() ran `load(at).then(() => note(null))`, so
// when the retried ask was refused, the load wrote the server's reason and the recovery's then() wiped it at once.
// The viewer was left on a black screen with no spinner and no words. The same cleared a second "busy" note: from the
// second 503 on, the wait showed a spinner with no words. Now only the picture playing (onPlaying) ends a note.
test("a refusal after a busy retry keeps the server's words", async () => {
  const answers = [Object.assign(new Error("busy"), { status: 503 }),
    Object.assign(new Error("Your account is already playing on 2 other screens."), { status: 409 })];
  const t = await tv({ library: [film(1)], session: (_r, i) => answers[i] });
  await t.open(1);
  await t.answer();
  await t.advance(1000);
  assert.equal(t.sessions.length, 2);
  assert.equal(t.spinner(), false);
  assert.equal(t.note(), "Your account is already playing on 2 other screens.");
});

test("a second busy answer keeps saying the server is busy", async () => {
  const t = await tv({ library: [film(1)], session: () => Object.assign(new Error("busy"), { status: 503 }) });
  await t.open(1);
  await t.answer();
  await t.advance(1000);
  assert.equal(t.sessions.length, 2);
  assert.equal(t.note(), "The server is busy with other films. Starting in a moment…");
});

test("a reconnect the TV won't start on its own: no Reconnecting… left once it is ready", async () => {
  const t = await playing({}, 40);
  t.client().raise({ fatal: true, type: t.Hls.ErrorTypes.NETWORK_ERROR, details: "fragLoadError" });
  await t.flush();
  await t.advance(1000);
  assert.equal(t.sessions.length, 2);
  assert.equal(t.note(), "Reconnecting…", "kept while the new session is prepared");
  t.video().play = () => Promise.reject(new Error("NotAllowedError"));
  await t.manifest();
  assert.equal(t.spinner(), false);
  assert.equal(t.note(), "", "the play button shows; nothing is reconnecting any more");
});

// Day-5 review F6: the TV's own player (no hls.js) took the same reconnect's words with it when play() was refused.
test("the TV's own player: a reconnect it won't start on its own leaves no Reconnecting… either", async () => {
  const t = await tv({ library: [film(1)], mse: false });
  t.document.nativeHls = true;
  await t.open(1);
  await t.answer();
  const v = t.video();
  v.emit("loadedmetadata");
  await t.flush();
  await t.plays(40);
  v.error = { code: 2 };
  v.emit("error"); // its stats ask finds the session is no other screen's: a reconnect
  await t.flush();
  assert.equal(t.note(), "Reconnecting…");
  await t.advance(1000);
  assert.equal(t.sessions.length, 2);
  v.play = () => Promise.reject(new Error("NotAllowedError"));
  v.emit("loadedmetadata");
  await t.flush();
  assert.equal(t.spinner(), false);
  assert.equal(t.note(), "", "the play button shows; nothing is reconnecting any more");
});

// Back used to PUT the same point up to three times (day 5, TV harness): the close's save, then the pause the close
// causes, queued behind it.
test("Back after watching on: the new point is sent once", async () => {
  const t = await playing({ position: 600 }, 30);
  await t.plays(40); // within 15 s of the last save: only the local checkpoint
  await t.key("back");
  assert.deepEqual(t.saves().map((r) => r.body.position), [627, 637]);
});

test("Back after a save that failed sends the point again, once", async () => {
  let puts = 0;
  const t = await playing({ position: 600, answers: {
    "/api/playback/1": (r) => (r.method === "PUT" ? (puts++ === 0 ? reply(500, { detail: "busy" }) : reply(204, null)) : { position: 600, duration: 5657.12, updated_at: 0 }),
  } }, 30);
  await t.key("back");
  assert.deepEqual(t.saves().map((r) => r.body.position), [627, 627], "the failed one and its retry");
});

test("a download in progress starts 10 s before what is on disk and stops there with the words", async () => {
  const t = await tv({ library: [film(1)], position: 600, info: { downloading: { playable_seconds: 120 } } });
  await t.open(1);
  assert.deepEqual(t.sessions.map((r) => r.query), ["start=110.00&audio=0&keep=1"], "capped, and not the VOD timeline");
  await t.answer();
  await t.manifest();
  await t.plays(0);
  assert.equal(t.note(), "");
  await t.plays(8.5); // 118.5 s into the film
  assert.equal(t.video().paused, true);
  assert.equal(t.note(), "Still downloading. You can watch up to 2:00.");
});

test("the next episode: Up next 25 s before the end, then it plays on its own after 10 s", async () => {
  const t = await tv({ library: [series(11, 3)], info: { duration: 1300, mode: "remux" },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" }) });
  await t.open(11, { startAt: 0 });
  assert.equal(t.title(), "Sandbox Show");
  assert.equal(t.subtitle(), "S1 E1"); // day 9 follow-up: one form ("Season 1 · Episode 1" before); day 14: "S1 E1"
  await t.answer();
  await t.manifest();
  await t.plays(1200);
  assert.equal(t.upnext(), "");
  await t.plays(1280);
  assert.match(t.upnext(), /Up next\s*S1 E2/);
  assert.match(t.focused().text, /Next episode/, "the focus is on Next episode");
  await t.advance(10500);
  assert.match(t.sessions.at(-1).path, /^\/api\/media\/12\/hls$/);
  assert.match(t.sessions.at(-1).query, /^start=0\.00/);
  assert.equal(t.subtitle(), "S1 E2");
});

test("a pending first playlist retries the same event session", async () => {
  const t = await tv({ library: [film(1)], playlist: (_, i) => ({ status: i ? 200 : 503 }) });
  await t.open(1);
  await t.answer();
  await t.advance(1100);
  assert.equal(t.sessions.length, 1);
  assert.equal(t.asked(/index\.m3u8$/).length, 2);
  assert.equal(t.client().source, "/api/media/hls/s0/index.m3u8");
});

test("Back during playlist buffering sends no further GET after DELETE", async () => {
  const t = await tv({ library: [film(1)], playlist: () => ({ status: 503 }) });
  await t.open(1);
  await t.answer();
  assert.equal(t.asked(/index\.m3u8$/).length, 1);
  await t.key("back");
  assert.equal(t.asked(/^\/api\/media\/hls\/s0$/).filter(r => r.method === "DELETE").length, 1);
  await t.advance(1100);
  assert.equal(t.asked(/index\.m3u8$/).length, 1);
});
