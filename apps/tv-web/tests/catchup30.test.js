// Day 30, the TV catches up with the web (clearstream-nas/docs/UI.md "Day 30: the TV catches up"):
// - the account's subtitle look from Settings (#354: `subtitle_look` in every identity answer, "l-box") sizes and backs
//   the TV player's words, as <html data-sub> does on the web;
// - each account's picture (#349: `avatar`, "face:hue") on Who's watching and in Settings, where it was a letter, and
//   never another account's pick from the NAS (SECURITY.md: only what this screen last saw, the web's rule);
// - "Showing results for …" when the catalog answered a name close to the one typed (its `corrected`);
// - Home's top wears the web's round-10 spill, painted once (no blur, no motion on the TV's GPU).
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { tv } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const PEOPLE = { people: [{ id: 4, name: "ana", current: false }, { id: 7, name: "viewer", current: true }] };
const me = (extra) => Object.assign({ authenticated: true, setup_required: false, username: "viewer", csrf_token: "csrf-test" }, extra);
const css = fs.readFileSync(path.join(__dirname, "../www/css/tv.css"), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
const look = (t) => t.document.documentElement.attrs["data-sub"];
const tiles = (t) => t.H.screens.whos.el.querySelectorAll(".person");
// A picture as [face, background]: its symbol and the tile's colour.
const pic = (el) => { const av = el.querySelector(".pic") || el; return [av.querySelector("use").attrs["xlink:href"], av.style.background]; };
const tile = (face, hue) => ["#i-face" + face,
  `radial-gradient(circle at 30% 18%,hsl(${hue},95%,80%),hsl(${hue},85%,58%) 50%,hsl(${hue + 35},80%,40%))`];

// The web's own picture from a name (app/static/app.js hueFor and avatar's fallback), run as the web runs it.
const web = fs.readFileSync(path.join(__dirname, "../../../app/static/app.js"), "utf8");
const webHue = vm.runInNewContext(/function hueFor\(text\) \{[\s\S]*?\n\}/.exec(web)[0] + "; hueFor");

test("the account's subtitle look goes on <html data-sub> from the start's session answer", async () => {
  const t = await tv({ answers: { "/api/auth/session": me({ subtitle_look: "l-box" }) } });
  assert.equal(t.screen(), "home");
  assert.equal(look(t), "l-box", "before: the TV never read the look (it played every account's words alike)");
});

test("a switch to another person takes their look, and one with none gets the player's own", async () => {
  const t = await tv({ who: null, answers: {
    "/api/auth/session": me({ subtitle_look: "s-none" }), "/api/auth/tv/people": PEOPLE,
    "/api/auth/tv/switch": () => me({ username: "ana", csrf_token: "csrf-ana", subtitle_look: null }),
  } });
  assert.equal(t.screen(), "whos");
  assert.equal(look(t), "s-none");
  await t.key("left");
  await t.key("ok");
  assert.equal(t.screen(), "home");
  assert.equal(look(t), "", "ana's words aren't viewer's small ones");
  // OK on the person already signed in (no switch asked) keeps their look and their session's token.
  const u = await tv({ who: { user: "viewer", at: 0 }, answers: { "/api/auth/session": me({ subtitle_look: "l-shadow" }), "/api/auth/tv/people": PEOPLE } });
  await u.key("ok");
  assert.equal(u.screen(), "home");
  assert.equal(u.asked(/\/api\/auth\/tv\/switch/).length, 0);
  assert.equal(look(u), "l-shadow");
});

test("a password sign-in carries the look too (the TV's remembered sign-in at the start)", async () => {
  const kept = new Map([["cs-tv:cred", Buffer.from(JSON.stringify({ u: "viewer", p: "pw" })).toString("base64")]]);
  const localStorage = { getItem: (k) => (kept.has(k) ? kept.get(k) : null), setItem: (k, v) => kept.set(k, String(v)),
    removeItem: (k) => kept.delete(k), key: (i) => [...kept.keys()][i] ?? null, get length() { return kept.size; } };
  const t = await tv({ who: null, globals: { localStorage, atob: (b) => Buffer.from(b, "base64").toString("binary"), btoa: (b) => Buffer.from(b, "binary").toString("base64") }, answers: {
    "/api/auth/session": { authenticated: false, setup_required: false }, "/api/auth/tv/people": { people: [] },
    "/api/auth/login": () => me({ subtitle_look: "m-box", avatar: "0:28" }),
  } });
  assert.equal(t.screen(), "home");
  assert.equal(t.asked(/\/api\/auth\/login/).length, 1);
  assert.equal(look(t), "m-box");
  assert.equal(kept.get("cs-tv:pic:viewer"), "0:28");
});

test("tv.css sizes and backs the player's words by the look, as the web's styles.css does", () => {
  // Medium and the shadow are the player's own (no rule); the rest change only .subs.
  assert.match(css, /\[data-sub\^=s\] \.subs \{ font-size: 40px; \}/, "small: 0.8 of the 50 px words");
  assert.match(css, /\[data-sub\^=l\] \.subs \{ font-size: 65px; \}/, "large: 1.3 of them");
  assert.match(css, /\[data-sub\$=none\] \.subs \{ text-shadow: 0 0 1px #000, 0 0 2px #000; \}/, "none: a crisp edge only");
  const box = /\[data-sub\$=box\] \.subs \{([^}]*)\}/.exec(css);
  assert.ok(box, "box: a box behind the words");
  assert.match(box[1], /background: rgba\(0, 0, 0, \.75\)/);
  assert.match(box[1], /text-shadow: none/);
  assert.match(box[1], /width: fit-content/, "as wide as the words, not the 1,440 px band");
});

test("Who's watching shows each person's picture: the one this TV last saw them pick, else the web's from their name", async () => {
  const t = await tv({ who: null, answers: { "/api/auth/session": me({ avatar: "1:130" }), "/api/auth/tv/people": PEOPLE } });
  assert.equal(t.screen(), "whos");
  const [ana, viewer, add] = tiles(t);
  assert.deepEqual(pic(viewer), tile(1, 130), "before: a letter (\"V\")");
  assert.equal(viewer.querySelector(".avatar").textContent, "");
  assert.deepEqual(pic(ana), tile("ana".length % 4, webHue("ana")), "never seen on this TV: the web's picture from the name");
  assert.ok(add.querySelector(".avatar").querySelector("use").attrs["xlink:href"] === "#i-plus", "Add a person keeps its plus");
  // What was kept is only what each person's own session said; the next start (nobody signed in yet) still has it.
  assert.deepEqual([...t.storage.keys()].filter((k) => /pic/.test(k)), ["cs-tv:pic:viewer"]);
  assert.equal(t.storage.get("cs-tv:pic:viewer"), "1:130");
});

test("a person's new pick shows once their own session says it (a switch), and stays for the next ask", async () => {
  const t = await tv({ who: null, answers: {
    "/api/auth/session": me(), "/api/auth/tv/people": PEOPLE,
    "/api/auth/tv/switch": () => me({ username: "ana", csrf_token: "csrf-ana", avatar: "3:320" }),
  } });
  await t.key("left");
  await t.key("ok");
  assert.equal(t.screen(), "home");
  t.H.show("settings", {});
  await t.flush();
  const row = t.H.screens.settings.el.querySelectorAll(".setting")[0];
  assert.equal(row.textContent, "Signed in as Ana");
  assert.deepEqual(pic(row.querySelector(".pic")), tile(3, 320), "Settings' person row wears the picture");
  const u = await tv({ who: null, answers: { "/api/auth/session": me(), "/api/auth/tv/people": PEOPLE } });
  u.storage.set("cs-tv:pic:ana", t.storage.get("cs-tv:pic:ana"));
  u.H.screens.whos.resume();
  await u.flush();
  assert.deepEqual(pic(tiles(u)[0]), tile(3, 320), "ana's pick, as this TV last saw it");
});

test("Sign out takes the person's kept picture off this TV with them, and nobody else's", async () => {
  const t = await tv({ answers: { "/api/auth/session": me({ avatar: "2:215", subtitle_look: "l-box" }), "/api/auth/tv/people": PEOPLE } });
  t.storage.set("cs-tv:pic:ana", "0:0");
  assert.equal(t.storage.get("cs-tv:pic:viewer"), "2:215");
  t.H.show("settings");
  await t.flush();
  t.H.nav.current = t.H.screens.settings.el.querySelector(".me");
  await t.key("ok"); // #338: the picture's panel carries Sign out
  t.H.nav.current = t.document.body.querySelector(".me-menu").querySelectorAll(".menu-item").find((el) => /Sign out/.test(el.textContent));
  await t.key("ok");
  assert.equal(t.storage.get("cs-tv:pic:viewer"), undefined);
  assert.equal(t.storage.get("cs-tv:pic:ana"), "0:0");
  assert.equal(look(t), "", "the desk's review: the next person never starts with the last one's look");
});

test("the desk's review: a person no longer on this TV's list leaves no picture behind for a name made again", async () => {
  const t = await tv({ who: null, answers: { "/api/auth/session": me(), "/api/auth/tv/people": PEOPLE } });
  t.storage.set("cs-tv:pic:gone", "3:10");
  t.storage.set("cs-tv:pic:ana", "0:0");
  t.H.screens.whos.resume();
  await t.flush();
  assert.equal(t.storage.get("cs-tv:pic:gone"), undefined, "before: kept until the site's data was cleared");
  assert.equal(t.storage.get("cs-tv:pic:ana"), "0:0");
  const u = await tv({ who: null, answers: { "/api/auth/session": me(), "/api/auth/tv/people": () => { throw Object.assign(new Error("down"), { status: 502 }); } } });
  u.storage.set("cs-tv:pic:ana", "0:0");
  u.H.screens.whos.resume();
  await u.flush();
  assert.equal(u.storage.get("cs-tv:pic:ana"), "0:0", "guard: an unanswered list forgets nothing");
});

test("guard: the TV asks the NAS for nobody's picture; the list's people carry none and none is read from it", async () => {
  const t = await tv({ who: null, answers: { "/api/auth/session": me(), "/api/auth/tv/people": { people: [
    { id: 4, name: "ana", current: false, avatar: "2:50" }, { id: 7, name: "viewer", current: true }] } } });
  assert.deepEqual(pic(tiles(t)[0]), tile("ana".length % 4, webHue("ana")), "a field the NAS doesn't send is never trusted");
  assert.equal(t.asked(/avatar/).length, 0);
  assert.deepEqual(CS.faceOf("ana", "2:50"), [2, 50]);
  assert.deepEqual(CS.faceOf("ana", "9:50"), [3, webHue("ana")], "not one of the 32: the name's");
  assert.deepEqual(CS.faceOf("ana", undefined), [3, webHue("ana")]);
  assert.deepEqual(CS.faceOf("sbx-member", null), ["sbx-member".length % 4, webHue("sbx-member")]);
});

// ----- "Showing results for …"

const MATRIX = { id: "tt0133093", title: "The Matrix", kind: "movie", year: "1999" };
const labels = (t) => t.H.screens.search.results.querySelectorAll(".section-label").map((el) => el.textContent);
async function search(t, q) {
  t.H.show("search");
  t.H.screens.search.set(q);
  await t.advance(400);
}

test("search says \"Showing results for …\" once, above the groups, when the catalog answered a respelled name", async () => {
  const t = await tv({ answers: { "/api/entertainment/catalog": (req) => (/kind=movie/.test(req.query)
    ? { items: [MATRIX], corrected: "the matrix" } : { items: [], corrected: null }) } });
  await search(t, "teh matrx");
  assert.deepEqual(labels(t), ["Showing results for “the matrix”", "Not downloaded yet: Get & play on its page"],
    "before: the cards with no word on why they don't match what was typed");
  assert.ok(t.H.screens.search.results.querySelector(".fixed"));
});

test("guard: no line when the catalog searched what was typed, or found nothing even respelled", async () => {
  const t = await tv({ answers: { "/api/entertainment/catalog": (req) => (/kind=movie/.test(req.query) ? { items: [MATRIX] } : { items: [] }) } });
  await search(t, "matrix");
  assert.deepEqual(labels(t), ["Not downloaded yet: Get & play on its page"]);
  const u = await tv({ answers: { "/api/entertainment/catalog": { items: [], corrected: "zzz" } } });
  await search(u, "zzzx");
  assert.deepEqual(labels(u), ["No matches. Try fewer letters."]);
});

// ----- Home's spill

test("Home's top wears the web's round-10 spill as two still gradients: no blur, no animation, no transition", () => {
  const rule = /\.hero-shade:after \{([^}]*)\}/.exec(css);
  assert.ok(rule, "before: Home had none of round 10's look");
  assert.match(rule[1], /radial-gradient\(70% 60% at 20% 0, rgba\(56, 189, 248, \.16\)/, "the web's sky, at its strength");
  assert.match(rule[1], /radial-gradient\(50% 50% at 85% 8%, rgba\(94, 234, 212, \.11\)/, "and its aqua");
  assert.doesNotMatch(rule[1], /filter|blur|animation|transition|will-change/);
});
