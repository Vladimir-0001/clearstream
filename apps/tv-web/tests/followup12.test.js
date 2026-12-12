// Day 12, clients follow-up (clearstream-nas/docs/PLAY-NOW.md "Day 12: apps", its follow-up note). The server now
// tells three GPU refusals apart (clearstream-nas/docs/STREAMING.md "Day 12: server" item 4), and the TV's Lower
// follows the web player's table: `no_gpu` (this NAS has no GPU it can use) holds for the viewing, as `not_lower`
// does, and playback-info can say it before any ask; `gpu_off` (switched off after failed starts) for 10 minutes;
// `gpu_busy` is temporary, as before.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const SEG = 4;
const VOD = "#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXT-X-TARGETDURATION:4\n" + Array.from({ length: 400 }, (_, i) => {
  const n = String(i).padStart(5, "0");
  return `#EXT-X-MAP:URI="init${n}.mp4?playback_token=t"\n#EXTINF:4.000000,\nseg${n}.m4s?playback_token=t\n`;
}).join("") + "#EXT-X-ENDLIST\n";
const FILM_BITS = 2.2e6;
// transcode.LOW_NO_GPU, LOW_GPU_OFF, LOW_GPU_BUSY (day 12).
const NO_GPU = "A lower quality of this film needs a graphics card, and your library has none it can use. This one keeps the original quality.";
const GPU_OFF = "A lower quality of this film needs the graphics card, which isn't available right now. This one keeps the original quality.";
const GPU_BUSY = "A lower quality of this film needs the graphics card, and it's in use for other films right now. This one keeps the original quality.";

function sessions(low = (r, start) => ({ quality: "low", timeline: "event", start })) {
  return (r, i) => {
    const start = +/start=([\d.]+)/.exec(r.query)[1];
    const base = { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8` };
    if (/quality=low/.test(r.query)) return { ...base, ...low(r, start) };
    return /native_vod=true/.test(r.query) ? { ...base, start: 0, timeline: "vod", quality: "auto" } : { ...base, start, timeline: "event", quality: "auto" };
  };
}
const playlist = () => ({ status: 200, body: VOD });
// The greedy feed's fetches over a link of `kbit` kbit/s (apps12.test.js's).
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
// Auto's step down on the slow link, refused with `code`; the copy then plays from 0 (the TV's lower quality is a new
// load, so its refusal is said once the picture plays).
async function refused(code, words) {
  const t = await stalled({ low: (r, start) => ({ quality: "auto", quality_reason: words, quality_code: code, timeline: "event", start }) });
  await t.advance(21000, { answer: false });
  assert.equal(lowAsks(t).length, 1, "Auto's step down asked once");
  await t.answer();
  await t.manifest();
  await t.plays(0);
  assert.equal(t.note(), words);
  return t;
}
async function lowerOff(t) {
  const m = await openQuality(t);
  const items = m.querySelectorAll(".menu-item");
  const off = items[1].classList.contains("off"), note = m.querySelector(".menu-note");
  return { items, off, note: note ? note.textContent : null };
}

test("day 12 follow-up: playback-info's no_gpu greys Lower out before any ask; a press asks nothing, nor does Auto", async () => {
  const t = await stalled({ info: { low_code: "no_gpu", low_reason: NO_GPU } });
  const got = await lowerOff(t);
  assert.equal(got.off, true, "before: on offer (no_gpu was a temporary code)");
  assert.equal(got.note, NO_GPU);
  t.H.nav.current = got.items[1];
  await t.key("ok");
  assert.equal(lowAsks(t).length, 0, "pressing it asks nothing");
  await t.key("back");
  await t.advance(60000, { answer: false });
  assert.equal(lowAsks(t).length, 0, "Auto never steps down for it");
});

test("day 12 follow-up: a refused ask with no_gpu greys Lower out for the whole viewing", async () => {
  const t = await refused("no_gpu", NO_GPU);
  let got = await lowerOff(t);
  assert.equal(got.off, true, "before: on offer, and the next press restarted the film for the same answer");
  assert.equal(got.note, NO_GPU);
  await t.key("back");
  await t.advance(30 * 60000, { answer: false });
  got = await lowerOff(t);
  assert.equal(got.off, true, "still after 30 minutes");
});

test("day 12 follow-up: gpu_off greys Lower out for 10 minutes, then the viewer may ask again", async () => {
  const t = await refused("gpu_off", GPU_OFF);
  let got = await lowerOff(t);
  assert.equal(got.off, true, "before: on offer at once");
  t.H.nav.current = got.items[1];
  await t.key("ok");
  assert.equal(lowAsks(t).length, 1, "a press asks nothing while it holds");
  await t.key("back");
  await t.advance(9 * 60000, { answer: false });
  assert.equal((await lowerOff(t)).off, true, "still at 9 minutes");
  await t.key("back");
  await t.advance(61000, { answer: false });
  got = await lowerOff(t);
  assert.equal(got.off, false, "on offer again after the NAS's 10 minutes");
  assert.equal(got.note, null);
  t.H.nav.current = got.items[1];
  await t.key("ok");
  assert.equal(lowAsks(t).length, 2, "the viewer's press asks");
});

test("day 12 follow-up guard: gpu_busy is temporary, as busy is: Lower stays on offer", async () => {
  const t = await refused("gpu_busy", GPU_BUSY);
  const got = await lowerOff(t);
  assert.equal(got.off, false);
  assert.equal(got.note, null);
  t.H.nav.current = got.items[1];
  await t.key("ok");
  assert.equal(lowAsks(t).length, 2, "the viewer may ask again");
});

test("day 12 follow-up: core lowHoldMs is the web player's table", () => {
  assert.equal(typeof CS.lowHoldMs, "function", "before: no such function");
  for (const code of ["not_lower", "no_picture", "no_vod", "no_gpu"]) {
    assert.equal(CS.lowHoldMs(code), Infinity, code);
    assert.equal(CS.lowForGood(code), true, code);
  }
  for (const code of ["gpu_off", "gpu_failed"]) {
    assert.equal(CS.lowHoldMs(code), 600000, code);
    assert.equal(CS.lowForGood(code), false, code);
  }
  for (const code of ["gpu_busy", "busy", "kept", "parked", "", null, undefined, "hasOwnProperty"]) assert.equal(CS.lowHoldMs(code), 0, String(code));
});
