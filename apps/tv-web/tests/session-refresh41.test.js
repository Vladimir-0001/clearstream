// Round 8, WEB-UX.md. Drive the whole TV app, including the actual player and profile picker.
// Hold HTTP replies independently of the virtual media clock. No household TV is involved.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, series, reply } = require("./tv_harness.js");

const session = (csrf_token) => ({ authenticated: true, username: "viewer", csrf_token });
const token = (request) => request.headers["X-CSRF-Token"];
const refused = () => reply(403, { detail: "Missing or invalid CSRF token" });
const key = "cs-tv:resume:viewer:11";
function hold() {
  let release;
  const response = new Promise(resolve => { release = resolve; });
  return { response, release };
}

async function start(testCase, { early, pause, refresh, heldPut, overlapping } = {}) {
  const errors = [];
  testCase.after(() => assert.deepEqual(errors, [], "no console errors"));
  let reads = 0;
  const t = await tv({
    library: [series()],
    globals: { console: { ...console, error: (...args) => errors.push(args) } },
    answers: {
      "/api/auth/session": () => {
        if (++reads === 1) return session("old");
        if (overlapping && reads === 3) return session("fresh");
        return refresh ? refresh.response : session("fresh");
      },
      // An ordinary read the player sends once per open (bugfinder #273 removed the /health read this used to hold).
      "/api/media/11/intro": () => early?.response,
      "/api/playback/11": (req) => {
        if (req.method !== "PUT") return;
        if (req.body.position === 31) return pause?.response;
        if (heldPut && req.body.position === 46) return heldPut.response;
        if (token(req) === "old") return refused();
      },
      "/api/playback/12": (req) => {
        if (overlapping && req.method === "PUT" && token(req) === "old") return refused();
      },
    },
  });
  await t.open(11);
  await t.answer();
  await t.manifest();
  await t.plays(31);
  t.wire = () => t.saves().map(r => [r.body.position, token(r)]);
  return t;
}

async function exit(t) {
  t.video().pause();
  await t.flush();
  t.video().currentTime = 149;
  t.H.player.close();
  await t.flush();
  assert.deepEqual(t.wire(), [[31, "old"], [149, "old"], [149, "fresh"]]);
  assert.equal(t.storage.has(key), false);
}

test("TV credentials: a 401 for a request sent before refresh cannot sign out the new session", async ctx => {
  const early = hold();
  const t = await start(ctx, { early });
  assert.equal(t.asked(/^\/api\/media\/11\/intro$/).length, 1);
  await exit(t);
  early.release(reply(401, {}));
  await t.flush();
  assert.equal(t.H.user(), "viewer");
  assert.equal(t.screen(), "home");
});

test("TV credentials: choosing the same profile keeps the token used to confirm Back", async ctx => {
  const t = await start(ctx);
  await exit(t);
  await t.H.askWho();
  assert.equal(t.screen(), "whos");
  await t.tap("ok");
  assert.equal(t.screen(), "home");
  await t.open(12);
  await t.answer();
  await t.manifest();
  await t.plays(52);
  assert.deepEqual(t.wire().at(-1), [52, "fresh"]);
});

async function deferredNext(ctx, overlapping = false) {
  const pause = hold(), refresh = hold();
  const t = await start(ctx, { pause, refresh, overlapping });
  t.video().pause();
  t.video().currentTime = 149;
  t.H.screens.player.el.querySelector(".osd-btn.next")._activate();
  await t.flush();
  pause.release(reply(503, {}));
  await t.flush();
  assert.deepEqual(t.wire(), [[31, "old"], [149, "old"]]);
  assert.equal(t.asked(/^\/api\/auth\/session$/).length, 2);
  return { t, refresh };
}

test("TV credentials: a forced Next write outlives the old player once, never for a retry", async ctx => {
  const { t, refresh } = await deferredNext(ctx);
  await t.open(13);
  refresh.release(session("fresh"));
  await t.flush();
  assert.deepEqual(t.wire(), [[31, "old"], [149, "old"]]);
  assert.equal(JSON.parse(t.storage.get(key)).position, 149);
});

test("TV credentials: a newer local checkpoint during refresh keeps playback on fresh credentials", async ctx => {
  const refresh = hold();
  const t = await start(ctx, { refresh });
  await t.advance(15000);
  await t.plays(46);
  assert.equal(t.asked(/^\/api\/auth\/session$/).length, 2);
  await t.advance(1100);
  await t.plays(47);
  assert.equal(JSON.parse(t.storage.get(key)).position, 47);
  refresh.release(session("fresh"));
  await t.flush();
  await t.advance(14000);
  await t.plays(61);
  assert.deepEqual(t.wire(), [[31, "old"], [46, "old"], [61, "fresh"]]);
  assert.equal(t.asked(/^\/api\/auth\/session$/).length, 2);
  assert.equal(t.storage.has(key), false);
});

