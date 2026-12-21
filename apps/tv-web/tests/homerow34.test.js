// Day 34 (clearstream-nas/docs/TV-HOME-SCREENS.md): the Android TV shell puts this person's Continue watching on the TV's
// own home screen. The page's side of the bridge contract: window.ClearstreamShell.publishContinue(json) with
// {v:1, items:[{id,title,subtitle,poster,position,duration,episode}]} and clearContinue(); a press on that row comes back as
// /tv/?launcher=android&play=ID, or window.ClearstreamTv.play(ID) on an open page. The shell's side: HomeRowTest.kt.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film, reply } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const START = 1_700_000_000_000;
const media = (id, title) => ({ id, title, kind: "video", size: 1, mtime: 1, rel_path: title + "/" + title + ".mkv" });
const point = (id, title, position, extra = {}) => ({ media: media(id, title), position, duration: 7200, played_at: START / 1000 - id * 60,
  display: { title, subtitle: "2024", kind: "movie", backdrop: "https://image.tmdb.org/" + id + ".jpg" }, ...extra });
const PEOPLE = { people: [{ id: 4, name: "ana", current: false }, { id: 7, name: "viewer", current: true }] };
const switched = (name) => () => ({ authenticated: true, setup_required: false, username: name, csrf_token: "csrf-" + name, admin: false });

function bridge(withCalls = true) {
  const calls = [];
  const ClearstreamShell = { exit() {}, changeServer() {} };
  if (withCalls) {
    ClearstreamShell.publishContinue = (json) => calls.push(["publish", JSON.parse(json)]);
    ClearstreamShell.clearContinue = () => calls.push(["clear"]);
  }
  return { calls, ClearstreamShell };
}
async function android(options = {}, withCalls = true) {
  const b = bridge(withCalls);
  const t = await tv({ library: [film(1, "Dune Part Two"), film(2, "Kilnfire")], search: "?launcher=android", globals: { ClearstreamShell: b.ClearstreamShell }, ...options });
  return { t, calls: b.calls };
}
const publishes = (calls) => calls.filter((c) => c[0] === "publish").map((c) => c[1]);

test("core: only a film or episode with a point to resume goes to the home row, newest first, art only when public", () => {
  const json = JSON.parse(CS.watchNextJson([
    point(1, "Dune Part Two", 4324),
    { ...point(2, "Kilnfire", 3), display: { title: "Kilnfire", kind: "movie" } },                       // 3 s in: nothing to resume
    point(3, "Alien", 7000),                                                                      // 97 %: finished
    { next_up: true, title: { id: "tt1" }, after_media_id: 9, display: { title: "Next one" } }, // no point at all
    { ...point(4, "Ep", 600), display: { title: "Larkspur", subtitle: "S2 · E4", kind: "series", backdrop: "/api/art/4", poster: "https://m.example/p.jpg" } },
    { ...point(5, "", 600), display: {} },                                                        // no name
    { ...point(6, "Zero", 600), duration: 0 },
  ]));
  assert.equal(json.v, 1);
  assert.deepEqual(json.items.map((i) => i.id), [1, 4]);
  assert.deepEqual(json.items[0], { id: 1, title: "Dune Part Two", subtitle: "2024", poster: "https://image.tmdb.org/1.jpg", position: 4324, duration: 7200, episode: false });
  assert.deepEqual(json.items[1], { id: 4, title: "Larkspur", subtitle: "S2 E4", poster: "https://m.example/p.jpg", position: 600, duration: 7200, episode: true },
    "a server-relative backdrop is skipped for the public poster; the episode words as the cards say them");
  const rel = JSON.parse(CS.watchNextJson([{ ...point(7, "Rel", 600), display: { title: "Rel", backdrop: "/api/art/7" } }]));
  assert.equal(rel.items[0].poster, null, "no cookie on the launcher: no picture rather than a broken one");
  const many = Array.from({ length: 14 }, (_, i) => point(i + 1, "T" + (i + 1), 600));
  assert.equal(JSON.parse(CS.watchNextJson(many)).items.length, CS.WATCH_NEXT_MAX, "the row's cap");
  assert.deepEqual(JSON.parse(CS.watchNextJson(null)), { v: 1, items: [] });
});

test("core: the deep link's id is a plain positive number or nothing", () => {
  assert.equal(CS.playParam("12"), 12);
  assert.equal(CS.playParam(undefined), null);
  assert.equal(CS.playParam("0"), null);
  assert.equal(CS.playParam("-3"), null);
  assert.equal(CS.playParam("1e3"), null);
  assert.equal(CS.playParam("12 OR 1"), null);
  assert.equal(CS.playParam("1.5"), null);
  assert.equal(CS.playParam(""), null);
});

test("Home hands the shell this person's Continue list once, and again when it changes", async () => {
  const rows = [point(1, "Dune Part Two", 4324), point(2, "Kilnfire", 900)];
  const { t, calls } = await android({ answers: { "/api/playback": rows } });
  assert.equal(t.screen(), "home");
  assert.equal(publishes(calls).length, 1, "one write, not one per render");
  assert.deepEqual(publishes(calls)[0].items.map((i) => i.id), [1, 2]);
  t.H.screens.home.render(t.H.screens.home.resumeRows, t.H.screens.home.watchlist, null);
  assert.equal(publishes(calls).length, 1, "the same list again writes nothing");
  t.H.screens.home.resumeRows = [point(2, "Kilnfire", 1000)];
  t.H.screens.home.render(t.H.screens.home.resumeRows, t.H.screens.home.watchlist, null);
  assert.equal(publishes(calls).length, 2);
  assert.deepEqual(publishes(calls)[1].items.map((i) => [i.id, i.position]), [[2, 1000]], "a saved point moved, a finished film left");
});

