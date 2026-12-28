// Day 13, apps team (clearstream-nas/docs/PLAY-NOW.md "Day 13: apps").
// 1. Watch again on an event session runs the Replay path itself: an engine that fires no "play" on play() at its
//    end never reached replayDue, so it replayed from this load's own 0:00 (the resume point), not the film's.
// 2. Auto doesn't step down when even the lower quality can't help (the web player's day-12 U12-2 `lowHelps`): a link
//    under half of the lower quality's ~1.17 Mbit/s gets the words why instead. And the too-many-screens card asks the
//    NAS again every 12 s while it shows (the web's U12-6 `takenAgain`), so the quiet words arrive.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, series, film, reply } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

// ----- 1: Watch again on an event session

// E1 of a 3-episode show (21:40) resumed at 20:00 on an event session (the harness's default answer: a lower quality,
// a film still downloading), Up next dismissed, played to its real end. `pauseAtEnd` false: an engine that leaves
// `paused` false at its end, whose play() then fires no "play".
async function eventAtTheEnd({ pauseAtEnd = true } = {}) {
  const t = await tv({ library: [series(11, 3)], info: { duration: 1300 } });
  await t.open(11, { startAt: 1200 });
  await t.answer();
  await t.manifest();
  await t.plays(80); // an event load's 0:00 is 20:00
  await t.key("back"); // keep watching (Up next)
  const v = t.video();
  Object.assign(v, { currentTime: 100, paused: pauseAtEnd, ended: true });
  if (pauseAtEnd) v.emit("pause");
  v.emit("ended");
  await t.flush();
  assert.equal(t.screen(), "player");
  return { t, v };
}
// Chrome's element on play() at its end: back at its own 0:00, then "play" only when it was paused (the spec).
function elementReplays(v) {
  v.play = function () { this.plays += 1; this.ended = false; this.currentTime = 0; this.emit("timeupdate"); if (this.paused) { this.paused = false; this.emit("play"); } return Promise.resolve(); };
}
const endCard = (t) => t.H.screens.player.el.querySelector(".end-card");
async function pressWatchAgain(t) {
  const card = endCard(t);
  assert.equal(card.classList.contains("hidden"), false, "the end card shows");
  t.H.nav.current = card.querySelectorAll(".btn")[1];
  assert.equal(t.focused().text, "Watch again");
  await t.key("ok");
}

test("day 13: Watch again on an event session with an engine that fires no \"play\" replays from the film's 0:00", async () => {
  const { t, v } = await eventAtTheEnd({ pauseAtEnd: false });
  elementReplays(v);
  await pressWatchAgain(t);
  // Was 1 session: the element replayed its own 0:00, which is 20:00 of the film.
  assert.equal(t.sessions.length, 2, "a new session");
  assert.match(t.sessions[1].query, /^start=0\.00&audio=0/, "at the film's 0:00, not this load's (20:00)");
  assert.equal(endCard(t).classList.contains("hidden"), true, "the card went");
  await t.answer();
  await t.manifest();
  assert.equal(t.video().paused, false, "and it plays");
});

test("day 13 guard: Watch again where the engine does fire \"play\" still starts one session at 0:00", async () => {
  const { t, v } = await eventAtTheEnd();
  elementReplays(v);
  await pressWatchAgain(t);
  assert.equal(t.sessions.length, 2, "one new session, not two");
  assert.match(t.sessions[1].query, /^start=0\.00&audio=0/);
  await t.advance(3000);
  assert.equal(t.sessions.length, 2);
});

// ----- 2a: the step down only where the lower quality helps

