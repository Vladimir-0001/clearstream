// Day 20, Who's watching? (clearstream-nas/docs/PLAY-NOW.md "Day 20: Who's watching?"; the owner's decision for a
// shared living-room TV). Each person links the TV once with their own phone; the TV lists them
// (GET /api/auth/tv/people) and a pick makes that person's TV session the TV's (POST /api/auth/tv/switch). No
// password on the TV, never another person's Continue watching, and the "From your iPhone" pick-up only once a person
// is chosen. Asks again after CS.WHO_IDLE_MS unused, never in the player. The server side: tests/test_d20_whos.py.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { tv, film, reply } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const START = 1_700_000_000_000; // tv_harness's clock
const MIN = 60000;
const PEOPLE = { people: [{ id: 4, name: "ana", current: false }, { id: 7, name: "viewer", current: true }] };
const media = (id, title) => ({ id, title, kind: "video", size: 1, mtime: 1, rel_path: title + "/" + title + ".mkv" });
const phonePoint = { media: media(1, "Dune Part Two"), position: 4324, duration: 9960, played_at: START / 1000 - 240,
  display: { title: "Dune: Part Two", subtitle: "2024", kind: "movie", backdrop: "https://image.tmdb.org/d2.jpg" },
  saved_from: { screen: "iPhone", here: false, ago: 240 } };
const tiles = (t) => t.H.screens.whos.el.querySelectorAll(".person");
const names = (t) => tiles(t).map((el) => el.querySelector(".person-name").textContent);
const badge = (t) => t.H.screens.home.el.querySelector(".badge.pickup");
const switched = (name, csrf) => (req) => ({ authenticated: true, setup_required: false, username: name, csrf_token: csrf || "csrf-" + name, admin: false, asked: req.body });

test("core: idle after 30 minutes, the same person within them, the tiles and their letters", () => {
  assert.equal(CS.WHO_IDLE_MS, 30 * MIN);
  assert.equal(CS.whoIdle({ user: "ana", at: START }, START + 29 * MIN), false);
  assert.equal(CS.whoIdle({ user: "ana", at: START }, START + 30 * MIN), true);
  assert.equal(CS.whoIdle(null, START), true, "nobody chosen yet");
  assert.equal(CS.whoIdle({ user: "ana", at: START + 5 * MIN }, START), true, "a TV clock that went back asks");
  assert.equal(CS.whoStillHere({ user: "ana", at: START }, "ana", START + MIN), true);
  assert.equal(CS.whoStillHere({ user: "ana", at: START }, "viewer", START + MIN), false, "another account");
  assert.equal(CS.whoStillHere({ user: "ana", at: START }, "", START), false, "nobody signed in");
  assert.deepEqual(CS.whoTiles(PEOPLE.people, "viewer", "ana"), { tiles: PEOPLE.people, focus: 0 }, "the last chosen first");
  assert.equal(CS.whoTiles(PEOPLE.people, "viewer", null).focus, 1, "else whoever is signed in");
  assert.deepEqual(CS.whoTiles([{ id: 4, name: "ana", current: false }], "rowan", null),
    { tiles: [{ id: 4, name: "ana", current: false }, { id: null, name: "rowan", current: true }], focus: 1 },
    "a password sign-in on the TV is offered too, though it never joins the list");
  assert.deepEqual(CS.whoTiles(null, "", null).tiles, [], "nobody: the sign-in screen's case");
  // Day 30: a tile's letter became the person's picture (catchup30.test.js).
  assert.deepEqual(CS.faceOf("ana", "1:130"), [1, 130]);
  assert.equal(CS.faceOf("", null)[0], 0);
});

test("a TV nobody chose lately asks who's watching before it shows anyone's rows", async () => {
  const t = await tv({ who: null, answers: { "/api/auth/tv/people": PEOPLE, "/api/playback": [phonePoint] } });
  assert.equal(t.screen(), "whos");
  assert.equal(t.H.screens.whos.el.querySelector("h1").textContent, "Who’s watching?");
  assert.deepEqual(names(t), ["Ana", "Viewer", "Add a person"], "day 21: the display form (CS.personName)");
  assert.equal(t.H.nav.current, tiles(t)[1], "the person signed in now has the focus");
  assert.ok(tiles(t)[0].querySelector(".avatar.pic"), "day 30: the person's picture, not the letter A");
  assert.equal(t.asked(/\/api\/playback/).length, 0, "no Continue watching, no pick-up asked for before a choice");
  assert.equal(t.asked(/\/api\/library/).length, 0);
});

