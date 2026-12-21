// Day 41 (README "Day 41: a lost session picks itself up"): a server restart forgets every HLS session. On 12-12 the
// Nebula played a stored film for 9 minutes on a session the NAS had lost: its heartbeat's 55 plain 404s were
// ignored, nothing else was fetched, and the film ended on Home when its run did. The whole TV app runs here
// (tests/tv_harness.js): the heartbeat's plain 404s now start a fresh session where the picture is, in calm words.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film, reply } = require("./tv_harness.js");

const BEAT = 10000;
const lost = () => reply(404, { detail: "Not Found" }); // no X-Clearstream-Stopped/-Ended: the server doesn't know it

async function playing(options, at) {
  const t = await tv({ library: [film(1)], ...options });
  if (options.mse === false) t.document.nativeHls = true;
  await t.open(1);
  await t.answer();
  await ready(t, options.mse !== false);
  await t.plays(at);
  return t;
}
async function ready(t, mse) {
  if (mse) return t.manifest();
  t.video().emit("loadedmetadata");
  await t.flush();
}
const beats = (t, session) => t.asked(new RegExp(`^/api/media/hls/${session}/stats\\?playing=1$`));

for (const mse of [true, false]) {
  const engine = mse ? "hls.js" : "the TV's own player";
  test(`${engine}: the server lost the session: a fresh one where the picture is, said calmly, once`, async () => {
    let gone = true;
    const t = await playing({ mse, answers: { "/api/media/hls/s0/stats": () => (gone ? lost() : { audio: "" }) } }, 40);
    assert.equal(t.sessions.length, 1);
    await t.advance(BEAT, { answer: false });
    assert.equal(beats(t, "s0").length, 1);
    assert.equal(t.sessions.length, 1, "one 404 could be a blip: the picture plays on");
    assert.equal(t.note(), "");
    await t.advance(BEAT, { answer: false });
    assert.equal(beats(t, "s0").length, 2);
    assert.equal(t.sessions.length, 2, "the second in a row: a fresh session");
    assert.match(t.sessions[1].query, /^start=40\.00&audio=0/, "from where the picture is");
    assert.equal(t.note(), "Picking it up again where you are…");
    assert.notEqual(t.note(), "Reconnecting…");
    assert.equal(t.asked(/^\/api\/media\/hls\/s0$/).filter((r) => r.method === "DELETE").length, 0, "nothing to delete: the server lost it");
    await t.answer();
    await ready(t, mse);
    await t.plays(0);
    assert.equal(t.note(), "", "gone once the picture plays");
    assert.equal(t.spinner(), false);
    // The fresh session answers: no more starts, and its heartbeat is the fresh one's.
    gone = false;
    await t.advance(3 * BEAT);
    assert.equal(t.sessions.length, 2);
    assert.ok(beats(t, "s1").length >= 2, "the heartbeat follows the fresh session");
  });
}

test("one plain 404 between good answers starts nothing", async () => {
  let n = 0;
  const t = await playing({ answers: { "/api/media/hls/s0/stats": () => (n++ % 2 === 0 ? lost() : { audio: "" }) } }, 12);
  await t.advance(6 * BEAT);
  assert.equal(beats(t, "s0").length, 6);
  assert.equal(t.sessions.length, 1, "the count starts again after every good answer");
  assert.equal(t.note(), "");
});

test("a lost session while paused waits for play: no beat, no start; then it picks up on play", async () => {
  const t = await playing({ answers: { "/api/media/hls/s0/stats": lost } }, 30);
  t.video().pause();
  await t.flush();
  const asked = beats(t, "s0").length;
  await t.advance(5 * BEAT, { answer: false });
  assert.equal(beats(t, "s0").length, asked, "paused: the heartbeat doesn't ask");
  assert.equal(t.sessions.length, 1);
  await t.plays(30);
  await t.advance(2 * BEAT, { answer: false });
  assert.equal(t.sessions.length, 2);
  assert.match(t.sessions[1].query, /^start=30\.00/);
});

test("another screen's stop still restarts at once with no words (day 3), not as a lost session", async () => {
  const stopped = reply(404, { detail: "stopped" }, { "x-clearstream-stopped": "account" });
  const t = await playing({ answers: { "/api/media/hls/s0/stats": () => stopped } }, 20);
  await t.advance(BEAT, { answer: false });
  assert.equal(t.sessions.length, 2, "the first stopped 404 restarts");
  assert.equal(t.note(), "");
});

test("CS.sessionBeat: GONE_BEATS plain 404s in a row for one session call onGone once; other answers reset the count", async () => {
  const CS = require("../www/js/core.js");
  assert.equal(CS.GONE_BEATS, 2);
  const gone = [], plain = { status: 404, headers: new Map() }, good = { status: 200, ok: true, headers: new Map(), json: async () => ({}) };
  let session = "a", answer = plain;
  const beat = CS.sessionBeat({ session: () => session, playing: () => true, fetch: () => Promise.resolve(answer),
    onStopped: () => gone.push("stopped"), onGone: (id) => gone.push(id) });
  assert.equal(await beat(), false);
  answer = good;
  assert.equal(await beat(), false);
  answer = plain;
  assert.equal(await beat(), false, "the count started again after a good answer");
  assert.equal(await beat(), true);
  assert.deepEqual(gone, ["a"]);
  assert.equal(await beat(), false, "counted afresh after onGone");
  session = "b"; // a new session's first 404 is its first
  assert.equal(await beat(), false);
  assert.equal(await beat(), true);
  assert.deepEqual(gone, ["a", "b"]);
  answer = Promise.reject(new Error("offline")); // an unreachable server is not a lost session
  answer.catch(() => {});
  assert.equal(await beat(), false);
  // Without onGone (an older caller), plain 404s stay ignored.
  const old = CS.sessionBeat({ session: () => "c", playing: () => true, fetch: () => Promise.resolve(plain), onStopped: () => {} });
  for (let i = 0; i < 4; i++) assert.equal(await old(), false);
});

// Review (#624, desk P2): the heartbeat asks only while the picture moves, but its answer can land after a pause. A
// lost session's second 404 arriving then started a fresh session and said "Picking it up…" over a paused film. An
// answer that lands paused counts for nothing; the next one after play does.
test("a lost session's 404 that lands after a pause starts nothing; play picks it up", async () => {
  let n = 0, release = null;
  const t = await playing({ answers: { "/api/media/hls/s0/stats": () => (n++ === 1 ? new Promise((r) => { release = r; }) : lost()) } }, 30);
  await t.advance(BEAT, { answer: false });
  assert.equal(beats(t, "s0").length, 1);
  await t.advance(BEAT, { answer: false });
  assert.equal(beats(t, "s0").length, 2, "the second beat asked while playing");
  t.video().pause();
  await t.flush();
  release(lost());
  await t.flush();
  assert.equal(t.sessions.length, 1, "paused: no fresh session");
  assert.equal(t.note(), "", "and no words over the paused film");
  await t.plays(30);
  await t.advance(BEAT, { answer: false });
  assert.equal(t.sessions.length, 2, "played again: the next 404 picks it up");
  assert.match(t.sessions[1].query, /^start=30\.00/);
});
