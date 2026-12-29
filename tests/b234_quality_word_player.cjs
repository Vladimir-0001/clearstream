// Bug 234 in the web player: the one word after the episode line ("S1 E5 • Flawless") for the picture THIS screen
// shows now, its tap sheet (server, this screen, the reason), and its going with the player. Runs app.js's real
// openPlayer in the fake page (player_harness.js); quality-rating.js itself is checked in b234_quality_word.cjs.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const harness = require("./player_harness.js");
const Q = require("../app/static/quality-rating.js");
const fs = require("node:fs");
const path = require("node:path");

// The server's file: 4K HDR HEVC at 18 Mbit/s (a synthetic plan, no library data).
const SERVER = { width: 3840, height: 2160, codec: "hevc", bit_rate: 18.2e6, transfer: "smpte2084" };

async function opened() {
  const imported = [];
  // The NAS grants Lower (`quality: 'low'`) when asked, as d12_polish's player does.
  const session = { metadata: null, setActionHandler() {}, setPositionState() {} };
  const t = harness.player({
    info: { mode: "transcode", video: SERVER },
    recordClasses: true,
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: t.start(r), timeline: "event",
      ...(/quality=low/.test(r.path) ? { quality: "low" } : {}) }),
    context: {
      navigator: { vendor: "Google Inc.", userAgent: "Chrome test", mediaSession: session },
      // The page's lazy import("/static/quality-rating.js"): in a browser the script sets window.CSQuality.
      __import: (spec) => { imported.push(spec); t.ctx.CSQuality = Q; return Promise.resolve({}); },
    },
  });
  t.ctx.window.MediaMetadata = class { constructor(data) { Object.assign(this, data); } };
  await t.open(); await t.answer(); await t.plays(0);
  const word = t.$("#player-quality");
  const picture = async (width, height, event = "loadedmetadata") => {
    Object.assign(t.video(), { videoWidth: width, videoHeight: height });
    t.video().emit(event);
    await t.flush();
  };
  const sheet = () => t.elements.find((e) => t.classesOf(e).includes("quality-sheet") && !e.removed) ?? null;
  const rows = () => sheet().children.filter((k) => t.classesOf(k).includes("qs-row")).map((r) => r.children.map((c) => c.textContent));
  const why = () => sheet().children.find((k) => t.classesOf(k).includes("qs-why"))?.textContent ?? "";
  const tap = async () => { word.emit("click", { stopPropagation() {} }); await t.flush(); };
  return { t, word, session, imported, picture, sheet, rows, why, tap };
}

test("the word sits after the episode line and stays hidden until the picture's size is known", async () => {
  const { t, word, imported } = await opened();
  // index.html holds the word as a button right after the episode line, so no player has to make or move one.
  const page = fs.readFileSync(path.join(__dirname, "../app/static/index.html"), "utf8");
  assert.match(page, /<p id="player-sub" class="player-sub"><\/p>\s*<button id="player-quality" class="quality-word" type="button" hidden><\/button>/);
  assert.equal(word.hidden, true);
  assert.equal(word.textContent, "");
  assert.deepEqual(imported, [], "nothing loads before the picture does");
});

test("the word is what this screen shows: 4K = Flawless in the accent, a smaller picture changes it quietly", async () => {
  const { t, word, session, imported, picture } = await opened();
  await picture(3840, 2160);
  assert.deepEqual(imported, ["/static/quality-rating.js"]);
  assert.equal(word.hidden, false);
  assert.equal(word.textContent, "Flawless");
  assert.ok(t.classesOf(word).includes("is-top"), "Flawless in the accent colour");
  assert.equal(word.getAttribute("aria-label"), "Picture: Flawless. Details");
  assert.equal(session.metadata.artist, "Static • Flawless", "the lock screen's line carries the word too");
  const before = t.elements.length;

  await picture(1280, 720, "resize"); // the picture changed size under the same element
  assert.equal(word.textContent, "Low");
  assert.ok(!t.classesOf(word).includes("is-top"), "the others are quiet grey");
  assert.equal(session.metadata.artist, "Static • Low");
  assert.equal(t.alert(), undefined, "no message");
  // No pop: nothing of the word's is new, and no note or status (fill's own button redraws its icon at resize).
  assert.deepEqual(t.elements.slice(before).filter((e) => /quality|qs-/.test(e.attrs?.class ?? "") || e.attrs?.role), []);
  assert.deepEqual(imported, ["/static/quality-rating.js"], "loaded once");

  await picture(0, 0, "resize");
  assert.equal(word.hidden, true, "unknown = no word");
  assert.equal(word.textContent, "");
  assert.equal(session.metadata.artist, "Static", "as before the word");
});