test("the last person chosen has the focus; OK on them continues without a switch, with their pick-up", async () => {
  const t = await tv({ who: { user: "viewer", at: START - 3 * 3600000 }, library: [film(1, "Dune Part Two")],
    answers: { "/api/auth/tv/people": PEOPLE, "/api/playback": [phonePoint] } });
  assert.equal(t.screen(), "whos", "three hours off: asked");
  assert.equal(t.H.nav.current, tiles(t)[1]);
  await t.key("ok");
  assert.equal(t.screen(), "home");
  assert.equal(t.asked(/\/api\/auth\/tv\/switch/).length, 0, "already this person's session");
  assert.equal(badge(t).textContent, "From your iPhone · 4 min ago", "chosen: their pick-up is offered");
  assert.equal(JSON.parse(t.storage.get("cs-tv:who")).user, "viewer");
});

test("picking another person switches the TV's session to theirs and starts Home afresh", async () => {
  const t = await tv({ who: null, library: [film(1, "Dune Part Two")],
    answers: { "/api/auth/tv/people": PEOPLE, "/api/auth/tv/switch": switched("ana"), "/api/playback": [phonePoint] } });
  await t.key("left");
  assert.equal(t.H.nav.current, tiles(t)[0]);
  const before = t.requests.length;
  await t.key("ok");
  const sw = t.asked(/\/api\/auth\/tv\/switch$/);
  assert.equal(sw.length, 1);
  assert.equal(sw[0].method, "POST");
  assert.deepEqual(sw[0].body, { id: 4 }, "the person's id only: no password, no token");
  assert.equal(t.screen(), "home");
  assert.equal(t.H.user(), "ana");
  const after = t.requests.slice(before).map((r) => r.path);
  assert.ok(after.indexOf("/api/playback") > after.indexOf("/api/auth/tv/switch"), "ana's rows, asked as ana");
  assert.ok(after.indexOf("/api/library") > after.indexOf("/api/auth/tv/switch"), "the library as ana's account sees it");
  assert.ok(badge(t), "ana chose herself: her pick-up");
  assert.equal(JSON.parse(t.storage.get("cs-tv:who")).user, "ana");
});

test("the pick-up badge stays off while nobody is chosen", async () => {
  const t = await tv({ library: [film(1, "Dune Part Two")], answers: { "/api/playback": [phonePoint] } });
  assert.ok(badge(t), "chosen just now (the harness's TV): offered");
  t.H.who.chose(null);
  t.H.screens.home.render(t.H.screens.home.resumeRows, t.H.screens.home.watchlist, null);
  assert.equal(badge(t), null, "not chosen: an ordinary Continue card");
  t.H.who.chose("someone-else");
  t.H.screens.home.render(t.H.screens.home.resumeRows, t.H.screens.home.watchlist, null);
  assert.equal(badge(t), null, "chosen as another account: never theirs as yours");
});

test("left 30 minutes on Home, the next key asks who's watching and does nothing else", async () => {
  const t = await tv({ library: [film(1, "Dune Part Two")], answers: { "/api/auth/tv/people": PEOPLE, "/api/playback": [phonePoint] } });
  await t.advance(29 * MIN);
  await t.key("right");
  assert.equal(t.screen(), "home", "29 minutes: the same sitting");
  const on = t.H.nav.current;
  await t.advance(30 * MIN);
  await t.key("right");
  assert.equal(t.screen(), "whos");
  assert.notEqual(t.H.nav.current, on);
  assert.equal(t.H.stack.length, 1, "Back from here is the Exit dialog, never the last person's Home");
});

// Day 20 review: LG's Magic Remote clicks (and a mouse) through the app's own click/mousedown/wheel handlers.
const pointer = (t, name, target, extra) => {
  const app = t.H.screens.home.el.parentNode;
  for (const fn of app.listeners.get(name) || []) fn({ target: target || app, clientX: 10, clientY: 10, deltaY: 1, preventDefault() {}, ...extra });
  return t.flush();
};

test("Magic Remote: left 40 minutes, a click on a Continue card asks who's watching and plays nothing", async () => {
  const t = await tv({ library: [film(1, "Dune Part Two")], answers: { "/api/auth/tv/people": PEOPLE, "/api/playback": [phonePoint] } });
  await t.advance(40 * MIN);
  // (After the wait: Home redraws its rows meanwhile, and the pick-up has become an ordinary Continue card.)
  const card = t.H.screens.home.el.querySelectorAll(".card").filter((c) => /^Continue/.test(c.getAttribute("aria-label")))[0];
  assert.ok(card, "the Continue card is on Home");
  await pointer(t, "mousedown", card);
  await pointer(t, "click", card);
  await t.answer();
  assert.equal(t.H.player.active, false, "was the player, as the person who watched 40 minutes ago");
  assert.equal(t.screen(), "whos");
  assert.equal(t.requests.filter((r) => /\/hls$/.test(r.path)).length, 0, "nothing plays");
});

