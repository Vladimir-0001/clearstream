'use strict';
// Day 30 P0 (docs/UI.md "Day 30 P0: clearing search keeps you on Search"). The Chrome debug agent, 3/3: on a search
// results page, clearing the box (Ctrl+A then Backspace, or the ×) jumped to Home and dropped the focus, so the next
// search typed was lost (~/.local/state/clearstream/chrome-debug/20261203/clips/1-search-clear-loses-typing.mp4).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d30_p0_search_clear.cjs
// The real web app in headless Chrome (tests/sheet_browser.js), every API answered here.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const TITLE = { id: 'tt0369339', kind: 'movie', title: 'Collateral', year: '2004', description: '', poster: null, backdrop: null,
  rating: '', runtime: '', genres: [], cast: [], directors: [], episodes: [] };
const answers = {
  '/api/entertainment/catalog': (req) => ({ items: /kind=movie/.test(req.query) ? [TITLE] : [], has_more: false,
    total: /kind=movie/.test(req.query) ? 1 : 0, total_exact: true, errors: [], corrected: null }),
  '/api/entertainment/suggest': { movie: [], series: [], library: [], ready: true },
};
// The search box a person types in here (the top bar's on a laptop, the page's own on a phone): the visible one.
const BOX = `[...document.querySelectorAll('#global-q, #search-page-q')].find((i) => i.offsetParent)`;

test('P0. clearing the box on a search results page keeps you on Search with the cursor in the box', { skip }, async () => {
  const b = await launch({ answers });
  try {
    await b.open('#/search?q=collateral');
    await b.waitFor(() => !!document.querySelector('#search-results .search-group .card:not(.is-skeleton)'), { what: 'the result' });
    // Select-all + Backspace, or the ×: the box empties and says so with an input event.
    await b.evaluate(new Function(`const box = ${BOX}; box.focus(); box.select(); box.value = '';
      box.dispatchEvent(new Event('input', { bubbles: true }));`));
    await new Promise((r) => setTimeout(r, 1200));
    const after = await b.evaluate(new Function(`const box = ${BOX};
      return { hash: location.hash, view: document.body.dataset.view, focused: document.activeElement === box && !!box };`));
    assert.equal(after.hash, '#/search', 'before: back to "#/home", the page the search started from');
    assert.equal(after.view, 'search');
    assert.equal(after.focused, true, 'before: the box was hidden with Search, so the next typing went nowhere');
    // The next search typed is not lost: it starts from this box.
    await b.evaluate(new Function(`const box = ${BOX}; box.value = 'heat'; box.dispatchEvent(new Event('input', { bubbles: true }));`));
    assert.equal(await b.evaluate(new Function(`return (${BOX}).value;`)), 'heat');
  } finally {
    await b.close();
  }
});
