// #110, Go back to where I fell asleep (clearstream-nas/docs/EPISODES.md "#110: Go back to where I fell asleep"): the
// server's `fell_asleep` on a show's Continue item (clearstream-nas/tests/test_asleep.py) is one wide card after the
// show's, "Go back to 9:14 PM · E2" on this TV's own clock; OK plays that episode from the spot and ends the offer.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, series } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const START = 1_700_000_000_000; // tv_harness's clock
const clock = (ms) => new Date(ms).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
const show = series(11, 3, "Sandbox Show");
const row = (over) => Object.assign({ media: show.files[2].media, position: 300, duration: 1500, played_at: START / 1000 - 6000,
  display: { title: "Sandbox Show", subtitle: "S1 E3", kind: "series", title_id: "tt0000002" } }, over || {});
const spot = { media_id: 12, position: 560, ago: 7230, season: 1, episode: 2 };
const rail = (t) => t.H.screens.home.el.querySelectorAll(".card").filter((c) => c.classList.contains("wide"));

test("the words: this TV's clock and the episode; only the episode a day or more ago", () => {
  assert.equal(CS.goBackWords(spot, START), "Go back to " + clock(START - 7230000) + " · E2");
  assert.equal(CS.goBackWords({ ...spot, ago: 86400 }, START), "Go back to E2");
  assert.equal(CS.goBackWords({ ...spot, ago: 90000, episode: null }, START), "Go back");
  assert.equal(CS.goBackWords({ ...spot, episode: 2.5 }, START), "Go back to " + clock(START - 7230000));
});

test("one card after the show's; OK plays that episode from the spot and ends the offer", async () => {
  const t = await tv({ library: [show], answers: { "/api/playback": [row({ fell_asleep: spot })], "/api/playback/fell-asleep": {} } });
  const [card, back] = rail(t);
  assert.ok(back.classList.contains("go-back"));
  assert.equal(back.querySelector(".sub").textContent, CS.goBackWords(spot, START));
  assert.equal(back.getAttribute("aria-label"), "Sandbox Show. " + CS.goBackWords(spot, START));
  assert.equal(back.querySelector(".progress"), null, "no bar: the show's own card has it");
  assert.match(card.getAttribute("aria-label"), /^Continue /);
  assert.equal(t.H.nav.current, card, "the show's own card keeps the focus");
  // The hero says what OK does on the focused card (it follows the focus on its own timer): the show's card resumes
  // E3; the Go back card goes back to E2 at the clock it names, with no "Resume at" and no E3.
  const hero = () => t.H.screens.home.hero;
  const showCard = async () => {
    await t.advance(300);
    assert.equal(hero().point.textContent, "Resume at 5:00");
    assert.match(hero().meta.textContent, /S1 E3/);
    assert.doesNotMatch(hero().meta.textContent, /S1 E2/);
  };
  const goBack = async () => {
    await t.advance(300);
    assert.equal(hero().title.textContent, "Sandbox Show");
    assert.equal(hero().point.textContent, "Go back to " + clock(START - 7230000));
    assert.match(hero().meta.textContent, /S1 E2/);
    assert.doesNotMatch(hero().meta.textContent, /S1 E3|Resume/);
  };
  await showCard();
  await t.key("right");
  assert.equal(t.H.nav.current, back);
  await goBack();
  await t.key("left");
  assert.equal(t.H.nav.current, card);
  await showCard();
  await t.key("right");
  await goBack();
  await t.key("ok");
  assert.equal(t.screen(), "player");
  await t.answer();
  assert.match(t.sessions[0].path, /\/api\/media\/12\/hls$/, "E2, the episode of the last press");
  assert.equal(+/start=([\d.]+)/.exec(t.sessions[0].query)[1], 560);
  assert.equal(t.asked(/\/api\/playback\/fell-asleep$/).filter((r) => r.method === "DELETE").length, 1);
});

