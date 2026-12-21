// Day 41, episodes team round 6 (apps/tv-web/README.md "Day 41: round 6"): a request asked in a session that has since
// ended never answers, so nothing it would have reset may stay set. The desk's re-check of #625 round 5 held a profile
// pick (the switch out), let a playback read answer 401 (the session ends), then answered the switch 404: the picker's
// `picking` (and the profile key's `busy`) stayed true, and every later pick sent nothing. The new session clears them.
// Rendered through the app's own screens (tv_harness). Each fails on aedefca3.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, reply } = require("./tv_harness.js");

for (const asks of [false, true]) {
  test(`R6 ${asks ? "a profile with a key" : "a profile"}: a pick held across a 401 never locks the picker`, async () => {
    let playback, switched, switches = 0;
    const answers = {
      "/api/auth/tv/people": { people: [{ id: 2, name: "Bee", asks }] },
      "/api/playback": () => new Promise((r) => { playback = r; }),
      "/api/auth/tv/switch": () => { switches++; return new Promise((r) => { switched = r; }); },
    };
    const t = await tv({ answers });
    await t.H.askWho();
    const pick = async () => {
      t.H.nav.current = t.H.screens.whos.row.children[0];
      await t.key("ok");
      if (asks && t.screen() === "whoskey") { // the profile's key, then submit
        const key = t.H.screens.whoskey;
        key.key = "x"; key.submit();
        await t.flush();
      }
    };
    await pick();
    assert.equal(switches, 1, "the first pick asked to switch");
    playback(reply(401, {})); // a playback read meanwhile: this session ended
    await t.flush();
    switched(reply(404, {})); // the held switch answers in a session that is gone: dropped
    await t.flush();
    assert.ok(!t.H.screens.whos.picking, "the picker still says a pick is out");
    assert.ok(!t.H.screens.whoskey.busy, "the profile key still says it is busy");
    await pick();
    assert.equal(switches, 2, "the next pick sent nothing: the picker is locked");
  });
}
