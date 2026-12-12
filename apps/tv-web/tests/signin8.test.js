// Day 8, apps team (clearstream-nas/docs/PLAY-NOW.md "Day 8: apps").
// Device sign-in in a disk stall: since day 7 the server answers a poll whose session write waited out a stalled disk
// with 503 {"detail": "Your NAS is busy writing to its disk…", "reason": "disk"}, and keeps the approval for the next
// poll. The TV went on polling but said nothing, so after the phone's approval it seemed to ignore it.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, reply } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const DISK = { detail: "Your NAS is busy writing to its disk. Try again in a moment.", reason: "disk", retry_after: 5 };

test("core: a disk 503 poll is busy, the next answer isn't, and the approval after it signs in", async () => {
  const replies = [{ status: 428 }, { status: 503, body: DISK }, { status: 503, body: { detail: "Busy" } },
    { status: 200, body: { authenticated: true, csrf_token: "c" } }];
  const seen = [];
  const r = await CS.pollDeviceLogin(() => Promise.resolve(replies.shift()), "dc",
    { wait: () => Promise.resolve(), onBusy: (on) => seen.push(on) });
  assert.equal(r.status, "ok");
  assert.deepEqual(seen, [false, true, false], "only the disk 503 is the disk; a sign-in ends the polling");
});

test("the sign-in screen says why the approved code is slow, and signs in when the disk catches up", async () => {
  let polls = 0;
  const t = await tv({
    answers: {
      "/api/auth/session": { authenticated: false },
      "/api/auth/device/start": { device_code: "dc", user_code: "ABCD-EFGH", verification_uri: "http://nas.test/#link", interval: 3, expires_in: 600 },
      "/api/auth/device/poll": () => {
        polls += 1;
        if (polls === 1) return reply(428, { detail: "Waiting for approval.", status: "pending" });
        if (polls <= 3) return reply(503, DISK);
        return { authenticated: true, username: "viewer", csrf_token: "csrf-dev" };
      },
    },
  });
  await t.advance(100);
  assert.equal(t.screen(), "signin");
  const busy = () => t.H.screens.signin.el.querySelector(".device-busy").textContent;
  assert.equal(busy(), "", "pending: nothing more to say");
  await t.advance(3000);
  assert.equal(polls, 2);
  assert.equal(busy(), "Your library is busy writing to its disk. This TV keeps checking…");
  await t.advance(3000);
  assert.equal(polls, 3);
  assert.equal(t.screen(), "signin", "still waiting, still saying why");
  assert.match(busy(), /busy writing to its disk/);
  await t.advance(3000);
  assert.equal(polls, 4);
  assert.equal(t.screen(), "home", "the approval went through on the next poll");
});
