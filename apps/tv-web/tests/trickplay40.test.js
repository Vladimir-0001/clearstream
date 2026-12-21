// Day 40 (the owner: "why no keyframes on 10foot"): the seek bubble shows the frame it aims at, from the server's scrub
// thumbnails (clearstream-nas/docs/TRICKPLAY.md). The whole app runs through tests/tv_harness.js: the player is opened,
// plays, ▶ is pressed, and the bubble the viewer sees is read back (its picture's sheet, size and offset), with
// every console.error / console.warn the app writes caught and required to be none.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const CS = require("../www/js/core.js");
const { tv, film, reply } = require("./tv_harness.js");

// The server's index for a 1:34:17 film: a frame every 10 s, 320×180, 5×5 per sheet (app/trickplay.py).
const INDEX = {
  version: 1, interval: 10, width: 320, height: 180, columns: 5, rows: 5, count: 566, duration: 5657.12,
  sheets: Array.from({ length: 23 }, (_, i) => `/api/media/1/trickplay/k1/sheet_${String(i).padStart(3, "0")}.jpg`),
  bif: "/api/media/1/trickplay/k1/hd.bif",
};

// Images as the browser makes them: the test says when each one's picture is in (load()).
function images() {
  const made = [];
  class FakeImage {
    constructor() { this.src = ""; this.onload = null; this.onerror = null; made.push(this); }
    load() { if (this.onload) this.onload({}); }
  }
  return { FakeImage, made, of: (url) => made.filter((i) => i.src === url) };
}
function quietConsole() {
  const said = [];
  const c = Object.create(console);
  c.error = (...a) => said.push(["error", a.join(" ")]);
  c.warn = (...a) => said.push(["warn", a.join(" ")]);
  return { c, said };
}

async function playing(answer, extra = {}) {
  const img = images();
  const log = quietConsole();
  const t = await tv({
    library: [film(1)], answers: { "/api/media/1/trickplay.json": answer }, ...extra,
    globals: { Image: img.FakeImage, console: log.c, ...(extra.globals || {}) },
  });
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(0);
  return { t, img, log };
}
const bubbleOf = (t) => t.H.screens.player.el.querySelector(".scrub-bubble");
const thumbOf = (t) => bubbleOf(t).querySelector(".scrub-thumb");

test("200: ▶ shows the frame it aims at in the bubble, the next sheet loads behind it, no console errors", async () => {
  const { t, img, log } = await playing(INDEX);
  assert.equal(t.asked(/trickplay\.json$/).length, 0, "not asked while the picture has just started");
  await t.advance(4000);
  assert.equal(t.asked(/trickplay\.json$/).length, 1, "asked once, 4 s after the picture plays");
  await t.key("right");
  const bubble = bubbleOf(t);
  assert.ok(!bubble.classList.contains("hidden"), "the bubble shows");
  assert.match(bubble.textContent, /^0:10/, "the time it aims at, as before");
  assert.equal(thumbOf(t), null, "no picture until its sheet is in");
  assert.ok(img.of(INDEX.sheets[0]).length === 1, "the sheet for 0:10 loads");
  assert.ok(img.of(INDEX.sheets[1]).length === 1, "and the next one, the way ▶ moves");

  img.of(INDEX.sheets[0])[0].load();
  await t.flush();
  const thumb = thumbOf(t);
  assert.ok(thumb, "the frame shows once its sheet is in");
  assert.ok(bubble.classList.contains("with-thumb"));
  assert.equal(thumb.style.backgroundImage, `url("${INDEX.sheets[0]}")`);
  assert.equal(thumb.style.backgroundSize, "1440px 810px", "5×5 frames drawn 288 px wide");
  assert.equal(thumb.style.backgroundPosition, "-288px 0px", "frame 1 (0:10): the sheet's second column");
  assert.equal(bubble.childNodes[0], thumb, "the picture sits over the time");
  assert.match(bubble.textContent, /^0:10\+0:10$/, "the bubble's words are as they were");

  // Held ▶ runs past the first sheet (250 s): the last frame stays until the next sheet is in.
  for (let i = 0; i < 12; i++) await t.key("right", { repeat: true });
  const aim = bubble.textContent.match(/^(\d+):(\d\d)/);
  const seconds = +aim[1] * 60 + +aim[2];
  assert.ok(seconds >= 250, `held ▶ is past the first sheet (${seconds} s)`);
  assert.equal(thumbOf(t).style.backgroundImage, `url("${INDEX.sheets[0]}")`, "the last frame drawn stays meanwhile");
  const sheet = Math.floor(Math.round(seconds / 10) / 25);
  img.of(INDEX.sheets[sheet])[0].load();
  await t.flush();
  assert.equal(thumbOf(t).style.backgroundImage, `url("${INDEX.sheets[sheet]}")`, "then the frame it aims at");
  assert.ok(img.made.length <= 6, `a handful of sheets asked, not one per press (${img.made.length})`);
  assert.deepEqual(log.said, [], "nothing in the console");
});

