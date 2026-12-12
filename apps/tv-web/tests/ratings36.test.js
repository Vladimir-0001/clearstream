// Day 36 (clearstream-nas/docs/PARENTAL.md "On the TV"): age ratings and parental controls on the TV app.
//   1. the board's rating by the year and runtime on the title page (words in the label, never in the row; nothing when
//      the title is unrated);
//   2. the idle screen's slides carry `certification` to the shared engine, which draws it (/static/idle.js);
//   3. the rating card at the first picture of a viewing, 4 s, and again after a pause of more than 30 minutes;
//   4. Who's watching?: a person who `asks` needs the household PIN or the administrator's password first;
//   5. a restricted person's refusals (403) are said in the server's words.
// The server's side: tests/test_ratings.py. Every wait here is the harness's virtual clock.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { tv, film, reply } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const MIN = 60000;
const rated = (extra) => Object.assign({ id: "tt0000036", title: "A Rated Film", kind: "movie", year: "2024", runtime: "2h 1m", certification: "PG-13", descriptors: ["Violence", "Language"] }, extra);
const page = (t) => t.H.screens.title.el;
const meta = (t) => page(t).querySelector(".meta");

// ----- 1. the title page

test("the title page shows the board's rating by the year and runtime, its words only in the label", async () => {
  const t = await tv({ answers: { "/api/entertainment/title/movie/tt0000036": rated() } });
  t.H.show("title", { entry: { title: rated(), lib: null, name: "A Rated Film", year: "2024" } });
  await t.flush();
  const cert = meta(t).querySelector(".cert");
  assert.ok(cert, "the badge is drawn");
  assert.equal(cert.textContent, "PG-13");
  assert.equal(cert.getAttribute("aria-label"), "Rated PG-13: Violence, Language", "the descriptors are read aloud");
  assert.ok(!/Violence|Language/.test(meta(t).textContent), "and not in the visible row");
  assert.ok(/2024/.test(meta(t).textContent) && /2h 1m/.test(meta(t).textContent), "beside the year and runtime");
  assert.ok(!cert.classList.contains("f"), "not focusable");
});

test("a rating that arrives with the title sheet shows too; a badge never changes the D-pad order", async () => {
  const bare = rated({ certification: "", descriptors: [] });
  const noBadge = await tv({ answers: { "/api/entertainment/title/movie/tt0000036": bare } });
  noBadge.H.show("title", { entry: { title: bare, lib: null, name: "A Rated Film", year: "2024" } });
  await noBadge.flush();
  const withBadge = await tv({ answers: { "/api/entertainment/title/movie/tt0000036": rated() } });
  withBadge.H.show("title", { entry: { title: Object.assign({}, rated(), { certification: "", descriptors: [] }), lib: null, name: "A Rated Film", year: "2024" } });
  await withBadge.flush();
  assert.ok(meta(withBadge).querySelector(".cert"), "the sheet's answer brought it");
  const order = (t) => page(t).querySelectorAll(".f").map((el) => el.textContent);
  assert.deepEqual(order(withBadge), order(noBadge), "the same focusable elements in the same order");
  assert.equal(withBadge.H.nav.current.textContent, noBadge.H.nav.current.textContent, "and the same first focus");
});

test("an unrated title has no badge, no label, no placeholder (true words or no words)", async () => {
  for (const cert of ["", undefined, null]) {
    const title = rated({ certification: cert, descriptors: ["Violence"] });
    const t = await tv({ answers: { "/api/entertainment/title/movie/tt0000036": title } });
    t.H.show("title", { entry: { title, lib: null, name: "A Rated Film", year: "2024" } });
    await t.flush();
    assert.equal(meta(t).querySelector(".cert"), null, `certification ${JSON.stringify(cert)}: nothing drawn`);
    assert.ok(!/Not rated|Unrated|NR/.test(meta(t).textContent));
  }
});

// ----- 2. the idle screen

