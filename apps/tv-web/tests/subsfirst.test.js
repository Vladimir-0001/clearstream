// Subtitles first, TV team December 26 (clearstream-nas/docs/TV-FINDING-AND-PLAYER.md, "Subtitles first"): the player's
// row is Play, Subtitles, Audio, -10, +10, Start over, then Episodes, Quality, Next episode. Subtitles is one Right from
// Play: 3 presses from a playing film (Down, Right, OK), 6 to 8 before. Nothing slides under the remote: Subtitles keeps
// its place from the first moment (quiet until its list comes; pressed early, the sheet says it is looking and fills
// in), and Audio shows or goes only while the remote is not in the row. The whole TV app in tv_harness, pressing keys.
// Run: node --test tests/subsfirst.test.js
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film, series } = require("./tv_harness.js");

const VTT = "WEBVTT\n\n00:00:10.100 --> 00:00:10.200\nFirst";
const LIST = [{ id: "s0", label: "English", language: "en", forced: false }, { id: "s1", label: "Spanish", language: "es", forced: false }];
const TWO = [{ language: "eng", default: true }, { language: "spa" }];
const INFO = { mode: "transcode", duration: 5657.12, audio: TWO, convertible: true, downloading: null };

function held() {
  const gate = {};
  gate.until = new Promise((resolve) => { gate.go = resolve; });
  return gate;
}
const el = (t) => t.H.screens.player.el;
const buttons = (t) => el(t).querySelector(".osd-buttons").children;
const btn = (t, name) => buttons(t).find((b) => b.getAttribute("aria-label") === name);
// What the remote walks through, left of the gap: the buttons that are there, in order.
const leftRow = (t) => {
  const kids = buttons(t), gap = kids.findIndex((k) => k.classList.contains("osd-gap"));
  return kids.slice(0, gap).filter((b) => !b.classList.contains("hidden")).map((b) => b.getAttribute("aria-label"));
};
const at = (t) => t.H.nav.current && (t.H.nav.current.getAttribute("aria-label") || t.H.nav.current.textContent);
const menu = (t) => el(t).querySelector(".menu");
const sheet = (t) => menu(t).classList.contains("hidden") ? null : {
  title: menu(t).querySelector("h3").textContent,
  rows: menu(t).querySelectorAll(".menu-item").map((m) => m.textContent),
  note: (menu(t).querySelector(".menu-note") || { textContent: "" }).textContent,
};
const rowOn = (t) => el(t).classList.contains("osd-on");

// Right along the row to a button, at most 10 presses (a missing button fails here, not as a hang).
async function walkTo(t, name) {
  for (let i = 0; i < 10 && at(t) !== name; i++) await t.tap("right");
  assert.equal(at(t), name, "walked the row to " + name);
}
async function playing(t, id) {
  await t.open(id);
  await t.answer();
  await t.manifest();
  await t.plays(0);
}

test("the order: Play, Subtitles, Audio, the 10 s steps, Start over; Episodes, Quality, Next episode after the gap", async () => {
  const t = await tv({ library: [series(11, 3)] });
  await playing(t, 11);
  await t.advance(8000); // the row hides on its own while it plays: Audio (two languages) takes its place then
  assert.equal(rowOn(t), false);
  assert.deepEqual(leftRow(t), ["Pause", "Subtitles", "Audio", "Back 10 seconds", "Forward 10 seconds", "Start over"]);
  const kids = buttons(t), gap = kids.findIndex((k) => k.classList.contains("osd-gap"));
  assert.deepEqual(kids.slice(gap + 1).filter((b) => !b.classList.contains("hidden")).map((b) => b.getAttribute("aria-label") || b.textContent.trim()),
    ["Episodes", "Quality", "Next episode"]);
});

for (const kind of ["film", "episode"]) {
  test(`a playing ${kind}: Subtitles in 3 presses (Down, Right, OK), Audio in 4`, async () => {
    const t = await tv({ library: [kind === "film" ? film(1) : series(1, 3)], answers: { "/api/media/1/subtitles": LIST } });
    await playing(t, 1);
    await t.advance(8000);
    assert.equal(rowOn(t), false, "the row hidden: just the picture");
    await t.tap("down"); await t.tap("right");
    assert.equal(at(t), "Subtitles");
    assert.equal(btn(t, "Subtitles").classList.contains("quiet"), false, "lit: its list is there");
    await t.tap("ok");
    assert.deepEqual(sheet(t), { title: "Subtitles", rows: ["✓Off", "English", "Spanish"], note: "" });
    await t.tap("back");
    await t.tap("right"); await t.tap("ok");
    assert.equal(sheet(t).title, "Audio", "Audio is the next one along");
  });
}

