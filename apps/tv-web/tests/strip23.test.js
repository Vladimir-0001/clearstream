"use strict";
// Day 23 (clearstream-nas/docs/FRONTEND-PERFORMANCE.md "Day 23: lean — comments stripped when served"): the server
// sends JS without comments and indentation (app/strip.py). Proof that this changes nothing a browser runs: acorn's
// token stream of each served file, every token, its value (a template's cooked text, a regex's body and flags)
// and whether a line break comes before it (for ASI), equals the original's, except the line breaks day 29 joins (below)
// and, in the web app.js only, those day 47 joins after a ";". Runs here because CI installs acorn for this
// folder; the stripper is stdlib Python, run with python3.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { execFileSync } = require("node:child_process");
const acorn = require("acorn");

const NAS = path.join(__dirname, "..", "..", "..");
// The web app's files come from the server's own list (app/assets.py STATIC_NAMES, read with Python's ast so no
// venv is needed): every JS file it strips is checked, so a new module can't be missed (review of #637, P1-b: 11 of
// them were). boot.js is a classic script; the others are ES modules (app.js and what it imports). sw.js is filled
// in as app/assets.py ShellWorker does before it is stripped (its placeholders are comments).
const NAMES_PY = String.raw`
import ast, importlib.util, json, sys
spec = importlib.util.spec_from_file_location("strip", sys.argv[1])
strip = importlib.util.module_from_spec(spec); spec.loader.exec_module(strip)
for node in ast.parse(open(sys.argv[2], encoding="utf-8").read()).body:
    if isinstance(node, ast.Assign) and [getattr(t, "id", "") for t in node.targets] == ["STATIC_NAMES"]:
        names = ast.literal_eval(node.value)
json.dump([n for n in names if n.endswith(".js") and strip.strippable(n)], sys.stdout)
`;
const STATIC = JSON.parse(execFileSync("python3", ["-I", "-c", NAMES_PY, path.join(NAS, "app/strip.py"),
  path.join(NAS, "app/assets.py")], { encoding: "utf8" }));
const FILES = [
  ...STATIC.map((name) => [`app/static/${name}`, name === "boot.js" ? "script" : "module"]),
  ["app/static/sw.js", "script"], ["apps/tv-web/www/js/core.js", "script"], ["apps/tv-web/www/js/app.js", "script"],
  ["apps/tv-web/www/js/channels.js", "script"],
];

test("every JS file the server strips is in the token check", () => {
  for (const name of ["app.js", "boot.js", "settings.js", "system.js", "library-use.js"]) assert.ok(STATIC.includes(name), name);
  assert.ok(STATIC.length >= 13, `only ${STATIC.length} served JS files: ${STATIC}`);
});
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

// A token's value as text: a template chunk's cooked string, a regex's pattern and flags, a string's contents.
function valueOf(v) {
  if (typeof v === "bigint") return `${v}n`;
  if (v && typeof v === "object") return `/${v.pattern}/${v.flags}`;
  return String(v);
}

function tokens(src, sourceType) {
  const out = [];
  let end = 0;
  acorn.parse(src, {
    ecmaVersion: "latest", sourceType, allowHashBang: true,
    onToken: (t) => {
      const before = src.slice(end, t.start);
      out.push([t.type.label, src.slice(t.start, t.end), out.length > 0 && LINE_BREAK.test(before), valueOf(t.value)]);
      end = t.end;
    },
  });
  return out;
}

// The first token that differs between source ``a`` and served ``b`` (null if none), how many line breaks the
// day-29 join took out, and (``semi``: the web app.js) how many the day-47 join after a ";" took out. (Day 41 joined
// the line after "{", "(", "[" and "," too, until review cut it: see FRONTEND-PERFORMANCE.md "Day 41: lean".)
function compare(a, b, semi = false) {
  let joined = 0, semis = 0;
  for (let i = 0; i < Math.max(a.length, b.length); i++) {
    if (!a[i] || !b[i]) return { diff: `token ${i}: ${JSON.stringify(a[i])} -> ${JSON.stringify(b[i])}`, joined, semis };
    // Day 29 (FRONTEND-PERFORMANCE.md "Day 29: lean"): a closing bracket may lose the line break before it.
    // No ASI hangs on that break: "}" ends a statement either way, and a ";" before ")" or "]" never parses.
    const closer = a[i][2] && !b[i][2] && ["}", ")", "]"].includes(a[i][1]);
    // Day 47 ("Day 47: lean"): in the web app.js, a token may lose the line break after the punctuator ";" before it.
    const afterSemi = semi && !closer && a[i][2] && !b[i][2] && i > 0 && a[i - 1][0] === ";";
    if (closer) joined++;
    if (afterSemi) semis++;
    if (a[i][0] !== b[i][0] || a[i][1] !== b[i][1] || a[i][3] !== b[i][3] || (a[i][2] !== b[i][2] && !closer && !afterSemi)) {
      return { diff: `token ${i}: ${JSON.stringify(a[i])} -> ${JSON.stringify(b[i])}`, joined, semis };
    }
  }
  return { diff: null, joined, semis };
}