test("an unanswered Continue ask never empties the TV's home row", async () => {
  const { t, calls } = await android({ answers: { "/api/playback": reply(503, { detail: "down" }) } });
  assert.equal(t.screen(), "home");
  assert.deepEqual(calls, [], "no list, no write, and no clear");
});

test("a person with nothing to continue empties the row once their answer says so", async () => {
  const { t, calls } = await android({ answers: { "/api/playback": [] } });
  assert.equal(t.screen(), "home");
  assert.deepEqual(publishes(calls), [{ v: 1, items: [] }]);
});

test("an older shell without the calls, and the Samsung and LG launchers, are never asked", async () => {
  const old = await android({ answers: { "/api/playback": [point(1, "Dune Part Two", 4324)] } }, false);
  assert.equal(old.t.screen(), "home");
  assert.deepEqual(old.calls, []);
  const calls = [];
  const samsung = await tv({ library: [film(1, "Dune Part Two")], search: "?launcher=tizen", globals: { ClearstreamShell: { publishContinue: (j) => calls.push(j), clearContinue: () => calls.push("clear") } },
    answers: { "/api/playback": [point(1, "Dune Part Two", 4324)] } });
  assert.equal(samsung.screen(), "home");
  assert.deepEqual(calls, [], "only the Android launcher's page has the shell's bridge");
});

test("Who's watching? and a switch clear the row before the next person's list is written", async () => {
  const { t, calls } = await android({ who: null, answers: { "/api/auth/tv/people": PEOPLE, "/api/auth/tv/switch": switched("ana"),
    "/api/playback": [point(1, "Dune Part Two", 4324)] } });
  assert.equal(t.screen(), "whos");
  assert.deepEqual(calls, [["clear"]], "nobody chosen: no one's film on the TV's home screen");
  await t.key("left");
  await t.key("ok"); // ana
  assert.equal(t.screen(), "home");
  assert.equal(t.H.user(), "ana");
  const order = calls.map((c) => c[0]);
  assert.equal(order[0], "clear");
  assert.ok(order.lastIndexOf("clear") < order.indexOf("publish"), "cleared first, then ana's own list");
  assert.deepEqual(publishes(calls).pop().items.map((i) => i.id), [1]);
});

test("a TV left idle asks who's watching and clears the row while it asks", async () => {
  const { t, calls } = await android({ answers: { "/api/auth/tv/people": PEOPLE, "/api/playback": [point(1, "Dune Part Two", 4324)] } });
  assert.equal(publishes(calls).length, 1);
  await t.advance(31 * 60000);
  await t.key("ok");
  assert.equal(t.screen(), "whos");
  assert.equal(calls[calls.length - 1][0], "clear");
});

test("a press on the home row opens the page with play=ID: that film plays when it is in this person's list", async () => {
  const { t } = await android({ search: "?launcher=android&play=2", answers: { "/api/playback": [point(1, "Dune Part Two", 4324), point(2, "Kilnfire", 900)] } });
  await t.answer();
  assert.equal(t.screen(), "player", "Kilnfire, the film the row said");
});

// Day 40 (README "Day 40: the Nebula's jump-back and replay after a reload"): a reload of /tv/?launcher=android (the
// shell's play=ID goes only into its first load) never starts the film on its own, however long Home waits; only a press
// on the Continue card does. The film that played after the team's DevTools reload on the Nebula was someone's OK.
test("a reload without play=ID stays on Home with the film in Continue; only OK on its card plays it", async () => {
  const { t } = await android({ answers: { "/api/playback": [point(1, "Dune Part Two", 4324)] } });
  await t.answer();
  await t.advance(90000);
  assert.equal(t.screen(), "home");
  assert.equal(t.sessions.length, 0, "no stream asked for");
  for (const k of ["play", "playpause", 179]) await t.key(k);
  await t.advance(3000);
  assert.equal(t.screen(), "home", "media keys on Home start nothing");
  assert.equal(t.sessions.length, 0);
  await t.key("ok");
  await t.answer();
  assert.equal(t.screen(), "player", "the viewer's press on the focused Continue card");
});

test("play=ID of a film that is not in this person's list plays nothing; Home shows what is there", async () => {
  const { t } = await android({ search: "?launcher=android&play=77", answers: { "/api/playback": [point(1, "Dune Part Two", 4324)] } });
  assert.equal(t.screen(), "home");
  assert.equal(t.sessions.length, 0);
});

test("an open page takes ClearstreamTv.play(ID) from the shell: the same rule, from Home or from another film's player", async () => {
  const { t } = await android({ answers: { "/api/playback": [point(1, "Dune Part Two", 4324), point(2, "Kilnfire", 900)] } });
  assert.equal(t.screen(), "home");
  assert.equal(t.ctx.ClearstreamTv.play("nope"), false);
  assert.equal(t.ctx.ClearstreamTv.play("2"), true);
  await t.answer();
  assert.equal(t.screen(), "player");
  assert.equal(t.ctx.ClearstreamTv.play("999"), true, "unknown film: the player closes to Home, nothing else starts");
  assert.equal(t.screen(), "home");
});
