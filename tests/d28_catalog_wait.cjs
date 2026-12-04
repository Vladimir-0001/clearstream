// Day 28, catalog-wait team round 2 (docs/CATALOG.md "Day 28: your library never waits on the catalog", the merge
// desk's MAJOR): on a slow catalog a Library read answers in about a second, with the films the catalog hasn't named
// yet under their file's name. The search box's "Your library" missed a film whose catalog title isn't its file's name,
// and the page kept that answer 30 s (Home's and the player's library reads 60 s). The server now says `naming` on such
// an answer: the page never keeps it, and the search box asks once more, 2 s on, in place.
// The whole real web app in headless Chrome (tests/sheet_browser.js), every API answer canned here.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d28_catalog_wait.cjs. Skipped without Chrome or Chromium.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const NAMED = { key: 'movie:tt0211915', kind: 'movie', name: 'Amélie', year: '2001',
  title: { id: 'tt0211915', kind: 'movie', title: 'Amélie', year: '2001', poster: null },
  files: [{ media: { id: 7, has_poster: false, rel_path: 'Amelie.2001.mkv' }, season: 0, episodes: [] }],
  summary: { ready: 0, missing: 0, complete: true }, resume: null, added_by: [], downloading: [] };
const LIB = '#search-results section[aria-label="In your library"]';
const catalog = { items: [], has_more: false, total: 0, total_exact: true, errors: [], corrected: null };
const asked = (b) => b.requests.filter((r) => r.path === '/api/library' && /q=am%C3%A9lie/.test(r.query)).length;
// Node-side state (the requests the page made), polled with a deadline of seconds, a page frame between looks.
const until = async (b, check, what, ms = 8000) => {
  const end = Date.now() + ms;
  while (!check()) {
    if (Date.now() > end) throw new Error(`timed out after ${ms} ms waiting for ${what}`);
    await b.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => resolve(0))));
  }
};
// Movies and TV Shows wait on the slow catalog for the whole test, as under --slow-catalog 25 (an empty answer from
// all three groups would draw "No results" over the sections instead).
const slowCatalog = () => {
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  return { release: () => release(), answer: async () => { await held; return catalog; } };
};

test('a library answer still naming films is asked once more in place, and its film appears', { skip }, async () => {
  // The first read: the catalog hasn't named the film yet, so "amelie" matches nothing ("Amelie.2001" isn't asked
  // for by its title here); the second, 2 s on, has it by its catalog title.
  const answers = [{ items: [], total: 0, naming: true }, { items: [NAMED], total: 1, naming: false }];
  const slow = slowCatalog();
  let b = null;
  b = await launch({ answers: {
    '/api/library': (req) => (/q=/.test(req.query) ? answers[Math.min(asked(b) - 1, 1)] : { items: [], total: 0 }),
    '/api/entertainment/catalog': slow.answer,
    '/api/entertainment/suggest': { movie: [], series: [], library: [], ready: true },
  } });
  try {
    await b.open('#/search?q=am%C3%A9lie');
    // Day 30: an empty group is hidden (was "No titles in your library match …").
    await b.waitFor((sel) => document.querySelector(sel)?.hidden === true,
      { what: 'the first, partial answer drawn' }, LIB);
    // Before round 2: one ask, and the film never showed (the partial answer was the last word for 30 s).
    await b.waitFor((sel) => /Amélie/.test(document.querySelector(sel)?.textContent ?? ''),
      { what: 'the film, from the second ask', timeout: 8000 }, LIB);
    assert.equal(asked(b), 2);
    // In place: no skeletons drawn over the first answer.
    assert.equal(await b.evaluate((sel) => document.querySelectorAll(`${sel} .is-skeleton`).length, LIB), 0);
    assert.deepEqual(await b.errors(), []);
  } finally {
    slow.release();
    await b.close();
  }
});

test('a naming answer is never kept by the page; a complete one still is (guard)', { skip }, async () => {
  let naming = true;
  const slow = slowCatalog();
  const b = await launch({ answers: {
    '/api/library': (req) => (/q=/.test(req.query) ? { items: [NAMED], total: 1, naming } : { items: [], total: 0 }),
    '/api/entertainment/catalog': slow.answer,
    '/api/entertainment/suggest': { movie: [], series: [], library: [], ready: true },
  } });
  const search = (q) => b.evaluate((hash) => { location.hash = hash; }, `#/search?q=${q}`);
  try {
    await b.open('#/search?q=am%C3%A9lie');
    await until(b, () => asked(b) === 2, 'the first answer and its one more ask');
    // The same search again, within the page's 30 s: a naming answer was never kept, so the server is asked again.
    // Before round 2: kept, and nothing asked (2).
    await search('other');
    await search('am%C3%A9lie');
    await until(b, () => asked(b) >= 3, 'the search asked again');
    naming = false;
    await until(b, () => asked(b) >= 4, 'that search\'s one more ask');
    // The desk: that ask's answer must be in (and kept) before the next search; one still out is the page's pending
    // request, and the next search aborts it (``cachedApi``), so the search after asks again. A completed fetch is a
    // resource-timing entry; then two frames for the answer's own handlers to keep it.
    const landed = () => b.evaluate(() => performance.getEntriesByType('resource')
      .filter((e) => e.name.includes('/api/library') && /q=am%C3%A9lie/.test(e.name) && e.responseEnd > 0).length);
    const end = Date.now() + 8000;
    while ((await landed()) < 4) {
      if (Date.now() > end) throw new Error('timed out after 8000 ms waiting for the fourth answer to land');
      await b.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => resolve(0))));
    }
    await b.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve(0)))));
    const settled = asked(b);
    // Guard: a complete answer is kept as before (30 s): the same search again asks nothing.
    await search('other');
    await search('am%C3%A9lie');
    await b.waitFor((sel) => /Amélie/.test(document.querySelector(sel)?.textContent ?? ''), { what: 'the film' }, LIB);
    assert.equal(asked(b), settled);
    assert.deepEqual(await b.errors(), []);
  } finally {
    slow.release();
    await b.close();
  }
});
