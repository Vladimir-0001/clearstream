'use strict';
// UI pass round 2, the merge desk's review (docs/UI.md "Round 2: the merge desk's review"): two words a viewer needs.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d29_ui_r2_desk.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');

const css = fs.readFileSync('app/static/styles.css', 'utf8');
const js = fs.readFileSync('app/static/app.js', 'utf8');

test('an episode row\'s Get & play in progress shows its words at every width (round 2 made the row icon-only)', () => {
  // pressing() writes "Starting…", "Still working…" or "Waiting for your answer" into the button's span and sets
  // aria-busy; the icon-only rule hides the span, so a busy button gets its words back.
  assert.match(js, /btn\.setAttribute\("aria-busy", "true"\)/);
  assert.match(css, /\.episode \.btn\.btn-sm\[aria-busy="true"\] > span \{\s*display:\s*inline;/);
  assert.match(css, /\.episode \.btn-sm\[aria-busy="true"\] \{[^}]*font-size:\s*inherit;/);
});

test('the ready-ahead opt-in says it fetches ahead (a rights and consent word stays)', () => {
  assert.match(js, /ready to play instantly \(fetches their openings ahead\)/);
});
