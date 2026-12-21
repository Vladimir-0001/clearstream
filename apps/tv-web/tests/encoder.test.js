// Day 6, apps team (clearstream-nas/docs/PLAY-NOW.md "Day 6"): the TV app reads day 5's two server signals as the web
// player does. Its encoder stopped (404 with X-Clearstream-Ended: encoder): what is held plays, then the film starts
// again once at the spot with true words, never "Reconnecting…"; a second stop there is "This copy is damaged around …"
// with a way out. The conversion couldn't read the sound (`audio`, X-Clearstream-Audio, /stats): a short note.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film, reply } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const header = (name, value) => ({ status: 404, getResponseHeader: (k) => (k.toLowerCase() === name ? value : null) });
const ended = header("x-clearstream-ended", "encoder");
const plain404 = { status: 404, getResponseHeader: () => null };
const ENDED = { "x-clearstream-ended": "encoder" };

async function playing(options = {}, at = 0) {
  const t = await tv({ library: [film(1)], ...options });
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(at);
  return t;
}
const modal = (t) => t.document.body.querySelector(".modal");
// The encoder of the current load stops: its live playlist was listed to `listed` s of film (hls.js gives the session's
// own time: the film time less the session's start), and the next playlist ask says so.
async function stops(t, listed) {
  const start = +/start=([\d.]+)/.exec(t.sessions[t.sessions.length - 1].query)[1];
  t.client().fire(t.Hls.Events.LEVEL_LOADED, { details: { live: true, edge: listed - start, fragments: [] } });
  t.client().raise({ fatal: true, type: t.Hls.ErrorTypes.NETWORK_ERROR, details: "levelLoadError", networkDetails: ended });
  await t.flush();
}

test("its encoder stopped: what is held plays, then one new start where it ran out, with the words", async () => {
  const t = await playing({}, 40);
  const v = t.video();
  v.ranges = [[30, 46]];
  const seen = [];
  await stops(t, 51);
  seen.push(t.note());
  await t.advance(3000);
  assert.equal(t.sessions.length, 1, "nothing while it still holds 6 s");
  seen.push(t.note());
  v.currentTime = 45.8; // the picture reaches the end of what it holds
  await t.advance(1000, { answer: false });
  assert.equal(t.sessions.length, 2, "one new start");
  assert.match(t.sessions[1].query, /^start=45\.80&audio=0/, "where the picture is");
  assert.equal(t.note(), "Your library stopped preparing the film at 0:51. Starting it again…", "names where it stopped");
  assert.equal(t.asked(/^\/api\/media\/hls\/s0$/).filter((r) => r.method === "DELETE").length, 1, "its place is freed");
  await t.answer();
  await t.manifest();
  await t.plays(0);
  assert.equal(t.note(), "");
  assert.deepEqual(seen, ["", ""], "no Reconnecting… while it played on");
  assert.equal(modal(t), null);
});

test("a fragment it never wrote names that fragment and stops hls.js loading", async () => {
  const t = await playing({}, 40);
  t.client().fire(t.Hls.Events.LEVEL_LOADED, { details: { live: true, edge: 70, fragments: [] } });
  t.client().raise({ fatal: false, type: t.Hls.ErrorTypes.NETWORK_ERROR, details: "fragLoadError", frag: { start: 48 }, networkDetails: ended });
  await t.flush();
  assert.equal(t.clients[0].stoppedLoad, 1);
  assert.equal(t.sessions.length, 2, "nothing held: at once");
  assert.equal(t.note(), "Your library stopped preparing the film at 0:48. Starting it again…");
});

test("a second stop near the first is the copy: the damage card, with a way past it and Back", async () => {
  const t = await playing({}, 40);
  await stops(t, 51);
  assert.equal(t.sessions.length, 2);
  await t.answer();
  await t.manifest();
  await t.plays(0); // the new session starts at 40
  await stops(t, 53);
  const card = modal(t);
  assert.ok(card, "the card shows");
  assert.equal(card.querySelector("h2").textContent, "This copy is damaged");
  assert.equal(card.querySelector("p").textContent, "It’s damaged around 0:53: your library stopped preparing the film there twice.");
  assert.equal(t.note(), "This copy is damaged around 0:53.");
  assert.equal(t.sessions.length, 2, "no third start behind the card");
  assert.equal(t.spinner(), false);
  assert.equal(t.video().paused, true);
  assert.deepEqual(card.querySelectorAll(".btn").map((b) => b.textContent), ["Skip ahead 1 minute", "Back"]);
  await t.key("ok"); // the first button has the focus
  assert.equal(modal(t), null);
  assert.equal(t.sessions.length, 3);
  assert.match(t.sessions[2].query, /^start=113\.00/, "a minute past the spot");
  assert.equal(t.note(), "");
  await t.answer();
  await t.manifest();
  await t.plays(0);
  await stops(t, 120); // 7 s on from the skip: a new spot, so a first stop again
  assert.equal(modal(t), null);
  assert.equal(t.sessions.length, 4);
});

