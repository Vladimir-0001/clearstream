"use strict";
// Day 23 (clearstream-nas/docs/FRONTEND-PERFORMANCE.md "Day 23: lean — comments stripped when served"): the server
// sends JS without comments and indentation (app/strip.py). Proof that this changes nothing a browser runs: acorn's
// token stream of each served file, every token and whether a line break comes before it (for ASI), equals the
// original's. Runs here because CI installs acorn for this folder; the stripper is stdlib Python, run with python3.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { execFileSync } = require("node:child_process");
const acorn = require("acorn");

const NAS = path.join(__dirname, "..", "..", "..");
// sw.js is filled in as app/assets.py ShellWorker does before it is stripped (its placeholders are comments).
const FILES = [
  ["app/static/app.js", "module"], ["app/static/boot.js", "script"], ["app/static/sw.js", "script"],
  ["apps/tv-web/www/js/core.js", "script"], ["apps/tv-web/www/js/app.js", "script"],
];
const PY = String.raw`
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("strip", sys.argv[1])
strip = importlib.util.module_from_spec(spec); spec.loader.exec_module(strip)
out = {}
for name in sys.argv[2:]:
    text = open(name, encoding="utf-8").read()
    if name.endswith("sw.js"):
        text = (text.replace('"__BUILD__"', '"b"').replace("[/*__PRECACHE__*/]", '["/", "/static/app.js?v=1"]')
                .replace("[/*__ASSETS__*/]", '["/static/boot.js?v=2"]'))
    body, unsure = strip.strip(text.encode(), name)
    out[name] = {"original": text, "served": body.decode(), "unsure": unsure}
json.dump(out, sys.stdout)
`;

// JS line terminators (acorn counts one inside a comment too).
const LINE_BREAK = new RegExp("[\\n\\r" + String.fromCharCode(0x2028, 0x2029) + "]");

function tokens(src, sourceType) {
  const out = [];
  let end = 0;
  acorn.parse(src, {
    ecmaVersion: "latest", sourceType, allowHashBang: true,
    onToken: (t) => {
      const before = src.slice(end, t.start);
      out.push([t.type.label, src.slice(t.start, t.end), out.length > 0 && LINE_BREAK.test(before)]);
      end = t.end;
    },
  });
  return out;
}

const served = JSON.parse(execFileSync("python3", ["-I", "-c", PY, path.join(NAS, "app/strip.py"),
  ...FILES.map(([f]) => path.join(NAS, f))], { encoding: "utf8", maxBuffer: 64 << 20 }));

for (const [rel, sourceType] of FILES) {
  test(`${rel} served stripped has the same tokens and line breaks as the source`, () => {
    const file = served[path.join(NAS, rel)];
    assert.equal(file.unsure, null, `the stripper fell back: ${file.unsure}`);
    assert.ok(file.served.length < file.original.length * 0.9, "comments and indentation came out");
    const a = tokens(file.original, sourceType);
    const b = tokens(file.served, sourceType);
    assert.equal(b.length, a.length);
    let joined = 0;
    for (let i = 0; i < a.length; i++) {
      // Day 29 (FRONTEND-PERFORMANCE.md "Day 29: lean"): only a closing bracket may lose the line break before it.
      // No ASI hangs on that break: "}" ends a statement either way, and a ";" before ")" or "]" never parses.
      const lost = a[i][2] && !b[i][2] && ["}", ")", "]"].includes(a[i][1]);
      if (lost) joined++;
      if (a[i][0] !== b[i][0] || a[i][1] !== b[i][1] || (a[i][2] !== b[i][2] && !lost)) {
        assert.fail(`token ${i} differs: ${JSON.stringify(a[i])} -> ${JSON.stringify(b[i])}`);
      }
    }
    if (rel.endsWith(".js") && !rel.endsWith("boot.js")) assert.ok(joined > 0, "a line of closing brackets joined the one above");
  });
}

// Day 27 (FRONTEND-PERFORMANCE.md "Day 27: lean"): a space between two tokens goes when they can't run together
// (strip.py _apart). Every pair of these tokens, with one space between them, in three places in a line, tokenizes
// the same once stripped as before. A pair acorn can't tokenize, or the stripper isn't sure of, proves nothing and is
// left out; the count of the rest is checked so the proof can't quietly shrink.
const PAIR_TOKENS = [
  "a", "in", "of", "return", "typeof", "instanceof", "yield", "await", "async", "static", "else",
  "1", "1.", ".5", "0x1f", "1e3", "1n", '"s"', "'s'", "`t`", "`t${a}t`", "/re/g", "/re/", "#p",
  "+", "++", "-", "--", "!", "~", "*", "**", "/", "%", "<", "<=", "<<", ">", ">=", ">>", ">>>", "=", "==", "===",
  "!=", "=>", "?", "?.", "??", ".", "...", ":", ";", ",", "&", "&&", "|", "||", "^", "()", "[]", "{}", "(a)",
];
const PAIR_PLACES = [(p) => p, (p) => `x = ${p};`, (p) => `f(${p})`];

function tokenStream(src) {
  const out = [];
  for (const t of acorn.tokenizer(src, { ecmaVersion: "latest", sourceType: "module" })) {
    out.push(`${t.type.label}:${src.slice(t.start, t.end)}`);
  }
  return out.join(" ");
}

test("a stripped space never joins two tokens (every pair of tokens)", () => {
  const sources = [], joined = new Set();
  for (const left of PAIR_TOKENS) for (const right of PAIR_TOKENS) {
    joined.add(left + right);
    for (const place of PAIR_PLACES) sources.push(place(`${left} ${right}`));
  }
  const PAIRS_PY = String.raw`
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("strip", sys.argv[1])
strip = importlib.util.module_from_spec(spec); spec.loader.exec_module(strip)
out = []
for text in json.load(sys.stdin):
    try:
        out.append(strip.strip_js(text))
    except strip.Unsure:
        out.append(None)
json.dump(out, sys.stdout)
`;
  const stripped = JSON.parse(execFileSync("python3", ["-I", "-c", PAIRS_PY, path.join(NAS, "app/strip.py")],
    { input: JSON.stringify(sources), encoding: "utf8", maxBuffer: 64 << 20 }));
  let checked = 0, tightened = 0;
  const wrong = [];
  sources.forEach((src, i) => {
    let before;
    try { before = tokenStream(src); } catch { return; }
    if (stripped[i] === null) return;
    checked++;
    if (joined.has(stripped[i])) tightened++;  // the bare pair lost its space
    let after;
    try { after = tokenStream(stripped[i]); } catch (e) { after = `throws ${e.message}`; }
    if (after !== before) wrong.push(`${JSON.stringify(src)} -> ${JSON.stringify(stripped[i])}`);
  });
  assert.deepEqual(wrong.slice(0, 20), []);
  assert.ok(checked > 11000, `only ${checked} pairs were checked`);  // 11,577 on day 27
  assert.ok(tightened > 1800, `only ${tightened} of ${checked} lost a space`);  // 1,937 bare pairs on day 27
});

test("the TV's served scripts still parse as ES2016 (old Chromium)", () => {
  for (const rel of ["apps/tv-web/www/js/core.js", "apps/tv-web/www/js/app.js"]) {
    assert.doesNotThrow(() => acorn.parse(served[path.join(NAS, rel)].served, { ecmaVersion: 2016, sourceType: "script" }));
  }
});
