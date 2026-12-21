// Day 40, owner P0 (apps/tv-web/README.md "Day 40"): "10 foot ... it plays then walls and says it's not downloaded yet
// until I close the stream and resume the episode when we actually do". An episode still downloading at its open is
// capped at what was on disk then (playback-info `downloading.playable_seconds`); the cap was never asked again, so a
// file that finished while it played still stopped at the old limit on "Still downloading". Production, 12-12: the
// Nebula's Get & play of media 80918 opened 47 s before the file finished and walled at 6:21 (playable ~383 s).
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film } = require("./tv_harness.js");

const capped = (t) => t.requests.filter((r) => /\/playback-info$/.test(r.path));

async function walled(playable = 120) {
  const t = await tv({ library: [film(1)], info: { duration: 1800, downloading: { playable_seconds: playable } } });
  await t.open(1);
  await t.answer(); await t.manifest(); await t.plays(30);
  const v = t.video();
  v.currentTime = playable - 1;
  v.emit("timeupdate"); // the limit: the app pauses with the words
  await t.flush();
  return t;
}

test("a file that finishes while it plays: the wall lifts and the episode plays on by itself", async () => {
  const t = await walled();
  const v = t.video();
  // the wall asked the server once more at once; still downloading then
  assert.equal(v.paused, true);
  assert.equal(t.note(), "Still downloading. You can watch up to 2:00.");
  t.info.downloading = null; // the download finished: playback-info says nothing about it any more
  await t.advance(10000); // the next refresh
  assert.equal(t.note(), "", "no 'Still downloading' for a file in the library");
  assert.equal(v.paused, false, "plays on, no close and resume");
  v.currentTime = 400; // well past the old limit
  v.emit("timeupdate");
  await t.flush();
  assert.equal(v.paused, false, "no wall past the old limit");
  assert.equal(t.note(), "");
  const asked = capped(t).length;
  await t.advance(60000);
  assert.equal(capped(t).length, asked, "the refresh stops once the file is finished");
});

test("finished before the wall: the refresh lifts the cap, so the wall never shows", async () => {
  const t = await tv({ library: [film(1)], info: { duration: 1800, downloading: { playable_seconds: 120 } } });
  await t.open(1);
  await t.answer(); await t.manifest(); await t.plays(30);
  t.info.downloading = null;
  await t.advance(10000);
  const v = t.video();
  v.currentTime = 125;
  v.emit("timeupdate");
  await t.flush();
  assert.equal(v.paused, false);
  assert.equal(t.note(), "");
});

test("still downloading: the limit follows the download, and a truly missing part still walls with its words", async () => {
  const t = await walled();
  const v = t.video();
  t.info.downloading = { playable_seconds: 125 }; // a little more: not enough to play on
  await t.advance(10000);
  assert.equal(v.paused, true);
  assert.equal(t.note(), "Still downloading. You can watch up to 2:05.");
  t.info.downloading = { playable_seconds: 300 }; // plenty more on disk
  await t.advance(10000);
  assert.equal(v.paused, false, "plays on with the new limit");
  assert.equal(t.note(), "");
  v.currentTime = 299;
  v.emit("timeupdate");
  await t.flush();
  assert.equal(v.paused, true, "the new limit is a wall too");
  assert.equal(t.note(), "Still downloading. You can watch up to 5:00.");
});

test("a quiet qBittorrent is no news: the cap holds", async () => {
  const t = await walled();
  t.info.downloading = null;
  t.info.download_unknown = true;
  await t.advance(30000);
  assert.equal(t.video().paused, true);
  assert.match(t.note(), /^Still downloading/);
});

test("the viewer's own pause at the wall stays when the file finishes", async () => {
  const t = await walled();
  await t.key("pause"); // already paused by the app; the viewer says pause too
  t.info.downloading = null;
  await t.advance(10000);
  assert.equal(t.video().paused, true, "the viewer paused: it stays paused");
  assert.equal(t.note(), "");
});
