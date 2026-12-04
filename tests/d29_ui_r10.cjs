'use strict';
// Day 29, UI round 10 (docs/UI.md "Day 29: round 10, the whole site"). The owner, on rounds 8 and 9: "can we expand
// that revision to the entire site i like it". Area 1: every page shares Home's look, by shared CSS only.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d29_ui_r10.cjs
// D29_CSS: another styles.css (the code before this change).
// G  every page wears Home's colour spill at its top, behind its content, never taking a press
// T  a page's title is the title sheet's size, not the old small heading
// C  every chip row is Home's chip: filled, 40 px or more
// E  an empty page's sign is a glowing brand tile, not a grey dot
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');

const css = fs.readFileSync(process.env.D29_CSS || 'app/static/styles.css', 'utf8');
const rule = (selector) => {
  const m = new RegExp(`\\n${selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')} \\{([^}]*)\\}`).exec(css);
  return m ? m[1] : '';
};

test('G. every page wears Home\'s colour spill at its top, behind its content, never taking a press', () => {
  const spill = rule('.view.page');
  assert.ok(spill, 'before: the pages were flat black under Home\'s glow');
  assert.match(spill, /radial-gradient\(ellipse 70% 60% at 20% 0%, rgb\(56 189 248 \/ 0\.16\), #0000 70%\) top \/ 100% 480px no-repeat/,
    'the brand\'s colours, the page\'s own background at its top: behind its content, never taking a press');
  // The desk's review: no layer and no isolation, so a page is never its own stack (Search's suggestions went under
  // the dock on a phone; the browser test is tests/d30_r10_suggest_dock.cjs).
  assert.equal(rule('.view.page::before'), '');
  assert.doesNotMatch(spill, /isolation|position/);
});

test('T. a page\'s title is the title sheet\'s size', () => {
  assert.match(rule('.page-header h1'), /font-size:clamp\(1\.75rem, 1\.2rem \+ 2vw, 2\.5rem\);\n\s+font-weight:800;/,
    'before: var(--fs-xl) at 700');
});

test('C. every chip is Home\'s chip: filled, 40 px or more; Home\'s own stays 44', () => {
  const chip = rule('.chip');
  assert.match(chip, /min-height:40px;/, 'before: 36 px, outlined');
  assert.match(chip, /background:rgb\(255 255 255 \/ 0\.06\);/);
  assert.match(rule('.home-chips .chip'), /line-height:42px;/, 'guard: Home\'s chips are 44 px targets');
});

test('E. an empty page\'s sign is a glowing brand tile', () => {
  const tile = rule('.empty-icon');
  assert.match(tile, /width:72px;/, 'before: a 56 px grey dot');
  assert.match(tile, /background:radial-gradient\(circle at 30% 18%, #8ff5e4, #38bdf8 55%, #1d6fa5\);/);
  assert.match(tile, /color:#06121a;/, 'a dark sign on the bright tile');
  assert.match(rule('.empty h2'), /font-size:var\(--fs-lg\);/);
});