test("a tap opens the two lines; the reason shows only when this screen has less, and says why", async () => {
  const { t, word, picture, sheet, rows, why, tap } = await opened();
  await picture(3840, 2160);
  await tap();
  assert.ok(sheet(), "the details sheet");
  assert.equal(sheet().getAttribute("aria-label"), "Picture details");
  assert.ok(t.$(".player-frame").kids.includes(sheet()));
  assert.deepEqual(rows(), [["Static server", "Flawless · 4K HDR · 18 Mbps"], ["This screen", "Flawless · 4K"]]);
  assert.equal(why(), "", "the same picture: no reason");
  await tap();
  assert.equal(sheet(), null, "a second tap closes it");

  await t.choose("Quality", "Lower"); // the viewer chose Lower: the NAS's smaller version plays
  await t.answer();
  await picture(1920, 1080, "resize");
  assert.equal(word.textContent, "Good");
  await tap();
  assert.deepEqual(rows()[1], ["This screen", "Good · 1080p"]);
  assert.equal(why(), "You chose Lower");
});

test("Escape closes the sheet (not the player) and gives focus back; so does a tap anywhere else", async () => {
  const { t, word, picture, sheet, tap } = await opened();
  await picture(3840, 2160);
  await tap();
  const open = sheet();
  let stopped = false;
  t.dialog().emit("keydown", { key: "Escape", stopPropagation() { stopped = true; } });
  assert.equal(sheet(), null);
  assert.ok(open.removed);
  assert.ok(stopped, "the player's own Escape never sees it");
  assert.equal(t.document.activeElement, word);
  assert.equal(t.dialog().open, true, "the player stays open");

  await tap();
  const outside = t.docListeners.get("pointerdown") ?? [];
  assert.equal(outside.length, 1);
  for (const fn of [...outside]) fn({ target: sheet() }); // a tap inside the sheet keeps it
  assert.ok(sheet());
  for (const fn of [...outside]) fn({ target: t.video() });
  assert.equal(sheet(), null);
  assert.equal((t.docListeners.get("pointerdown") ?? []).length, 0, "the outside listener goes with the sheet");

  let kept = false;
  t.dialog().emit("keydown", { key: "Escape", stopPropagation() { kept = true; } });
  assert.equal(kept, false, "with no sheet, Escape is the player's");
});

test("the sheet and the listeners go with the player; the word is left empty for the next one", async () => {
  const { t, word, picture, sheet, tap } = await opened();
  await picture(3840, 2160);
  await tap();
  const open = sheet();
  const keys = (t.dialog().listeners.get("keydown") || []).length;
  t.ctx.state.player.destroy();
  assert.equal(word.hidden, true, "the next player starts with no word");
  assert.equal(word.textContent, "");
  assert.ok(!t.classesOf(word).includes("is-top"));
  assert.equal((word.listeners?.get("click") ?? []).length, 0, "its tap goes too");
  assert.ok(open.removed);
  assert.ok((t.dialog().listeners.get("keydown") || []).length <= keys - 1, "the sheet's Escape listener goes too");
  assert.equal((t.docListeners.get("pointerdown") ?? []).length, 0);
  await picture(1280, 720, "resize");
  assert.equal(word.textContent, "", "a closed player's word no longer changes");
  assert.equal(word.hidden, true);
});

// #330 (docs/PICTURE.md "The picture word"): the viewer chose Lower and the picture is under 720p: the title line says
// Low, not Bad (the details sheet keeps the plain scale). The same picture nobody chose still says Bad.
test("#330: a picture the viewer chose smaller says Low on the title line, not Bad; unchosen it still says Bad", async () => {
  const { t, word, session, picture, tap, rows } = await opened();
  await picture(854, 480);
  assert.equal(word.textContent, "Bad", "nobody chose this: the plain scale");
  await t.choose("Quality", "Lower");
  await t.answer();
  await picture(640, 360, "resize");
  assert.equal(word.textContent, "Low", "chosen smaller: Low");
  assert.equal(word.getAttribute("aria-label"), "Picture: Low. Details");
  assert.equal(session.metadata.artist, "Static • Low");
  await tap();
  assert.deepEqual(rows()[1], ["This screen", "Bad · SD"], "the details keep the plain scale");
});

// #1245 r1: the word follows the choice itself. Back to Auto on a slow link, Auto may keep the very same stream, so no
// loadedmetadata or resize comes: the same small picture must say Bad again at once (it said Low while chosen).
test("#330: back to Auto with the same small picture, the word says Bad again at once (no picture event needed)", async () => {
  const { t, word, session, picture } = await opened();
  await t.choose("Quality", "Lower");
  await t.answer();
  await picture(640, 360, "resize");
  assert.equal(word.textContent, "Low");
  await t.choose("Quality", "Auto");
  await t.flush();
  assert.equal(word.textContent, "Bad", "nobody chose it now: the plain scale");
  assert.equal(word.getAttribute("aria-label"), "Picture: Bad. Details");
  assert.equal(session.metadata.artist, "Static • Bad", "the lock screen's line too");
});
