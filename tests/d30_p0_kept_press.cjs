'use strict';
// Day 30 P0 (docs/PLAY-NOW.md "Day 30 P0: a kept tap doesn't wait for the catalog"): with a slow catalog
// (promises.sh --only 2 --slow-catalog 25) search -> Get & play took ~25 s on 34239e5 (first frame 24.77 s), and the
// gate's log said "a play() refused 1× by the press rule". A tap on Play's waiting button (#353, round 10 area 2) was
// kept and pressed only once the title's full details arrived, and the catalog gave them 25 s late. Now it is pressed as
// soon as the library has answered and Play knows what it plays (the card's id and type, the episode if known), and
// #353's guarantees hold: exactly one press, the tap never lost, no second press when the details arrive.
// The real web app in headless Chrome (tests/sheet_browser.js), every API answered here.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d30_p0_kept_press.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const ID = 'tt0369339';
const TITLE = { id: ID, kind: 'movie', title: 'Collateral', year: '2004', description: 'A cab driver.', poster: null,
  backdrop: null, rating: '', runtime: '120 min', genres: [], cast: [], directors: [], country: '', popularity: 5,
  adult: false, trailer: null, episodes: [], disambiguator: null };
const MEDIA = { id: 42, title: 'Collateral.2004.mkv', rel_path: 'Films/Collateral.2004.mkv', kind: 'video', size: 2e9,
  browser_playable: true, mime: 'video/mp4' };
const OWNED = { local: [{ media: MEDIA, season: null, episodes: [], position: 0, duration: 0, added_by: null }], downloads: [],
  downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1' };
const NOTHING = { local: [], downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1' };
const PRIMARY = '#title-dialog[open] .hero-actions .btn-primary';
const CATALOG_S = 25; // the gate's --slow-catalog 25
const later = (ms, body) => () => new Promise((r) => setTimeout(() => r(body), ms));

for (const [name, avail] of [['a film on the NAS (Play)', OWNED], ['a film to get (Get & play)', NOTHING]]) {
  test(`P0: ${name}, the catalog ${CATALOG_S} s late: a tap on the waiting button reaches the player in seconds, once`, { skip }, async () => {
    const b = await launch({
      answers: {
        [`/api/entertainment/title/movie/${ID}`]: later(CATALOG_S * 1000, TITLE),
        [`/api/entertainment/availability/movie/${ID}`]: later(800, avail),
        '/api/entertainment/catalog': (req) => ({ items: /kind=movie/.test(req.query) ? [{ ...TITLE, runtime: undefined }] : [], has_more: false,
          total: /kind=movie/.test(req.query) ? 1 : 0, total_exact: true, errors: [], corrected: null }),
        '/api/entertainment/suggest': { movie: [], series: [], library: [], ready: true },
      },
      storage: { 'clearstream.rights.sbx-member': '1' }, // the rights question answered on this device before
    });
    try {
      await b.open('#/search?q=collateral');
      await b.click('#search-results .search-group .card:not(.is-skeleton)');
      await b.evaluate(() => {
        window.playerOpens = 0;
        new MutationObserver(() => { if (document.querySelector('#player-dialog').open) window.playerOpens += 1; })
          .observe(document.querySelector('#player-dialog'), { attributes: true, attributeFilter: ['open'] });
      });
      await b.waitFor((sel) => document.querySelector(sel)?.classList.contains('is-pending'), { what: 'the waiting button' }, PRIMARY);
      const tapped = Date.now();
      await b.click(`${PRIMARY}.is-pending`);
      assert.equal(await b.evaluate((sel) => document.querySelector(sel)?.classList.contains('is-pending'), PRIMARY), true,
        'the tap landed while the button was still waiting (else this test checks nothing)');
      await b.waitFor(() => window.playerOpens > 0, { what: `the player (before: only once the details came, ${CATALOG_S} s)`, timeout: 15000 });
      const took = (Date.now() - tapped) / 1000;
      assert.ok(took < 5, `the player ${took.toFixed(1)} s after the tap (before: ${CATALOG_S} s; the press rule refuses play() after 5 s)`);
      // The details arrive later (CATALOG_S after the sheet opened) and redraw the sheet: no second press.
      await new Promise((r) => setTimeout(r, Math.max(1000, CATALOG_S * 1000 + 2000 - (Date.now() - tapped))));
      assert.equal(await b.evaluate(() => window.playerOpens), 1, 'exactly one press, also after the details arrived');
    } finally {
      await b.close();
    }
  });
}

// A show with an episode under way: the library names it (S1 E2), so Play knows it before the episode list comes.
const SHOW = { id: 'tt0903747', kind: 'series', title: 'Breaking Bad', year: '2008', description: 'A teacher.', poster: null,
  backdrop: null, rating: '', runtime: '47 min', genres: [], cast: [], directors: [], country: '', popularity: 5, adult: false,
  trailer: null, disambiguator: null,
  episodes: [1, 2, 3].map((episode) => ({ season: 1, episode, title: `E${episode}`, released: '2008-01-20T00:00:00Z', overview: '', still: null })) };
const EPISODE = { id: 43, title: 'Breaking.Bad.S01E02.mkv', rel_path: 'TV/Breaking.Bad.S01E02.mkv', kind: 'video', size: 1e9,
  browser_playable: true, mime: 'video/mp4' };
const UNDER_WAY = { ...NOTHING, episodes: [], summary: null,
  local: [{ media: EPISODE, season: 1, episodes: [2], position: 900, duration: 2800, played_at: Date.now() / 1000 - 3600, added_by: null }] };
test(`P0: a show with S1 E2 under way, the catalog ${CATALOG_S} s late: the waiting button's tap resumes it in seconds, once`, { skip }, async () => {
  const b = await launch({ answers: {
    [`/api/entertainment/title/series/${SHOW.id}`]: later(CATALOG_S * 1000, SHOW),
    [`/api/entertainment/availability/series/${SHOW.id}`]: later(800, UNDER_WAY),
    '/api/entertainment/catalog': (req) => ({ items: /kind=series/.test(req.query) ? [{ ...SHOW, episodes: undefined, runtime: undefined }] : [],
      has_more: false, total: /kind=series/.test(req.query) ? 1 : 0, total_exact: true, errors: [], corrected: null }),
    '/api/entertainment/suggest': { movie: [], series: [], library: [], ready: true },
  } });
  try {
    await b.open('#/search?q=breaking');
    await b.click('#search-results .search-group .card:not(.is-skeleton)');
    await b.evaluate(() => {
      window.playerOpens = 0;
      new MutationObserver(() => { if (document.querySelector('#player-dialog').open) window.playerOpens += 1; })
        .observe(document.querySelector('#player-dialog'), { attributes: true, attributeFilter: ['open'] });
    });
    await b.waitFor((sel) => document.querySelector(sel)?.classList.contains('is-pending'), { what: 'the waiting button' }, PRIMARY);
    const tapped = Date.now();
    await b.click(`${PRIMARY}.is-pending`);
    await b.waitFor(() => window.playerOpens > 0, { what: 'the player (before: only once the episode list came)', timeout: 15000 });
    assert.ok((Date.now() - tapped) / 1000 < 5, 'in seconds');
    assert.ok(b.requests.some((r) => r.path.startsWith('/api/media/43/')), 'it plays S1 E2, the episode under way (file 43)');
    await new Promise((r) => setTimeout(r, Math.max(1000, CATALOG_S * 1000 + 2000 - (Date.now() - tapped))));
    assert.equal(await b.evaluate(() => window.playerOpens), 1, 'exactly one press, also after the episode list arrived');
  } finally {
    await b.close();
  }
});
