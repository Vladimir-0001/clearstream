'use strict';
// Round 10 area 1, the merge desk's review of #350: `.view.page { isolation:isolate }` made every page its own stack,
// so on a phone Search's suggestions (z 45) went under the dock (z 40) and their last ~70 px couldn't be tapped
// (iPhone SE size). The page's glow is now its own background (docs/UI.md "Day 29: round 10, the whole site").
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d30_r10_suggest_dock.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const film = (n) => ({ id: `tt100000${n}`, kind: 'movie', title: `The Test ${n}`, year: '2020', poster: null });
const show = (n) => ({ id: `tt200000${n}`, kind: 'series', title: `The Show ${n}`, year: '2021', poster: null });
const answers = {
  '/api/entertainment/suggest': { movie: [1, 2, 3].map(film), series: [1, 2, 3].map(show), library: [], ready: true },
  '/api/entertainment/catalog': { items: [], has_more: false, total: 0, total_exact: true, errors: [], corrected: null },
};

test('a phone\'s Search suggestions over the dock can be tapped (the dock never covers them)', { skip }, async () => {
  // A short phone, so the list surely reaches the dock (an iPhone SE with its toolbars).
  const b = await launch({ answers, viewport: { width: 375, height: 560 }, mobile: true });
  try {
    await b.open('#/search');
    await b.evaluate(() => {
      const box = document.querySelector('#search-page-q');
      box.focus();
      box.value = 'the';
      box.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await b.waitFor(() => document.querySelectorAll('#search-page-suggest:not([hidden]) .suggest-option').length >= 4, { what: 'the suggestions' });
    // Once the page's own 0.22 s arrival is over: while it fades in it is briefly a stack of its own (as any fading
    // element is), and this test types faster than a person can.
    await b.waitFor(() => document.getAnimations().every((a) => a.playState !== 'running' || a.effect?.getTiming().iterations === Infinity), { what: 'the page settled' });
    const hit = await b.evaluate(() => {
      const dock = document.querySelector('.tabbar').getBoundingClientRect();
      const under = [...document.querySelectorAll('#search-page-suggest .suggest-option')]
        .map((el) => ({ el, r: el.getBoundingClientRect() })).filter(({ r }) => r.bottom > dock.top + 8 && r.top < dock.bottom);
      if (!under.length) return { overlaps: 0 };
      const { el, r } = under[0];
      const top = document.elementFromPoint(r.left + r.width / 2, Math.max(r.top, dock.top) + 6);
      return { overlaps: under.length, inside: el.contains(top), got: top?.closest('.tabbar') ? 'the dock' : top?.className };
    });
    assert.ok(hit.overlaps > 0, 'the list reaches the dock at this size (else this test checks nothing)');
    assert.equal(hit.inside, true, `before: a tap there landed on ${hit.got}`);
  } finally {
    await b.close();
  }
});
