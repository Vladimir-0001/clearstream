'use strict';
// A show page whose download check never answers (bugfinder #131, docs/PLAY-NOW.md "Day 42: a check that never ends"),
// in a real browser (headless Chrome, tests/sheet_browser.js), on a laptop's screen. The library's quick answer comes at
// once; the full answer (downloads, the episode list) hangs. Before, the season line said "Checking downloads…" with its
// spinner and every row "Checking availability…" for as long as the page was open (the walker waited over a minute).
// Now, once AVAILABILITY_GIVE_UP has passed, the line says the download status is unavailable, the spinner stops and
// the rows have their Get & play; an answer that comes later still lands.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d42_show_check_bound_browser.cjs. Skipped without Chrome or Chromium.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const SHOW = { id: 'tt0000131', kind: 'series', title: 'Sandbox Show', year: '2020', description: '', poster: null, backdrop: null,
  rating: '', runtime: '', genres: [], cast: [], directors: [], country: '', popularity: 5, adult: false, trailer: null,
  disambiguator: null, episodes: [1, 2].flatMap((season) => [1, 2, 3].map((episode) => ({ season, episode,
    title: `Part ${episode}`, released: '2020-01-20T00:00:00Z', overview: '', still: null }))) };
const NOTHING = { local: [], downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1' };
const FULL = { ...NOTHING, episodes: SHOW.episodes.map(({ season, episode }) => ({ season, episode, status: 'missing', owned: false })),
  summary: { total: 6, seasons: 2, available: 0, ready: 0, missing: 6, downloading: 0, upcoming: 0, unknown: 0, by_season: {} } };
const BASE = `/api/entertainment/availability/series/${SHOW.id}`;

// The season's line and every row of the open season, as a person sees them.
const page = () => {
  const counts = document.querySelector('#title-dialog[open] .season-completion');
  return { counts: counts?.textContent.trim() ?? null, spinning: !!counts?.classList.contains('is-checking'),
    checking: [...document.querySelectorAll('#title-dialog[open] [data-ep]')].filter((li) => /Checking availability/.test(li.textContent)).length,
    gets: document.querySelectorAll('#title-dialog[open] [data-ep] [data-ep-action][data-row="get"]').length,
    rows: document.querySelectorAll('#title-dialog[open] [data-ep]').length };
};

test('a download check that never answers: the show page stops checking and its rows work', { skip, timeout: 90000 }, async () => {
  let answer;
  const held = new Promise((r) => { answer = r; });
  const b = await launch({ viewport: { width: 1280, height: 800 }, timeout: 40000, answers: {
    [`/api/entertainment/title/series/${SHOW.id}`]: SHOW,
    [`${BASE}?library=true`]: { ...NOTHING, partial: true },
    [BASE]: () => held.then(() => FULL),
  } });
  try {
    await b.open(`#/title/series/${SHOW.id}`);
    await b.waitFor(() => /Checking downloads/.test(document.querySelector('#title-dialog[open] .season-completion')?.textContent ?? ''),
      { what: 'the library half, while downloads are checked' });
    const before = await b.evaluate(page);
    assert.equal(before.spinning, true, 'the line spins while the check runs');
    assert.equal(before.rows, 3);
    // Before the fix this never came: "Checking downloads…" and "Checking availability…" stayed.
    await b.waitFor(() => document.querySelector('#title-dialog[open] .season-completion')?.textContent.trim() === 'Download status is unavailable',
      { what: 'the line to say the download status is unavailable' });
    const after = await b.evaluate(page);
    assert.deepEqual(after, { counts: 'Download status is unavailable', spinning: false, checking: 0, gets: 3, rows: 3 },
      'no spinner, no row still checking, every row has its Get & play');
    // The ask was kept: its answer, when it comes, is the page's.
    answer();
    await b.waitFor(() => !/unavailable/.test(document.querySelector('#title-dialog[open] .season-completion')?.textContent ?? 'unavailable'),
      { what: 'the late answer to land' });
    assert.equal((await b.evaluate(page)).spinning, false);
    assert.equal(b.requests.filter((r) => r.path === BASE && !/library=true/.test(r.query)).length, 1, 'one full ask, kept open');
    assert.deepEqual(await b.errors(), []);
  } catch (error) {
    console.log(await b.errors(), b.requests.map((r) => r.path + r.query), await b.evaluate(page));
    throw error;
  } finally {
    await b.close();
  }
});
