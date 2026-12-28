// Day 9, apps team (clearstream-nas/docs/PLAY-NOW.md "Day 9: apps").
// A lower quality on a slow link, in the TV app: the web player's day-8 rule (docs/IOS-PLAYBACK.md "Day 8: player").
// The TV showed its spinner stop after stop at the film's one quality. Now a measured slow link says so with both
// speeds, and after 15 s of such waiting within a minute Auto starts again once at the same spot with the NAS's
// `quality=low` (docs/STREAMING.md "Day 8: server"), as an event session; the Quality menu is the way back.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const SEG = 4; // seconds of film a fragment
const VOD = "#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXT-X-TARGETDURATION:4\n" + Array.from({ length: 400 }, (_, i) => {
  const n = String(i).padStart(5, "0");
  return `#EXT-X-MAP:URI="init${n}.mp4?playback_token=t"\n#EXTINF:4.000000,\nseg${n}.m4s?playback_token=t\n`;
}).join("") + "#EXT-X-ENDLIST\n";
const FILM_BITS = 2.2e6; // the film's own quality: 2.2 Mbit/s

// Sessions: the first is the film's own quality on native VOD (the greedy feed); an ask with quality=low is answered
// by `low(r)` (default: the NAS gives it, an event session at the asked point).
function sessions(low = (r, start) => ({ quality: "low", timeline: "event", start })) {
  return (r, i) => {
    const start = +/start=([\d.]+)/.exec(r.query)[1];
    const base = { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8` };
    if (/quality=low/.test(r.query)) { const got = low(r, start); return got instanceof Error ? got : { ...base, ...got }; }
    return /native_vod=true/.test(r.query) ? { ...base, start: 0, timeline: "vod", quality: "auto" } : { ...base, start, timeline: "event", quality: "auto" };
  };
}
const playlist = (url) => (/\/s0\//.test(url) ? { status: 200, body: VOD } : { status: 200 });

// The greedy feed's fetches over a link of `kbit` kbit/s: headers 50 ms after the ask, then the bytes at that rate,
// with a progress event each second (XMLHttpRequest's come about every 50 ms). `kbit: 0`: no answer at all.
function link(t, kbit) {
  const fetched = [];
  t.ctx.CS.xhrFetch = (url, signal, progress) => new Promise((resolve) => {
    const media = /seg\d{5}\.m4s/.test(url), bytes = media ? (FILM_BITS * SEG) / 8 : 800;
    fetched.push(url);
    if (!kbit) return;
    t.ctx.setTimeout(() => {
      const ms = Math.ceil((bytes * 8) / kbit), from = t.now(); // whole ms: the clock is 1.7e12, a float remainder never comes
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
  return fetched;
}

// Opens the film at 10:00, plays it, then the picture stops for want of data (nothing held ahead).
async function stalled(options = {}, kbit = 700) { // day 13: over half of the lower quality's 1.17 Mbit/s (CS.lowHelps), so Auto still steps down
  const t = await tv({ library: [film(1)], position: 600, session: sessions(options.low), playlist, info: options.info || {} });
  const fetched = link(t, kbit);
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(600);
  t.video().readyState = 2; // waiting: its time no longer moves
  t.video().emit("waiting");
  return { t, fetched };
}
const lowAsks = (t) => t.sessions.filter((r) => /quality=low/.test(r.query));
const qualityBtn = (t) => t.H.screens.player.el.querySelector(".osd-buttons").children.find((b) => /^Quality/.test(b.textContent));

test("a measured slow link says so, then Auto steps down once at the same spot, and says so", async () => {
  // At 700 kbit/s a 4 s fragment of a 2.2 Mbit/s film takes 12.6 s: it is slower than its film from 4 s on its way.
  // (Day 13: was 350 kbit/s, where Auto no longer steps down: apps13.test.js.)
  const { t } = await stalled();
  await t.advance(3000, { answer: false });
  assert.equal(t.note(), "", "not measured slow yet: under 4 s on its way");
  await t.advance(2500, { answer: false });
  assert.equal(t.note(), "Your connection is slower than this film needs. Waiting for more… Pause to let it load ahead.",
    "the fragment on its way is slower than its film (no speeds before one finished)");
  await t.advance(11000, { answer: false });
  assert.equal(lowAsks(t).length, 0, "not yet: 15 slow seconds within a minute");
  await t.advance(4000, { answer: false });
  assert.equal(lowAsks(t).length, 1, "the step down, about 19 s into the stop");
  const ask = lowAsks(t)[0];
  assert.match(ask.query, /^start=600\.00&audio=0&quality=low&keep=1$/, "at the same spot, an event session (no native_vod)");
  assert.equal(t.note(), "Your connection is slow. Switching to a lower quality…");
  assert.ok(t.requests.some((r) => r.method === "DELETE" && r.path === "/api/media/hls/s0"), "the old session goes, as a seek's");
  await t.answer();
  await t.manifest();
  await t.plays(0);
  assert.equal(t.note(), "Playing a lower quality because your connection is slow");
  assert.equal(qualityBtn(t).textContent, "Quality (Lower)");
  assert.equal(qualityBtn(t).classList.contains("on"), true);
  await t.advance(10500, { answer: false });
  assert.equal(t.note(), "", "the note's 10 s");
  // Once a viewing: the lower quality (1.2 Mbit/s) stops too on this link, and gets the words only, true ones.
  t.video().readyState = 2;
  const hls = t.client(), bytes = (1.2e6 * SEG) / 8;
  for (let i = 0; i < 3; i++) { // hls.js's own fragments now (an event session): 13.7 s on the wire for 4 s of film
    const at = t.now();
    const frag = { start: i * SEG, duration: SEG, stats: { loading: { start: at, first: at + 50, end: at + 50 + 13714 }, loaded: bytes } };
    hls.fire(t.Hls.Events.FRAG_LOADING, { frag });
    hls.fire(t.Hls.Events.FRAG_LOADED, { frag });
  }
  await t.advance(3000, { answer: false });
  assert.equal(t.note(), "Your connection is slower than this film needs (350 kbit/⁠s of 1.2 Mbit/⁠s). Waiting for more… Pause to let it load ahead.");
  await t.advance(60000, { answer: false });
  assert.equal(lowAsks(t).length, 1, "no second step down");
  assert.equal(t.sessions.length, 2);
  assert.match(t.note(), /^Your connection is slower than this film needs/, "still saying so");
});

test("a fragment held but not yet playing keeps the words and counts nothing; the picture moving once keeps them too", async () => {
  // Sandbox at 350 kbit/s: the element waited up to 6 s with the next 2 s fragment held, and the words went mid-stop.
  const { t } = await stalled();
  await t.advance(6000, { answer: false });
  assert.match(t.note(), /^Your connection is slower than this film needs/);
  t.video().ranges = [[600, 602]]; // the next fragment is in, the element hasn't played it yet
  await t.advance(30000, { answer: false });
  assert.match(t.note(), /^Your connection is slower than this film needs/, "still the words, not a blank");
  assert.equal(lowAsks(t).length, 0, "a stall with data held counts nothing");
  // Owner 12-25 (no flicker): one second of picture on a link still slower than the film doesn't end them; 5 s of
  // steady play with enough ahead does (tests/aheadquiet.test.js).
  t.video().currentTime = 601;
  await t.advance(1000, { answer: false });
  assert.match(t.note(), /^Your connection is slower than this film needs/, "a moment of picture: the words stay");
});

test("guards: a link that keeps up, a dead link, and a film the NAS can't convert never step down", async () => {
  // A stall while fragments arrive faster than they play: a busy TV, not the link. Nothing is claimed.
  let { t } = await stalled({}, 20000);
  await t.advance(40000, { answer: false });
  assert.equal(t.note(), "", "a link that keeps up");
  assert.equal(lowAsks(t).length, 0);
  // No answer at all (no headers): a dead link or a NAS that isn't answering, never "slower than this film needs".
  ({ t } = await stalled({}, 0));
  await t.advance(40000, { answer: false });
  assert.doesNotMatch(t.note(), /slower/, "a dead link");
  assert.equal(lowAsks(t).length, 0);
  // A film the NAS can't convert (no lower quality to give): the words, true, but no step and no Quality button.
  ({ t } = await stalled({ info: { convertible: false } }));
  await t.advance(40000, { answer: false });
  assert.match(t.note(), /^Your connection is slower than this film needs/);
  assert.equal(lowAsks(t).length, 0);
  assert.equal(qualityBtn(t).classList.contains("hidden"), true);
});

test("the NAS couldn't: its reason once the picture plays, the film plays on, and Auto doesn't try again", async () => {
  const reason = "A lower quality needs a converter, and every one is in use on another screen. This one keeps the original quality.";
  const { t } = await stalled({ low: (r, start) => ({ quality: "auto", quality_reason: reason, timeline: "event", start }) });
  await t.advance(21000, { answer: false });
  assert.equal(lowAsks(t).length, 1);
  await t.answer();
  await t.manifest();
  await t.plays(0);
  assert.equal(t.note(), reason, "the NAS's words, never a claim of a lower quality");
  assert.equal(qualityBtn(t).textContent, "Quality");
  t.video().readyState = 2;
  await t.advance(60000, { answer: false });
  assert.equal(lowAsks(t).length, 1, "no second ask in this viewing");
});

test("a lower quality that won't start (422) goes on at the film's own quality at the same spot", async () => {
  const refused = Object.assign(new Error("This file couldn't be converted"), { status: 422 });
  const { t } = await stalled({ low: () => refused });
  await t.advance(21000, { answer: false });
  await t.answer(); // the low ask: 422
  assert.equal(t.note(), "Your library couldn’t start the lower quality. Going on at the film’s own quality…");
  const again = t.sessions.at(-1);
  assert.match(again.query, /^start=600\.00&audio=0&native_vod=true&keep=1$/, "the film's own quality, where it was");
  assert.equal(lowAsks(t).length, 1);
});

// Day 9 review fixes (apps): a Lower the viewer chose that the NAS refuses fell through to "This file couldn't be
// converted", the picture stopped and the button still "Quality (Lower)". The web player's day-9 rule now.
test("the viewer's Lower refused (422): the film's own quality at the same spot, the menu says Auto, no second ask", async () => {
  const refused = Object.assign(new Error("This file couldn't be converted"), { status: 422 });
  // Every session is the native VOD playlist, so the start again is measured on its slow link like the first.
  const t = await tv({ library: [film(1)], position: 600, session: sessions(() => refused), playlist: () => ({ status: 200, body: VOD }) });
  link(t, 350);
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(600);
  await t.key("down");
  t.H.nav.current = qualityBtn(t);
  await t.key("ok");
  t.H.nav.current = t.H.screens.player.el.querySelector(".menu").querySelectorAll(".menu-item")[1];
  await t.key("ok");
  await t.answer(); // the low ask: 422
  assert.equal(t.note(), "Your library couldn’t start the lower quality. Going on at the film’s own quality…");
  assert.match(t.sessions.at(-1).query, /^start=600\.00&audio=0&native_vod=true&keep=1$/, "the film's own quality, where it was");
  assert.equal(qualityBtn(t).textContent, "Quality", "not claimed as Lower");
  await t.answer();
  await t.manifest();
  await t.plays(600);
  t.H.nav.current = qualityBtn(t);
  await t.key("ok");
  const items = t.H.screens.player.el.querySelector(".menu").querySelectorAll(".menu-item");
  assert.deepEqual(items.map((m) => m.textContent), ["✓Auto", "Lower"], "the menu says what plays");
  await t.key("back");
  t.video().readyState = 2; // a slow link now: Auto doesn't try the lower quality again in this viewing
  t.video().emit("waiting");
  await t.advance(60000, { answer: false });
  assert.equal(lowAsks(t).length, 1);
});

test("the Quality menu: Lower at the same spot with no note, Auto brings the film's own quality back", async () => {
  const t = await tv({ library: [film(1)], position: 600, session: sessions(), playlist });
  link(t, 20000);
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(600);
  await t.key("down"); // the buttons
  assert.equal(qualityBtn(t).classList.contains("hidden"), false, "offered for a film the NAS can convert");
  t.H.nav.current = qualityBtn(t);
  await t.key("ok");
  const menu = t.H.screens.player.el.querySelector(".menu");
  assert.deepEqual(menu.querySelectorAll(".menu-item").map((m) => m.textContent), ["✓Auto", "Lower"]);
  t.H.nav.current = menu.querySelectorAll(".menu-item")[1];
  await t.key("ok");
  assert.match(t.sessions.at(-1).query, /^start=600\.00&audio=0&quality=low&keep=1$/);
  await t.answer();
  await t.manifest();
  await t.plays(0);
  assert.equal(t.note(), "", "the viewer chose it: no note");
  assert.equal(qualityBtn(t).textContent, "Quality (Lower)");
  t.H.nav.current = qualityBtn(t);
  await t.key("ok");
  const items = t.H.screens.player.el.querySelector(".menu").querySelectorAll(".menu-item");
  assert.deepEqual(items.map((m) => m.textContent), ["Auto", "✓Lower"]);
  t.H.nav.current = items[0];
  await t.key("ok");
  assert.match(t.sessions.at(-1).query, /^start=600\.00&audio=0&native_vod=true&keep=1$/, "Auto: the film's own quality again");
  assert.equal(qualityBtn(t).textContent, "Quality");
});

test("hls.js's own fragments are measured too (no greedy feed)", async () => {
  const t = await tv({ library: [film(1)], position: 600, session: sessions(), playlist });
  t.storage.set("cs-tv:greedy", "off");
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(600);
  t.video().readyState = 2;
  const hls = t.client(), bytes = (FILM_BITS * SEG) / 8;
  for (let i = 0; i < 3; i++) { // three fragments, each 26 s on the wire for 4 s of film
    const at = t.now();
    const frag = { start: 600 + i * SEG, duration: SEG, stats: { loading: { start: at, first: at + 100, end: at + 100 + 26000 }, loaded: bytes } };
    hls.fire(t.Hls.Events.FRAG_LOADING, { frag });
    hls.fire(t.Hls.Events.FRAG_LOADED, { frag });
  }
  await t.advance(4000, { answer: false }); // owner 12-25: the words wait 3 s of a stop (was 1.5 s)
  // Day 12: the figures shown are rounded to 10 kbit/s (CS.steadyRate): 338 kbit/s shows as 340.
  assert.match(t.note(), /^Your connection is slower than this film needs \(340 kbit\/⁠s of 2\.2 Mbit\/⁠s\)/);
});

test("core: slowLink measures finished fragments and the one on its way, and claims nothing for a dead link", () => {
  const slow = [{ bytes: 1.1e6, wire: 25000, duration: 4 }, { bytes: 1.1e6, wire: 25000, duration: 4 }];
  const got = CS.slowLink(slow, null);
  assert.equal(Math.round(got.have / 1000), 352);
  assert.equal(got.need, 2.2e6);
  assert.equal(CS.slowLink([{ bytes: 1.1e6, wire: 2000, duration: 4 }], null), null, "faster than the film");
  assert.equal(CS.slowLink([], null), null, "nothing measured");
  const arriving = { duration: 4, arriving: 6000, loaded: 2.6e5, moving: true, asked: 6100, netError: false };
  assert.equal(Math.round(CS.slowLink([], arriving).have / 1000), 347, "the fragment on its way, slower than its film");
  assert.equal(CS.slowLink(slow, { ...arriving, moving: false }), null, "headers in, no bytes for 6 s: the link died");
  assert.equal(CS.slowLink(slow, { duration: 4, arriving: 0, loaded: 0, moving: false, asked: 7000, netError: false }), null, "no headers");
  assert.equal(CS.slowLink(slow, { duration: 4, arriving: 0, loaded: 0, moving: false, asked: 100, netError: true }), null, "a network error");
  assert.ok(CS.slowLink(slow, { duration: 4, arriving: 0, loaded: 0, moving: false, asked: 100, netError: false }), "a normal wait for headers keeps the history");
  assert.equal(CS.mbps(338000), "338 kbit/⁠s");
  assert.equal(CS.mbps(2.2e6), "2.2 Mbit/⁠s");
});
