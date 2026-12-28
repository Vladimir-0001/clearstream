// 12-26 (README "December 26: no server address on the start screen", bugfinder list #9): when the server doesn't
// answer at start, the TV said "Can’t reach the Static server at <address>. Trying again…" over the start screen.
// The family reads that line; an address is plumbing. It now says what is happening, without the address, keeps asking,
// and the app opens once the server answers. The whole TV app runs here (tests/tv_harness.js).
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv } = require("./tv_harness.js");

test("start screen: the server not answering is said without its address, and the app opens once it answers", async () => {
  let up = false, asked = 0;
  const t = await tv({
    answers: {
      "/api/auth/session": () => {
        asked++;
        if (!up) throw new TypeError("Failed to fetch");
        return { authenticated: true, username: "kid", csrf_token: "csrf-test" };
      },
    },
  });
  await t.flush();
  const msg = () => t.document.getElementById("boot-msg").textContent;
  assert.equal(msg(), "Static isn’t answering. Trying again…");
  assert.ok(!msg().includes("nas.test"), "no server address: " + msg());
  const before = asked;
  await t.advance(1100);
  assert.ok(asked > before, "it keeps asking");
  assert.equal(msg(), "Static isn’t answering. Trying again…");
  up = true;
  await t.advance(2100);
  assert.ok(["home", "whos"].includes(t.screen()), "a screen opens once the server answers: " + t.screen());
});