test("the idle slides reach the shared engine with their certification as the server gave it (and none made up)", async () => {
  const slides = [
    { id: "tt0000010", kind: "movie", title: "A Popular Film", why: "popular", label: "#1 popular film", certification: "PG", backdrop: "https://images.metahub.space/background/medium/tt0000010/img" },
    { id: "tt0000011", kind: "series", title: "A Show", why: "continue", label: "Up next", certification: "", backdrop: "https://images.metahub.space/background/medium/tt0000011/img" },
  ];
  const made = [];
  const engine = { create(opts) { made.push(opts); return { start() {} }; } };
  const t = await tv({ library: [film(1)], answers: { "/api/entertainment/idle": { slides } } });
  await t.advance(46000);
  t.ctx.ClearstreamIdle = engine;
  for (const s of t.document.head.children.filter((n) => n.localName === "script")) if (s.onload) s.onload();
  await t.flush();
  assert.equal(made.length, 1);
  assert.deepEqual(made[0].slides.map((s) => s.certification), ["PG", ""], "the engine draws the badge from this, only when set");
});

// ----- 3. the rating card in the player

const FILM_DISPLAY = { title: "A Rated Film", kind: "movie", certification: "R", descriptors: ["Violence", "Language"] };
async function playing(display, options = {}) {
  const t = await tv({ library: [film(1, "A Rated Film")], answers: { "/api/media/1/display": display }, ...options });
  await t.open(1);
  await t.answer();
  await t.manifest();
  return t;
}
const card = (t) => t.H.screens.player.el.querySelector(".rating-card");
const cardShown = (t) => !!card(t) && !card(t).classList.contains("hidden");
const cardFading = (t) => cardShown(t) && card(t).classList.contains("out");

test("the card shows at the first picture, the rating large and the words small, ~4 s, then fades; the film never waits", async () => {
  const t = await playing(FILM_DISPLAY);
  assert.equal(cardShown(t), false, "not before the first picture");
  const focus = t.focused();
  await t.plays(0);
  assert.equal(cardShown(t), true);
  assert.equal(card(t).querySelector(".cert").textContent, "R");
  assert.equal(card(t).querySelector(".words").textContent, "Violence · Language");
  assert.equal(card(t).getAttribute("aria-label"), "Rated R: Violence, Language");
  assert.equal(card(t).querySelectorAll(".f").length, 0, "nothing in it can take the focus");
  assert.equal(card(t).classList.contains("f"), false);
  assert.deepEqual(t.focused(), focus, "the remote's focus did not move");
  assert.equal(t.video().paused, false, "playing: the card paused and delayed nothing");
  await t.advance(3900);
  assert.equal(cardShown(t) && !cardFading(t), true, "still there at 3.9 s");
  await t.advance(300);
  assert.equal(cardFading(t), true, "fading after 4 s (the transition is tv.css's, and reduced motion removes it)");
  await t.advance(700);
  assert.equal(cardShown(t), false, "gone");
  assert.equal(t.video().paused, false);
});

test("it shows once: a stall, a seek or another 'playing' later does not bring it back", async () => {
  const t = await playing(FILM_DISPLAY);
  await t.plays(0);
  await t.advance(6000);
  assert.equal(cardShown(t), false);
  await t.plays(30);
  await t.advance(MIN);
  await t.plays(90);
  assert.equal(cardShown(t), false, "once per playback");
});

test("it shows again when the film plays on after a pause of more than 30 minutes, not after a shorter one", async () => {
  const long = await playing(FILM_DISPLAY);
  await long.plays(0);
  await long.advance(6000);
  long.video().pause();
  await long.advance(31 * MIN);
  assert.equal(cardShown(long), false, "nothing while it is paused");
  await long.plays(20);
  assert.equal(cardShown(long), true, "31 minutes: shown again");
  assert.equal(card(long).querySelector(".cert").textContent, "R");
  await long.advance(4800);
  assert.equal(cardShown(long), false, "and it goes after its 4 s again");

  const short = await playing(FILM_DISPLAY);
  await short.plays(0);
  await short.advance(6000);
  short.video().pause();
  await short.advance(29 * MIN);
  await short.plays(20);
  assert.equal(cardShown(short), false, "29 minutes: it was a pause, not a new sitting");
});

