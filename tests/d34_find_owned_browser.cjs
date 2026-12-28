'use strict';
// Day 34 find what you own (docs/UI.md "Day 34: find what you own"; the blind test's "find a film you already own").
// Real Chrome (tests/sheet_browser.js) draws the real page; every API answer is the test's. The same checks run in
// Playwright's WebKit in tests/d34_find_owned_webkit.py (a manual gate; this file is the CI one).
// R  the results page: your own film is the first group at phone, desktop and TV widths, however late the catalog's
//    answers come, a late group is added below and nothing moves under it; its card names it when no picture is found
// T  a tap during a late answer opens what was under the finger when it was pressed, never the row that slid in
// H  Home's row of what you own holds a film the catalog has no title for, with a card that names it, and never a name
//    the server's adult name rule flagged (review of #473)
// L  a slow library holds no catalog group back; once catalog cards are on screen it comes in below them, so nothing
//    moves, whether the page was pressed, a mouse rests on it, or nothing at all (day 44: a phone's finger aims without
//    a press; before, it came in first and pushed the rows down; review of #473)
// A  day 44 (docs/UI.md "Day 44: nothing you aim at moves"): a finger aims at the first film while the library is out;
//    the library answers, then the finger lands where it aimed. It opens the film it aimed at, at phone and desktop
//    size, and a film you own (the library's answer marks it) opens your copy: Play, not Get & play
// F  day 49 (docs/UI.md "Day 49: a library a moment late still goes first"): the library answers right after the catalog,
//    before anyone could aim at a catalog card (SEARCH_AIM_MS): your film is still the first group, at phone and desktop
//    size (before: it went last, and a Tab walk or a scroll met every catalog card first; tests/mix_search.cjs)
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d34_find_owned_browser.cjs. Skipped without Chrome or Chromium.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const WIDTHS = [{ name: 'phone', width: 390, height: 844, mobile: true }, { name: 'desktop', width: 1280, height: 800 },
  { name: 'tv', width: 1920, height: 1080 }];

// An owned film no catalog lists: a name on a file, nothing more.
const OWN = { key: 'movie:100', kind: 'movie', name: 'Sintel', year: '2010', title: null, file_count: 1, size: 1e6, mtime: 1e9, added_by: null,
  files: [{ media: { id: 100, title: 'Sintel.2010.mkv', kind: 'video', mime: 'video/x-matroska', size: 1e6, mtime: 1e9, rel_path: 'Sintel.2010.mkv', has_poster: false } }],
  summary: { ready: 1, missing: 0 } };
const hit = (id, title, extra = {}) => ({ id, kind: 'movie', title, year: '2011', poster: null, description: '', genres: [], ...extra });
const library = (items) => ({ items, total: items.length, page: 1, page_size: 24 });
// The catalog answers: one movie, one show, as a person's fuzzy neighbours of the name.
const catalog = (movies, shows = []) => (req) => ({ items: new URLSearchParams(req.query).get('kind') === 'movie' ? movies : shows, corrected: null });

// The page's hold (SEARCH_HOLD_MS, 1.5 s) stretched to a minute: groups held for the library would not show in the wait
// for them, whatever the machine's speed (no wall-clock bound; the timing lint).
const STRETCH = 'const st = window.setTimeout; window.setTimeout = (f, ms, ...a) => st(f, ms === 1500 ? 60000 : ms, ...a);';
// After the cards' fade, ten frames still; the card's top.
async function still(sel) {
  const at = () => document.querySelector(sel).getBoundingClientRect().top;
  for (let same = 0, last = at(); same < 10;) {
    await new Promise((r) => requestAnimationFrame(r));
    const now = at();
    same = now === last ? same + 1 : 0;
    last = now;
  }
  return at();
}
// A person's eye-to-finger time after the cards stand still, well over the page's SEARCH_AIM_MS (300 ms): the cards on
// screen now count as aimed at. A wait on the page's own clock, no timer (the timing lint).
async function aimed(b) {
  const t0 = await b.evaluate(() => performance.now());
  await b.waitFor((t) => performance.now() > t + 1000, { what: 'an eye-to-finger time' }, t0);
}
// F's page clock (Date.now) runs 20 times slower, so the library's answer a moment after the catalog's is inside
// SEARCH_AIM_MS however slow the machine is (no wall-clock bound; the timing lint).
const SLOW_CLOCK = 'const n = Date.now, t0 = n(); Date.now = () => t0 + Math.floor((n() - t0) / 20);';
const sections = () => [...document.querySelectorAll('#search-results .search-group')].filter((s) => !s.hidden).map((s) => s.getAttribute('aria-label'));

