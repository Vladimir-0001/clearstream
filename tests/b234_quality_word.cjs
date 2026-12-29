// Bug 234: the one-word picture rating (app/static/quality-rating.js), shared by web, the Home Screen app and the TV.
// Loaded the way the TV page does (a plain script in a window with no module), and checked at every edge of its size
// classes, and that the rate never changes the word. Its Chrome 53 syntax and APIs are checked by apps/tv-web/tests/compat.test.js.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const SRC = fs.readFileSync(path.join(__dirname, "../app/static/quality-rating.js"), "utf8");

function load() {
  const window = {};
  const ctx = vm.createContext({ window });
  vm.runInContext(SRC, ctx, { filename: "quality-rating.js" });
  return window.CSQuality;
}
const Q = load();
const word = (v) => Q.rate(v).word;

test("a plain script sets one global and needs no DOM, as the TV page loads it", () => {
  const window = {};
  vm.runInContext(SRC, vm.createContext({ window }), { filename: "quality-rating.js" });
  assert.deepEqual(Object.keys(window), ["CSQuality"]);
  assert.equal(typeof window.CSQuality.rate, "function");
  assert.equal(require("../app/static/quality-rating.js").rate({ width: 3840, height: 2160 }).word, "Flawless");
});

test("the word comes from the picture's size", () => {
  assert.equal(word({ width: 3840, height: 2160 }), "Flawless");
  assert.equal(word({ width: 2560, height: 1440 }), "Good");
  assert.equal(word({ width: 1920, height: 1080 }), "Good");
  assert.equal(word({ width: 1280, height: 720 }), "Low");
  assert.equal(word({ width: 854, height: 480 }), "Bad");
  assert.equal(word({ width: 640, height: 360 }), "Bad");
});

test("size class edges, by width or height, whichever is larger in class", () => {
  // Letterboxed films are judged by their width.
  assert.equal(Q.rate({ width: 3840, height: 1600 }).size, "4K");
  assert.equal(Q.rate({ width: 1920, height: 800 }).size, "1080p");
  assert.equal(Q.rate({ width: 1280, height: 536 }).size, "720p");
  // Each line: one pixel under falls to the class below.
  assert.equal(Q.sizeClass(3200, 0), 2160);
  assert.equal(Q.sizeClass(3199, 0), 1440);
  assert.equal(Q.sizeClass(0, 1800), 2160);
  assert.equal(Q.sizeClass(0, 1799), 1440);
  assert.equal(Q.sizeClass(1600, 0), 1080);
  assert.equal(Q.sizeClass(1599, 0), 720);
  assert.equal(Q.sizeClass(0, 900), 1080);
  assert.equal(Q.sizeClass(0, 899), 720);
  assert.equal(Q.sizeClass(1100, 0), 720);
  assert.equal(Q.sizeClass(1099, 0), 480);
  assert.equal(Q.sizeClass(0, 600), 720);
  assert.equal(Q.sizeClass(0, 599), 480);
  assert.equal(Q.sizeClass(0, 399), 0);
  assert.equal(Q.rate({ width: 480, height: 270 }).size, "SD");
});

test("unknown size = no word, whatever else is known", () => {
  for (const v of [undefined, null, {}, { width: 0, height: 0 }, { width: "x" }, { codec: "hevc", bit_rate: 9e6 }, { width: -1920 }]) {
    const r = Q.rate(v);
    assert.equal(r.word, "");
    assert.equal(r.tier, -1);
    assert.equal(r.top, false);
    assert.equal(Q.line(r), "");
  }
});

test("HDR and Dolby Vision are named but never lift the word", () => {
  assert.deepEqual([Q.rate({ width: 1920, height: 1080, transfer: "smpte2084" }).word, Q.rate({ width: 1920, height: 1080, transfer: "smpte2084" }).hdr], ["Good", "HDR"]);
  assert.equal(Q.rate({ width: 3840, height: 2160, transfer: "arib-std-b67" }).hdr, "HDR");
  assert.equal(Q.rate({ width: 3840, height: 2160, transfer: "smpte2084", dovi: { profile: 8 } }).hdr, "Dolby Vision");
  assert.equal(Q.rate({ width: 1280, height: 720, dovi: { profile: 5 } }).word, "Low");
  assert.equal(Q.rate({ width: 3840, height: 2160, transfer: "bt709" }).hdr, "");
});

test("the rate never changes the word: Mbps is for the details sheet only (docs/PICTURE.md)", () => {
  // The 12-26 frame check: the lowest-rate 1080p files were clean flat animation, so a starved rate keeps its size word.
  assert.equal(word({ width: 1920, height: 1080, codec: "h264", bit_rate: 0.4e6 }), "Good");
  assert.equal(word({ width: 3840, height: 2160, codec: "h264", bit_rate: 1e6, fps: 60 }), "Flawless");
  // And a generous rate never lifts a small picture.
  assert.equal(word({ width: 1280, height: 720, codec: "h264", bit_rate: 40e6 }), "Low");
  assert.equal(word({ width: 854, height: 480, codec: "hevc", mbps: 40 }), "Bad");
  assert.equal(Q.rate({ width: 1920, height: 1080, codec: "hevc", bit_rate: 0.45e6 }).mbps, 0.5, "still shown");
  assert.equal(Q.rate.length, 1, "no switched-off rate option");
  assert.equal(Q.h264Mbps, undefined);
});

test("the details line and the reason, only when the player shows less than the server has", () => {
  const server = Q.rate({ width: 3840, height: 2160, transfer: "smpte2084", codec: "hevc", bit_rate: 18.2e6 });
  const player = Q.rate({ width: 1920, height: 1080, codec: "h264", mbps: 6 });
  assert.equal(Q.line(server), "Flawless · 4K HDR · 18 Mbps");
  assert.equal(Q.line(player), "Good · 1080p · 6 Mbps");
  assert.equal(Q.line(Q.rate({ width: 1280, height: 720 })), "Low · 720p");
  assert.equal(Q.line(Q.rate({ width: 1920, height: 1080, bit_rate: 4.44e6 })), "Good · 1080p · 4.4 Mbps");
  assert.equal(Q.reason(server, player, "connection"), "Smaller to suit your connection");
  assert.equal(Q.reason(server, player, "server"), "This server can't make a smaller version");
  assert.equal(Q.reason(server, player, "chosen"), "You chose Lower");
  assert.equal(Q.reason(server, player, "other"), "");
  assert.equal(Q.reason(server, server, "connection"), "");
  assert.equal(Q.reason(player, server, "connection"), "");
  assert.equal(Q.reason(Q.rate({}), player, "connection"), "");
  assert.equal(Q.rate({ width: 3840, height: 2160 }).top, true);
  assert.equal(Q.rate({ width: 1920, height: 1080 }).top, false);
});

test("#330: titleWord: chosen Lower turns Bad into Low and nothing else; unchosen keeps the word", () => {
  const Q = require("../app/static/quality-rating.js");
  const at = (w, h) => Q.rate({ width: w, height: h });
  assert.equal(Q.titleWord(at(640, 360), true), "Low");
  assert.equal(Q.titleWord(at(640, 360), false), "Bad");
  assert.equal(Q.titleWord(at(1280, 720), true), "Low");
  assert.equal(Q.titleWord(at(1920, 1080), true), "Good");
  assert.equal(Q.titleWord(at(3840, 2160), true), "Flawless");
  assert.equal(Q.titleWord(at(0, 0), true), "");
});
