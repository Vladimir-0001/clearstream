// Owner P0 (clearstream-nas/docs/TV-CREDITS.md): the TV asked GET /api/media/ID/credits once, 660 s before the end,
// and kept a null for the rest of the episode when that answer said nothing ({start: null}: the file still
// downloading, a failed read) or the request failed. The web player asks again; the TV now does too: every 60 s near
// the end and at once when the download cap lifts, one ask at a time, never for another viewing, and never again
// after a verdict (a start, or the server's `guess` for none found).
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, reply, series } = require("./tv_harness.js");

const HIT = { start: 1180, duration: 1300 };
const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" });
// Episode 11 of 3 (12 is next), 1300 s long; `answers` is the credits route's answers in order (the last repeats).
async function episode(answers, info = {}) {
  const list = [].concat(answers);
  let n = 0;
  const credits = () => list[Math.min(n++, list.length - 1)];
  const t = await tv({ library: [series(11, 3)], info: { duration: 1300, mode: "remux", ...info }, session: vod,
    answers: { "/api/media/11/credits": credits } });
  await t.open(11, { startAt: 0 });
  await t.answer();
  await t.manifest();
  return t;
}
const asks = (t, id = 11) => t.asked(new RegExp("/api/media/" + id + "/credits$")).length;

test("still downloading at the first ask, then found: the card comes at the credits (before: 25 s before the end only)", async () => {
  const t = await episode([{ start: null }, HIT]);
  await t.plays(1000);
  assert.equal(asks(t), 1);
  await t.plays(1030);
  assert.equal(asks(t), 1, "not again within 60 s");
  await t.advance(60000);
  await t.plays(1100);
  assert.equal(asks(t), 2, "asked again a minute later");
  assert.equal(t.upnext(), "");
  await t.plays(1185);
  assert.match(t.upnext(), /Up next/, "before: no card until 25 s left");
  await t.advance(120000);
  await t.plays(1190);
  assert.equal(asks(t), 2, "a hit is final");
});

test("a failed ask, then found: asked again and the card comes at the credits", async () => {
  for (const failed of [reply(503, { detail: "busy" }), reply(500, "oops")]) {
    const t = await episode([failed, HIT]);
    await t.plays(1000);
    assert.equal(asks(t), 1);
    await t.advance(60000);
    await t.plays(1120);
    assert.equal(asks(t), 2);
    await t.plays(1182);
    assert.match(t.upnext(), /Up next/);
  }
});

test("a download that finishes during play: credits asked at once, not a minute later", async () => {
  const t = await episode([{ start: null }, HIT], { downloading: { playable_seconds: 1250 } });
  await t.plays(1000);
  assert.equal(asks(t), 1);
  t.info.downloading = null; // finished
  await t.advance(10000); // the cap's refresh lifts it
  await t.plays(1012);
  assert.equal(asks(t), 2, "the finished file's credits, 10 s after the first ask");
  await t.plays(1181);
  assert.match(t.upnext(), /Up next/);
});

test("controls: a verdict of none found or implausible credits is final, and no card covers the story", async () => {
  for (const [answer, why] of [[{ start: null, duration: 1300, guess: 1222 }, "none found (guess)"],
    [{ start: 1000, duration: 1300 }, "implausible credits"]]) {
    const t = await episode([answer, HIT]);
    await t.plays(1000);
    await t.advance(120000);
    await t.plays(1100);
    await t.advance(120000);
    await t.plays(1200);
    assert.equal(asks(t), 1, why + ": asked once");
    assert.equal(t.upnext(), "", why + ": no card at 100 s left (no new skip at the guess)");
    await t.plays(1280);
    assert.equal(t.upnext(), "", why + ": 12-23, no card in the last 25 s either (before: day 18's window)");
    assert.equal(asks(t), 1, why + ": still once");
  }
});

test("controls: inconclusive answers are asked at most once a minute, asked again never in the last 20 s, and never mid-episode", async () => {
  const t = await episode([{ start: null }]);
  await t.plays(600);
  assert.equal(asks(t), 0, "mid-episode: not asked");
  for (let at = 641; at < 1270; at += 5) { await t.advance(5000); await t.plays(at); }
  // 629 s of play from 659 s left: the first ask, then one a minute
  assert.ok(asks(t) >= 10 && asks(t) <= 11, "one a minute, got " + asks(t));
  const late = await episode([{ start: null }]);
  await late.plays(1000);
  await late.advance(61000);
  await late.plays(1285);
  assert.equal(asks(late), 1, "not again in the last 20 s");
  assert.equal(late.upnext(), "", "12-23: no credits found, no card over the story");
  // A jump straight into the last 20 s still asks once (the card needs the credits found).
  const jump = await episode([{ start: null }]);
  await jump.plays(1290);
  assert.equal(asks(jump), 1, "the first ask comes at any point");
  await jump.advance(61000);
  await jump.plays(1295);
  assert.equal(asks(jump), 1, "but never again in the last 20 s");
});

test("controls: one ask at a time, and an answer for the last episode never lands on the next one", async () => {
  let release;
  const slow = new Promise((resolve) => { release = resolve; });
  const t = await tv({ library: [series(11, 3)], info: { duration: 1300, mode: "remux" }, session: vod,
    answers: { "/api/media/11/credits": () => slow, "/api/media/12/credits": { start: null } } });
  await t.open(11, { startAt: 0 });
  await t.answer(); await t.manifest();
  await t.plays(1000);
  await t.advance(70000);
  await t.plays(1100);
  assert.equal(asks(t, 11), 1, "the first ask still out: no second");
  await t.open(12, { startAt: 0 });
  await t.answer(); await t.manifest();
  await t.plays(1000);
  assert.equal(asks(t, 12), 1);
  release(HIT); // episode 11's answer, late
  await t.flush();
  await t.plays(1190);
  assert.equal(t.upnext(), "", "episode 11's credits are not episode 12's");
  await t.advance(60000);
  await t.plays(1200);
  assert.equal(asks(t, 12), 2, "episode 12 still asks for its own");
});