test("an unrated film, or a server that does not say, never shows a card", async () => {
  for (const display of [{ title: "A Film", kind: "movie", certification: "", descriptors: [] }, { title: "A Film", kind: "movie" }]) {
    const t = await playing(display);
    await t.plays(0);
    await t.advance(2000);
    assert.equal(cardShown(t), false, JSON.stringify(display));
    t.video().pause();
    await t.advance(31 * MIN);
    await t.plays(5);
    assert.equal(cardShown(t), false, "not after a long pause either");
  }
});

test("a rating with no descriptors is the rating alone; /display answering after the first picture still shows it", async () => {
  let release;
  const slow = new Promise((resolve) => { release = resolve; });
  const t = await playing(async () => { await slow; return { title: "A Film", kind: "movie", certification: "TV-14", descriptors: [] }; });
  await t.plays(0);
  assert.equal(cardShown(t), false, "not known yet: nothing is guessed");
  release();
  await t.flush();
  assert.equal(cardShown(t), true);
  assert.equal(card(t).querySelector(".cert").textContent, "TV-14");
  assert.equal(card(t).querySelector(".words"), null, "no empty words line");
  assert.equal(card(t).getAttribute("aria-label"), "Rated TV-14");
});

test("closing the player takes the card away, and the next film starts without it until its own first picture", async () => {
  const t = await playing(FILM_DISPLAY);
  await t.plays(0);
  assert.equal(cardShown(t), true);
  t.H.player.close(true);
  assert.equal(cardShown(t), false);
  await t.flush();
  await t.advance(5000);
  assert.equal(cardShown(t), false);
});

test("layout: the card is under the player's own heading and moves a note down, nothing at the bottom is touched", async () => {
  const t = await playing(FILM_DISPLAY);
  const kids = t.H.screens.player.el.children;
  const at = (cls) => kids.findIndex((k) => k.classList.contains(cls));
  assert.ok(at("rating-card") > at("osd-top") && at("rating-card") < at("player-note"), "after the OSD's heading, before the note (the sibling rule in tv.css)");
  assert.ok(!kids[at("osd-top")].contains(card(t)) && !kids[at("osd-bottom")].contains(card(t)), "in neither OSD bar");
  const css = fs.readFileSync(path.join(__dirname, "..", "www", "css", "tv.css"), "utf8");
  const rule = /\.rating-card \{([^}]*)\}/.exec(css)[1];
  const px = (name) => +new RegExp(name + ": (\\d+)px").exec(rule)[1];
  const heading = /\.osd-top \{[^}]*padding: (\d+)px/.exec(css);
  assert.ok(px("top") >= 172 + 8, "starts under the heading and its episode line (56 px padding + 52 px title + 32 px line ≈ 172)");
  assert.equal(px("left"), 96, "the heading's own left edge");
  assert.ok(heading && +heading[1] === 56);
  assert.match(css, /\.rating-card:not\(\.hidden\) ~ \.player-note \{ top: (\d+)px; \}/, "a note waits below it");
  assert.match(css, /@media \(prefers-reduced-motion: reduce\) \{ \.rating-card \{ transition: none; \} \}/, "reduced motion: no fade");
});

// ----- 4. Who's watching?

const PEOPLE = { people: [{ id: 4, name: "ana", current: false, asks: true, pin: true }, { id: 5, name: "ben", current: false }, { id: 7, name: "viewer", current: true }] };
const switched = (name) => (req) => ({ authenticated: true, setup_required: false, username: name, csrf_token: "csrf-" + name, admin: false, asked: req.body });
const keyScreen = (t) => t.H.screens.whoskey.el;
async function asking(extra = {}) {
  const t = await tv({ who: null, library: [film(1)], answers: Object.assign({ "/api/auth/tv/people": PEOPLE, "/api/playback": [], "/api/auth/tv/switch": switched("ana") }, extra) });
  assert.equal(t.screen(), "whos");
  return t;
}
const tile = (t, name) => t.H.screens.whos.el.querySelectorAll(".person").filter((el) => el._tile.name === name)[0];
async function type(t, text) {
  for (const ch of text) await t.key(/\d/.test(ch) ? 48 + Number(ch) : 65, { key: ch });
}
const done = (t) => keyScreen(t).querySelector(".osk-done")._activate();

