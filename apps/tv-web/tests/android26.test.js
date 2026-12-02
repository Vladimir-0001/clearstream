// Day 26 (clearstream-nas/apps/android/README.md "Day 26: the TV app is the web TV app"): the Android TV app is a
// WebView around this page at /tv/?launcher=android. The shell sends Back as Escape (27) and the media keys as the
// codes core.js maps (shell/Shell.kt ShellKeys); the page's Exit dialog leaves through the shell's bridge
// (window.ClearstreamShell.exit / changeServer), and the Samsung and LG launchers' paths stay as they were.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film } = require("./tv_harness.js");

function bridge() {
  const calls = [];
  return { calls, ClearstreamShell: { exit: () => calls.push("exit"), changeServer: () => calls.push("changeServer") } };
}
const modal = (t) => t.H.screens.home.el.parentNode.querySelector(".modal");
const buttons = (t) => modal(t).querySelectorAll(".btn").map((b) => b.textContent);
// The shell's Back: a keydown and its keyup with the DOM key Escape (ShellKeys.script).
async function shellBack(t) {
  await t.key(27, { key: "Escape" });
  await t.keyup(27);
}
async function android(extra = {}) {
  const b = bridge();
  let backs = 0;
  const t = await tv({ library: [film(1)], search: "?launcher=android", globals: { ClearstreamShell: b.ClearstreamShell }, ...extra });
  t.ctx.history.back = () => { backs += 1; };
  return { t, calls: b.calls, backs: () => backs };
}

test("android shell: Back at Home asks Exit Clearstream?, and Exit leaves through the shell's bridge", async () => {
  const { t, calls, backs } = await android();
  assert.equal(t.screen(), "home");
  await shellBack(t);
  assert.ok(modal(t), "Back at Home: the page asks first, the app stays");
  assert.deepEqual(buttons(t), ["Exit", "Change server", "Cancel"]);
  assert.deepEqual(calls, [], "nothing left yet");
  await t.tap("ok"); // Exit has the focus
  assert.deepEqual(calls, ["exit"]);
  await t.advance(1000);
  assert.equal(backs(), 0, "no launcher page to go back to: history.back() is never the way out");
});

test("android shell: Change server asks the shell for the address prompt", async () => {
  const { t, calls, backs } = await android();
  await shellBack(t);
  await t.tap("right");
  assert.equal(t.focused().text, "Change server");
  await t.tap("ok");
  assert.deepEqual(calls, ["changeServer"]);
  assert.equal(backs(), 0);
});

test("android shell: a second Back closes the question; Back in the player leaves the player, never the app", async () => {
  const { t, calls } = await android({ position: 600 });
  await shellBack(t);
  await shellBack(t);
  assert.equal(modal(t), null, "Back closes Exit Clearstream?");
  await t.open(1); await t.answer(); await t.manifest(); await t.plays(0);
  assert.equal(t.screen(), "player");
  await shellBack(t);
  assert.equal(t.screen(), "home");
  assert.equal(modal(t), null);
  assert.deepEqual(calls, []);
});

test("android shell: the media keys the shell forwards (MediaPlayPause 179) pause and play the film", async () => {
  const { t } = await android({ position: 600 });
  await t.open(1); await t.answer(); await t.manifest(); await t.plays(0);
  await t.advance(2500);
  const v = t.video();
  assert.equal(v.paused, false);
  await t.key(179, { key: "MediaPlayPause" }); await t.keyup(179);
  assert.equal(v.paused, true);
  await t.advance(1000);
  await t.key(179, { key: "MediaPlayPause" }); await t.keyup(179);
  assert.equal(v.paused, false);
});

test("Samsung and LG launchers unchanged: Change server and Exit go back to the launcher page", async () => {
  for (const search of ["?launcher=tizen", "?launcher=webos"]) {
    let backs = 0;
    const t = await tv({ library: [film(1)], search });
    t.ctx.history.back = () => { backs += 1; };
    await t.tap("back");
    assert.deepEqual(buttons(t), ["Exit", "Change server", "Cancel"], search);
    await t.tap("right");
    await t.tap("ok");
    assert.equal(backs, 1, `${search}: Change server is the launcher, the previous page`);
    await t.tap("back");
    await t.tap("ok"); // Exit: no platform exit API in the harness, so the launcher (previous page) offers it
    await t.advance(400);
    assert.equal(backs, 2, search);
  }
});

test("a page that says launcher=android without the shell's bridge (a browser) keeps the launcher's way out", async () => {
  let backs = 0;
  const t = await tv({ library: [film(1)], search: "?launcher=android" });
  t.ctx.history.back = () => { backs += 1; };
  await t.tap("back");
  assert.deepEqual(buttons(t), ["Exit", "Change server", "Cancel"]);
  await t.tap("ok");
  await t.advance(400);
  assert.equal(backs, 1);
});