test("202 (not drawn yet): the bubble is exactly as before, no picture, no sheet asked, no console errors", async () => {
  const { t, img, log } = await playing(reply(202, { status: "queued" }, { "Retry-After": "60" }));
  await t.advance(4000);
  assert.equal(t.asked(/trickplay\.json$/).length, 1);
  await t.key("right");
  const bubble = bubbleOf(t);
  assert.ok(!bubble.classList.contains("hidden"));
  assert.equal(thumbOf(t), null);
  assert.ok(!bubble.classList.contains("with-thumb"));
  assert.match(bubble.textContent, /^0:10\+0:10$/);
  assert.equal(img.made.length, 0, "no sheet is asked");
  await t.advance(60000);
  assert.equal(t.asked(/trickplay\.json$/).length, 1, "asked once per viewing: the next opening asks again");
  assert.deepEqual(log.said, []);
});

test("404 or a signed-out answer: no picture, no sign-out, no console errors", async () => {
  for (const answer of [reply(404, { detail: "No thumbnails for this file" }), reply(401, { detail: "Not signed in" })]) {
    const { t, img, log } = await playing(answer);
    await t.advance(4000);
    await t.key("right");
    assert.equal(t.screen(), "player", "still in the player");
    assert.equal(thumbOf(t), null);
    assert.equal(img.made.length, 0);
    assert.deepEqual(log.said, []);
  }
});

test("never in front of a start: not asked before the picture plays, nor for a download or with thumbnails off", async () => {
  const img = images();
  const t = await tv({ library: [film(1)], answers: { "/api/media/1/trickplay.json": INDEX }, globals: { Image: img.FakeImage } });
  await t.open(1);
  await t.advance(20000, { answer: false });
  assert.equal(t.asked(/trickplay\.json$/).length, 0, "the session isn't answered yet: nothing else is asked");

  for (const info of [{ downloading: { playable_seconds: 600 } }, { trickplay: false }]) {
    const { t: t2 } = await playing(INDEX, { info });
    await t2.advance(10000);
    assert.equal(t2.asked(/trickplay\.json$/).length, 0, JSON.stringify(info));
  }
});

test("a seek with thumbnails commits as it did without: one seek to the aimed time", async () => {
  const without = await playing(reply(202, { status: "queued" }));
  const withThumbs = await playing(INDEX);
  for (const { t, img } of [without, withThumbs]) {
    await t.advance(4000);
    await t.key("right"); await t.key("right"); await t.key("right");
    img.made.forEach((i) => i.load());
    await t.advance(1000);
  }
  const seeks = (t) => t.sessions.map((r) => r.query);
  assert.deepEqual(seeks(withThumbs.t), seeks(without.t), "the same session asks");
  assert.equal(withThumbs.t.video().currentTime, without.t.video().currentTime, "and the same place");
});

test("trickplayTile and TrickplaySheets: the web player's maths, at most `keep` sheets held", () => {
  assert.equal(CS.trickplayTile(null, 10, 288), null);
  assert.equal(CS.trickplayTile({ status: "queued" }, 10, 288), null, "a 202's body is no index");
  const last = CS.trickplayTile(INDEX, 99999, 288);
  assert.equal(last.index, 565);
  assert.equal(last.sheet, 22);
  assert.equal(last.position, "0px -486px", "frame 565: cell 15, column 0, row 3");
  assert.equal(CS.trickplayTile(INDEX, 254, 320).index, 25);
  assert.equal(CS.trickplayTile(INDEX, 254, 320).sheet, 1);

  const { FakeImage, made } = images();
  const readyCalls = [];
  const sheets = new CS.TrickplaySheets(() => new FakeImage(), (url) => readyCalls.push(url), 3);
  ["a", "b", "c", "a", "d"].forEach((u) => sheets.want(u));
  assert.equal(made.length, 4, "a sheet asked again is the one already loading");
  assert.deepEqual(sheets.held.map((x) => x.url), ["c", "a", "d"], "the oldest asked is let go first");
  made[1].load(); // b, let go: nothing drawn
  made[0].load(); // a
  assert.deepEqual(readyCalls, ["a"]);
  assert.ok(sheets.ready("a"));
  assert.ok(!sheets.ready("b"));
  sheets.clear();
  assert.ok(!sheets.ready("a"));
});