test("the damage card's Back leaves the player", async () => {
  const t = await playing({}, 40);
  await stops(t, 51);
  await t.answer();
  await t.manifest();
  await t.plays(0);
  await stops(t, 51);
  await t.key("right");
  await t.key("ok");
  assert.equal(t.screen(), "home");
});

test("a stop well past the last one is a first stop again", async () => {
  const t = await playing({}, 40);
  await stops(t, 51);
  await t.answer();
  await t.manifest();
  await t.plays(0);
  await t.plays(45); // 85 s into the film: 34 s of film past the stop
  await stops(t, 95);
  assert.equal(modal(t), null);
  assert.equal(t.note(), "Your library stopped preparing the film at 1:35. Starting it again…");
  assert.equal(t.sessions.length, 3);
});

test("its encoder stopped before the playlist was ready: at once; and a 422 there is the copy", async () => {
  const t = await tv({ library: [film(1)], position: 300,
    playlist: (_url, i) => (i === 0 ? { status: 404, headers: ENDED } : { status: 200 }),
    session: (r, i) => (i === 1 ? Object.assign(new Error("This file couldn’t be converted."), { status: 422 })
      : { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: +/start=([\d.]+)/.exec(r.query)[1], timeline: "event" }) });
  await t.open(1);
  await t.answer();
  assert.equal(t.sessions.length, 2);
  assert.match(t.sessions[1].query, /^start=297\.00/, "the same start");
  await t.answer();
  assert.ok(modal(t), "the start again can't convert that spot: the card");
  assert.equal(t.note(), "This copy is damaged around 4:57.");
});

test("guards: a plain 404 still reconnects, another screen's stop still restarts at once", async () => {
  const t = await playing({}, 40);
  t.client().raise({ fatal: true, type: t.Hls.ErrorTypes.NETWORK_ERROR, details: "levelLoadError", networkDetails: plain404 });
  await t.flush();
  assert.equal(t.note(), "Reconnecting…", "a deploy or the reaper: unchanged");
  const u = await playing({}, 40);
  u.client().raise({ fatal: false, type: u.Hls.ErrorTypes.NETWORK_ERROR, networkDetails: header("x-clearstream-stopped", "account") });
  await u.flush();
  assert.equal(u.sessions.length, 2);
  assert.equal(u.note(), "");
});

test("a download in progress only starts again, with the words", async () => {
  const t = await tv({ library: [film(1)], info: { downloading: { playable_seconds: 600 } } });
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(40);
  await stops(t, 51);
  assert.equal(t.note(), "Your library stopped preparing the film at 0:51. Starting it again…");
  await t.advance(1000);
  assert.equal(t.sessions.length, 2);
  await t.answer();
  await t.manifest();
  await t.plays(0);
  await stops(t, 51);
  assert.equal(modal(t), null, "never the damage card for a download");
});

test("the TV's own player: its error asks /stats, and the encoder's stop starts it again at once", async () => {
  const t = await tv({ library: [film(1)], mse: false, answers: { "/api/media/hls/s0/stats": reply(404, { detail: "gone" }, ENDED) } });
  t.document.nativeHls = true;
  await t.open(1);
  await t.answer();
  const v = t.video();
  v.emit("loadedmetadata");
  await t.flush();
  await t.plays(40);
  v.error = { code: 2 };
  v.emit("error");
  await t.flush();
  assert.equal(t.sessions.length, 2);
  assert.equal(t.note(), "Your library stopped preparing the film at 0:40. Starting it again…");
});

test("the beat hears the stop for a film held in the buffer, and the film plays on to its end first", async () => {
  const t = await playing({ answers: { "/api/media/hls/s0/stats": reply(404, { detail: "gone" }, ENDED) } }, 40);
  const v = t.video();
  v.ranges = [[0, 70]];
  await t.advance(10000);
  assert.ok(t.asked(/\/api\/media\/hls\/s0\/stats\?playing=1$/).length >= 1);
  assert.equal(t.sessions.length, 1, "still 30 s held");
  v.currentTime = 69.9;
  await t.advance(1000, { answer: false });
  assert.equal(t.sessions.length, 2);
  assert.equal(t.note(), "Your library stopped preparing the film at 1:09. Starting it again…");
});

