// docs/NEWCOMER-TEST.md, finding 3, on the TV: where no VPN was ever set up, nothing offers a Get & play the server can
// only refuse. `no_vpn` in /api/system/status speaks for the title page and the player's Episodes list, `no_vpn` in
// /display's next_status for the card at an episode's end. Without the keys (a VPN, or an older server) all is as before.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film } = require("./tv_harness.js");
const fs = require("node:fs");
const path = require("node:path");
const CS = require("../www/js/core.js");

const WORDS = "Downloads are off until a VPN is set up.";
const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" });
const ep = (e) => ({ season: 2, episodes: [e], media: { id: 20 + e, title: `VIP S02E0${e}`, kind: "video", rel_path: `VIP/Season 02/VIP S02E0${e}.mkv`, size: 1 } });
const VIP = () => ({ kind: "series", name: "VIP", title: { id: "tt0000002", title: "VIP" }, files: [ep(1), ep(2), ep(3), ep(7)] });
const display = (more) => ({ title: "VIP", subtitle: "S2 · E3", kind: "series", title_id: "tt0000002", season: 2, episode: 3,
  next: { media_id: 27, season: 2, episode: 7, last: 7, title: "VIP", subtitle: "S2 · E7 · Seventh", episode_title: "Seventh" },
  next_status: Object.assign({ season: 2, episode: 4, title: "Fourth Witch", state: "missing", media_id: null, progress: null }, more) });
const OFF = { "/api/system/status": { no_vpn: true } };

const FILM = { id: "tt1375666", kind: "movie", title: "Inception", year: "2010" };
const page = (t) => t.H.screens.title.el;
const buttons = (t) => page(t).querySelector(".t-actions").children.map((b) => b.textContent);
const note = (t) => page(t).querySelector(".t-note").textContent;
const releases = (t) => t.asked(/\/releases\//).length;
async function open(t, title, lib) {
  t.H.show("title", { entry: { title, lib: lib || null, name: title.title, year: title.year } });
  for (let i = 0; i < 4; i++) await t.flush();
}
async function atEnd(more, answers) {
  const t = await tv({ library: [VIP()], info: { duration: 1300, mode: "remux" }, session: vod,
    answers: Object.assign({ "/api/media/23/display": display(more) }, answers) });
  await t.open(23, { startAt: 0 });
  await t.answer();
  await t.manifest();
  await t.plays(1280);
  return t;
}

test("the end of S2 E3, S2 E4 missing: the reason and the Skip, no Get & play, and nothing starts on its own", async () => {
  const t = await atEnd({ no_vpn: WORDS });
  const card = t.upnext();
  assert.match(card, /S2 E4/);
  assert.match(card, /isn.t in your library yet\. Downloads are off until a VPN is set up\./);
  assert.doesNotMatch(card, /Get & play/);
  assert.match(card, /Skip to S2 E7/);
  await t.advance(15000);
  Object.assign(t.video(), { currentTime: 1300, ended: true });
  t.video().emit("ended");
  await t.flush();
  assert.doesNotMatch(t.H.screens.player.el.querySelector(".end-card").textContent, /Get & play/, "nor does the end card");
  assert.equal(t.sessions.length, 1, "no countdown and no jump over the gap");
  assert.equal(releases(t), 0, "no source was searched for it");
});

test("the same end with a VPN keeps its Get & play", async () => {
  assert.match((await atEnd({})).upnext(), /Get & play/);
});

test("a film that isn't here: the reason, and no Get & play; with a VPN, and from an older server, Get & play", async () => {
  const answers = { [`/api/entertainment/title/movie/${FILM.id}`]: FILM };
  const off = await tv({ answers: Object.assign({}, answers, OFF) });
  await open(off, FILM);
  assert.ok(!buttons(off).some((b) => /Get & play/.test(b)), buttons(off).join(" | "));
  assert.equal(note(off), "Not in your library yet. " + WORDS);
  assert.equal(releases(off), 0, "nothing is warmed that can't be fetched");
  for (const status of [{ no_vpn: false, vpn_off: true }, {}]) {
    const on = await tv({ answers: Object.assign({}, answers, { "/api/system/status": status }) });
    await open(on, FILM);
    assert.ok(buttons(on).some((b) => /Get & play/.test(b)), buttons(on).join(" | "));
  }
});

test("a VPN set up since: the next title page asks again, and Get & play is back", async () => {
  let off = true;
  const t = await tv({ library: [film()], answers: { [`/api/entertainment/title/movie/${FILM.id}`]: FILM, "/api/system/status": () => ({ no_vpn: off }) } });
  await open(t, FILM);
  assert.ok(!buttons(t).some((b) => /Get & play/.test(b)), buttons(t).join(" | "));
  off = false;
  t.H.show("home");
  await t.flush();
  const asked = t.asked(/\/api\/system\/status/).length;
  t.H.screens.home.el.querySelector(".card")._activate();
  await t.flush();
  await open(t, FILM);
  assert.ok(t.asked(/\/api\/system\/status/).length > asked, "asked again");
  assert.ok(buttons(t).some((b) => /Get & play/.test(b)), buttons(t).join(" | "));
});

test("the words: a gap, a waiting episode and Home's next-up card give the server's reason in place of Get & play", () => {
  const gap = CS.nextOrGap(display({ no_vpn: WORDS }));
  assert.equal(gap.gap.fetch, false);
  assert.match(CS.gapWords(gap.gap), /isn.t in your library yet\. Downloads are off until a VPN is set up\.$/);
  assert.equal(CS.nextOrGap(display({})).gap.fetch, true);
  const card = { season: 2, episode: 4, state: "missing" };
  assert.match(CS.nextUpNote(Object.assign({ no_vpn: WORDS }, card)), /Downloads are off/);
  assert.match(CS.nextUpNote(card), /Get & play it from its page/);
});

test("the player's Episodes list: a missing episode is said to be missing, and can't be pressed", async () => {
  const title = { id: "tt0000002", kind: "series", title: "VIP" };
  const episodes = [{ season: 2, episode: 3, status: "in_library", media: { id: 23 } }, { season: 2, episode: 4, status: "missing" }];
  const rows = async (noVpn) => {
    const t = await tv();
    require("node:vm").runInContext(fs.readFileSync(path.join(__dirname, "../../../app/static/episodes.js"), "utf8"), t.ctx);
    const menu = t.document.createElement("dialog");
    menu.open = true;
    menu.textContent = "Loading";
    menu.close = () => { menu.open = false; };
    t.ctx.playerEpisodes({ menu, current: { title, season: 2, episode: 3 }, api: async () => ({ title, episodes }), noVpn,
      epShort: (s, e) => "S" + s + " E" + e, playNext() {}, getGap() {}, CS });
    await t.flush();
    return menu.querySelectorAll("button").map((b) => [b.textContent, !!b.disabled]);
  };
  const [off, on] = [await rows(true), await rows(false)];
  assert.deepEqual(off[1], ["S2 E4Not in your library", true]);
  assert.match(on[1][0], /Get & play/);
  assert.equal(on[1][1], false);
  assert.deepEqual(off[0], on[0], "an episode that is here is as it was");
});
