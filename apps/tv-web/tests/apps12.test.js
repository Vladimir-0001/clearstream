// Day 12, apps team (clearstream-nas/docs/PLAY-NOW.md "Day 12: apps"). The web player's day-11 rules, in the TV app:
// 1. the NAS's refusal codes (playback-info's `low_code`, a session answer's `quality_code`): a Lower it can never
//    give is greyed out with its words before any ask, and Auto never steps down for it (docs/IOS-PLAYBACK.md "Day 11:
//    player 3" item 1);
// 2. the screens card's "when" and `quiet` as a clock time with a 2-digit hour (the same section, items 2 and 3);
// 3. steady speeds in the slow words, and an end card at the real end of a film ("Day 11 follow-up" items 2 and 3).
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film, series, reply } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const SEG = 4;
const VOD = "#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXT-X-TARGETDURATION:4\n" + Array.from({ length: 400 }, (_, i) => {
  const n = String(i).padStart(5, "0");
  return `#EXT-X-MAP:URI="init${n}.mp4?playback_token=t"\n#EXTINF:4.000000,\nseg${n}.m4s?playback_token=t\n`;
}).join("") + "#EXT-X-ENDLIST\n";
const FILM_BITS = 2.2e6;
const SMALL = "This film is already small: a lower quality wouldn't load any faster. This one keeps the original quality.";
const BUSY = "A lower quality needs a converter, and every one is in use on another screen. This one keeps the original quality.";