test("unreadable sound: said once the picture plays, for 10 s, once a viewing", async () => {
  const t = await tv({ library: [film(1)], session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "event", audio: "silent" }) });
  await t.open(1);
  await t.answer();
  await t.manifest();
  assert.equal(t.note(), "", "not before the picture");
  await t.plays(0);
  assert.equal(t.note(), "This copy’s sound couldn’t be read");
  await t.advance(9000);
  assert.equal(t.note(), "This copy’s sound couldn’t be read");
  await t.advance(1500);
  assert.equal(t.note(), "");
  t.client().raise({ fatal: true, type: t.Hls.ErrorTypes.NETWORK_ERROR, details: "fragLoadError" });
  await t.advance(1500);
  await t.manifest();
  await t.plays(0);
  assert.equal(t.note(), "", "once a viewing");
});

test("the playlist's X-Clearstream-Audio says another soundtrack plays", async () => {
  const t = await playing({ playlist: () => ({ status: 200, headers: { "x-clearstream-audio": "other" } }) });
  assert.equal(t.note(), "This soundtrack couldn’t be read. Playing another one");
});

test("native VOD says it through /stats: the beat's answer shows it", async () => {
  const t = await playing({ answers: { "/api/media/hls/s0/stats": { timeline: "vod", audio: "silent" } } }, 5);
  assert.equal(t.note(), "");
  await t.advance(10000);
  assert.equal(t.note(), "This copy’s sound couldn’t be read");
});

test("after another screen's note: the sound note follows it", async () => {
  const t = await tv({ library: [film(1)], session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "event", audio: "other", replaced: "Started here. Playback on your other screen (Phone) was stopped." }) });
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(0);
  assert.match(t.note(), /^Started here/);
  await t.advance(12500);
  assert.equal(t.note(), "This soundtrack couldn’t be read. Playing another one");
});

test("an older server: no audio, no header, nothing said", async () => {
  const t = await playing({}, 0);
  await t.advance(20000);
  assert.equal(t.note(), "");
});

test("core: endedBy across the answer kinds, soundNote's words", () => {
  const response = (status, headers) => ({ status, headers: { get: (k) => headers[k.toLowerCase()] || null } });
  assert.equal(CS.endedBy(response(404, ENDED)), "encoder");
  assert.equal(CS.endedBy(ended), "encoder", "the XMLHttpRequest hls.js reports");
  assert.equal(CS.endedBy({ status: 404, ended: "encoder", stopped: null }), "encoder", "the feed fetcher's result");
  assert.equal(CS.endedBy({ status: 404, ended: null }), "");
  assert.equal(CS.endedBy(response(404, {})), "", "an older server");
  assert.equal(CS.endedBy(response(200, ENDED)), "");
  assert.equal(CS.endedBy(null), "");
  assert.equal(CS.stoppedBy(response(404, ENDED)), "", "not another screen's stop");
  assert.equal(CS.soundNote("silent"), "This copy’s sound couldn’t be read");
  assert.equal(CS.soundNote("other"), "This soundtrack couldn’t be read. Playing another one");
  assert.equal(CS.soundNote(null), "");
  assert.equal(CS.soundNote("toString"), "");
});

test("core: the beat's onEnded and onAudio", async () => {
  const calls = [];
  const beatWith = (r) => CS.sessionBeat({ session: () => "s1", playing: () => true, fetch: () => Promise.resolve(r),
    onStopped: (w) => calls.push(["stopped", w]), onEnded: (w) => calls.push(["ended", w]), onAudio: (a) => calls.push(["audio", a]) });
  const response = (status, headers, body) => ({ status, ok: status === 200, headers: { get: (k) => headers[k.toLowerCase()] || null }, json: () => Promise.resolve(body) });
  assert.equal(await beatWith(response(404, ENDED))(), true);
  assert.equal(await beatWith(response(200, {}, { audio: "silent" }))(), false);
  assert.equal(await beatWith(response(200, {}, { audio: null }))(), false);
  assert.equal(await beatWith(response(404, {}))(), false);
  assert.deepEqual(calls, [["ended", "encoder"], ["audio", "silent"]]);
  // Without the new hooks (day-3 callers): unchanged.
  const old = CS.sessionBeat({ session: () => "s1", playing: () => true, fetch: () => Promise.resolve(response(404, ENDED)), onStopped: () => calls.push("x") });
  assert.equal(await old(), true);
  assert.equal(calls.length, 2);
});

