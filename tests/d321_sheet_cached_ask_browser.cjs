'use strict';
// A show's sheet opened within a minute of a dwell or a focus on its card (bugfinder #321, docs/UI.md "#321: a sheet
// seeded from a card's warm answer"), in a real browser (headless Chrome, tests/sheet_browser.js). The dwell asks the
// library's quick answer (warmReleases, cached a minute) and the sheet opens drawn from it (sheetFor's `cached` seed).
// Before, a seeded sheet never asked anything itself: no full answer, no give-up, the season line on "Checking
// downloads…" for good (on the iPhone: a sheet closed, Home, back within a minute, the same show again).
// Now it asks once, the season line settles on the full answer.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d321_sheet_cached_ask_browser.cjs. Skipped without Chrome or Chromium.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const SHOW = { id: 'tt0000321', kind: 'series', title: 'Sandbox Show', year: '2020', description: '', poster: null, backdrop: null,
  rating: '', runtime: '', genres: [], cast: [], directors: [], country: '', popularity: 5, adult: false, trailer: null,
  disambiguator: null, episodes: [1, 2].flatMap((season) => [1, 2, 3].map((episode) => ({ season, episode,
    title: `Part ${episode}`, released: '2020-01-20T00:00:00Z', overview: '', still: null }))) };
const CARD = { ...SHOW, episodes: undefined, cast: undefined, directors: undefined };
const NOTHING = { local: [], downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1' };
const FULL = { ...NOTHING, episodes: SHOW.episodes.map(({ season, episode }) => ({ season, episode, status: 'missing', owned: false })),
  summary: { total: 6, seasons: 2, available: 0, ready: 0, missing: 6, downloading: 0, upcoming: 0, unknown: 0, by_season: {} } };
const BASE = `/api/entertainment/availability/series/${SHOW.id}`;

const line = () => {
  const counts = document.querySelector('#title-dialog[open] .season-completion');
  return counts && { text: counts.textContent.trim(), spinning: counts.classList.contains('is-checking') };
};

test('a show sheet opened right after a dwell on its card asks its own answer and stops checking', { skip, timeout: 90000 }, async () => {
  const b = await launch({ viewport: { width: 1280, height: 800 }, timeout: 20000, answers: {
    '/api/entertainment/recommendations': { hero: null, for_you: [CARD], explore: [] },
    [`/api/entertainment/title/series/${SHOW.id}`]: SHOW,
    [`${BASE}?library=true`]: { ...NOTHING, partial: true },
    [BASE]: FULL,
    [`/api/entertainment/releases/series/${SHOW.id}`]: { results: [], pending: false },
  } });
  const full = () => b.requests.filter((r) => r.path === BASE && !/library=true/.test(r.query)).length;
  const quick = () => b.requests.filter((r) => r.path === BASE && /library=true/.test(r.query)).length;
  try {
    await b.send('Emulation.setFocusEmulationEnabled', { enabled: true });
    await b.open('#/home');
    await b.waitFor(() => !!document.querySelector('.shelf .card'), { what: 'Home\'s show card' });
    // Keyboard focus on the card is intent (as a closed sheet hands focus back to its card): after the dwell the card
    // warms, which asks the library's quick answer and keeps it a minute.
    await b.evaluate(() => document.querySelector('.shelf .card').focus());
    const t0 = Date.now();  // a page frame per check, no wall-clock bet (docs/CI.md "The timing lint")
    while (!quick() && Date.now() - t0 < 10000) await b.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => resolve(0))));
    assert.equal(quick(), 1, 'the dwell asked the quick answer');
    assert.equal(full(), 0, 'nothing else yet');
    // Open the sheet within the minute: it's drawn from the warm answer.
    await b.evaluate(() => document.querySelector('.shelf .card').click());
    await b.waitFor(() => !!document.querySelector('#title-dialog[open] .season-completion'), { what: 'the sheet\'s season line' });
    // Before the fix this never came: no full ask went out and the line said "Checking downloads…" for good.
    await b.waitFor(() => {
      const counts = document.querySelector('#title-dialog[open] .season-completion');
      return counts && !counts.classList.contains('is-checking') && !/Checking/i.test(counts.textContent);
    }, { what: 'the season line to settle on the full answer', timeout: 8000 });
    assert.equal(full(), 1, 'one full ask, from the sheet');
    const settled = await b.evaluate(line);
    assert.equal(settled.spinning, false);
    assert.doesNotMatch(settled.text, /checking/i);
  } catch (error) {
    console.log(b.requests.map((r) => r.method + ' ' + r.path + r.query), await b.evaluate(line).catch(() => null));
    throw error;
  } finally {
    await b.close();
  }
});