for (const w of WIDTHS) {
  test(`R. at ${w.name} width your own film is the first group, a late catalog group is added below, with no errors`, { skip }, async () => {
    let release;
    const late = new Promise((r) => { release = r; });
    const b = await launch({ viewport: { width: w.width, height: w.height }, mobile: !!w.mobile, answers: {
      '/api/library': (req) => (new URLSearchParams(req.query).get('q') ? library([OWN]) : library([OWN])),
      // The movie group answers after the hold (1.5 s) is up: the page is placed without it, then adds it.
      '/api/entertainment/catalog': async (req) => {
        if (new URLSearchParams(req.query).get('kind') === 'movie') await late;
        return catalog([hit('tt1', 'Single Street')], [hit('tt2', 'Sintel Wanderers', { kind: 'series' })])(req);
      },
    } });
    try {
      await b.open('#/search?q=Sintel');
      await b.waitFor(() => document.querySelector('#search-results .search-group[aria-label="In your library"]:not([hidden]) .collection-film'), { what: 'your film', timeout: 8000 });
      const first = await b.evaluate(sections);
      assert.equal(first[0], 'In your library', `your film is first: ${first}`);
      // Let the first card come in (its fade) and hold still for ten frames before looking at where it stands.
      await b.evaluate(async () => {
        const top = () => document.querySelector('#search-results .search-group .card').getBoundingClientRect().top;
        for (let same = 0, last = top(); same < 10;) {
          await new Promise((r) => requestAnimationFrame(r));
          const now = top();
          same = now === last ? same + 1 : 0;
          last = now;
        }
      });
      const before = await b.evaluate(() => { const c = document.querySelector('#search-results .search-group .card'); return { top: c.getBoundingClientRect().top, name: c.textContent }; });
      assert.match(before.name, /Sintel/);
      release();
      await b.waitFor(() => [...document.querySelectorAll('#search-results .search-group')].some((s) => s.getAttribute('aria-label') === 'Movies' && s.querySelector('.card')), { what: 'the late Movies group' });
      const after = await b.evaluate(() => ({ order: [...document.querySelectorAll('#search-results .search-group')].filter((s) => !s.hidden).map((s) => s.getAttribute('aria-label')),
        top: document.querySelector('#search-results .search-group .card').getBoundingClientRect().top }));
      assert.equal(after.order[0], 'In your library', `still first: ${after.order}`);
      assert.equal(after.top, before.top, 'the first card did not move when the late group came');
      // No picture was found for it: the tile says what it is, and is not a bare grey box.
      const tile = await b.evaluate(() => document.querySelector('#search-results .collection-film .poster-fallback')?.textContent.trim());
      assert.equal(tile, 'Sintel');
      assert.equal(await b.evaluate(() => document.querySelector('#search-results .search-respelled').hidden), true, 'nothing was respelled');
      assert.deepEqual(await b.errors(), []);
    } finally { release(); await b.close(); }
  });
}

test('T. a tap during a late answer opens the row that was under the finger, not the one that slid up', { skip }, async () => {
  let release;
  const held = new Promise((r) => { release = r; });
  const b = await launch({ viewport: { width: 1280, height: 800 }, answers: {
    // The index lists a film the Library has since lost: its row goes when the Library's own answer comes (review of #116).
    '/api/entertainment/suggest': { movie: [], series: [], library: [{ key: 'movie:9', kind: 'movie', name: 'Stale Film', year: '', title: null, ready: true }] },
    '/api/entertainment/catalog': catalog([hit('tt77', 'Stranger Picture', { match: 'prefix' })]),
    '/api/library': async () => { await held; return library([]); },
    '/api/entertainment/title/movie/tt77': { ...hit('tt77', 'Stranger Picture'), cast: [], directors: [], trailer: null },
    '/api/entertainment/availability/movie/tt77': { partial: false, local: [], downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1', summary: null },
  } });
  try {
    await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 1 });
    await b.open('#/home');
    await b.click('#global-q');
    for (const ch of 'sta') await b.key(ch);
    await b.waitFor(() => [...document.querySelectorAll('.suggest-option:not(.suggest-all)')].map((o) => o.textContent).join('|').includes('Stale Film'), { what: 'the local row' });
    await b.waitFor(() => [...document.querySelectorAll('.suggest-option:not(.suggest-all)')].map((o) => o.textContent).join('|').includes('Stranger Picture'), { what: 'the catalog row' });
    const at = await b.evaluate(() => { const o = [...document.querySelectorAll('.suggest-option')].find((x) => x.textContent.includes('Stale Film')); const r = o.getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; });
    await b.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ ...at, id: 1 }] });
    // The Library answers while the finger is down: the row under it goes, and the next one is there.
    release();
    await b.waitFor(() => ![...document.querySelectorAll('.suggest-option')].some((o) => o.textContent.includes('Stale Film')), { what: 'the row to go' });
    await b.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
    await wait(1200);
    const seen = await b.evaluate(() => ({ hash: location.hash, sheet: !!document.querySelector('#title-dialog[open]') }));
    assert.equal(seen.sheet, false, 'the stranger did not open');
    assert.match(decodeURIComponent(seen.hash).replace('+', ' '), /^#\/library\?q=Stale Film$/, `the pressed row was acted on: ${seen.hash}`);
    assert.deepEqual(await b.errors(), []);
  } finally { release(); await b.close(); }
});