test("day 13: CS.lowHelps is the web player's rule (half of 1.17 Mbit/s)", () => {
  assert.equal(CS.lowHelps({ have: 350e3, need: 2.2e6 }), false);
  assert.equal(CS.lowHelps({ have: 584e3, need: 2.2e6 }), false);
  assert.equal(CS.lowHelps({ have: 585e3, need: 2.2e6 }), true);
  assert.equal(CS.lowHelps({ have: 900e3, need: 2.2e6 }), true);
  assert.equal(CS.lowHelps({ have: 0, need: 2.2e6 }), true, "no speed measured decides nothing");
  assert.equal(CS.lowHelps(null), true);
  assert.equal(CS.LOW_NO_HELP_WORDS, "A lower quality needs about 1.2\u00a0Mbit/\u2060s, so it would keep stopping too.");
});

const SEG = 4;
const VOD = "#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXT-X-TARGETDURATION:4\n" + Array.from({ length: 400 }, (_, i) => {
  const n = String(i).padStart(5, "0");
  return `#EXT-X-MAP:URI="init${n}.mp4?playback_token=t"\n#EXTINF:4.000000,\nseg${n}.m4s?playback_token=t\n`;
}).join("") + "#EXT-X-ENDLIST\n";
const FILM_BITS = 2.2e6;
function sessions() {
  return (r, i) => {
    const start = +/start=([\d.]+)/.exec(r.query)[1];
    const base = { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8` };
    if (/quality=low/.test(r.query)) return { ...base, quality: "low", timeline: "event", start };
    return /native_vod=true/.test(r.query) ? { ...base, start: 0, timeline: "vod", quality: "auto" } : { ...base, start, timeline: "event", quality: "auto" };
  };
}
const playlist = (url) => (/\/s0\//.test(url) ? { status: 200, body: VOD } : { status: 200 });
// The greedy feed's fetches over a link of `kbit` kbit/s (quality9.test.js's model).
function link(t, kbit) {
  t.ctx.CS.xhrFetch = (url, signal, progress) => new Promise((resolve) => {
    const media = /seg\d{5}\.m4s/.test(url), bytes = media ? (FILM_BITS * SEG) / 8 : 800;
    t.ctx.setTimeout(() => {
      const ms = Math.ceil((bytes * 8) / kbit), from = t.now();
      if (progress) progress(0);
      const tick = () => {
        const done = t.now() - from >= ms;
        if (progress) progress(Math.min(bytes, Math.round(((t.now() - from) * kbit) / 8)));
        if (done) resolve({ status: 200, data: { byteLength: bytes, slice() { return this; } } });
        else t.ctx.setTimeout(tick, Math.min(1000, ms - (t.now() - from)));
      };
      t.ctx.setTimeout(tick, Math.min(1000, ms));
    }, 50);
  });
}
async function stalled(kbit) {
  const t = await tv({ library: [film(1)], position: 600, session: sessions(), playlist });
  link(t, kbit);
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(600);
  t.video().readyState = 2;
  t.video().emit("waiting");
  return t;
}
const lowAsks = (t) => t.sessions.filter((r) => /quality=low/.test(r.query));

test("day 13: at 350 kbit/s Auto doesn't step down (the lower quality would stop too) and says why", async () => {
  const t = await stalled(350);
  await t.advance(16500, { answer: false });
  assert.doesNotMatch(t.note(), /lower quality needs/, "not before the step would have come");
  await t.advance(4000, { answer: false });
  // Was: "Your connection is slow. Switching to a lower quality…", and a quality=low ask at 600.
  assert.equal(lowAsks(t).length, 0, "no step down");
  assert.equal(t.note(), "Your connection is slower than this film needs. Waiting for more… " +
    "A lower quality needs about 1.2\u00a0Mbit/\u2060s, so it would keep stopping too. Pause to let it load ahead.");
  await t.advance(60000, { answer: false });
  assert.equal(lowAsks(t).length, 0);
  assert.equal(t.sessions.length, 1, "nothing restarted");
});

test("day 13 guard: at 700 kbit/s (over half of the lower quality) Auto still steps down", async () => {
  const t = await stalled(700);
  await t.advance(40000, { answer: false });
  assert.equal(lowAsks(t).length, 1, "the step down");
  assert.match(lowAsks(t)[0].query, /^start=600\.00&audio=0&quality=low&keep=1$/);
});

// ----- 2b: the screens card asks again while it shows

const TAKEN = "Your other screen (Chrome on Linux) took this screen's place 1 s ago: one account can play on 2 screens " +
  "at once. Play here instead to stop it there, or watch here once one of your screens stops.";
const QUIET = "Your other screen (Chrome on Linux, was playing Film 1) took this screen's place 13 s ago: one account can " +
  "play on 2 screens at once. Your NAS hasn't heard from it for 10 s. Play here instead to watch here.";
const LIMIT = "Your account is already playing on 2 other screens. Playback here stopped when one of them started.";
const ok = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: +/start=([\d.]+)/.exec(r.query)[1], timeline: "event" });
const modal = (t) => t.document.body.querySelector(".modal");
const takenAsks = (t) => t.requests.filter((r) => r.path === "/api/media/screens/taken");

async function replaced(taken) {
  const t = await tv({
    library: [film(1)], answers: { "/api/media/screens/taken": taken, "/api/media/screens/take-back": reply(204, null) },
    session: (r, i) => (i === 1 ? Object.assign(new Error(LIMIT), { status: 409 }) : ok(r, i)),
  });
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(40);
  t.client().raise({ fatal: false, type: t.Hls.ErrorTypes.NETWORK_ERROR, details: "levelLoadError",
    networkDetails: { status: 404, getResponseHeader: (k) => (k.toLowerCase() === "x-clearstream-stopped" ? "account" : null) } });
  await t.flush();
  await t.answer();
  return t;
}

test("day 13: the screens card asks again every 12 s and takes the quiet words, without re-setting the same ones", async () => {
  let n = 0;
  const t = await replaced(() => (n++ < 2 ? { text: TAKEN, holds: true, ago: 1 } : { text: QUIET, holds: true, ago: 13, quiet: 10 }));
  const card = modal(t);
  assert.ok(card, "the card shows");
  const first = card.querySelector("p").textContent;
  assert.match(first, /has had this screen's place since \d\d[:.]\d\d/); // a clock time, not "1 s ago"
  assert.equal(takenAsks(t).length, 1);
  await t.advance(12000);
  assert.equal(takenAsks(t).length, 2, "asked again at 12 s");
  assert.equal(modal(t), card, "the same card (no new alert)");
  assert.equal(card.querySelector("p").textContent, first, "the same answer: the words stay");
  await t.advance(12000);
  assert.equal(takenAsks(t).length, 3);
  const words = card.querySelector("p").textContent;
  // Was: the first answer's words for as long as the card showed.
  const clock = "\\d\\d[:.]\\d\\d(?:\\s?[AP]M)?"; // the TV's clock: 24-hour, AM/PM, or a locale's "17.13" (CS.takenWords)
  assert.match(words, new RegExp(`^Your other screen \\(Chrome on Linux, was playing Film 1\\) has had this screen's place since ${clock}: .*Your NAS hasn't heard from it since ${clock}\\. Play here instead to watch here\\.$`));
  assert.equal(t.note(), words, "the note under the card follows");
  assert.equal(t.focused().text, "Play here instead", "the focus stays");
});

test("day 13: the asks stop once the card goes (Play here instead), and a failed answer keeps the words", async () => {
  let n = 0;
  const t = await replaced(() => (n++ === 1 ? reply(500, { detail: "boom" }) : { text: TAKEN, holds: true, ago: 1 }));
  const card = modal(t);
  const first = card.querySelector("p").textContent;
  await t.advance(12000);
  assert.equal(takenAsks(t).length, 2);
  assert.equal(card.querySelector("p").textContent, first, "no answer: the words stay");
  await t.advance(12000);
  assert.equal(takenAsks(t).length, 3, "and it goes on asking");
  await t.key("ok"); // Play here instead
  await t.flush();
  assert.equal(!!modal(t), false);
  await t.advance(60000);
  assert.equal(takenAsks(t).length, 3, "no ask after the card went");
});