// Chrome pictures (tests/d39_tv_player_dpad_browser.cjs D1): the controls open on the progress bar, and Down went to
// what sat under the bar's middle, Start over, not Play. One OK there lost the person's place.
test("the controls just opened on the progress bar: Down is Play, Right is Subtitles", async () => {
  const t = await tv({ library: [film(1)], answers: { "/api/media/1/subtitles": LIST } });
  await playing(t, 1);
  assert.equal(at(t), "Playback position", "the controls open on the progress bar");
  await t.tap("down");
  assert.equal(at(t), "Pause", "Down lands on Play, never Start over");
  await t.tap("right");
  assert.equal(at(t), "Subtitles");
  // Up to the bar and Down back to the same control are walked with layout in the Chrome test (D2).
});

test("pressed before the list came: the sheet says it is looking, then fills in with the cursor where it was", async () => {
  const gate = held();
  const t = await tv({ library: [film(1)], answers: {
    "/api/media/1/subtitles": async () => { await gate.until; return LIST; }, "/api/media/1/subtitles/s0.vtt": VTT } });
  await playing(t, 1);
  assert.equal(btn(t, "Subtitles").classList.contains("hidden"), false, "Subtitles is there from the first moment");
  assert.equal(btn(t, "Subtitles").classList.contains("quiet"), true, "quiet until its list comes");
  await t.advance(8000); // a slow list: the row has hidden, the film plays
  assert.equal(rowOn(t), false);
  await t.tap("down"); await t.tap("right");
  assert.equal(at(t), "Subtitles", "the same 2 presses as with a list");
  await t.tap("ok");
  assert.deepEqual(sheet(t), { title: "Subtitles", rows: ["✓Off"], note: "Looking for subtitles…" });
  assert.equal(at(t), "✓Off");
  gate.go();
  await t.advance(500);
  assert.deepEqual(sheet(t), { title: "Subtitles", rows: ["✓Off", "English", "Spanish"], note: "" }, "filled in, in place");
  assert.equal(at(t), "✓Off", "the cursor stays on the row the person is on");
  assert.equal(btn(t, "Subtitles").classList.contains("quiet"), false);
  t.H.nav.current = menu(t).querySelectorAll(".menu-item")[1]; // Down in the sheet: placed by hand (one fake row height)
  await t.tap("ok");
  assert.equal(sheet(t), null, "picked");
  await t.advance(500); // lit once the track is read
  assert.equal(btn(t, "Subtitles").classList.contains("on"), true, "English on");
});

for (const [kind, words] of [["film", "This film has no subtitles."], ["episode", "This episode has no subtitles."]]) {
  test(`a ${kind} with none: Subtitles stays in its place, quiet, and its sheet says so plainly`, async () => {
    const t = await tv({ library: [kind === "film" ? film(1) : series(1, 3)], answers: { "/api/media/1/subtitles": [] } });
    await playing(t, 1);
    await t.advance(8000);
    assert.deepEqual(leftRow(t).slice(0, 3), ["Pause", "Subtitles", "Audio"]);
    assert.equal(btn(t, "Subtitles").classList.contains("quiet"), true);
    await t.tap("down"); await t.tap("right"); await t.tap("ok");
    assert.deepEqual(sheet(t), { title: "Subtitles", rows: ["✓Off"], note: words });
  });
}

test("a list that stays away: the sheet says subtitles aren't available right now, never a code", async () => {
  const t = await tv({ library: [film(1)], answers: { "/api/media/1/subtitles": () => { throw new TypeError("Failed to fetch"); } } });
  await playing(t, 1);
  await t.advance(300000);
  await t.tap("down"); await t.tap("right"); await t.tap("ok");
  assert.deepEqual(sheet(t), { title: "Subtitles", rows: ["✓Off"], note: "Subtitles aren’t available right now." });
});

