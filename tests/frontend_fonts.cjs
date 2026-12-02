// Frontend-perf round 5: app.js fetches Inter's symbols face at idle, so the first Play doesn't (the player clock's
// "−" is not in the Latin subset). The coverage of the faces themselves is tests/test_frontend_fonts.py.
// Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const css = fs.readFileSync('app/static/base.css', 'utf8');
const start = source.indexOf("// Fetch Inter's 7 KB symbols face");
const warmUp = source.slice(start, source.indexOf('\n});', start) + 4);

function symbolsRange() {
  const face = css.split('@font-face').find((block) => block.includes('fonts/InterSymbols.woff2'));
  const points = new Set();
  for (const token of face.match(/unicode-range:\s*([^;]+);/)[1].split(',')) {
    const [from, to] = token.trim().replace(/^U\+/i, '').split('-').map((hex) => parseInt(hex, 16));
    for (let p = from; p <= (to ?? from); p += 1) points.add(p);
  }
  return points;
}

function run(env) {
  const loads = [], idle = [], timers = [];
  const ctx = vm.createContext({
    setTimeout: (fn, ms) => timers.push({ fn, ms }),
    document: env.fonts === false ? {} : { fonts: { load: (font, text) => { loads.push([font, text]); return env.reject ? Promise.reject(new Error('x')) : Promise.resolve([]); } } },
  });
  ctx.globalThis = ctx;
  if (env.idle) ctx.requestIdleCallback = (fn) => idle.push(fn);
  vm.runInContext(warmUp, ctx);
  return { loads, idle, timers };
}

test('the symbols face is requested at idle, not while the first screen is built', () => {
  assert.ok(start > 0 && warmUp.includes('document.fonts?.load'));
  const r = run({ idle: true });
  assert.equal(r.loads.length, 0);
  assert.equal(r.idle.length, 1);
  r.idle[0]();
  assert.equal(r.loads.length, 1);
  const [font, text] = r.loads[0];
  assert.equal(font, '1em Inter');
  // Only InterSymbols' characters: one in another face's range would fetch that file too (FontFaceSet.load
  // loads every face whose range meets the text).
  const range = symbolsRange();
  for (const ch of text) assert.ok(range.has(ch.codePointAt(0)), `U+${ch.codePointAt(0).toString(16)}`);
  assert.ok(text.includes('−'));
});

test('without requestIdleCallback (Safari) it waits 2 s; no FontFaceSet or a failed load is harmless', async () => {
  const r = run({ idle: false });
  assert.equal(r.timers.length, 1);
  assert.equal(r.timers[0].ms, 2000);
  r.timers[0].fn();
  assert.equal(r.loads.length, 1);
  const none = run({ idle: true, fonts: false });
  assert.doesNotThrow(() => none.idle[0]());
  const failing = run({ idle: true, reject: true });
  failing.idle[0]();
  await new Promise((resolve) => setImmediate(resolve)); // an unhandled rejection would fail the test run
});

test('the symbols face is declared after the full font and not preloaded by the shell', () => {
  assert.ok(css.indexOf('fonts/InterSymbols.woff2') > css.indexOf('fonts/InterVariable.woff2'));
  const html = fs.readFileSync('app/static/index.html', 'utf8');
  assert.ok(!html.includes('InterSymbols') && !html.includes('InterLatinExt') && !html.includes('InterVariable'));
});
