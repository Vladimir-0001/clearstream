// Day 24, TV team (clearstream-nas/docs/PLAY-NOW.md "Day 24: a held OK acts once"): family promise 6, "a TV never gets
// stuck, and a key never does something many times". The gate (scripts/sandbox/promises.sh --only 6) held OK 1.5 s in
// the player and it flipped the pause 11 times; on a card never watched it went home → title → player, then flipped
// the pause 9 times. A held OK, Back or media key now acts once per press (CS.PressGate); held arrows still repeat.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

// A held remote key as the gate's play.py holds one: its keydown, repeats every 100 ms from 500 ms on (`repeat` as
// the TV sets it), then its release unless `release` is false.
async function hold(t, name, ms, { repeat = true, release = true } = {}) {
  await t.key(name);
  let at = 0;
  if (ms >= 500) { await t.advance(500); at = 500; await t.key(name, { repeat }); }
  while (at + 100 <= ms) { await t.advance(100); at += 100; await t.key(name, { repeat }); }
  await t.advance(ms - at);
  if (release) await t.keyup(name);
}
async function playing(options = {}) {
  const t = await tv({ library: [film(1)], position: 600, ...options });
  await t.open(1); await t.answer(); await t.manifest(); await t.plays(0);
  await t.advance(2500);
  const v = t.video();
  v.flips = 0;
  const pause = v.pause.bind(v), play = v.play.bind(v);
  v.pause = () => { if (!v.paused) v.flips += 1; pause(); };
  v.play = () => { if (v.paused) v.flips += 1; return play(); };
  return t;
}
// Whether a question is open (a boolean: an assert that prints a fake DOM node takes minutes).
const modal = (t) => !!t.H.screens.home.el.parentNode.querySelector(".modal");
const startOf = (r) => +/start=([\d.]+)/.exec(r.query)[1];
const starts = (t) => t.requests.filter((r) => /^\/api\/media\/\d+\/playback-info$/.test(r.path)).length;

// ----- core: the gate itself

test("core: PressGate: `repeat`, or a key with no release since its keydown < 750 ms ago, once this TV sends releases", () => {
  let now = 0;
  const g = new CS.PressGate(() => now);
  assert.equal(g.press("ok", false), false, "a press");
  now = 100;
  assert.equal(g.press("ok", false), false, "no release seen yet on this TV: a press, as before (a TV that sends none)");
  assert.equal(g.press("ok", true), true, "a repeat that says so");
  g.release("ok");
  assert.equal(g.upSeen, true);
  now = 200;
  assert.equal(g.press("ok", false), false, "pressed again after its release");
  now = 700;
  assert.equal(g.press("ok", false), true, "no release since: held (webOS and Tizen remotes whose repeats say repeat: false)");
  now = 1400;
  assert.equal(g.press("ok", false), true, "each repeat keeps it held");
  now = 2200;
  assert.equal(g.press("ok", false), false, "800 ms without a keydown: its release was lost; this is a new press");
  assert.equal(g.press("down", false), false, "another key: the remote let OK go");
  assert.equal(g.press("ok", false), false);
  assert.equal(g.press(null, false), false, "a key the app doesn't know");
  assert.equal(g.press(null, false), false);
  assert.ok(["ok", "back", "play", "pause", "playpause", "stop", "info"].every((k) => CS.ONCE_KEYS[k]));
  assert.ok(!["up", "down", "left", "right", "pageup", "pagedown", "ff", "rw", "digit"].some((k) => CS.ONCE_KEYS[k]));
});

// ----- the player

test("player: a held OK of 1.5 s flips the pause once (before: 11 times, as the gate measured)", async () => {
  const t = await playing();
  const v = t.video();
  await hold(t, "ok", 1500);
  assert.equal(v.flips, 1, "one pause, then nothing while OK is held");
  assert.equal(v.paused, true);
  await t.tap("ok"); // a fresh press plays again (the OSD's scrub has the focus)
  assert.equal(v.paused, false);
  assert.equal(v.flips, 2);
});

test("player: the same on a TV whose repeats say repeat: false, once it has sent a release", async () => {
  const t = await playing();
  await t.keyup("info"); // this TV sends releases
  const v = t.video();
  await hold(t, "ok", 1500, { repeat: false });
  assert.equal(v.flips, 1);
  assert.equal(v.paused, true);
});

test("player: held Play/Pause and Back act once: one flip; one Back to the title page, not on to Home", async () => {
  const t = await playing();
  const v = t.video();
  await hold(t, "playpause", 1500);
  assert.equal(v.flips, 1);
  t.H.show("home");
  await t.flush();
  t.H.show("title", { entry: { title: { id: "tt0000001", title: "Sandbox Test Film" }, lib: t.H.lib.byMedia[1], name: "Sandbox Test Film" } });
  await t.flush();
  await t.open(1); await t.answer(); await t.manifest(); await t.plays(0);
  assert.equal(t.screen(), "player");
  await hold(t, "back", 1500);
  assert.equal(t.screen(), "title", "one screen back (before: title, Home, then the Exit question opening and closing)");
  assert.equal(modal(t), false);
});

