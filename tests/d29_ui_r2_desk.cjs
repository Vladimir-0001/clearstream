'use strict';
// UI pass round 2, the merge desk's review (docs/UI.md "Round 2: the merge desk's review"): two words a viewer needs.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d29_ui_r2_desk.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');

const css = fs.readFileSync('app/static/styles.css', 'utf8');
const js = fs.readFileSync('app/static/app.js', 'utf8');

// The first check here (a busy episode ▶ showed "Starting…" at every width) was replaced by #335 part 2 (docs/UI.md):
// the words grew the button under the finger, so a busy ▶ now keeps its size and turns a circle instead; the render
// test is A2 in tests/alive_waits_browser.cjs. pressing() still writes the words and sets aria-busy (a screen reader
// hears the busy state; the aria-label wins over the words).
test('a busy episode ▶ is marked busy and pressing() still writes its words', () => {
  assert.match(js, /btn\.setAttribute\("aria-busy", "true"\)/);
  assert.match(js, /const label = h\("span", \{\}, "Starting…"\);/);
  assert.doesNotMatch(css, /\.episode \.btn-sm\[aria-busy="true"\] \{[^}]*font-size:\s*inherit;/);
});

test('the ready-ahead opt-in says it fetches ahead (a rights and consent word stays)', () => {
  assert.match(js, /ready to play instantly \(fetches their openings ahead\)/);
});
