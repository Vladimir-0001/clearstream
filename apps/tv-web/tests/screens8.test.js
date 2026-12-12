// Day 8, apps team (clearstream-nas/docs/PLAY-NOW.md "Day 8: apps").
// "Play here instead" on the TV: the screen limit's 409 was a dead end ("Your account is already playing on 2 other
// screens…" for 10 minutes). As the web player since day 7, the TV asks /api/media/screens/taken and offers the place
// back; only the viewer's press takes it (POST /api/media/screens/take-back), a failure says why, and a viewing the
// viewer left is never opened again.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film, reply } = require("./tv_harness.js");

const LIMIT = "Your account is already playing on 2 other screens. Playback here stopped when one of them started.";
const TAKEN = "Your other screen (Chrome on Linux) took this screen's place 1 s ago: one account can play on 2 screens " +
  "at once. Play here instead to stop it there, or watch here once one of your screens stops.";
const refused = (text = LIMIT) => Object.assign(new Error(text), { status: 409 });
const ok = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: +/start=([\d.]+)/.exec(r.query)[1], timeline: "event" });
const modal = (t) => t.document.body.querySelector(".modal");
const takeBacks = (t) => t.requests.filter((r) => r.path === "/api/media/screens/take-back");

// A failed assertion about a DOM node would print the whole fake DOM: tests compare `!!modal(t)` instead.
// The film played to 40 s; another screen of the account took its place (the playlist's 404 with
// X-Clearstream-Stopped), and its start again got the 409. `answers` are the screen routes' answers.
async function replaced(answers, sessionAnswers = [refused()]) {
  let n = 0;
  const t = await tv({
    library: [film(1)], answers,
    session: (r, i) => (i === 0 ? ok(r, i) : sessionAnswers[n++] ?? ok(r, i)),
  });
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(40);
  t.client().raise({ fatal: false, type: t.Hls.ErrorTypes.NETWORK_ERROR, details: "levelLoadError",
    networkDetails: { status: 404, getResponseHeader: (k) => (k.toLowerCase() === "x-clearstream-stopped" ? "account" : null) } });
  await t.flush();
  await t.answer(); // the start again: refused
  return t;
}

test("the screen limit names the screen that took this one's place and offers Play here instead", async () => {
  const t = await replaced({ "/api/media/screens/taken": { text: TAKEN, holds: true, ago: 1.2 },
    "/api/media/screens/take-back": reply(204, null) });
  assert.equal(t.sessions.length, 2);
  const card = modal(t);
  assert.ok(card, "the card shows");
  assert.equal(card.querySelector("h2").textContent, "Playing on too many screens");
  // Day 12 (apps12.test.js): the server's "1 s ago" becomes the TV's clock time, with a 2-digit hour.
  const clock = new Date(t.now() - 1200).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  assert.equal(card.querySelector("p").textContent, TAKEN.replace("took this screen's place 1 s ago", `has had this screen's place since ${clock}`));
  assert.deepEqual(card.querySelectorAll(".btn").map((b) => b.textContent), ["Play here instead", "Back"]);
  assert.equal(t.focused().text, "Play here instead");
  assert.equal(t.spinner(), false);
  await t.advance(120000);
  assert.equal(takeBacks(t).length, 0, "only a press takes the place back");
  assert.equal(t.sessions.length, 2, "and nothing starts by itself");
  await t.key("ok");
  assert.equal(!!modal(t), false);
  assert.equal(takeBacks(t).length, 1);
  assert.equal(takeBacks(t)[0].method, "POST");
  assert.equal(takeBacks(t)[0].headers["X-CSRF-Token"], "csrf-test", "the cookie session's CSRF header");
  await t.flush();
  assert.equal(t.sessions.length, 3, "the start again");
  assert.match(t.sessions[2].query, /^start=40\.00&audio=0/, "where the film was");
  await t.answer();
  await t.manifest();
  assert.equal(t.video().paused, false, "it plays");
});

test("a failed take-back says why on the card, and the next press works", async () => {
  let n = 0;
  const t = await replaced({
    "/api/media/screens/taken": { text: TAKEN, holds: true, ago: 1 },
    "/api/media/screens/take-back": () => (n++ === 0 ? reply(500, { detail: "Your NAS had a problem. Try again." }) : reply(204, null)),
  });
  await t.key("ok");
  await t.flush();
  const card = modal(t);
  assert.ok(card, "the card again");
  assert.equal(card.querySelector(".said").textContent, "Your NAS had a problem. Try again.");
  assert.equal(t.sessions.length, 2, "no start after a failure");
  assert.equal(t.spinner(), false);
  await t.key("ok");
  await t.flush();
  assert.equal(takeBacks(t).length, 2);
  assert.equal(t.sessions.length, 3);
});

test("an unreachable NAS says so; a 409 (no screen holds this one's place now) starts anyway", async () => {
  const t = await replaced({
    "/api/media/screens/taken": { text: TAKEN, holds: false, ago: 1 },
    "/api/media/screens/take-back": () => { throw new TypeError("Failed to fetch"); },
  });
  await t.key("ok");
  await t.flush();
  assert.equal(modal(t).querySelector(".said").textContent, "Can’t reach your library. Check the TV’s connection, then try again.");
  assert.equal(t.sessions.length, 2);

  const u = await replaced({
    "/api/media/screens/taken": { text: TAKEN, holds: false, ago: 1 },
    "/api/media/screens/take-back": reply(409, { detail: "No other screen of yours took this screen's place" }),
  });
  await u.key("ok");
  await u.flush();
  assert.equal(!!modal(u), false);
  assert.equal(u.sessions.length, 3, "the start shows its own answer");
});

test("Back while the NAS answers the take-back: nothing reopens", async () => {
  let release;
  const t = await replaced({
    "/api/media/screens/taken": { text: TAKEN, holds: true, ago: 1 },
    "/api/media/screens/take-back": () => new Promise((resolve) => { release = resolve; }),
  });
  await t.key("ok");
  assert.equal(t.spinner(), true);
  await t.key("back");
  assert.notEqual(t.screen(), "player");
  release(reply(204, null));
  await t.flush();
  assert.equal(t.sessions.length, 2, "no start after the viewer left");
  assert.equal(!!modal(t), false);
});

test("the card's Back leaves the player", async () => {
  const t = await replaced({ "/api/media/screens/taken": { text: TAKEN, holds: true, ago: 1 } });
  await t.key("right");
  assert.equal(t.focused().text, "Back");
  await t.key("ok");
  assert.notEqual(t.screen(), "player");
  assert.equal(takeBacks(t).length, 0);
});

test("guards: an older server (no record) and another account's conversion keep their words, with no card", async () => {
  const t = await replaced({ "/api/media/screens/taken": { text: null } });
  assert.equal(!!modal(t), false);
  assert.equal(t.note(), LIMIT);
  // The server's words, before round 4 of day 32 ("The NAS converts") and since ("Your library converts").
  for (const who of ["The NAS", "Your library"]) {
    const share = `${who} converts 2 films at once, and other accounts are using both. Try again when one finishes.`;
    const u = await replaced({ "/api/media/screens/taken": { text: TAKEN, holds: true, ago: 1 } }, [refused(share)]);
    assert.equal(!!modal(u), false);
    assert.equal(u.note(), share);
    assert.equal(u.asked(/screens\/taken/).length, 0, "nothing to take back from another account");
  }
});
