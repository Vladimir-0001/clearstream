// A calmer Search, TV team December 26 (clearstream-nas/docs/TV-FINDING-AND-PLAYER.md, "A calmer Search keyboard" and
// "Easier on your phone"). The Search keyboard has letters, 123, Space, delete, Clear and Results, and nothing a title
// search never needs (ABC, @, ".", "_", "-"); the sign-in keyboard keeps everything. One quiet line, "Easier on your
// phone", sits under the box for a person who used Static on a phone in the last 30 days, while nothing is typed and
// the TV has no real keyboard. Rendered through the whole app (tv_harness) and driven with remote keys.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const START_S = 1_700_000_000; // tv_harness's clock, in seconds
const DAY = 86400;
const phone = (ago = 2 * DAY, client = "Safari on iPhone", kind = "browser") =>
  ({ id: 7, kind, client, created_at: START_S - 40 * DAY, last_seen_at: START_S - ago, expires_at: START_S + 60 * DAY, current: false });
const thisTv = { id: 1, kind: "device", client: "Static on webOS TV", created_at: START_S - DAY, last_seen_at: START_S, expires_at: START_S + DAY, current: true };

async function search(devices, extra = {}) {
  const t = await tv({
    library: [film(1, "Spider-Man"), film(2, "Mr. Robot"), film(3, "Amélie"), film(4, "Ocean's 11")],
    answers: { "/api/auth/devices": devices, "/api/entertainment/catalog": { items: [] } },
    ...extra,
  });
  t.H.show("search");
  await t.advance(400);
  return t;
}
const s = (t) => t.H.screens.search;
const labels = (osk) => Array.from(osk.querySelectorAll(".key")).map((k) => k.textContent);
const hint = (t) => {
  const el = s(t).el.querySelector(".search-hint");
  return el && el.classList.contains("on") ? el.textContent : "";
};
const names = (t) => Array.from(s(t).results.querySelectorAll(".card")).map((el) => el._entry && el._entry.name);

test("Search's keyboard: letters, 123, Space, delete, Clear, Results; no ABC, @, '.', '_' or '-'", async () => {
  const t = await search([thisTv]);
  const keys = labels(s(t).osk);
  assert.deepEqual(keys.slice(0, 26), "abcdefghijklmnopqrstuvwxyz".split(""), "the 26 letters, in order");
  assert.deepEqual(keys.slice(26), ["123", "Space", "", "Clear", "Results"], "then 123, Space, delete, Clear, Results");
  for (const gone of ["ABC", "@", ".", "_", "-", "123 #+="]) assert.ok(!keys.includes(gone), `no ${gone} key`);
  // 123: the digits, and back to the letters.
  const toggle = Array.from(s(t).osk.querySelectorAll(".key")).find((k) => k.textContent === "123");
  t.H.nav.current = toggle;
  await t.key("ok");
  const digits = labels(s(t).osk);
  assert.deepEqual(digits.slice(0, 10), "1234567890".split(""), "the 123 page: digits only");
  assert.deepEqual(digits.slice(10), ["abc", "Space", "", "Clear", "Results"]);
  assert.equal(t.H.nav.current.textContent, "abc", "the remote stays on the toggle");
  await t.key("ok");
  assert.equal(labels(s(t).osk)[0], "a", "back on the letters");
});

test("typing with the remote finds a title with marks and punctuation, no symbol key needed", async () => {
  const t = await search([thisTv]);
  // Down from "a" is "h"... press letters by aiming at them (the remote's path is the d-pad; the keys are what count).
  const press = async (c) => {
    t.H.nav.current = Array.from(s(t).osk.querySelectorAll(".key")).find((k) => k.textContent === c);
    await t.key("ok");
  };
  for (const c of "spiderman") await press(c);
  await t.advance(400);
  assert.equal(s(t).query, "spiderman");
  assert.deepEqual(names(t), ["Spider-Man"], "\"spiderman\" finds Spider-Man");
  t.H.nav.current = Array.from(s(t).osk.querySelectorAll(".key")).find((k) => k.textContent === "Clear");
  await t.key("ok");
  for (const c of "amelie") await press(c);
  await t.advance(400);
  assert.deepEqual(names(t), ["Amélie"], "\"amelie\" finds Amélie");
  t.H.nav.current = Array.from(s(t).osk.querySelectorAll(".key")).find((k) => k.textContent === "Clear");
  await t.key("ok");
  for (const c of "oceans") await press(c);
  await t.advance(400);
  assert.deepEqual(names(t), ["Ocean's 11"]);
});