test("player: a held → seeks once, 10 s steps then 30 s, also when the TV's repeats say repeat: false", async () => {
  for (const repeat of [true, false]) {
    const t = await playing();
    await t.keyup("info");
    const before = t.sessions.length, from = startOf(t.sessions[before - 1]);
    await hold(t, "right", 1400, { repeat });
    await t.advance(3000);
    assert.equal(t.sessions.length - before, 1, "one start, after the key settles");
    // The press and 4 repeats: 10 s each; the 6 repeats after them: 30 s each (core.js SeekAccumulator.step).
    assert.equal(startOf(t.sessions[before]), from + 50 + 180, "repeat: " + repeat + " (before, with false: +110, no speed-up)");
  }
});

// ----- cards, buttons and dialogs

test("a held OK on a card never watched opens its title page once; Play isn't pressed (before: home → title → player)", async () => {
  const t = await tv({ library: [film(1), film(2, "Other Film")] });
  await t.advance(100);
  // 12-26 (names26): a poster card also carries its name tag, so the card is told by its label, not its text.
  assert.equal(t.H.nav.current.getAttribute("aria-label"), "Sandbox Test Film (2024)");
  await hold(t, "ok", 1500);
  assert.equal(t.screen(), "title");
  assert.equal(t.focused().text, "Play");
  assert.equal(starts(t), 0, "nothing started playing");
  assert.equal(t.sessions.length, 0);
  await t.tap("ok"); // a fresh press on Play plays
  assert.equal(t.screen(), "player");
  assert.equal(starts(t), 1);
});

test("a held Back goes back one screen; on Home it opens the Exit question and leaves it open", async () => {
  const t = await tv({ library: [film(1)] });
  await t.advance(100);
  await t.tap("ok");
  assert.equal(t.screen(), "title");
  await hold(t, "back", 1500);
  assert.equal(t.screen(), "home");
  assert.equal(modal(t), false, "before: the repeats went on to the Exit question and opened and closed it");
  await hold(t, "back", 1500);
  assert.ok(modal(t), "the Exit question stays open (before: each repeat closed or opened it)");
  assert.equal(t.focused().text, "Exit");
  await t.tap("back"); // a fresh Back closes it
  assert.equal(modal(t), false);
  assert.equal(t.screen(), "home");
});

test("a held OK on a dialog's button presses it once: the Exit question's Cancel, then nothing on Home's card", async () => {
  const t = await tv({ library: [film(1)] });
  await t.advance(100);
  await t.tap("back");
  assert.ok(modal(t));
  await t.tap("right");
  assert.equal(t.focused().text, "Cancel");
  await hold(t, "ok", 1500);
  assert.equal(modal(t), false);
  assert.equal(t.screen(), "home", "before: the repeats opened the card's title page and pressed its Play");
  assert.equal(starts(t), 0);
});

test("Who's watching?: a held OK picks the person once, and the repeats press nothing on Home", async () => {
  const t = await tv({ library: [film(1)], who: null });
  await t.advance(100);
  assert.equal(t.screen(), "whos");
  await hold(t, "ok", 1500);
  assert.equal(t.screen(), "home", "before: home → title → player");
  assert.deepEqual([...t.H.stack].map((e) => e.name), ["home"]);
  assert.equal(starts(t), 0);
});

test("a TV left idle: the key that wakes Who's watching? is held; its repeats don't pick a person", async () => {
  const t = await tv({ library: [film(1)] });
  await t.advance(100);
  await t.advance(CS.WHO_IDLE_MS + 60000); // the app's own idle clock
  await hold(t, "ok", 1500);
  assert.equal(t.screen(), "whos", "the person still gets to choose (before: the repeats chose the focused one)");
});

// ----- guards: what still repeats, and TVs that send no releases

test("guard: held arrows still repeat (scrolling): a held → moves as far as five presses", async () => {
  const library = [1, 2, 3, 4, 5, 6].map((i) => film(i, "Film " + i));
  const tapped = await tv({ library });
  await tapped.advance(100);
  const path = [];
  for (let i = 0; i < 5; i++) { await tapped.tap("right"); path.push(tapped.focused().text); }
  assert.equal(new Set(path).size, 5, "five different places: " + path.join(", "));
  const t = await tv({ library });
  await t.advance(100);
  await hold(t, "right", 800); // the press and 4 repeats
  assert.equal(t.focused().text, path[4]);
});

test("guard: a TV that sends no releases and no repeat flag still acts on every press, as before", async () => {
  const t = await tv({ library: [film(1)] });
  await t.advance(100);
  await t.key("ok");
  assert.equal(t.screen(), "title");
  await t.key("back");
  assert.equal(t.screen(), "home");
  await t.key("ok");
  assert.equal(t.screen(), "title", "two quick OKs, no releases: both act");
});