test("Magic Remote: within 30 minutes a click on the card plays it, as before", async () => {
  const t = await tv({ library: [film(1, "Dune Part Two")], answers: { "/api/auth/tv/people": PEOPLE, "/api/playback": [phonePoint] } });
  await t.advance(10 * MIN);
  const card = badge(t);
  await pointer(t, "mousedown", card);
  await pointer(t, "click", card);
  await t.answer();
  assert.equal(t.screen(), "player");
});

test("Magic Remote: pointing and clicking counts as use, so the next arrow key doesn't ask mid-browse", async () => {
  const t = await tv({ library: [film(1, "Dune Part Two")], limit: 3 * 3600, answers: { "/api/auth/tv/people": PEOPLE, "/api/playback": [phonePoint] } });
  await t.advance(20 * MIN);
  await pointer(t, "click"); // on the page, not a card
  await t.advance(20 * MIN);
  await pointer(t, "wheel");
  await t.advance(20 * MIN);
  await pointer(t, "mousedown");
  await t.advance(20 * MIN);
  await t.key("right");
  assert.equal(t.screen(), "home", "80 minutes of pointing, never 30 unused: was Who's watching? on the first key");
  await t.advance(31 * MIN);
  await pointer(t, "wheel");
  assert.equal(t.screen(), "whos", "the wheel after 31 unused minutes asks too");
});

test("never in the player: a film played for hours, then Home, asks nothing", async () => {
  const t = await tv({ library: [film(1, "Dune Part Two")], limit: 3 * 3600, answers: { "/api/auth/tv/people": PEOPLE } });
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(0);
  await t.advance(45 * MIN);
  await t.key("up");
  assert.equal(t.screen(), "player", "a key in the player is the player's");
  await t.advance(70 * MIN);
  t.H.player.close(); // the film's end (no key: the last one was 70 minutes ago)
  await t.flush();
  assert.equal(t.screen(), "home");
  await t.key("down");
  assert.equal(t.screen(), "home", "the player counted as use");
});

test("coming back to the front after 30 minutes asks at once", async () => {
  const t = await tv({ answers: { "/api/auth/tv/people": PEOPLE } });
  t.document.hidden = true;
  await t.advance(40 * MIN);
  t.document.hidden = false;
  for (const fn of t.document.listeners.get("visibilitychange") || []) fn({});
  await t.flush();
  assert.equal(t.screen(), "whos");
});

test("opened within 30 minutes of the last use: Home at once, and the list keeps this TV's person", async () => {
  const t = await tv({ who: { user: "viewer", at: START - 10 * MIN }, answers: { "/api/auth/tv/people": PEOPLE } });
  assert.equal(t.screen(), "home");
  assert.equal(t.asked(/\/api\/auth\/tv\/people/).length, 1, "asked in the background (a TV linked before day 20 joins)");
});