test("TV credentials: an older refresh cannot replace the credential that the next episode uses", async ctx => {
  const { t, refresh } = await deferredNext(ctx, true);
  await t.answer();
  await t.manifest();
  await t.plays(52);
  assert.deepEqual(t.wire().slice(-2), [[52, "old"], [52, "fresh"]]);
  refresh.release(session("superseded"));
  await t.flush();
  t.video().currentTime = 81;
  t.video().pause();
  await t.flush();
  assert.deepEqual(t.wire(), [[31, "old"], [149, "old"], [52, "old"], [52, "fresh"], [81, "fresh"]]);
});

test("TV credentials: the point can advance before the stale PUT comes back", async ctx => {
  const heldPut = hold();
  const t = await start(ctx, { heldPut });
  await t.advance(15000);
  await t.plays(46);
  await t.advance(1100);
  await t.plays(47);
  heldPut.release(refused());
  await t.flush();
  await t.advance(14000);
  await t.plays(61);
  assert.deepEqual(t.wire(), [[31, "old"], [46, "old"], [61, "fresh"]]);
});

test("TV credentials: a rejected session read does not retire the exit position", async ctx => {
  const refresh = hold();
  const t = await start(ctx, { refresh });
  t.video().pause();
  await t.flush();
  t.video().currentTime = 149;
  t.H.player.close();
  await t.flush();
  const saved = t.storage.get(key);
  assert.equal(JSON.parse(saved).position, 149);
  refresh.release(reply(403, {}));
  await t.flush();
  assert.deepEqual(t.wire(), [[31, "old"], [149, "old"]]);
  assert.equal(t.storage.get(key), saved);
});

// Round 9: two session refreshes overlap. A starts for the deferred Next write at 149 s,
// B for the next episode's exit at 83 s. Only the newest refresh may install its token,
// whichever reply lands first.
async function overlap(ctx, order) {
  const errors = [];
  ctx.after(() => assert.deepEqual(errors, [], "no console errors"));
  const pause = hold(), held = [hold(), hold()];
  let reads = 0;
  const t = await tv({
    library: [series()],
    globals: { console: { ...console, error: (...args) => errors.push(args) } },
    answers: {
      "/api/auth/session": () => {
        reads++;
        return reads === 1 ? session("old") : held[reads - 2]?.response ?? reply(503, {});
      },
      "/api/playback/11": (req) => {
        if (req.method !== "PUT") return;
        if (req.body.position === 31) return pause.response;
        if (token(req) !== "fresh") return refused();
      },
      "/api/playback/12": (req) => {
        if (req.method === "PUT" && token(req) !== "fresh") return refused();
      },
    },
  });
  await t.open(11);
  await t.answer();
  await t.manifest();
  await t.plays(31);
  const wire = () => t.saves().map(r => [r.path.slice(-2), r.body.position, token(r)]);
  t.video().pause();
  t.video().currentTime = 149;
  t.H.screens.player.el.querySelector(".osd-btn.next")._activate();
  await t.flush();
  pause.release(reply(503, {}));
  await t.flush();
  await t.answer();
  await t.manifest();
  await t.plays(52);
  t.video().pause();
  await t.flush();
  t.video().currentTime = 83;
  t.H.player.close();
  await t.flush();
  assert.equal(reads, 3, "refresh A and refresh B are both held");
  const [a, b] = held;
  const tokens = { a: "superseded", b: "fresh" };
  for (const which of order) {
    (which === "a" ? a : b).release(session(tokens[which]));
    await t.flush();
  }
  await t.flush();
  const sent = wire();
  assert.deepEqual(sent.filter(([, , tk]) => tk === "superseded"), [], "the older refresh's token is never used");
  assert.deepEqual(sent.at(-1), ["12", 83, "fresh"]);
  assert.equal(t.storage.has("cs-tv:resume:viewer:12"), false, "the exit at 83 s is confirmed");
  return t;
}

test("TV credentials: an older refresh arriving first is ignored, the newest refresh's token is kept", async ctx => {
  await overlap(ctx, ["a", "b"]);
});

test("TV credentials: an older refresh arriving last cannot replace the newest refresh's token", async ctx => {
  await overlap(ctx, ["b", "a"]);
});
