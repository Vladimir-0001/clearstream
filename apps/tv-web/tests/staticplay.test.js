// Static Play (clearstream-nas/docs/SCREENS-CLIENT.md): the TV app as a receiver. /static/screens-listen.js (the web
// app's own file, loaded by a script tag) long-polls POST /api/screens {action: "listen"} on the chosen person's Home
// or while a film plays, and does what another screen of the same person asks: open a film on Home (never over a busy
// player), pause, resume or move the one playing (only the instance it was meant for). Here a fake server holds each
// listen until the test answers it and records the acks.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { webcrypto } = require("node:crypto");
const { tv, film, reply } = require("./tv_harness.js");

const LISTEN = fs.readFileSync(path.join(__dirname, "../../../app/static/screens-listen.js"), "utf8");
const HEX = /^[0-9a-f]{32}$/;
const R1 = "a".repeat(32), R2 = "b".repeat(32);

async function receiver(options = {}) {
  const listens = [], acks = [], events = [];
  const route = options.route || ((req) => {
    if (req.body.action === "ack") { acks.push(req.body); return {}; }
    return new Promise((resolve) => listens.push({ req, resolve }));
  });
  const t = await tv({
    library: [film(1)], media: [5],
    answers: { "/api/screens": route, "/api/media/5": options.item || { id: 5, title: "Film 5", kind: "video" }, ...(options.answers || {}) },
    globals: { crypto: webcrypto, dispatchEvent: (e) => events.push(e.type) },
    ...options.tv,
  });
  vm.runInContext(LISTEN, t.ctx, { filename: "screens-listen.js" });
  // Hand the held listen a command (or {} for the server's own timeout) and let the screen act on it.
  const give = async (c) => { const l = listens.find((x) => !x.done); l.done = true; l.resolve(reply(200, c)); await t.flush(); };
  const open = () => listens.filter((x) => !x.done);
  return { t, listens, acks, events, give, open };
}

test("Home listens from about 9 s after the page opens: idle, with a private screen id and the CSRF token", async () => {
  const { t, listens } = await receiver();
  assert.equal(t.screen(), "home");
  await t.advance(8000);
  assert.equal(listens.length, 0, "nothing is asked during the first paint");
  await t.advance(2000);
  assert.equal(listens.length, 1);
  const { req } = listens[0];
  assert.equal(req.method, "POST");
  assert.equal(req.headers["X-CSRF-Token"], "csrf-test");
  assert.match(req.body.screen, HEX);
  assert.deepEqual({ ...req.body, screen: 0 }, { screen: 0, action: "listen", media: null, position: 0, paused: true, play: null, tv: true });
});

test("an open on Home plays the film from the sender's position, ends the idle screen and acks; the next listen names the play", async () => {
  const { t, listens, acks, events, give } = await receiver();
  await t.advance(10000);
  await give({ action: "open", receipt: R1, media: 5, position: 754.5, play: null });
  assert.equal(t.asked(/^\/api\/media\/5$/).length, 1, "the film is read with the app's own api, nothing downloaded");
  assert.deepEqual(events, ["pointerdown"], "the idle screen hears a press");
  assert.equal(t.screen(), "player");
  assert.equal(t.sessions.length, 1);
  assert.match(t.sessions[0].query, /start=754\.5/);
  assert.deepEqual(acks.map((a) => ({ receipt: a.receipt, ok: a.ok, position: a.position })), [{ receipt: R1, ok: true, position: 754.5 }]);
  assert.equal(acks[0].screen, listens[0].req.body.screen);
  await t.advance(10);
  const next = listens[listens.length - 1].req.body;
  assert.equal(next.media, 5);
  assert.match(next.play, HEX);
});

test("a busy player is never replaced: an open while a film plays is declined and nothing is fetched", async () => {
  const { t, acks, give } = await receiver();
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(30);
  await t.advance(10000);
  await give({ action: "open", receipt: R1, media: 5, position: 0, play: null });
  assert.equal(t.asked(/^\/api\/media\/5$/).length, 0);
  assert.deepEqual(acks.map((a) => [a.receipt, a.ok]), [[R1, false]]);
  assert.equal(t.H.player.now().media, 1);
});

test("pause reaches the instance it names; a pause meant for another play is declined", async () => {
  const { t, listens, acks, give } = await receiver();
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(30);
  await t.advance(10000);
  const play = listens[0].req.body.play;
  assert.match(play, HEX);
  assert.equal(listens[0].req.body.media, 1);
  await give({ action: "pause", receipt: R1, media: 1, position: 0, play: "c".repeat(32) });
  assert.equal(t.video().paused, false, "the wrong play changes nothing");
  await t.advance(10);
  await give({ action: "pause", receipt: R2, media: 1, position: 0, play });
  assert.equal(t.video().paused, true);
  assert.deepEqual(acks.map((a) => [a.receipt, a.ok]), [[R1, false], [R2, true]]);
});

test("a person switched while the film is read: no open and no ack (the sender times out)", async () => {
  let hold;
  const { t, acks, give } = await receiver({ item: () => new Promise((r) => { hold = r; }) });
  await t.advance(10000);
  await give({ action: "open", receipt: R1, media: 5, position: 0, play: null });
  assert.ok(hold, "the film is being read");
  t.H.setUser(null);
  await t.flush();
  hold({ id: 5, title: "Film 5", kind: "video" });
  await t.advance(5000);
  assert.equal(t.sessions.length, 0, "nothing opens");
  assert.equal(acks.length, 0, "and nothing answers for someone else");
});

test("a server from before Static Play (404) is asked again only after about a quarter of an hour", async () => {
  const { t } = await receiver({ route: () => reply(404, { detail: "Not Found" }) });
  await t.advance(10000);
  assert.equal(t.asked(/\/api\/screens/).length, 1);
  await t.advance(10 * 60000);
  assert.equal(t.asked(/\/api\/screens/).length, 1, "not every few seconds");
  await t.advance(10 * 60000);
  assert.equal(t.asked(/\/api\/screens/).length, 2);
});

test("a reply that never waits (a mocked or stale route) backs off instead of looping", async () => {
  const { t } = await receiver({ route: () => ({}) });
  await t.advance(70000);
  const n = t.asked(/\/api\/screens/).length;
  assert.ok(n >= 3 && n <= 12, `${n} asks in a minute`);
  // Cross both the signed shift overflow and the 32-bit shift-count wrap.
  await t.advance(35 * 60000);
  const asks = t.asked(/\/api\/screens/);
  assert.ok(asks.length > 32, "the listener stays active");
  for (let i = 7; i < asks.length; i++) {
    assert.equal(asks[i].at - asks[i - 1].at, 60000, `gap before listen ${i + 1}`);
  }
});

test("Who's watching never listens", async () => {
  const { t, listens } = await receiver({ tv: { who: null } });
  await t.advance(60000);
  assert.equal(listens.length, 0);
});