test("core: the feed's 404 carries the encoder's stop to onDead", async () => {
  const text = "#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXT-X-MAP:URI=\"init00000.mp4\"\n#EXTINF:6,\nseg00000.m4s\n#EXT-X-ENDLIST\n";
  const dead = [];
  const feed = CS.createFeed({ playlist: "http://nas.test/api/media/hls/v/index.m3u8", text, name: "f",
    fetcher: () => Promise.resolve({ status: 404, stopped: null, ended: "encoder" }), onDead: (e) => dead.push(e), wait: () => Promise.resolve() });
  feed.start();
  for (let i = 0; i < 20 && !dead.length; i++) await new Promise(setImmediate);
  feed.destroy();
  assert.equal(dead.length, 1);
  assert.equal(dead[0].ended, "encoder");
  assert.equal(dead[0].stopped, "");
});

// ---------- day-6 review fixes, client team (docs/PLAY-NOW.md "Day 6 review fixes (client)")

test("review 4: one stop, then a start again the NAS can't convert (422): the card says so, not \"twice\"", async () => {
  const t = await tv({ library: [film(1)], position: 300,
    playlist: (_url, i) => (i === 0 ? { status: 404, headers: ENDED } : { status: 200 }),
    session: (r, i) => (i === 1 ? Object.assign(new Error("This file couldn’t be converted."), { status: 422 })
      : { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: +/start=([\d.]+)/.exec(r.query)[1], timeline: "event" }) });
  await t.open(1);
  await t.answer();
  await t.answer();
  const card = modal(t);
  assert.ok(card);
  assert.equal(card.querySelector("p").textContent,
    "It’s damaged around 4:57: your library stopped preparing the film there, and can’t convert it from that point.");
});

test("review 5: a fatal media error while a stop waits on what is held: the start again comes at once", async () => {
  const t = await playing({}, 40);
  const v = t.video();
  v.ranges = [[30, 46]];
  await stops(t, 51);
  assert.equal(t.sessions.length, 1, "it holds 6 s: waiting");
  t.client().raise({ fatal: true, type: t.Hls.ErrorTypes.MEDIA_ERROR, details: "bufferAppendError" });
  await t.flush();
  assert.equal(t.sessions.length, 2, "what it holds won't play: not waited on for good");
  assert.equal(t.note(), "Your library stopped preparing the film at 0:51. Starting it again…", "with the words");
  await t.advance(10000, { answer: false });
  assert.equal(t.sessions.length, 2, "once");
});

test("review 5: a non-fatal error while a stop waits is still that stop's (nothing at once)", async () => {
  const t = await playing({}, 40);
  t.video().ranges = [[30, 46]];
  await stops(t, 51);
  t.client().raise({ fatal: false, type: t.Hls.ErrorTypes.MEDIA_ERROR, details: "bufferStalledError" });
  t.client().raise({ fatal: true, type: t.Hls.ErrorTypes.NETWORK_ERROR, details: "fragLoadError" });
  await t.flush();
  assert.equal(t.sessions.length, 1);
  assert.equal(t.note(), "", "no Reconnecting…");
});

test("repeated encoder exits before the first frame stop at Try again", async () => {
  let failing = true;
  const t = await tv({ library: [film(1)], info: { downloading: { playable_seconds: 300 } },
    playlist: () => failing ? { status: 404, headers: ENDED } : { status: 200 } });
  await t.open(1);
  await t.advance(600000);
  assert.equal(t.sessions.length, 3);
  assert.equal(t.focused().text, "Try again");
  assert.doesNotMatch(modal(t).textContent, /damage|broken|convert/i);
  assert.equal(t.asked(/diagnostic$/).length, 0);
  failing = false;
  await t.key("ok");
  await t.answer();
  assert.equal(t.sessions.length, 4);
  assert.equal(t.client().source, "/api/media/hls/s3/index.m3u8");
});

for (const remote of [true, false]) {
  test((remote ? "queued remote seek" : "late native error") + " respects the terminal gate", async () => {
    const t = await tv({ library: [film(1)], mse: remote, info: { downloading: { playable_seconds: 300 } },
      playlist: () => ({ status: 404, headers: ENDED }) });
    t.document.nativeHls = !remote;
    await t.open(1);
    await t.answer();
    await t.advance(1000);
    await t.advance(1000, { answer: false });
    assert.equal(t.sessions.length, 3);
    assert.equal(t.pending().length, 1);
    if (remote) await t.key("ff");
    await t.answer();
    assert.equal(t.focused().text, "Try again");
    if (!remote) {
      t.video().error = { code: 2 };
      t.video().emit("error");
    }
    await t.advance(30000);
    assert.equal(t.sessions.length, 3);
    assert.equal(t.focused().text, "Try again");
    assert.equal(t.note(), "");
  });
}