test("answers arriving while the row is open move nothing: the same buttons, the cursor on the same one", async () => {
  const info = held(), subs = held();
  const t = await tv({ library: [film(1)], answers: {
    "/api/media/1/playback-info": async () => { await info.until; return INFO; },
    "/api/media/1/subtitles": async () => { await subs.until; return LIST; } } });
  await t.open(1);
  await t.advance(300, { answer: false });
  assert.equal(rowOn(t), true, "the row is up while it starts");
  // The fake layout puts every row at the same height, so Down from the progress bar is placed by hand (as followup9).
  t.H.nav.current = buttons(t)[0]; // Play (it says Play or Pause)
  await walkTo(t, "Subtitles");
  const before = leftRow(t).slice(1); // the first is Play, then Pause once it plays: the same button
  assert.deepEqual(before, [ "Subtitles", "Back 10 seconds", "Forward 10 seconds", "Start over"], "Audio not known yet: not there");
  info.go();
  await t.advance(1000);
  await t.manifest(); await t.plays(0);
  subs.go();
  await t.advance(500);
  await t.tap("left"); await t.tap("right"); // pressing keeps the row up
  assert.equal(rowOn(t), true);
  assert.deepEqual(leftRow(t).slice(1), before, "two languages came, but Audio waits until the row is down");
  assert.equal(at(t), "Subtitles", "the cursor on the button the person is on");
  await t.tap("right");
  assert.equal(at(t), "Back 10 seconds", "Right lands where it did before the answers");
  await t.advance(8000);
  assert.equal(rowOn(t), false);
  assert.deepEqual(leftRow(t), ["Pause", "Subtitles", "Audio", "Back 10 seconds", "Forward 10 seconds", "Start over"], "Audio took its place out of sight");
});

test("Next episode, the person already in the row: Audio keeps its place until the row is down", async () => {
  const one = { ...INFO, audio: [{ language: "eng", default: true }] }, info = held();
  const t = await tv({ library: [series(1, 3)], answers: { "/api/media/2/playback-info": async () => { await info.until; return one; } } });
  await playing(t, 1);
  await t.advance(8000);
  assert.deepEqual(leftRow(t).slice(0, 3), ["Pause", "Subtitles", "Audio"]);
  await t.tap("down");
  t.H.nav.current = buttons(t).find((b) => /Next episode/.test(b.textContent));
  await t.tap("ok");
  await t.advance(300, { answer: false });
  t.H.nav.current = buttons(t)[0]; // placed by hand: see above
  await walkTo(t, "Subtitles");
  info.go();
  await t.advance(1000);
  await t.manifest(); await t.plays(0);
  await t.tap("left"); await t.tap("right");
  assert.equal(rowOn(t), true);
  assert.deepEqual(leftRow(t).slice(0, 3), ["Pause", "Subtitles", "Audio"], "one language now, but nothing goes under the remote");
  assert.equal(at(t), "Subtitles");
  await t.advance(8000);
  assert.equal(rowOn(t), false);
  assert.deepEqual(leftRow(t).slice(0, 3), ["Pause", "Subtitles", "Back 10 seconds"], "gone out of sight");
});

test("languages known while the cursor is on the progress bar: Audio takes its place at once, the cursor stays put", async () => {
  const info = held();
  const t = await tv({ library: [film(1)], answers: { "/api/media/1/playback-info": async () => { await info.until; return INFO; } } });
  await t.open(1);
  await t.advance(300, { answer: false });
  assert.equal(rowOn(t), true);
  assert.equal(at(t), "Playback position", "the row opens on the progress bar");
  assert.equal(leftRow(t).includes("Audio"), false);
  info.go();
  await t.advance(500);
  assert.equal(rowOn(t), true, "the row is still up");
  assert.deepEqual(leftRow(t).slice(1, 3), ["Subtitles", "Audio"], "the remote is not in the row: Audio shows now");
  assert.equal(at(t), "Playback position");
});

test("the Audio sheet opened before the languages are known says it is looking, then lists them", async () => {
  const info = held();
  const t = await tv({ library: [series(1, 3)], answers: { "/api/media/2/playback-info": async () => { await info.until; return INFO; } } });
  await playing(t, 1);
  await t.advance(8000);
  await t.tap("down");
  t.H.nav.current = buttons(t).find((b) => /Next episode/.test(b.textContent));
  await t.tap("ok");
  await t.advance(300, { answer: false });
  t.H.nav.current = buttons(t)[0]; // placed by hand: see above
  await walkTo(t, "Audio");
  await t.tap("ok");
  assert.deepEqual(sheet(t), { title: "Audio", rows: ["Looking for audio tracks…"], note: "" });
  info.go();
  await t.advance(500);
  assert.equal(sheet(t).title, "Audio");
  assert.equal(sheet(t).rows.length, 2, "both languages, in place");
  assert.equal(sheet(t).rows.some((r) => /Looking/.test(r)), false);
});