test("core: a tile asks only when the server said so", () => {
  const tiles = CS.whoTiles(PEOPLE.people, "viewer", null).tiles;
  assert.equal(tiles[0].asks, true);
  assert.ok(!("asks" in tiles[1]) && !("asks" in tiles[2]), "no key, no field");
});

test("core: the PIN words only when the server says a PIN can answer", () => {
  const tiles = CS.whoTiles([{ id: 1, name: "admin", current: false, asks: true }, PEOPLE.people[0], { id: 2, name: "x", current: false, pin: true }], null, null).tiles;
  assert.ok(tiles[0].asks && !("pin" in tiles[0]), "the administrator's tile: the password only");
  assert.equal(tiles[1].pin, true);
  assert.ok(!("pin" in tiles[2]), "no ask, no PIN");
});

test("the administrator's tile asks for the password, not a PIN", async () => {
  const t = await asking({ "/api/auth/tv/people": { people: [{ id: 3, name: "admin", current: false, asks: true }, PEOPLE.people[2]] } });
  tile(t, "admin")._activate();
  await t.flush();
  assert.equal(t.screen(), "whoskey");
  assert.equal(keyScreen(t).querySelector("h1").textContent, "Enter the password to switch");
  assert.equal(keyScreen(t).querySelector(".label").textContent, "Password");
});

test("a person who asks needs the key on the TV: the PIN goes with the switch, then Home is theirs", async () => {
  const t = await asking();
  tile(t, "ana")._activate();
  await t.flush();
  assert.equal(t.screen(), "whoskey");
  assert.equal(keyScreen(t).querySelector("h1").textContent, "Enter the password or PIN to switch");
  assert.equal(t.asked(/\/tv\/switch/).length, 0, "nothing is sent before the key");
  await type(t, "4821");
  assert.equal(keyScreen(t).querySelector(".value").textContent, "••••", "masked as typed");
  done(t);
  await t.flush();
  const sent = t.asked(/\/tv\/switch$/);
  assert.equal(sent.length, 1);
  assert.deepEqual(sent[0].body, { id: 4, password: "4821" });
  assert.equal(t.screen(), "home");
  assert.equal(t.H.user(), "ana");
});

test("a wrong key says the server's words, clears the field, and the next one can go through", async () => {
  let n = 0;
  const t = await asking({ "/api/auth/tv/switch": (req) => (n++ === 0 ? reply(401, { detail: "That PIN isn't right", tries_left: 4 }) : switched("ana")(req)) });
  tile(t, "ana")._activate();
  await t.flush();
  await type(t, "0000");
  done(t);
  await t.flush();
  assert.equal(t.screen(), "whoskey", "still asking");
  assert.equal(keyScreen(t).querySelector(".form-error").textContent, "That PIN isn't right");
  assert.equal(keyScreen(t).querySelector(".value").textContent, "", "ready to try again");
  await type(t, "4821");
  assert.equal(keyScreen(t).querySelector(".form-error").textContent, "", "typing clears the words");
  done(t);
  await t.flush();
  assert.equal(t.screen(), "home");
  assert.deepEqual(t.asked(/\/tv\/switch$/).map((r) => r.body.password), ["0000", "4821"]);
});

test("too many tries (429) and a refusal (403) are said in the server's own words", async () => {
  const words = { 429: "Too many wrong PINs. Try again later, or use the password.", 403: "Ask a grown-up to enter the PIN here." };
  for (const status of [429, 403]) {
    const t = await asking({ "/api/auth/tv/switch": reply(status, { detail: words[status] }, status === 429 ? { "retry-after": "300" } : {}) });
    tile(t, "ana")._activate();
    await t.flush();
    await type(t, "123456");
    done(t);
    await t.flush();
    assert.equal(t.screen(), "whoskey", String(status));
    assert.equal(keyScreen(t).querySelector(".form-error").textContent, words[status]);
  }
});

