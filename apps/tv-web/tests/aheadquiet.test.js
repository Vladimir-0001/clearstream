// The TV speaks only when it is bad for the viewer (docs/PLAY-NOW.md, 12-25). The player said "0:48 ahead on this TV" or
// "Whole film on this TV" beside the clock, refreshed every second. Normal play now says nothing there. The one line
// that speaks is the slow link's (SLOW_WORDS): after 3 s of a stop, or 3 s of playing with little ahead on a link
// slower than the film. A moment of picture leaves it; 5 s of clear play takes it away. Rendered, not source text.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film } = require("./tv_harness.js");

const SEG = 4, FILM_BITS = 2.2e6;
const VOD = "#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXT-X-TARGETDURATION:4\n" + Array.from({ length: 400 }, (_, i) => {
  const n = String(i).padStart(5, "0");
  return `#EXT-X-MAP:URI="init${n}.mp4?playback_token=t"\n#EXTINF:4.000000,\nseg${n}.m4s?playback_token=t\n`;
}).join("") + "#EXT-X-ENDLIST\n";
const session = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod", quality: "auto" });
const playlist = (url) => (/\/s0\//.test(url) ? { status: 200, body: VOD } : { status: 200 });
const SLOW = /^Your connection is slower than this film needs/;

// The greedy feed's fetches over a link of `kbit` kbit/s (as tests/quality9.test.js): the bytes at that rate, a
// progress event each second. `t.rate` can change it for the fetches asked after.
function link(t, kbit) {
  t.rate = kbit;
  t.ctx.CS.xhrFetch = (url, signal, progress) => new Promise((resolve) => {
    const bytes = /seg\d{5}\.m4s/.test(url) ? (FILM_BITS * SEG) / 8 : 800, rate = t.rate;
    t.ctx.setTimeout(() => {
      const ms = Math.ceil((bytes * 8) / rate), from = t.now();
      if (progress) progress(0);
      const tick = () => {
        const done = t.now() - from >= ms;
        if (progress) progress(Math.min(bytes, Math.round(((t.now() - from) * rate) / 8)));
        if (done) resolve({ status: 200, data: { byteLength: bytes, slice() { return this; } } });
        else t.ctx.setTimeout(tick, Math.min(1000, ms - (t.now() - from)));
      };
      t.ctx.setTimeout(tick, Math.min(1000, ms));
    }, 50);
  });
}
// Plays on for `seconds`: the picture's time moves a second each second, held ahead as far as `held` seconds.
async function play(t, seconds, held = 60) {
  for (let i = 0; i < seconds; i++) {
    const v = t.video();
    v.readyState = 4;
    v.currentTime += 1;
    v.ranges = [[600, v.currentTime + held]];
    await t.advance(1000, { answer: false });
  }
}
// The 1 s timers by name: linkWatch's, set once when the player first starts, is the only one (the corner had its own).
const perSecond = (t) => t.timers.filter((x) => x.every === 1000).map((x) => x.fn.name || "anonymous").join(",");
const corner = (t) => (t.H.screens.player.el.querySelector(".osd-status") === null ? "none" : "a corner");
const playerText = (t) => String(t.H.screens.player.el.textContent);

async function opened(kbit, options = {}) {
  const t = await tv({ library: [film(1)], position: 600, session, playlist, info: { duration: 1600, mode: "remux", ...options.info } });
  Object.assign(t.H.cache, { store: new t.ctx.CS.MemoryStore(1e9), budget: 1e9 });
  link(t, kbit);
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(600);
  return { t };
}

test("normal play: nothing beside the clock, no note, and no 1 s timer of the player's own", async () => {
  const { t } = await opened(20000); // a link far faster than the film
  if (!t.H.screens.player.el.classList.contains("osd-on")) await t.key("info");
  for (let i = 0; i < 4; i++) {
    await play(t, 5);
    assert.equal(t.note(), "", `${5 * (i + 1)} s in: no words`);
  }
  assert.equal(corner(t), "none");
  assert.doesNotMatch(playerText(t), /ahead on this TV|on this TV/);
  assert.equal(perSecond(t), "linkWatch", "linkWatch's alone");
});

test("a starved player: nothing for the first seconds, then the one slow line, and it clears once clearly playing", async () => {
  const { t } = await opened(700); // 700 kbit/s for a 2.2 Mbit/s film: a 4 s fragment takes 12.6 s
  t.video().readyState = 2; // the picture stops: nothing to play
  t.video().ranges = [];
  t.video().emit("waiting");
  await t.advance(2000, { answer: false });
  assert.equal(t.note(), "", "no words for a moment's stop (no flicker)");
  await t.advance(4000, { answer: false });
  assert.match(t.note(), SLOW, "6 s of a stop on a link slower than the film");
  assert.equal(corner(t), "none", "the one line only");
  const said = t.note();
  // The link comes back: what's asked now arrives fast, and the picture plays with plenty ahead.
  t.rate = 50000;
  await t.advance(13000, { answer: false }); // the slow fragment on its way finishes
  await t.plays(601);
  assert.equal(t.note(), said, "the picture's return alone doesn't take the line away");
  await play(t, 2);
  assert.equal(t.note(), said, "2 s of picture: the line stays (no flicker)");
  await play(t, 5);
  assert.equal(t.note(), "", "5 s of clear play: gone");
  await play(t, 10);
  assert.equal(t.note(), "", "and stays gone");
});

test("about to run out: playing with little ahead on a slow link says the slow line before the picture stops", async () => {
  const { t } = await opened(700);
  await play(t, 2, 1); // just started: nothing measured yet
  assert.equal(t.note(), "");
  await play(t, 14, 1); // the first fragment took 12.6 s for 4 s of film: measured slower than the film
  assert.match(t.note(), SLOW);
  assert.match(t.note(), /Pause to let it load ahead\.$/, "what to do about it");
  assert.doesNotMatch(t.note(), /Waiting for more/, "the picture still plays");
  assert.equal(corner(t), "none");
});

test("a pause takes the slow line away", async () => {
  const { t } = await opened(700);
  t.video().readyState = 2;
  t.video().ranges = [];
  await t.advance(6000, { answer: false });
  assert.match(t.note(), SLOW);
  await t.key("pause");
  await t.advance(1000, { answer: false });
  assert.equal(t.note(), "", "paused: nothing to wait for");
});
