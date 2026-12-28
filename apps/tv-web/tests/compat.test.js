"use strict";
// Old TVs run old Chromium: webOS 4.x = Chromium 53, Tizen 4 = Chromium 56. No build step, so the
// shipped files must already be that old: ES2016 syntax (no async/await, object spread, optional
// chaining) and no newer DOM/JS/CSS features unless guarded. hls.js is checked too (it ships ES5).
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const acorn = require("acorn");

const ROOT = path.join(__dirname, "..");
// Bug 234: the picture word (app/static/quality-rating.js) is shared with the web app too.
// Day 34: the idle screen's engine is the web app's own file (app/static/idle.js), loaded by this app once Home has sat idle.
const SCRIPTS = ["www/js/core.js", "www/js/app.js", "www/vendor/hls.light.min.js", "launcher/launcher.js", "../../app/static/idle.js", "../../app/static/intro.js", "../../app/static/screens-listen.js", "../../app/static/quality-rating.js"];

for (const rel of SCRIPTS) {
  test(`${rel} parses as ES2016 (Chromium 53)`, () => {
    const src = fs.readFileSync(path.join(ROOT, rel), "utf8");
    assert.doesNotThrow(() => acorn.parse(src, { ecmaVersion: 2016, sourceType: "script" }));
  });
}

// APIs newer than Chromium 53 (version in brackets). Guarded uses must sit behind a feature check.
const FORBIDDEN = [
  [/\bObject\.(values|entries)\(/, "Object.values/entries [54]"],
  [/\.padStart\(|\.padEnd\(/, "padStart/padEnd [57]"],
  [/\.finally\(/, "Promise#finally [63]"],
  [/\.flat\(|\.flatMap\(/, "Array#flat [69]"],
  [/\.replaceAll\(/, "replaceAll [85]"],
  [/\.replaceChildren\(|\.append\(|\.prepend\(/, "ParentNode.append/prepend/replaceChildren [54/86]"],
  [/\bnew AbortController\b/, "AbortController [66]"],
  [/\bglobalThis\b/, "globalThis [71]"],
  [/\bstructuredClone\b|\bqueueMicrotask\b/, "structuredClone/queueMicrotask [71+]"],
  [/Promise\.allSettled|Promise\.any/, "Promise.allSettled/any [76/85]"],
  [/\.at\(-?\d/, "Array#at [92]"],
  [/preventScroll/, "focus({preventScroll}) [64]"],
];
for (const rel of ["www/js/core.js", "www/js/app.js", "launcher/launcher.js", "../../app/static/idle.js", "../../app/static/intro.js", "../../app/static/screens-listen.js", "../../app/static/quality-rating.js"]) {
  test(`${rel} uses no APIs newer than Chromium 53`, () => {
    const src = fs.readFileSync(path.join(ROOT, rel), "utf8");
    for (const [re, label] of FORBIDDEN) assert.ok(!re.test(src), `${rel}: ${label}`);
  });
}

const CSS_FORBIDDEN = [
  [/display:\s*grid/, "CSS grid [57]"],
  [/[^-]gap:\s*\d/, "flex gap [84]"],
  [/clamp\(|\bmin\(|\bmax\(/, "clamp/min/max [79]"],
  [/:focus-visible/, ":focus-visible [86]"],
  [/\binset:/, "inset [87]"],
  [/aspect-ratio/, "aspect-ratio [88]"],
  [/position:\s*sticky/, "sticky [56]"],
  [/backdrop-filter/, "backdrop-filter [76]"],
];
for (const rel of ["www/css/tv.css", "launcher/launcher.css", "../../app/static/idle.css"]) {
  test(`${rel} avoids CSS newer than Chromium 53`, () => {
    const src = fs.readFileSync(path.join(ROOT, rel), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
    for (const [re, label] of CSS_FORBIDDEN) assert.ok(!re.test(src), `${rel}: ${label}`);
  });
}

test("no inline scripts or style attributes (the server's CSP allows 'self' only)", () => {
  for (const rel of ["www/index.html", "launcher/index.html"]) {
    const html = fs.readFileSync(path.join(ROOT, rel), "utf8");
    assert.ok(!/<script(?![^>]*\bsrc=)[^>]*>/.test(html), `${rel}: inline <script>`);
    assert.ok(!/\sstyle="/.test(html), `${rel}: style attribute`);
    assert.ok(!/\son[a-z]+="/.test(html), `${rel}: inline event handler`);
  }
  const app = fs.readFileSync(path.join(ROOT, "www/js/app.js"), "utf8");
  assert.ok(!/setAttribute\(\s*["']style/.test(app), "app.js sets a style attribute");
});

test("packaging metadata is consistent", () => {
  const info = JSON.parse(fs.readFileSync(path.join(ROOT, "launcher/appinfo.json"), "utf8"));
  const pkg = JSON.parse(fs.readFileSync(path.join(ROOT, "package.json"), "utf8"));
  assert.equal(info.version, pkg.version);
  assert.equal(info.disableBackHistoryAPI, true, "webOS must deliver Back as key 461");
  const xml = fs.readFileSync(path.join(ROOT, "launcher/config.xml"), "utf8");
  assert.match(xml, new RegExp(`version="${pkg.version.replace(/\./g, "\\.")}"`));
  assert.match(xml, /<tizen:allow-navigation>\*<\/tizen:allow-navigation>/);
  assert.match(xml, /http:\/\/tizen\.org\/privilege\/tv\.inputdevice/);
});

test("screen names are not also styling classes (a screen carries its name as a class)", () => {
  const app = fs.readFileSync(path.join(ROOT, "www/js/app.js"), "utf8");
  const css = fs.readFileSync(path.join(ROOT, "www/css/tv.css"), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  const names = Array.from(app.matchAll(/screen\("([a-z]+)"/g), (m) => m[1]);
  assert.ok(names.length >= 7, names.join());
  for (const name of names) {
    if (name === "player") continue; // styles the player screen itself on purpose
    const bare = new RegExp(`(^|[\\s,}>])\\.${name}(?![\\w-])`, "m");
    assert.ok(!bare.test(css), `tv.css styles .${name}, which is also a screen`);
  }
});
