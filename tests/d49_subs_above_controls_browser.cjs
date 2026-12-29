'use strict';
// Day 49 (#203, bugfinder; docs/PLAY-NOW.md "#203: words above the controls"): whenever the player's controls show, the
// subtitle words stand fully above the progress bar and off the centre buttons; when the controls hide they go back to
// where they stood. Real Chrome, the real player, measured boxes (no source regex).
// Before: the words rose only for "playing" and "paused". In every other state that shows the controls (loading,
// preparing, and a control with keyboard focus: a closed Subtitles menu leaves its button focused) they stayed down on
// the progress bar and the button row ("Zoom to fill"), and neither could be read.
// Each phone, tablet and desktop size: 1- and 2-line cues, Small/Medium/Large and the Box look, each state that shows the
// controls (with Zoom to fill on too), the words lifted for Up next, the screen lock, and the web player's full screen.
// Also: the lift never rewraps the words (no jump inside a line) and never moves a button (no layout shift).
// And the status pill ("Preparing playback…", shown exactly while someone waits) stays off the lifted words, the centre
// buttons, the controls and the title row (a long title ends before it), on the screen.
// #1062 R1: during a stall (a stopped clock) the wait message stays on the screen with Up next or Skip Intro due: the
// card steps aside, the words come back down, and the pill sits clear of them. Before, the card stayed up and the
// pill hid for as long as the stall lasted.
// D49_STATIC=<another app/static> runs the same cases on another tree (the fail-before run on the base).
// The phones here; the iPad and desktop sizes in tests/d49_subs_large_screens_browser.cjs, the cases in tests/d49_subs_cases.js.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d49_subs_above_controls_browser.cjs
require('./d49_subs_cases.js').sizes([
  ['phone portrait', 390, 844, true], ['phone landscape', 844, 390, true],
  ['small phone landscape', 568, 320, true], ['big phone landscape', 932, 430, true],
]);