test('H. Home has a row of what you own, with a film the catalog has no title for, named on its card', { skip }, async () => {
  const flagged = { ...OWN, key: 'movie:101', name: 'Flagged Name', adult: true, files: [{ media: { ...OWN.files[0].media, id: 101 } }] };
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers: { '/api/library': library([flagged, OWN]),
    '/api/entertainment/recommendations': { hero: null, for_you: [hit('tt5', 'A Pick')], explore: [], personalized: true, stale: false } } });
  try {
    await b.open('#/home');
    await b.waitFor(() => [...document.querySelectorAll('#home-shelves .shelf')].some((s) => s.getAttribute('aria-label') === 'Your library' && s.querySelector('.card')), { what: 'the row' });
    const card = await b.evaluate(() => document.querySelector('#home-shelves .shelf[aria-label="Your library"] .card').textContent.replace(/\s+/g, ' ').trim());
    assert.match(card, /Sintel/);
    const row = await b.evaluate(() => document.querySelector('#home-shelves .shelf[aria-label="Your library"]').textContent);
    assert.doesNotMatch(row, /Flagged Name/, 'a flagged name is not on Home');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

for (const mode of ['still', 'press', 'hover']) {
  test(`L. a slow library holds no catalog group back, and comes in below with nothing moved (${mode === 'still' ? 'nothing pressed' : `after a ${mode}`})`, { skip }, async () => {
    let release;
    const late = new Promise((r) => { release = r; });
    const b = await launch({ viewport: { width: 1280, height: 800 }, answers: {
      '/api/library': async () => { await late; return library([OWN]); },
      '/api/entertainment/catalog': catalog([hit('tt1', 'Single Street')], [hit('tt2', 'Sintel Wanderers', { kind: 'series' })]),
    } });
    try {
      await b.send('Page.addScriptToEvaluateOnNewDocument', { source: STRETCH });
      await b.open('#/search?q=Sintel');
      await b.waitFor(() => ['Movies', 'TV Shows'].every((l) => document.querySelector(`#search-results .search-group[aria-label="${l}"]:not([hidden]) .card:not(.is-skeleton)`)), { what: 'the catalog groups while the library is out', timeout: 10000 });
      const card = '#search-results .search-group:not([hidden]) .card';
      if (mode === 'press') await b.evaluate(() => document.querySelector('#search-results').dispatchEvent(new PointerEvent('pointerdown', { bubbles: true })));
      if (mode === 'hover') {
        const at = await b.evaluate(() => { const r = document.querySelector('#search-results .search-group:not([hidden]) .card').getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; });
        await b.send('Input.dispatchMouseEvent', { type: 'mouseMoved', ...at });
      }
      const top = await b.evaluate(still, card);
      await aimed(b);
      release();
      await b.waitFor(() => document.querySelector('#search-results .search-group[aria-label="In your library"]:not([hidden]) .collection-film'), { what: 'your film' });
      const order = await b.evaluate(sections);
      assert.equal(order.at(-1), 'In your library', `${order}`);
      assert.equal(await b.evaluate((sel) => document.querySelector(sel).getBoundingClientRect().top, card), top, `nothing moved (${mode}); before day 44 an unpressed page put the library first`);
      assert.deepEqual(await b.errors(), []);
    } finally { release(); await b.close(); }
  });
}

// Day 44 A: many catalog cards, a library that answers only when the test says, and a tap that lands after it answered.
const OWNED = { ...OWN, key: 'movie:110', name: 'Sintel Street', title: { id: 'tt11', kind: 'movie', title: 'Sintel Street', year: '2011' },
  files: [{ media: { ...OWN.files[0].media, id: 110 } }] };
const COPY = { media: { id: 110, title: 'x.mkv', rel_path: 'x.mkv', kind: 'video', size: 1e9, browser_playable: true, mime: 'video/mp4' },
  season: null, episodes: [], position: 0, duration: 0, added_by: null };
const NONE = { partial: false, local: [], downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1', summary: null };
for (const w of WIDTHS.slice(0, 2)) {
  for (const own of [false, true]) {
    test(`A. at ${w.name} size a tap that lands after a late library answer opens the ${own ? 'film you own, as your copy' : 'film aimed at'}`, { skip }, async () => {
      let release;
      const late = new Promise((r) => { release = r; });
      const movies = Array.from({ length: 12 }, (_, i) => hit(`tt${11 + i}`, `Sintel Street ${i ? i + 1 : ''}`.trim()));
      const shows = Array.from({ length: 8 }, (_, i) => hit(`tt${41 + i}`, `Sintel Show ${i + 1}`, { kind: 'series' }));
      const answers = {
        '/api/library': async () => { await late; return library(own ? [OWNED] : [{ ...OWN, name: 'Sintel Home' }]); },
        '/api/entertainment/catalog': catalog(movies, shows),
        '/api/entertainment/title/movie/tt11': { ...movies[0], cast: [], directors: [], trailer: null },
        '/api/entertainment/availability/movie/tt11': own ? { ...NONE, local: [COPY] } : NONE,
      };
      const b = await launch({ viewport: { width: w.width, height: w.height }, mobile: !!w.mobile, answers });
      try {
        await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 1 });
        await b.send('Page.addScriptToEvaluateOnNewDocument', { source: STRETCH });
        await b.open('#/search?q=Sintel');
        await b.waitFor(() => ['Movies', 'TV Shows'].every((l) => document.querySelector(`#search-results .search-group[aria-label="${l}"]:not([hidden]) .card:not(.is-skeleton)`)), { what: 'the catalog groups while the library is out', timeout: 10000 });
        const first = '#search-results .search-group[aria-label="Movies"] .card';
        await b.evaluate(still, first);
        await aimed(b);
        // Where the finger aims: the middle of the first film, and what is there now.
        const aim = await b.evaluate((sel) => { const r = document.querySelector(sel).getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2, label: document.querySelector(sel).getAttribute('aria-label') }; }, first);
        assert.equal(aim.label, 'Sintel Street, 2011');
        release();
        await b.waitFor(() => document.querySelector('#search-results .search-group[aria-label="In your library"]:not([hidden]) .card'), { what: 'the late library' });
        await b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
        const under = await b.evaluate((at) => (document.elementFromPoint(at.x, at.y)?.closest('.card')?.getAttribute('aria-label') ?? '').replace(/, in your library$/, '') || null, aim);
        // markOwned may badge the very card aimed at (its label gains ", in your library"): that is the same card, not a move.
        assert.equal(under, aim.label, 'the film aimed at is still under the finger (before day 44 the library pushed it down)');
        await b.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: aim.x, y: aim.y, id: 1 }] });
        await b.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
        await b.waitFor(() => document.querySelector('#title-dialog[open] #title-dialog-heading')?.textContent.trim(), { what: 'the sheet' });
        assert.equal(await b.evaluate(() => document.querySelector('#title-dialog-heading').textContent.trim()), 'Sintel Street', 'the sheet of the film aimed at');
        if (own) {
          await b.waitFor(() => /^(Play|Resume)/.test(document.querySelector('#title-dialog[open] .primary-slot button:not(.is-pending)')?.textContent.trim() ?? ''), { what: 'Play on your copy' });
        }
        assert.deepEqual(await b.errors(), []);
      } finally { release(); await b.close(); }
    });
  }
}