function sessions(low = (r, start) => ({ quality: "low", timeline: "event", start })) {
  return (r, i) => {
    const start = +/start=([\d.]+)/.exec(r.query)[1];
    const base = { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8` };
    if (/quality=low/.test(r.query)) return { ...base, ...low(r, start) };
    return /native_vod=true/.test(r.query) ? { ...base, start: 0, timeline: "vod", quality: "auto" } : { ...base, start, timeline: "event", quality: "auto" };
  };
}
const playlist = () => ({ status: 200, body: VOD });
// The greedy feed's fetches over a link of `kbit` kbit/s (quality9.test.js's measure).
function link(t, kbit) {
  t.ctx.CS.xhrFetch = (url, signal, progress) => new Promise((resolve) => {
    const bytes = /seg\d{5}\.m4s/.test(url) ? (FILM_BITS * SEG) / 8 : 800;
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
async function stalled(options = {}) {
  const t = await tv({ library: [film(1)], position: 600, session: sessions(options.low), playlist, info: options.info || {} });
  link(t, 700); // day 13: over half of the lower quality's 1.17 Mbit/s (CS.lowHelps), so Auto still steps down
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(600);
  t.video().readyState = 2;
  t.video().emit("waiting");
  return t;
}
const lowAsks = (t) => t.sessions.filter((r) => /quality=low/.test(r.query));
const qualityBtn = (t) => t.H.screens.player.el.querySelector(".osd-buttons").children.find((b) => /^Quality/.test(b.textContent));
const menu = (t) => t.H.screens.player.el.querySelector(".menu");
async function openQuality(t) {
  await t.key("down");
  t.H.nav.current = qualityBtn(t);
  await t.key("ok");
  return menu(t);
}

// ---------- 1. refusal codes

test("day 12: playback-info's not_lower greys Lower out with the NAS's words, asks nothing, and Auto never steps down", async () => {
  const t = await stalled({ info: { low_code: "not_lower", low_reason: SMALL } });
  const m = await openQuality(t);
  const items = m.querySelectorAll(".menu-item");
  assert.deepEqual(items.map((x) => x.textContent), ["✓Auto", "Lower"]);
  assert.equal(items[1].classList.contains("off"), true, "Lower is greyed out");
  assert.equal(m.querySelector(".menu-note").textContent, SMALL, "the NAS's words under the menu");
  t.H.nav.current = items[1];
  await t.key("ok");
  assert.equal(lowAsks(t).length, 0, "pressing it asks nothing");
  assert.equal(menu(t).classList.contains("hidden"), false, "the menu stays");
  await t.key("back");
  await t.advance(60000, { answer: false });
  assert.match(t.note(), /^Your connection is slower than this film needs/, "the slow words, true");
  assert.equal(lowAsks(t).length, 0, "Auto never steps down for a Lower the NAS can't give");
});

test("day 12: a refused step down with quality_code not_lower greys Lower out; the viewer's press asks nothing", async () => {
  const t = await stalled({ low: (r, start) => ({ quality: "auto", quality_reason: SMALL, quality_code: "not_lower", timeline: "event", start }) });
  await t.advance(21000, { answer: false });
  assert.equal(lowAsks(t).length, 1, "Auto's step down asked once (playback-info said nothing)");
  await t.answer();
  await t.manifest();
  await t.plays(0);
  assert.equal(t.note(), SMALL);
  const m = await openQuality(t);
  const items = m.querySelectorAll(".menu-item");
  assert.equal(items[1].classList.contains("off"), true);
  assert.equal(m.querySelector(".menu-note").textContent, SMALL);
  t.H.nav.current = items[1];
  await t.key("ok");
  assert.equal(lowAsks(t).length, 1, "no second ask for the same answer");
});

test("day 12 guard: a temporary refusal (busy) keeps Lower on offer, as before", async () => {
  const t = await stalled({ low: (r, start) => ({ quality: "auto", quality_reason: BUSY, quality_code: "busy", timeline: "event", start }) });
  await t.advance(21000, { answer: false });
  await t.answer();
  await t.manifest();
  await t.plays(0);
  const m = await openQuality(t);
  const items = m.querySelectorAll(".menu-item");
  assert.equal(items[1].classList.contains("off"), false, "not greyed out");
  assert.equal(m.querySelector(".menu-note"), null);
  t.H.nav.current = items[1];
  await t.key("ok");
  assert.equal(lowAsks(t).length, 2, "the viewer may ask again");
});

test("day 12: core lowForGood: not_lower, no_picture and no_vod hold; the rest are temporary", () => {
  // Day 12 follow-up: `no_gpu` now holds too (followup12.test.js); `gpu_failed` and `gpu_off` hold 10 minutes, not for good.
  for (const code of ["not_lower", "no_picture", "no_vod", "no_gpu"]) assert.equal(CS.lowForGood(code), true, code);
  for (const code of ["busy", "kept", "parked", "gpu_busy", "gpu_off", "gpu_failed", "", null, undefined, "hasOwnProperty"]) assert.equal(CS.lowForGood(code), false, String(code));
});

// ---------- 2. the screens card's clock

const TAKEN = "Your other screen (Chrome on Linux) took this screen's place 3 minutes ago: one account can play on 2 screens " +
  "at once. Play here instead to stop it there, or watch here once one of your screens stops.";
const QUIET = "Your other screen (Chrome on Linux, was playing Mr Halfway S2 · E2) took this screen's place just now: one " +
  "account can play on 2 screens at once. Your NAS hasn't heard from it for 25 s. Play here instead to watch here.";
const NOW = Date.UTC(2026, 10, 23, 3, 13, 40); // 03:13:40 UTC

test("day 12: core takenWords: a 2-digit clock time for `ago` and `quiet`, never a film's 3:10", () => {
  const at = (ms) => new Date(ms).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  assert.equal(CS.takenWords({ text: TAKEN, holds: true, ago: 200 }, NOW),
    TAKEN.replace("took this screen's place 3 minutes ago", `has had this screen's place since ${at(NOW - 200000)}`));
  assert.equal(CS.takenWords({ text: TAKEN, holds: false, ago: 200 }, NOW),
    TAKEN.replace("3 minutes ago", `at ${at(NOW - 200000)}`), "one that stopped: took it at");
  assert.equal(CS.takenWords({ text: QUIET, holds: true, ago: 0.4, quiet: 25.2 }, NOW),
    QUIET.replace("took this screen's place just now", `has had this screen's place since ${at(NOW - 400)}`)
      .replace("for 25 s", `since ${at(NOW - 25200)}`));
  if (process.env.TZ === "UTC" && /^en_US/.test(process.env.LANG || "")) { // CI's locale: the literal
    assert.match(CS.takenWords({ text: TAKEN, holds: true, ago: 200 }, NOW), /since 03:10 AM: one account/);
  }
  assert.equal(CS.takenWords({ text: TAKEN, holds: true }, NOW), TAKEN, "an older server (no ago): as written");
  assert.equal(CS.takenWords({ text: "Something else 3 minutes ago: x.", holds: true, ago: 200 }, NOW), "Something else 3 minutes ago: x.");
});

test("day 12: the TV's card shows the clock time and the quiet one's since", async () => {
  const LIMIT = "Your account is already playing on 2 other screens. Playback here stopped when one of them started.";
  const t = await tv({
    library: [film(1)], answers: { "/api/media/screens/taken": { text: QUIET, holds: true, ago: 0.4, quiet: 25.2 }, "/api/media/screens/take-back": reply(204, null) },
    session: (r, i) => (i === 0 ? { session: "s0", playlist: "/api/media/hls/s0/index.m3u8", start: 0, timeline: "event" } : Object.assign(new Error(LIMIT), { status: 409 })),
  });
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(40);
  t.client().raise({ fatal: false, type: t.Hls.ErrorTypes.NETWORK_ERROR, details: "levelLoadError",
    networkDetails: { status: 404, getResponseHeader: (k) => (k.toLowerCase() === "x-clearstream-stopped" ? "account" : null) } });
  await t.flush();
  await t.answer();
  const text = t.document.body.querySelector(".modal").querySelector("p").textContent;
  assert.match(text, /has had this screen's place since \d\d[:.]\d\d/, text);
  assert.match(text, /Your NAS hasn't heard from it since \d\d[:.]\d\d/, text);
  assert.doesNotMatch(text, /just now|for 25 s/);
});

// ---------- 3. steady speeds and the end of a film

test("day 12: core slowSpeeds keeps a figure within 15 % (U11-7's 349, 361, 364, 370, 363, 368 all read 350)", () => {
  let shown = null;
  const said = [349, 361, 364, 370, 363, 368].map((k) => (shown = CS.slowSpeeds(shown, { have: k * 1e3, need: 1.1e6 })).text);
  assert.deepEqual([...new Set(said)], [" (" + CS.mbps(350e3) + " of " + CS.mbps(1.1e6) + ")"]);
  shown = CS.slowSpeeds(shown, { have: 420e3, need: 1.1e6 }); // 20 % off what shows: measured afresh
  assert.match(shown.text, /^ \(420 kbit/);
  assert.equal(CS.slowSpeeds(null, { have: 1e6, need: 1e6 }).text, "", "equal figures show no speeds");
  const near = CS.slowSpeeds({ have: 1.0e6, need: 1.1e6 }, { have: 1.04e6, need: 1.06e6 });
  assert.ok(!(near.have >= near.need), "the shown have never reaches the shown need");
});

test("day 12: the TV's slow words keep their figure while the measure wobbles", async () => {
  const t = await tv({ library: [film(1)], position: 600, session: sessions(), playlist });
  t.storage.set("cs-tv:greedy", "off");
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(600);
  t.video().readyState = 2;
  const hls = t.client(), bytes = (FILM_BITS * SEG) / 8;
  const fragments = (wire, from) => {
    for (let i = 0; i < 3; i++) {
      const at = t.now();
      const frag = { start: 600 + (from + i) * SEG, duration: SEG, stats: { loading: { start: at, first: at + 100, end: at + 100 + wire }, loaded: bytes } };
      hls.fire(t.Hls.Events.FRAG_LOADING, { frag });
      hls.fire(t.Hls.Events.FRAG_LOADED, { frag });
    }
  };
  fragments(26000, 0); // 338 kbit/s
  await t.advance(4000, { answer: false }); // owner 12-25: the words wait 3 s of a stop (was 1.5 s)
  const first = t.note();
  assert.match(first, /\(340 kbit/);
  fragments(24500, 3); // 359 kbit/s: within 15 %
  await t.advance(1000, { answer: false });
  assert.equal(t.note(), first, "the same words, not 360 or 359");
});

// E1 of a 3-episode show (21:40), resumed at 20:00, Up next dismissed (Back: keep watching), played to its end.
async function atTheEnd(at = 100) {
  const t = await tv({ library: [series(11, 3)], info: { duration: 1300 } });
  await t.open(11, { startAt: 1200 });
  await t.answer();
  await t.manifest();
  await t.plays(80);
  await t.key("back");
  const v = t.video();
  Object.assign(v, { currentTime: at, paused: true, ended: true });
  v.emit("pause");
  v.emit("ended");
  await t.flush();
  return { t, v };
}
const endCard = (t) => t.H.screens.player.el.querySelector(".end-card");
const playBtn = (t) => t.H.screens.player.el.querySelector(".osd-buttons").children[0];

test("day 12: at the real end the card says so and offers Next episode, Watch again and Close; Play says Watch again", async () => {
  const { t } = await atTheEnd();
  assert.equal(t.screen(), "player");
  const card = endCard(t);
  assert.equal(card.classList.contains("hidden"), false, "the end card shows");
  assert.equal(card.querySelector(".label").textContent, "End of this episode");
  assert.deepEqual(card.querySelectorAll(".btn").map((b) => b.textContent), ["Next episode", "Watch again", "Close"]);
  assert.equal(t.focused().text, "Next episode");
  assert.equal(playBtn(t).getAttribute("aria-label"), "Watch again");
  t.H.nav.current = card.querySelectorAll(".btn")[1]; // the harness lays nothing out: focus moves by hand
  await t.key("ok");
  assert.equal(endCard(t).classList.contains("hidden"), true, "a play takes it away");
  assert.equal(t.sessions.length, 2, "Watch again is Replay");
  assert.match(t.sessions[1].query, /^start=0\.00/, "from the film's 0:00 (day 11)");
});

test("day 12: Close on the end card leaves the player", async () => {
  const { t } = await atTheEnd();
  t.H.nav.current = endCard(t).querySelectorAll(".btn")[2];
  assert.equal(t.focused().text, "Close");
  await t.key("ok");
  assert.notEqual(t.screen(), "player");
});

test("day 12 guard: an end that isn't the film's end (a stream that stopped short) shows no card", async () => {
  const { t } = await atTheEnd(50); // this load began at 20:00: its element ended at 20:50, 50 s short of 21:40
  assert.equal(endCard(t).classList.contains("hidden"), true);
  assert.equal(playBtn(t).getAttribute("aria-label"), "Play");
});
