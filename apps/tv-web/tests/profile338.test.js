// #338: Settings left the top row so it stays uncrowded; the
// person's round picture sits at its right end by the clock, and OK on it opens a small panel: Settings, Switch person,
// Sign out (apps/tv-web/README.md "#338: Settings behind the picture").
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { tv, film } = require("./tv_harness.js");

const row = (t, name) => t.H.screens[name || "home"].el.querySelector(".topbar");
const me = (t, name) => row(t, name).querySelector(".me");
const panel = (t) => t.document.body.querySelector(".me-menu");
const items = (t) => (panel(t) ? panel(t).querySelectorAll(".menu-item").map((el) => el.getAttribute("data-item")) : []);

test("#338: the row has no Settings tab; the picture is last, after the clock, with the name only on focus", async () => {
  const t = await tv();
  const kids = row(t).children;
  assert.deepEqual(kids.filter((el) => el.classList.contains("tab")).map((el) => el.getAttribute("data-tab")),
    ["home", "search", "films", "series", "channels", "mylist"]);
  assert.equal(kids[kids.length - 1], me(t), "the picture ends the row");
  assert.ok(kids[kids.length - 2].classList.contains("clock"), "by the clock");
  assert.ok(me(t).querySelector(".avatar"), "the person's picture");
  assert.equal(me(t).querySelector(".me-name").textContent, "Viewer");
  assert.equal(me(t).getAttribute("aria-label"), "Viewer");
  const css = fs.readFileSync(path.join(__dirname, "..", "www", "css", "tv.css"), "utf8");
  assert.match(css, /\.me-name \{[^}]*opacity: 0;/, "no word next to the picture at rest");
  assert.match(css, /\.me\.f\.is-focus \.me-name \{ opacity: 1; \}/, "the name while it has the focus");
});

test("#338: words on every tab, the icon only on the page you are on; the clock reads as status", async () => {
  const t = await tv();
  const css = fs.readFileSync(path.join(__dirname, "..", "www", "css", "tv.css"), "utf8");
  assert.match(css, /\.tab:not\(\.current\) \.ico \{ display: none; \}/, "no icon on the other tabs");
  assert.doesNotMatch(css, /\.tab[^{}]*is-focus[^{}]*\.ico \{[^}]*display/, "focus never brings an icon back (nothing moves sideways)");
  assert.match(css, /\.clock \{[^}]*opacity: \.6;/, "a dimmer clock");
  const tabs = row(t).querySelectorAll(".tab");
  assert.deepEqual(tabs.filter((el) => el.classList.contains("current")).map((el) => el.getAttribute("data-tab")), ["home"]);
  assert.ok(tabs.every((el) => el.textContent.trim()), "each tab keeps its word");
});

test("#338: Home's first focus is where it was (the first card), never the picture", async () => {
  const t = await tv({ library: [film(11, "Sample")] });
  await t.flush();
  assert.equal(t.screen(), "home");
  assert.ok(t.H.nav.current && t.H.nav.current.classList.contains("card"), "a card has the first focus");
  assert.notEqual(t.H.nav.current, me(t));
});

test("#338: OK opens Settings, Switch person, Sign out with Settings focused; Back closes it onto the picture", async () => {
  const t = await tv();
  t.H.nav.current = me(t);
  await t.key("ok");
  assert.deepEqual(items(t), ["settings", "switch", "signout"], "Sign out last");
  assert.equal(t.H.nav.current.getAttribute("data-item"), "settings", "a held OK can't land on Sign out");
  await t.key("back");
  assert.equal(panel(t), null, "closed");
  assert.equal(t.H.nav.current, me(t), "the focus is on the picture again");
  assert.equal(t.screen(), "home");
  assert.equal(t.asked(/auth\/logout/).length, 0);
});

test("#338: Settings in the panel opens Settings, with the focus on the picture it came from", async () => {
  const t = await tv();
  t.H.nav.current = me(t);
  await t.key("ok");
  await t.key("ok");
  assert.equal(panel(t), null);
  assert.equal(t.screen(), "settings");
  assert.equal(t.H.nav.current, me(t, "settings"));
  assert.ok(me(t, "settings").classList.contains("current"), "Settings' own row marks the picture as where you are");
  assert.equal(t.H.screens.settings.el.querySelectorAll(".setting").filter((el) => /Sign out|Switch person/.test(el.textContent)).length, 0,
    "the panel's lines are not in Settings twice");
  assert.ok(t.H.screens.settings.el.querySelectorAll(".setting").some((el) => /Signed in as/.test(el.textContent)), "who it is stays");
});

test("#338: nobody chosen yet: a plain person mark named Settings, and the panel has no Sign out", async () => {
  const t = await tv();
  t.H.setUser("");
  t.H.show("search", {});
  await t.flush();
  const el = me(t, "search");
  assert.ok(el.querySelector(".pic.none"), "no one's picture");
  assert.equal(el.getAttribute("aria-label"), "Settings");
  t.H.nav.current = el;
  await t.key("ok");
  assert.deepEqual(items(t), ["settings", "switch"]);
});

test("#338: a sign-out draws Home's picture again: nothing of the last person stays in the row", async () => {
  const t = await tv({ answers: { "/api/auth/tv/people": { people: [{ id: 4, name: "ana", current: false }, { id: 7, name: "viewer", current: true }] } } });
  const before = me(t);
  assert.equal(before.querySelector(".me-name").textContent, "Viewer");
  t.H.nav.current = before;
  await t.key("ok");
  t.H.nav.current = panel(t).querySelectorAll(".menu-item").find((x) => x.getAttribute("data-item") === "signout");
  await t.key("ok");
  assert.equal(t.screen(), "whos");
  assert.notEqual(me(t), before, "drawn again");
  assert.equal(me(t).getAttribute("aria-label"), "Settings");
});
