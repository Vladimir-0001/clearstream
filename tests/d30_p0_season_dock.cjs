'use strict';
// Day 30 P0 (docs/UI.md "Day 30 P0: the season block and the dock's motion"). The owner, on production e82a451:
// "this is really gross, there's also no switching animations on the dock it's just fucking windows 95 instant
// switching". The rows' own behaviour (the count once, in the picker) is tests/d3_sheet.cjs P0.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d30_p0_season_dock.cjs
// D30_CSS: another styles.css (the code before this change).
// B  the season block is no opaque box on the spill, and the half-width divider is gone
// G  the dock's pill is one element that glides to the tapped tab
// V  a page arrives with a short fade and rise; reduced motion stills it; dialogs (the player, the title) never wait
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');

const css = fs.readFileSync(process.env.D30_CSS || 'app/static/styles.css', 'utf8');
const base = fs.readFileSync('app/static/base.css', 'utf8');
const rule = (selector, block = css) => {
  const m = new RegExp(`\\n\\s*${selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')} \\{([^}]*)\\}`).exec(block);
  return m ? m[1] : '';
};

test('B. the season block is no opaque box on the spill, and the half-width divider is gone', () => {
  const bar = rule('.collection-episodes .episode-toolbar');
  assert.ok(bar, 'the sticky season bar');
  assert.doesNotMatch(bar, /background:var\(--bg/, 'before: background:var(--bg-elevated), a hard dark rectangle on the spill');
  // Transparent at rest (no dark box over the title-sheet atmosphere); full-bleed solid once .is-stuck.
  const tint = /background:rgb\([^/]*\/\s*([\d.]+)\)/.exec(bar);
  assert.ok(!/background/.test(bar) || /background:transparent;/.test(bar) || (tint && Number(tint[1]) <= 0.4), 'no opaque box at rest');
  const stuck = rule('.collection-episodes .episode-toolbar.is-stuck');
  assert.match(stuck, /background:rgb\(18 18 22\);/, 'solid when stuck under the sheet bar');
  assert.match(stuck, /margin-inline:calc\(var\(--sheet-pad-l\) \* -1\)/, 'full-bleed when stuck, no side bleed gaps');
  assert.match(bar, /position:sticky;/, 'guard: the picker still stays in reach while the list scrolls');
  const line = /\.season-completion \{([^}]*)\}/.exec(css)[1];
  assert.doesNotMatch(line, /border-bottom/, 'before: a divider only as wide as the pickers (max-content columns)');
});

test('G. the dock\'s pill is one element that glides to the tapped tab', () => {
  const pill = rule('.tabbar::before');
  assert.ok(pill, 'before: each tab painted its own pill, so the highlight jumped');
  assert.match(pill, /transform:translateX\(calc\(var\(--tab, 0\) \* 100%\)\);/);
  assert.match(pill, /transition:transform 0\.25s var\(--ease\);/);
  // Hands-on judges: positioned, it painted over the tabs and took their taps (a re-tap on the active tab did nothing).
  assert.match(pill, /z-index:-1;/, 'under the tabs');
  assert.match(pill, /pointer-events:none;/, 'never takes a tap');
  for (let n = 2; n <= 5; n++) assert.ok(css.includes(`.tabbar:has(:nth-child(${n})[aria-current]) { --tab:${n - 1}; }`), `tab ${n}`);
  assert.match(css, /\.tabbar:not\(:has\(\[aria-current\]\)\):before \{\n\s+opacity:0;/, 'no pill when no tab is the page');
  assert.doesNotMatch(rule('.tabbar a[aria-current="page"]'), /background/, 'the tab itself paints no pill any more');
});

test('V. a page arrives with a short fade and rise; reduced motion stills it; the player and the title never wait', () => {
  assert.match(rule('.view:not([hidden])'), /animation:view-in 0\.22s var\(--ease\);/, 'before: pages swapped instantly');
  assert.match(css, /@keyframes view-in \{\n\s+from \{\n\s+opacity:0;\n\s+transform:translateY\(8px\);/);
  assert.match(base, /@media \(prefers-reduced-motion: reduce\) \{\n\s+\*,\n\s+\*::before,\n\s+\*::after \{\n\s+animation-duration: 0\.01ms !important;/,
    'reduced motion: the global rule stills the page\'s arrival and the pill\'s glide');
  // Pages only: the player and the title sheet are dialogs, not .view sections.
  const html = fs.readFileSync('app/static/index.html', 'utf8');
  assert.match(html, /<dialog id="title-dialog" class="sheet title-sheet"/);
  assert.doesNotMatch(html, /<dialog[^>]*class="[^"]*\bview\b/, 'no dialog is a .view');
});