test("Add a person: a code for their phone, then Home as them", async () => {
  let polls = 0, listed = 0;
  const t = await tv({ who: null, answers: {
    "/api/auth/tv/people": () => { listed += 1; return listed === 1 ? PEOPLE : { people: [...PEOPLE.people, { id: 9, name: "rowan", current: true }] }; },
    "/api/auth/device/start": { device_code: "dc", user_code: "K7Q-4M2", verification_uri: "https://nas.example/#link", interval: 3, expires_in: 600 },
    "/api/auth/device/poll": () => { polls += 1; return polls < 2 ? reply(428, { status: "pending" }) : { authenticated: true, username: "rowan", csrf_token: "csrf-b" }; },
  } });
  await t.key("right");
  assert.equal(t.H.nav.current.getAttribute("aria-label"), "Add a person");
  await t.key("ok");
  assert.equal(t.screen(), "whosadd");
  const code = t.H.screens.whosadd.el.querySelector(".whos-code");
  assert.equal(code.querySelector("b").textContent, "K7Q-4M2");
  assert.match(code.textContent, /On their phone, open https:\/\/nas\.example\/#link and enter/);
  assert.deepEqual(t.asked(/device\/start/)[0].body, { client: "Clearstream TV (webos)" });
  await t.advance(3000);
  await t.advance(3000);
  assert.equal(t.screen(), "home");
  assert.equal(t.H.user(), "rowan");
  assert.equal(listed, 2, "listed again after the link, which keeps rowan on this TV");
  assert.equal(JSON.parse(t.storage.get("cs-tv:who")).user, "rowan");
  assert.equal(t.asked(/auth\/login/).length, 0, "no password anywhere");
});

test("Add a person: a phone that says no gets a new code, and Back returns to the list", async () => {
  let codes = 0;
  const t = await tv({ who: null, answers: {
    "/api/auth/tv/people": PEOPLE,
    "/api/auth/device/start": () => { codes += 1; return { device_code: "dc" + codes, user_code: "AAA-00" + codes, verification_uri: "https://nas.example/#link", interval: 3, expires_in: 600 }; },
    "/api/auth/device/poll": (req) => (req.body.device_code === "dc1" ? reply(403, { detail: "Declined" }) : reply(428, { status: "pending" })),
  } });
  t.H.show("whosadd", {});
  await t.flush();
  await t.advance(3000);
  assert.equal(codes, 2);
  assert.equal(t.H.screens.whosadd.el.querySelector(".whos-code").querySelector("b").textContent, "AAA-002");
  assert.equal(t.H.screens.whosadd.el.querySelector(".whos-note").textContent, "The phone said no. Here is a new code.");
  t.H.stack.length = 0;
  t.H.show("whos", { tiles: CS.whoTiles(PEOPLE.people, "viewer", null) });
  t.H.show("whosadd", {});
  await t.flush();
  await t.key("back");
  assert.equal(t.screen(), "whos");
  const pollsAfter = t.asked(/device\/poll/).length;
  await t.advance(9000);
  assert.equal(t.asked(/device\/poll/).length, pollsAfter, "left: no more polling");
});

test("a person taken off the TV from their phone meanwhile: said plainly, and the list again", async () => {
  let listed = 0;
  const t = await tv({ who: null, answers: {
    "/api/auth/tv/people": () => (++listed === 1 ? PEOPLE : { people: [PEOPLE.people[1]] }),
    "/api/auth/tv/switch": reply(404, { detail: "That person isn't on this TV any more." }),
  } });
  await t.key("left");
  await t.key("ok");
  assert.equal(t.screen(), "whos");
  const toastEl = t.H.screens.whos.el.parentNode.querySelectorAll(".toast")[0];
  assert.equal(toastEl.textContent, "Ana isn’t on this TV any more.");
  assert.deepEqual(names(t), ["Viewer", "Add a person"]);
});

test("signed out of this TV from the phone: the others are still offered, not the password form", async () => {
  const t = await tv({ library: [film(1, "Dune Part Two")], answers: { "/api/auth/tv/people": { people: [PEOPLE.people[0]] },
    "/api/entertainment/watchlist": reply(401, { detail: "Authentication required" }) } });
  await t.advance(100);
  assert.equal(t.screen(), "whos");
  assert.deepEqual(names(t), ["Ana", "Add a person"]);
  assert.equal(t.H.user(), "", "nobody is signed in now");
});

test("#338: the picture's panel: Switch person opens the list; Sign out takes this person off and asks for the others", async () => {
  const t = await tv({ answers: { "/api/auth/tv/people": PEOPLE } });
  const item = (re) => {
    t.H.currentScreen().el.querySelector(".me")._activate();
    return t.document.body.querySelector(".me-menu").querySelectorAll(".menu-item").find((el) => re.test(el.textContent));
  };
  t.H.show("settings", {});
  await t.flush();
  assert.equal(t.H.screens.settings.el.querySelectorAll(".setting").filter((el) => /Sign out|Switch person/.test(el.textContent)).length, 0,
    "not in Settings twice");
  item(/Switch person/)._activate();
  await t.flush();
  assert.equal(t.screen(), "whos");
  t.H.show("settings", {});
  await t.flush();
  item(/Sign out/)._activate();
  await t.flush();
  assert.equal(t.asked(/auth\/logout/).length, 1);
  assert.equal(t.screen(), "whos");
  assert.equal(t.storage.get("cs-tv:who"), undefined, "nobody chosen now");
});

test("compat: the screens use the brand gradient and the TV's own tokens, never periwinkle", () => {
  const css = fs.readFileSync(path.join(__dirname, "..", "www", "css", "tv.css"), "utf8");
  const block = css.slice(css.indexOf("day 20: Who's watching?"), css.indexOf("/* ---------- search"));
  assert.match(block, /\.person\.f\.is-focus \.avatar \{ background: linear-gradient\(135deg, var\(--aqua\), var\(--sky\)\);/);
  assert.doesNotMatch(block, /#8b9bff|periwinkle/i);
  assert.doesNotMatch(block, /\bgap:|display: grid|\binset:/, "Chromium 53");
});