// Day 49 F: the library is served right after the catalog (it waits for the catalog's answers to go out).
for (const w of WIDTHS.slice(0, 2)) {
  test(`F. at ${w.name} size a library that answers a moment after the catalog is still the first group`, { skip }, async () => {
    let served;
    const catalogOut = new Promise((r) => { served = r; });
    let kinds = 0;
    const b = await launch({ viewport: { width: w.width, height: w.height }, mobile: !!w.mobile, answers: {
      '/api/library': async () => { await catalogOut; return library([{ ...OWN, name: 'Sintel Home' }]); },
      '/api/entertainment/catalog': (req) => {
        if (++kinds === 2) served();
        return catalog(Array.from({ length: 8 }, (_, i) => hit(`tt${11 + i}`, `Sintel Street ${i + 1}`)),
          Array.from({ length: 8 }, (_, i) => hit(`tt${41 + i}`, `Sintel Show ${i + 1}`, { kind: 'series' })))(req);
      },
    } });
    try {
      await b.send('Page.addScriptToEvaluateOnNewDocument', { source: SLOW_CLOCK });
      await b.open('#/search?q=Sintel');
      await b.waitFor(() => ['Movies', 'TV Shows', 'In your library'].every((l) => document.querySelector(`#search-results .search-group[aria-label="${l}"]:not([hidden]) .card:not(.is-skeleton)`)), { what: 'all three groups', timeout: 10000 });
      const order = await b.evaluate(sections);
      assert.equal(order[0], 'In your library', `your film is first: ${order} (before day 49 a library a moment late went last)`);
      assert.deepEqual(await b.errors(), []);
    } finally { served(); await b.close(); }
  });
}