test("no title becomes unfindable: every name searches as letters, digits and spaces, and finds itself first", () => {
  const tricky = ["Spider-Man: No Way Home", "Mr. Robot", "Ocean's 11", "Amélie", "Law & Order: SVU", "WALL·E", "M*A*S*H",
    "9-1-1", "Se7en", "Æon Flux", "Søren", "Crouching Tiger, Hidden Dragon", "The Lord of the Rings: The Two Towers",
    "Mission: Impossible – Dead Reckoning", "#Alive", "Don't Look Up", "(500) Days of Summer", "E.T. the Extra-Terrestrial",
    "Pokémon: Detective Pikachu", "Ça", "Sandbox Test Film", "Big Buck Bunny", "Sintel", "Tears of Steel"];
  for (const name of tricky) {
    const typed = CS.nameWords(name);
    assert.match(typed, /^[a-z0-9 ]+$/, `${name}: typed as "${typed}" on the calmer keyboard`);
    assert.equal(CS.nameRank(name, typed), 0, `${name}: finds itself first`);
    assert.equal(CS.nameRank(name, typed.split(" ")[0]), 0, `${name}: its first word is enough`);
  }
  // Every character the search compares is one of the keyboard's: nameWords can't give anything else.
  for (let c = 0; c < 0x3000; c += 1) {
    const w = CS.nameWords("x" + String.fromCharCode(c) + "y");
    assert.match(w, /^[a-z0-9 ]*$/, `U+${c.toString(16)}`);
  }
});

test("a phone used in the last 30 days: \"Easier on your phone\" under the box, gone at the first letter", async () => {
  const t = await search([thisTv, phone()]);
  assert.equal(hint(t), "Easier on your phone");
  const left = s(t).el.querySelector(".search-left");
  const order = Array.from(left.children).map((el) => el.className.split(" ")[0]);
  assert.deepEqual(order, ["search-box", "search-hint", "osk"], "right under the box, above the keyboard");
  await t.key("ok"); // "a", the key the remote starts on
  assert.equal(s(t).query, "a");
  assert.equal(hint(t), "", "gone as soon as they type");
  t.H.nav.current = Array.from(s(t).osk.querySelectorAll(".key")).find((k) => k.textContent === "Clear");
  await t.key("ok");
  await t.advance(400);
  assert.equal(s(t).query, "");
  assert.equal(hint(t), "", "and stays gone for this search");
  assert.equal(t.asked(/\/api\/auth\/devices/).length, 1, "one ask");
});

test("the Android app and an Android phone browser count; old phones, TVs and computers don't", async () => {
  for (const [devices, want, why] of [
    [[thisTv, phone(2 * DAY, "Browser on Android", "app")], "Easier on your phone", "the Android app"],
    [[thisTv, phone(29 * DAY, "Chrome on Android")], "Easier on your phone", "a phone 29 days ago"],
    [[thisTv, phone(31 * DAY)], "", "a phone 31 days ago"],
    [[thisTv], "", "only this TV"],
    [[thisTv, phone(DAY, "Browser on Android TV", "app"), phone(DAY, "Chrome on Windows")], "", "an Android TV and a computer"],
    [[thisTv, phone(DAY, "Static on webOS TV", "device")], "", "another code-linked TV"],
    [{ __reply: true, status: 500, body: { detail: "busy" } }, "", "the ask failed"],
  ]) {
    const t = await search(devices);
    assert.equal(hint(t), want, why);
    assert.equal(t.screen(), "search", `${why}: Search stays`);
  }
});

test("a TV with a real keyboard: once a letter is typed on it, the line never shows on this TV", async () => {
  const t = await search([thisTv, phone()]);
  assert.equal(hint(t), "Easier on your phone");
  await t.key(83, { key: "s" }); // a USB or Bluetooth keyboard's S
  assert.equal(s(t).query, "s");
  assert.equal(hint(t), "");
  assert.equal(t.storage.get("cs-tv:keyboard"), "1");
  t.H.show("home");
  await t.advance(100);
  t.H.show("search");
  await t.advance(400);
  assert.equal(hint(t), "", "the next Search on this TV doesn't point at the phone");
});

test("the remote's number keys aren't a keyboard", async () => {
  const t = await search([thisTv, phone()]);
  await t.key(53); // the remote's 5
  assert.equal(s(t).query, "5");
  assert.equal(t.storage.get("cs-tv:keyboard"), undefined);
});

test("the sign-in keyboard keeps everything: ABC, 123 #+=, @, '.', '_' and '-'", async () => {
  const t = await tv({ username: null, who: null });
  t.H.show("signin");
  await t.advance(100);
  const osk = t.H.screens.signin.osk;
  assert.ok(osk, "the sign-in screen has its keyboard");
  const keys = labels(osk);
  for (const kept of ["ABC", "123 #+=", "@", ".", "_", "-", "Space", "Clear"]) assert.ok(keys.includes(kept), `keeps ${kept}`);
});
