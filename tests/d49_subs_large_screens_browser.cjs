'use strict';
// Day 49 (#203): the subtitle words above the controls on the iPad and desktop sizes. The story and the phones are in
// tests/d49_subs_above_controls_browser.cjs, the cases in tests/d49_subs_cases.js (split 2026-12-28: one file ran past
// the nightly's 300 s). D49_STATIC=<another app/static> runs them on another tree.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d49_subs_large_screens_browser.cjs
require('./d49_subs_cases.js').sizes([
  ['iPad portrait', 820, 1180, true], ['iPad landscape', 1180, 820, true], ['desktop', 1280, 800, false],
]);