test("a day or more ago: the hero says Go back and the episode, no clock", async () => {
  const t = await tv({ library: [show], answers: { "/api/playback": [row({ fell_asleep: { ...spot, ago: 90000 } })] } });
  await t.key("right");
  await t.advance(300);
  const hero = t.H.screens.home.hero;
  assert.equal(hero.point.textContent, "Go back");
  assert.match(hero.meta.textContent, /S1 E2/);
  assert.doesNotMatch(hero.meta.textContent, /S1 E3/);
});

test("no offer, or a malformed one: no card", async () => {
  const t = await tv({ library: [show], answers: { "/api/playback": [row()] } });
  assert.equal(rail(t).filter((c) => c.classList.contains("go-back")).length, 0);
  const u = await tv({ library: [show], answers: { "/api/playback": [row({ fell_asleep: { ...spot, media_id: "12" } })] } });
  assert.equal(rail(u).filter((c) => c.classList.contains("go-back")).length, 0, "a malformed offer shows nothing");
});

// The saves' one field, `awake: {ago, chain, asked?}` (both endings: the server tells them apart, test_asleep.py).
const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" });
const awake = (t) => t.saves().map((r) => [r.path.split("/").pop(), r.body.position, r.body.awake.chain]);

test("an episode that played on by itself saves its chain; Back at the end card is a new save, even at the same place", async () => {
  const t = await tv({ library: [series(11, 3)], info: { duration: 1300, mode: "remux" }, session: vod });
  await t.open(11, { startAt: 0 });
  for (let i = 0; i < 2; i++) {
    await t.answer();
    await t.manifest();
    await t.plays(1280);
    await t.advance(11000);
  }
  Object.assign(t.video(), { currentTime: 1300, ended: true });
  t.video().emit("ended");
  await t.flush();
  // E12's credits ask "Still watching?" (two in a row): the same place saved again, now `asked` (app/asleep.py).
  assert.deepEqual(awake(t), [["11", 1300, 0], ["12", 1300, 1], ["12", 1300, 1]], "E12 started by itself");
  assert.deepEqual(t.saves().map((r) => !!r.body.awake.asked), [false, false, true]);
  await t.tap("back"); // awake at the end: the press reaches the server and answers the question
  await t.advance(2000, { answer: false });
  assert.deepEqual(awake(t), [["11", 1300, 0], ["12", 1300, 1], ["12", 1300, 1], ["12", 1300, 0]]);
  assert.equal(t.saves().at(-1).body.awake.ago, 0);
  assert.equal(t.saves().at(-1).body.awake.asked, undefined);
});

// Desk r1 (A): a press, then episodes that play on by themselves. The chain and `ago` count from the press, not from
// each autoplayed episode's start; only the save under an unanswered "Still watching?" says `asked`.
test("a press in an episode, then autoplay: the chain counts on from the press; the question marks the save", async () => {
  const t = await tv({ library: [series(11, 4)], info: { duration: 1300, mode: "remux" }, session: vod });
  await t.open(11, { startAt: 0 });
  await t.answer();
  await t.manifest();
  await t.plays(200);
  await t.tap("up"); // awake at 200 s in E11
  await t.advance(60000);
  for (let i = 0; i < 3; i++) {
    if (i) { await t.answer(); await t.manifest(); }
    await t.plays(1280);
    await t.advance(11000);
  }
  Object.assign(t.video(), { currentTime: 1300, ended: true });
  t.video().emit("ended");
  await t.flush();
  const saves = t.saves().map((r) => [r.path.split("/").pop(), r.body.awake]);
  const of = (m) => saves.filter(([id]) => id === m).map(([, a]) => a);
  assert.ok(of("12").length && of("12").every((a) => a.chain === 1 && a.ago >= 70), JSON.stringify(of("12")));
  assert.ok(of("13").length && of("13").every((a) => a.chain === 2), JSON.stringify(of("13")));
  assert.equal(of("13").at(-1).asked, true, "E13's credits ask; nothing answered");
  assert.ok(saves.slice(0, -1).filter(([id]) => id !== "13").every(([, a]) => !("asked" in a)), JSON.stringify(saves));
  assert.equal(t.sessions.length, 3, "no fourth episode after the question");
});
