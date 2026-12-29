// Bugfinder #327 (the real-life tester, 2026-12-28; docs/notes/tv/327-player-choice.md): OK on Settings' "Player"
// switched to "TV's own player" at once, and Back couldn't take it back. Now the row is a choice of two plain options,
// as "Space for downloaded video" above it: the current one marked, OK on it changes nothing, Back leaves as it was.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv } = require("./tv_harness.js");

const ENGINE = "cs-tv:engine";
const chips = (t) => t.H.screens.settings.el.querySelectorAll(".chip").filter((c) => /^(Static|TV’s own player)$/.test(c.textContent));
const current = (t) => chips(t).filter((c) => c.classList.contains("current")).map((c) => c.textContent);
// The fake page has no real layout to walk the remote through Settings, so the focus is put on the choice (as
// tests/apps14.test.js does).
async function walkTo(t, words) {
  t.H.nav.current = chips(t).find((c) => c.textContent === words);
  assert.ok(t.H.nav.current, `the "${words}" choice`);
}

test("#327: Settings' Player is two plain choices, Static marked; OK on the marked one and Back change nothing", async () => {
  const t = await tv();
  t.H.show("settings", {});
  await t.flush();
  const el = t.H.screens.settings.el;
  const row = el.querySelectorAll(".setting").find((x) => /^Player/.test(x.textContent));
  assert.ok(row, "the Player row");
  assert.ok(row.classList.contains("static"), "the row itself is a label, not a switch (before: OK on it switched)");
  assert.deepEqual(chips(t).map((c) => c.textContent), ["Static", "TV’s own player"]);
  assert.deepEqual(current(t), ["Static"], "the one in use is marked");
  await walkTo(t, "Static");
  await t.key("ok");
  assert.equal(t.storage.get(ENGINE), undefined, "OK on the current one switches nothing");
  assert.deepEqual(current(t), ["Static"]);
  assert.equal(t.H.nav.current.textContent, "Static", "and keeps the focus");
  await walkTo(t, "TV’s own player");
  await t.key("back");
  assert.notEqual(t.screen(), "settings", "Back leaves Settings");
  assert.equal(t.storage.get(ENGINE), undefined, "and nothing was switched");
});

test("#327: OK on \"TV’s own player\" chooses it, marked with the focus kept; OK on Static goes back", async () => {
  const t = await tv();
  t.H.show("settings", {});
  await t.flush();
  await walkTo(t, "TV’s own player");
  await t.key("ok");
  assert.equal(t.storage.get(ENGINE), "native");
  assert.deepEqual(current(t), ["TV’s own player"]);
  assert.equal(t.H.nav.current.textContent, "TV’s own player", "the focus stays on the choice after the redraw");
  await walkTo(t, "Static");
  await t.key("ok");
  assert.equal(t.storage.get(ENGINE), "auto");
  assert.deepEqual(current(t), ["Static"]);
});

test("#327: a TV already on its own player opens Settings with that one marked", async () => {
  const t = await tv({ mse: false });
  t.storage.set(ENGINE, "native");
  t.H.show("settings", {});
  await t.flush();
  assert.deepEqual(current(t), ["TV’s own player"]);
});

// #1192 r1 (the desk's review): a slow storage estimate holds Settings' redraw. "TV’s own player" chosen, then Left and
// OK on Static before the redraw came: the old drawing's Static compared with the value it was drawn with (Static) and
// saved nothing, so the TV's own player stayed saved and marked with Static focused.
test("#1192 r1: TV’s own player, then Static before a slow redraw: Static is saved and marked", async () => {
  const t = await tv();
  t.H.show("settings", {});
  await t.flush();
  const waits = [];
  t.ctx.navigator.storage = { estimate: () => new Promise((resolve) => waits.push(resolve)) };
  await walkTo(t, "TV’s own player");
  await t.key("ok");
  assert.equal(t.storage.get(ENGINE), "native");
  await walkTo(t, "Static"); // the drawing from before the press: its redraw waits for the estimate
  await t.key("ok");
  assert.equal(t.storage.get(ENGINE), "auto", "before: the second choice was dropped (native stayed saved)");
  waits.forEach((resolve) => resolve({ quota: 8e9, usage: 1e9 }));
  await t.flush();
  assert.deepEqual(current(t), ["Static"], "and marked once the redraw comes");
});
