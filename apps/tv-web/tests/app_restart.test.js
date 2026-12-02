// Day-4 review: app.js restartStopped starts one new session per load, however many stopped 404s arrive (hls.js
// reports the playlist's and each fragment's). app.js runs only on a TV page, so its function is cut out and run alone.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "..", "www", "js", "app.js"), "utf8");
const from = source.indexOf("    function restartStopped(at) {");
const to = source.indexOf("\n    }\n", from) + 6;

test("restartStopped: one new load per stopped load, and again for the next one", () => {
  assert.ok(from > 0 && to > from, "app.js has restartStopped");
  const loads = [];
  const ctx = vm.createContext({ s: { seq: 3, session: "abc" }, loads });
  vm.runInContext(source.slice(from, to) + "\nfunction load(at) { loads.push(at); s.seq += 1; }", ctx);
  ctx.restartStopped(40);
  ctx.s.seq = 3; // the same load's next 404 (its handler checked seq before load() moved it on)
  ctx.restartStopped(41);
  assert.deepEqual(loads, [40]);
  ctx.s.seq = 4; // the new load stopped too: it restarts once more, once
  ctx.restartStopped(50);
  ctx.s.seq = 4;
  ctx.restartStopped(51);
  assert.deepEqual(loads, [40, 50]);
});
