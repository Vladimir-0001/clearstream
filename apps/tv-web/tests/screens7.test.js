// Day 7, screens team (clearstream-nas/docs/PLAY-NOW.md "Day 7: screens").
// U7-6: the player's corner said "275 MB · hls.js + greedy cache" under "13:24 ahead on this TV". It says only what a
// family member reads: how much is ahead (or "Whole film on this TV"), and nothing at all without a download ahead.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film } = require("./tv_harness.js");

const VOD = "#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXT-X-TARGETDURATION:4\n#EXT-X-MAP:URI=\"init.mp4\"\n" +
  Array.from({ length: 10 }, (_, i) => `#EXTINF:4.0,\nseg${i}.m4s\n`).join("") + "#EXT-X-ENDLIST\n";
// What the corner shows, as markup (the day-6 code wrote innerHTML) and as text (h() and fill()).
const corner = (t) => {
  const el = t.H.screens.player.el.querySelector(".osd-status");
  return `${el.innerHTML ?? ""}|${el.textContent}`;
};

async function playing(options) {
  const t = await tv({ library: [film(1)], ...options });
  t.ctx.CS.xhrFetch = () => new Promise(() => {}); // the greedy feed's fragments never arrive: nothing ahead yet
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(0);
  if (!t.H.screens.player.el.classList.contains("osd-on")) await t.key("up"); // the OSD, with its corner
  await t.advance(2000); // its corner is drawn again every 2 s while the OSD shows
  return t;
}

test("U7-6: a download ahead shows how much is ahead, never the size or the engine", async () => {
  const t = await playing({ session: () => ({ session: "s0", playlist: "/api/media/hls/s0/index.m3u8", start: 0, timeline: "vod" }),
    playlist: () => ({ status: 200, body: VOD }) });
  const shown = corner(t);
  assert.match(shown, /0:00 ahead on this TV/);
  assert.doesNotMatch(shown, /hls\.js|greedy|cache|memory|\bMB\b|\bB\b/, shown);
});

test("U7-6: without a download ahead the corner is empty (it said hls.js)", async () => {
  const t = await playing({});
  assert.equal(corner(t), "|");
});