test("the field takes a full administrator password too, and shows it on request", async () => {
  const t = await asking();
  tile(t, "ana")._activate();
  await t.flush();
  await type(t, "a-long-admin-pass-1");
  assert.equal(keyScreen(t).querySelector(".value").textContent.length, "a-long-admin-pass-1".length);
  keyScreen(t).querySelector(".check")._activate();
  assert.equal(keyScreen(t).querySelector(".value").textContent, "a-long-admin-pass-1");
  done(t);
  await t.flush();
  assert.equal(t.asked(/\/tv\/switch$/)[0].body.password, "a-long-admin-pass-1");
});

test("an empty field sends nothing; Back erases first, then leaves to Who's watching?", async () => {
  const t = await asking();
  tile(t, "ana")._activate();
  await t.flush();
  done(t);
  await t.flush();
  assert.equal(t.asked(/\/tv\/switch$/).length, 0);
  assert.equal(keyScreen(t).querySelector(".form-error").textContent, "Enter the password or PIN.");
  await type(t, "12");
  await t.key("back");
  assert.equal(t.screen(), "whoskey");
  assert.equal(keyScreen(t).querySelector(".value").textContent, "•");
  await t.key("back");
  await t.key("back");
  assert.equal(t.screen(), "whos");
});

test("a person with no `asks` switches at once with no prompt, as before", async () => {
  const t = await asking({ "/api/auth/tv/switch": switched("ben") });
  tile(t, "ben")._activate();
  await t.flush();
  assert.equal(t.screen(), "home");
  assert.deepEqual(t.asked(/\/tv\/switch$/)[0].body, { id: 5 }, "the id only");
  assert.equal(t.H.user(), "ben");
});

test("a person taken off the TV meanwhile is said so, and Who's watching? comes back", async () => {
  const t = await asking({ "/api/auth/tv/switch": reply(404, { detail: "That person isn't on this TV any more." }) });
  tile(t, "ana")._activate();
  await t.flush();
  await type(t, "4821");
  done(t);
  await t.flush();
  assert.equal(t.screen(), "whos");
});

// ----- 5. a restricted person's refusals

const REFUSED = "This one is rated R. Ask a grown-up to change your ratings in Settings.";

test("Play on a title above the person's level says the server's words in the player", async () => {
  const t = await tv({ library: [film(1)], answers: { "/api/media/1/playback-info": reply(403, { detail: REFUSED }) } });
  await t.open(1);
  await t.answer();
  assert.equal(t.note(), REFUSED);
  assert.equal(t.spinner(), false, "not left spinning");
});

test("opening a title the server refuses says its words on the page and in the toast", async () => {
  const title = rated({ certification: "R" });
  const t = await tv({ answers: { "/api/entertainment/title/movie/tt0000036": reply(403, { detail: REFUSED }) } });
  t.H.show("title", { entry: { title, lib: null, name: "A Rated Film", year: "2024" } });
  await t.flush();
  assert.equal(page(t).querySelector(".t-note").textContent, REFUSED);
  assert.equal(t.document.body.querySelector(".toast").textContent, REFUSED);
});

test("Get & play refused (403) says the server's words and starts nothing", async () => {
  const title = rated({ certification: "R" });
  const t = await tv({ answers: { "/api/entertainment/title/movie/tt0000036": title, "/api/entertainment/releases/movie/tt0000036": reply(403, { detail: REFUSED }) } });
  t.storage.set("cs-tv:rights:viewer", "1");
  t.H.show("title", { entry: { title, lib: null, name: "A Rated Film", year: "2024" } });
  await t.flush();
  page(t).querySelectorAll(".btn").filter((b) => /Get & play/.test(b.textContent))[0]._activate();
  await t.flush();
  assert.equal(page(t).querySelector(".t-note").textContent, REFUSED);
  assert.equal(t.asked(/from-result/).length, 0);
});