const served = JSON.parse(execFileSync("python3", ["-I", "-c", PY, path.join(NAS, "app/strip.py"),
  ...FILES.map(([f]) => path.join(NAS, f))], { encoding: "utf8", maxBuffer: 64 << 20 }));

for (const [rel, sourceType] of FILES) {
  test(`${rel} served stripped has the same tokens and line breaks as the source`, () => {
    const file = served[path.join(NAS, rel)];
    assert.equal(file.unsure, null, `the stripper fell back: ${file.unsure}`);
    assert.ok(file.served.length < file.original.length * 0.9, "comments and indentation came out");
    const web = rel === "app/static/app.js";  // the only file whose lines join after a ";" (strip.py joins())
    const { diff, joined, semis } = compare(tokens(file.original, sourceType), tokens(file.served, sourceType), web);
    assert.equal(diff, null);
    if (rel.endsWith(".js") && !rel.endsWith("boot.js")) assert.ok(joined > 0, "a line of closing brackets joined the one above");
    if (web) assert.ok(semis > 7000, `only ${semis} lines joined the one ending in ";" above`);  // 7,823 on day 47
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

// Review of #637 (r3, P1-a): across a line break, ASI can end a statement and a "/" on the next line then starts a
// regex, which a lexer reading it as division turns into text it changes (a template loses its line break, a string
// becomes a "//" comment that is cut). Every way a line can end a statement, followed by a line that starts with a
// regex holding a backtick, a quote or "//", is stripped and must tokenize exactly as the source (values included),
// or be served as written. "@" marks where the regex line goes. After an expression, JS reads the "/" as division;
// the lines that parse both ways check that too.
const STATEMENT_ENDS = [
  "", ";", "let x", "var x", "const x = 1", "let x = a", "x = a", "a.b", "a?.b", "x = this", "x = null", "x = true",
  "x = 1", "x = 1n", "x = .5", 'x = "s"', "x = 's'", "x = `t`", "x = `t${a}t`", "x = /r/g", "x = a // a comment",
  "x = a /* a comment */", "x = a /* two\nlines */", "debugger", "export let x", "export const x = 1",
  'import "m"', 'import a from "m"', 'export { a } from "m"', "x++", "x--", "f()", "a[0]", "x = []", "{}", "if (a) {}",
  "if (a) x", "do {} while (a)", "while (a) x", "class A {}", "function g() {}", "x = class {}", "x = function () {}",
  "x = () => {}", "x = y => y", "new A", "typeof x", "l:", "throw x", "for (;;) { break\n@\n}",
  "for (;;) { continue\n@\n}", "l: for (;;) { break l\n@\n}", "l: for (;;) { continue l\n@\n}",
  "function f() { return\n@\n}", "function f() { return x\n@\n}", "function* g() { yield\n@\n}",
  "function* g() { yield x\n@\n}", "async function h() { await x\n@\n}",
  "async function h() { for await (const y of z) {}\n@\n}", "switch (a) { case 1:\n@\n}", "switch (a) { default:\n@\n}",
  "x = a ? b : c", "x = -a", "x = !a", "x = a\n.b", "let { a } = b", "let [a] = b",
  // Review of #637 r4: bare control headers, whose ")" a regex may follow ("with" parses only as a script)...
  "if (a)", "while (a)", "for (;;)", "for (const y of z)", "with (o)", "async function h() { for await (const y of z)\n@\n}",
  // ...and a line break that is U+2028, U+2029 or LF inside a comment, or bare (JS ends a line at all three).
  ...["\n", "\u2028", "\u2029"].flatMap((t) => [`for (;;) { break/*${t}*/@\n}`, `for (;;) { continue/*${t}*/@\n}`,
    `{ let x/*${t}*/@\n}`, `for (;;) { break${t}@\n}`, `{ let x // why${t}@\n}`]),
  // Review of #637 r5: "await" and "yield" as names (a script) before a "/", across each line break and on one line
  // (P1-a), and a "/" on the same line as a "for await (...)" header (P1-b).
  ...["await", "yield"].flatMap((w) => [`var ${w} = 4; x = ${w} @`,
    ...["\n", "\u2028", "\u2029"].map((t) => `var ${w} = 4; ${w}${t}@`)]),
  "async function h() { for await (const y of z) @\n}",
].map((s) => s.replace(/\\n/g, "\n"));
const REGEX_LINES = [
  "/^`/.test(s) ? log(`Hello,\nworld`) : /`$/.test(s) && log(s);",
  "/`/.test(s) && log(`a ${b}\n  c`);",
  '/"/.test(s) && log(" // kept ");',
  "/'/.test(s) && log(' // kept ');",
  "/[//]/.test(s) && log(1);",
  "/a\\/\\/b/.test(s) && log(`x\n  y`);",
  "/=`/.test(s) && log(`a\n  b`);",
  // These parse either way, so after an expression they are division and must stay division.
  "/ 1 /g.test(s) && log(`a\n  b`);",
  "/ s /i.test(s) && log(' // kept ');",
  "/ 2 /g; log(`a ${b}\n  c`);",
  '/ "file:///tmp".length;',  // review of #637 r5: as a regex, its "//" starts a comment
];

test("a line starting with \"/\" tokenizes as JS reads it, after every statement end", () => {
  const sources = [];
  for (const end of STATEMENT_ENDS) for (const line of REGEX_LINES) {
    sources.push(end.includes("@") ? end.replace("@", line) : `${end}\n${line}\n`);
  }
  const CORPUS_PY = String.raw`
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("strip", sys.argv[1])
strip = importlib.util.module_from_spec(spec); spec.loader.exec_module(strip)
json.dump([strip.strip(text.encode(), sys.argv[2])[0].decode() for text in json.load(sys.stdin)], sys.stdout)
`;
  // Day 47: the same corpus stripped as the web app.js too, whose lines after a ";" join.
  for (const name of ["c.js", "app.js"]) corpus(sources, CORPUS_PY, name);
});

function corpus(sources, CORPUS_PY, name) {
  const stripped = JSON.parse(execFileSync("python3", ["-I", "-c", CORPUS_PY, path.join(NAS, "app/strip.py"), name],
    { input: JSON.stringify(sources), encoding: "utf8", maxBuffer: 64 << 20 }));
  let checked = 0, changed = 0;
  const wrong = [];
  sources.forEach((src, i) => {
    let sourceType = "module", before;
    try { before = tokens(src, "module"); } catch {
      try { before = tokens(src, "script"); sourceType = "script"; } catch { return; }
    }
    checked++;
    if (stripped[i] !== src) changed++;
    let after;
    try { after = tokens(stripped[i], sourceType); } catch (e) {
      wrong.push(`${JSON.stringify(src)} -> ${JSON.stringify(stripped[i])}: ${e.message}`);
      return;
    }
    const { diff } = compare(before, after, name === "app.js");
    if (diff) wrong.push(`${name}: ${JSON.stringify(src)} -> ${JSON.stringify(stripped[i])}: ${diff}`);
  });
  assert.deepEqual(wrong.slice(0, 10), []);
  assert.ok(checked > 750, `only ${checked} sources parsed`);  // 789 of 97 ends x 11 lines on day 41 (r6)
  assert.ok(changed > 115, `only ${changed} of ${checked} were stripped, not served as written`);  // 132 on day 41 (r6)
}

test("the TV's served scripts still parse as ES2016 (old Chromium)", () => {
  for (const rel of ["apps/tv-web/www/js/core.js", "apps/tv-web/www/js/app.js"]) {
    assert.doesNotThrow(() => acorn.parse(served[path.join(NAS, rel)].served, { ecmaVersion: 2016, sourceType: "script" }));
  }
});
