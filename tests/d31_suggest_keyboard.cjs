'use strict';
// Round 13, item 3 (docs/UI.md "Round 13: the phone's suggestions above its keyboard"): at 390x844 with the keyboard up
// the suggestion list ran under the keyboard (its max-height was 70vh, and a phone's vh doesn't shrink for the
// keyboard). It fills exactly the room above the keyboard now. The keyboard is simulated as the browser reports it:
// the visual viewport shorter than the window, and its resize event. (The same in WebKit: docs/UI.md "Round 13".)
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d31_suggest_keyboard.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const film = (n) => ({ id: `tt100000${n}`, kind: 'movie', title: `The Test ${n}`, year: '2020', poster: null });
const show = (n) => ({ id: `tt200000${n}`, kind: 'series', title: `The Show ${n}`, year: '2021', poster: null });
const answers = {
  '/api/entertainment/suggest': { movie: [1, 2, 3, 4, 5, 6].map(film), series: [1, 2, 3, 4, 5, 6].map(show), library: [], ready: true },
  '/api/entertainment/catalog': { items: [], has_more: false, total: 0, total_exact: true, errors: [], corrected: null },
};
const KEYBOARD = 336; // an iPhone's keyboard with its suggestion bar, at 390x844

test('at 390x844 with the keyboard up, the suggestions fill exactly the room above it; down again, as before', { skip }, async () => {
  const b = await launch({ answers, viewport: { width: 390, height: 844 }, mobile: true });
  try {
    await b.open('#/search');
    await b.evaluate(() => {
      const box = document.querySelector('#search-page-q');
      box.focus();
      box.value = 'the';
      box.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await b.waitFor(() => document.querySelectorAll('#search-page-suggest:not([hidden]) .suggest-option').length >= 6, { what: 'the suggestions' });
    const keyboard = (up) => b.evaluate((k) => {
      const vv = window.visualViewport;
      Object.defineProperty(vv, 'height', { configurable: true, get: () => innerHeight - k });
      vv.dispatchEvent(new Event('resize'));
      const r = document.querySelector('#search-page-suggest').getBoundingClientRect();
      return { bottom: Math.round(r.bottom), above: innerHeight - k, scrolls: document.querySelector('#search-page-suggest').scrollHeight > r.height + 1 };
    }, up ? KEYBOARD : 0);
    const up = await keyboard(true);
    assert.ok(up.bottom <= up.above, `its bottom (${up.bottom}) above the keyboard (${up.above}); before: under it, at 70vh of the window`);
    assert.ok(up.scrolls, 'more suggestions than room, so the list is as tall as it may be (else this checks nothing)');
    assert.ok(up.bottom >= up.above - 12, `and no dead gap over the keyboard (${up.above - up.bottom} px)`);
    const down = await keyboard(false);
    assert.ok(down.bottom > up.above, 'the keyboard down: the list as before (70vh, at most 520 px)');
  } finally {
    await b.close();
  }
});
