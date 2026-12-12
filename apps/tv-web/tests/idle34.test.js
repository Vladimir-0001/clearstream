// Day 34 (clearstream-nas/docs/IDLE.md): the TV app's idle screen. Home left alone for 45 s loads the shared engine
// (/static/idle.js, the web app's own file) and shows the server's slides for this account; the first key wakes it,
// OK opens the slide's title page. Nothing is asked or loaded while the TV is in use, in the player or a dialog.
// The engine's drawing is tested in a real browser (tests/test_d34_idle_browser.cjs); here a stand-in records
// what the app hands it.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film } = require("./tv_harness.js");

const SLIDES = [
  { id: "tt0000010", kind: "movie", title: "A Popular Film", year: "2024", why: "popular", label: "#1 popular film", backdrop: "https://images.metahub.space/background/medium/tt0000010/img" },
  { id: "tt0000011", kind: "series", title: "A Show", why: "continue", label: "Up next", backdrop: "https://images.metahub.space/background/medium/tt0000011/img" },
];

async function withIdle(options = {}) {
  const made = [];
  const engine = { create(opts) { const e = { opts, started: 0, start() { this.started += 1; } }; made.push(e); return e; } };
  const t = await tv({ library: [film(1)], answers: { "/api/entertainment/idle": { slides: SLIDES }, "/api/entertainment/title/movie/tt0000010": { id: "tt0000010", kind: "movie", title: "A Popular Film" } }, ...options });
  const loaded = () => t.document.head.children.filter((n) => n.localName === "script");
  // The page loads the file; the stand-in engine appears with it.
  const arrive = async () => { t.ctx.ClearstreamIdle = engine; for (const s of loaded()) if (s.onload) s.onload(); await t.flush(); };
  return { t, made, loaded, arrive };
}
const idleAsks = (t) => t.asked(/\/api\/entertainment\/idle/);

test("Home left alone for 45 s loads the engine and starts the slides; not a second sooner", async () => {
  const { t, made, loaded, arrive } = await withIdle();
  assert.equal(t.screen(), "home");
  await t.advance(44000);
  assert.equal(idleAsks(t).length, 0, "nothing is asked while the TV is in use");
  assert.equal(loaded().length, 0, "nothing is loaded either");
  await t.advance(2000);
  assert.equal(idleAsks(t).length, 1);
  assert.equal(loaded().length, 1);
  assert.equal(loaded()[0].getAttribute("src"), "/static/idle.js");
  await arrive();
  assert.equal(made.length, 1);
  assert.equal(made[0].started, 1);
  assert.deepEqual(made[0].opts.slides.map((s) => s.label), ["#1 popular film", "Up next"]);
});

test("a key press starts the 45 s over", async () => {
  const { t } = await withIdle();
  await t.advance(40000);
  await t.key("right");
  await t.advance(40000);
  assert.equal(idleAsks(t).length, 0);
  await t.advance(6000);
  assert.equal(idleAsks(t).length, 1);
});

test("a wake leaves Home as it was; OK on a slide then opens that title’s page", async () => {
  const { t, made, arrive } = await withIdle();
  await t.advance(46000);
  await arrive();
  made[0].opts.onEnd();
  await t.flush();
  assert.equal(t.screen(), "home", "Home as it was");
  made[0].opts.onOpen(SLIDES[0]);
  await t.flush();
  assert.equal(t.screen(), "title");
});

test("after a wake the idle clock starts over, and the engine is loaded once", async () => {
  const { t, made, loaded, arrive } = await withIdle();
  await t.advance(46000);
  await arrive();
  made[0].opts.onEnd();
  await t.advance(30000);
  assert.equal(idleAsks(t).length, 1, "not yet");
  await t.advance(20000);
  assert.equal(idleAsks(t).length, 2);
  await t.flush();
  assert.equal(loaded().length, 1, "the file is not fetched again");
  assert.equal(made.length, 2);
});

test("never in the player", async () => {
  const { t } = await withIdle();
  await t.open(1);
  await t.answer();
  await t.advance(120000);
  assert.equal(idleAsks(t).length, 0);
});

test("a TV nobody chose, or one left past Who's watching?, wakes to that question, not to a title", async () => {
  const { t, made, arrive } = await withIdle({ answers: { "/api/entertainment/idle": { slides: SLIDES }, "/api/auth/tv/people": { people: [{ username: "viewer" }, { username: "other" }] } } });
  await t.advance(46000);
  await arrive();
  t.storage.set("cs-tv:who", JSON.stringify({ user: "viewer", at: t.now() - 31 * 60000 })); // left past WHO_IDLE_MS
  made[0].opts.onEnd();
  made[0].opts.onOpen(SLIDES[0]);
  await t.flush();
  assert.notEqual(t.screen(), "title");
});

test("no slides, no screen", async () => {
  const { t, made, loaded, arrive } = await withIdle({ answers: { "/api/entertainment/idle": { slides: [] } } });
  await t.advance(46000);
  await arrive();
  assert.equal(made.length, 0);
  assert.equal(t.screen(), "home");
});
