'use strict';
// Day 37 (docs/UI.md "Day 37: search owns the screen"): on a phone, an open search owns the screen. Home's sticky genre
// pills drew over the suggestions (the owner, on the iPhone app). Real Chrome, the real web app, API answers canned.
// The second engine (WebKit) and the screenshots: tests/d37_search_overlay_engines.py.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d37_search_overlay.cjs
// Fail-before on base: CS_STATIC_DIR=<base app/static> LANG=en_US.UTF-8 TZ=UTC node --test tests/d37_search_overlay.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const svg = (c) => `data:image/svg+xml,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="300" height="450"><rect width="300" height="450" fill="${c}"/></svg>`)}`;
const HERO = { id: 'tt0000001', kind: 'series', title: 'Red Planet Hour', year: '2020', rating: '8.1', runtime: '45 min', description: 'A show.',
  poster: svg('#a01'), backdrop: svg('#e22'), genres: ['Sci-Fi'], cast: [], directors: [], country: '', episodes: [], trailer: null, reason: 'Popular' };
const PICKS = [1, 2, 3, 4, 5, 6].map((n) => ({ ...HERO, id: `tt00001${n}`, title: `Pick ${n}`, backdrop: null, poster: svg('#234') }));
const HITS = {
  movie: [{ id: 'tt100', kind: 'movie', title: 'Mr. Nobody', year: '2009', poster: null, match: 'prefix', popularity: 5 }],
  series: [{ id: 'tt200', kind: 'series', title: 'Mr. Robot', year: '2015', poster: null, match: 'prefix', popularity: 9 },
    { id: 'tt201', kind: 'series', title: 'Mr Halfway', year: '2018', poster: null, match: 'prefix', popularity: 4 }],
  library: [],
};
const answers = {
  '/api/entertainment/recommendations': { hero: HERO, for_you: PICKS, explore: PICKS, personalized: true, stale: false },
  '/api/playback': [{ media: { id: 7, title: 'Show.S01E05.mkv', kind: 'video', mime: 'video/x-matroska', size: 1, mtime: 1 }, position: 400,
    duration: 1300, played_at: Date.now() / 1000 - 240, display: { title: 'Cartoon Show', subtitle: 'S1 E5 · An Episode', kind: 'series', title_id: 'tt0000009' } }],
  '/api/entertainment/suggest': HITS,
  '/api/entertainment/catalog': (req) => ({ items: HITS[new URLSearchParams(req.query).get('kind')] ?? [], corrected: null }),
};

// The open list's area on a grid: what is on top at each point that isn't the list; and the backdrop's state.
const probe = () => {
  const list = document.querySelector('#search-suggest'), r = list.getBoundingClientRect(), misses = [];
  for (let y = r.top + 4; y < r.bottom - 4; y += 12) for (let x = r.left + 4; x < r.right - 4; x += 12) {
    const el = document.elementFromPoint(x, y);
    if (!list.contains(el)) misses.push(`${el?.tagName}.${el?.className}`);
  }
  const scrim = document.querySelector('.search-scrim'), cs = scrim && getComputedStyle(scrim);
  return { open: !list.hidden, bottom: r.bottom, misses: [...new Set(misses)], scrim: cs?.display ?? 'missing',
    backdrop: cs ? cs.backdropFilter || cs.webkitBackdropFilter : '', image: cs?.backgroundImage ?? '' };
};

async function typeInSearch(b) {
  await b.click('#global-q');
  for (const k of 'mr') await b.key(k);
  await b.waitFor(() => document.querySelector('#search-suggest:not([hidden]) [role=option]'), { what: 'the suggestions' });
}

for (const width of [320, 390, 430]) {
  test(`${width} px phone: nothing on Home sits over the open suggestions; Home recedes behind a blurred, grained backdrop; a tap on it leaves search`, { skip }, async () => {
    const b = await launch({ viewport: { width, height: 844 }, mobile: true, answers });
    try {
      await b.open('#/home');
      await b.waitFor(() => document.querySelector('.view-home .home-chips .chip') && document.querySelector('.continue-wrap'), { what: 'Home with pills and Continue' });
      // Settled: while Home's entry animation runs, the view is a stacking context of its own and holds the pills under the
      // list for that moment; the owner sees the page at rest.
      await b.waitFor(() => { const v = getComputedStyle(document.querySelector('#view-home')); return v.opacity === '1' && v.transform === 'none'; }, { what: 'Home at rest' });
      await typeInSearch(b);
      const p = await b.evaluate(probe);
      assert.ok(p.open);
      assert.deepEqual(p.misses, [], 'every point over the suggestions hits the suggestions');
      assert.equal(p.scrim, 'block', 'the backdrop is on');
      assert.match(p.backdrop, /blur/);
      assert.match(p.image, /grain/);
      // A tap on the backdrop (under the list, over Home's rows) leaves search and opens nothing behind it.
      // Near the screen's foot: a late answer still grows the list, so a point just under it can become a row.
      for (const type of ['mousePressed', 'mouseReleased']) await b.send('Input.dispatchMouseEvent', { type, x: width / 2, y: 844 - 44, button: 'left', clickCount: 1 });
      await b.waitFor(() => document.activeElement?.id !== 'global-q' && document.querySelector('#search-suggest').hidden, { what: 'search left' });
      assert.deepEqual(await b.evaluate(() => ({ scrim: getComputedStyle(document.querySelector('.search-scrim')).display, hash: location.hash,
        dialog: !!document.querySelector('dialog[open]') })), { scrim: 'none', hash: '#/home', dialog: false });
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  });
}

// The desk's review of r2: every way out of search on a phone takes the backdrop with it. A tap straight after the last key
// (inside SUGGEST_WAIT_MS: the pending lookup reopened the list and left a dead blurred layer), "See all", one Escape, a
// page change, and a title opened from the list and closed again (its sheet gave the box its focus back, and the backdrop).
test('390 px phone: a quick tap, See all, Escape, a page change and a picked title each leave no backdrop behind', { skip }, async () => {
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers });
  const gone = () => ({ scrim: getComputedStyle(document.querySelector('.search-scrim')).display, inBox: document.activeElement?.id === 'global-q',
    open: !document.querySelector('#search-suggest').hidden });
  const settled = () => b.evaluate(() => new Promise((r) => setTimeout(r, 1000))); // past SUGGEST_WAIT_MS and the lookups
  const again = async () => { await b.evaluate(() => { document.querySelector('#global-q').value = ''; }); await typeInSearch(b); }; // a fresh "mr"
  const tapBackdrop = async () => {
    for (const type of ['mousePressed', 'mouseReleased']) await b.send('Input.dispatchMouseEvent', { type, x: 195, y: 844 - 44, button: 'left', clickCount: 1 });
  };
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('.continue-wrap'), { what: 'Home' });
    await b.waitFor(() => { const v = getComputedStyle(document.querySelector('#view-home')); return v.opacity === '1' && v.transform === 'none'; }, { what: 'Home at rest' });
    await b.click('#global-q');
    for (const k of 'mr') await b.key(k);
    await tapBackdrop(); // no wait: the lookup is still pending
    await settled();
    assert.deepEqual(await b.evaluate(gone), { scrim: 'none', inBox: false, open: false }, 'a quick tap away leaves search for good');

    await again();
    await b.key('Escape');
    assert.deepEqual(await b.evaluate(gone), { scrim: 'none', inBox: false, open: false }, 'one Escape leaves search on a phone');

    await again();
    await b.waitFor(() => document.querySelector('#search-suggest [role=option]:not(.suggest-all)'), { what: 'a title in the list' });
    await b.click('#search-suggest [role=option]:not(.suggest-all)');
    await b.waitFor(() => document.querySelector('#title-dialog[open]'), { what: 'the title sheet' });
    await b.evaluate(() => document.querySelector('#title-dialog').close());
    await settled();
    assert.deepEqual(await b.evaluate(gone), { scrim: 'none', inBox: false, open: false }, 'a closed title gives Home back, not the backdrop');
    assert.equal(await b.evaluate(() => document.activeElement?.id), 'main', 'its focus goes to the page, not to <body>');

    await again();
    await b.evaluate(() => { location.hash = '#/movies'; }); // a page change (Back) with words in the box
    await settled();
    assert.deepEqual(await b.evaluate(gone), { scrim: 'none', inBox: false, open: false }, 'a page change leaves search on a phone');
    await b.evaluate(() => { location.hash = '#/home'; });
    await b.waitFor(() => document.querySelector('.continue-wrap') && !document.querySelector('#view-home').hidden, { what: 'Home again' });

    await again();
    await b.click('#search-suggest .suggest-all');
    await b.waitFor(() => location.hash.startsWith('#/search'), { what: 'the results page' });
    await settled();
    assert.deepEqual(await b.evaluate(gone), { scrim: 'none', inBox: false, open: false }, 'See all shows the results unblurred');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

// #550 r3's 20x (16/20): a late answer redrew the list while a finger aimed or pressed. The library's answer is held back
// here (its group shows "· Searching…" meanwhile) and let go at the moment that matters, so each case is exact.
const holdLibrary = () => {
  let go;
  const held = new Promise((r) => { go = r; });
  return { go: () => go({ items: [] }), answers: { ...answers, '/api/library': (req) => (req.query.includes('q=') ? held : { items: [] }) } };
};
async function searchWithLibraryHeld(b) {
  await b.open('#/home');
  await b.waitFor(() => document.querySelector('.continue-wrap'), { what: 'Home' });
  await b.waitFor(() => { const v = getComputedStyle(document.querySelector('#view-home')); return v.opacity === '1' && v.transform === 'none'; }, { what: 'Home at rest' });
  await typeInSearch(b);
  await b.waitFor(() => document.querySelector('#search-suggest [role=option]:not(.suggest-all)') && [...document.querySelectorAll('#search-suggest .suggest-head')]
    .some((h) => /Searching/.test(h.textContent)), { what: 'a title, and a group still searching' });
  return b.evaluate(() => {
    const at = (el) => { const r = el.getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; };
    const title = document.querySelector('#search-suggest [role=option]:not(.suggest-all)');
    return { all: at(document.querySelector('#search-suggest .suggest-all')), title: at(title), name: title.querySelector('.suggest-text > span').textContent };
  });
}
const mouse = (b, type, p) => b.send('Input.dispatchMouseEvent', { type, ...p, button: 'left', clickCount: 1 });

test('390 px phone: a late answer moves nothing a finger is aiming at; See all and a title stay where they were seen', { skip }, async () => {
  const hold = holdLibrary();
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers: hold.answers });
  try {
    const seen = await searchWithLibraryHeld(b);
    hold.go();
    await b.waitFor(() => ![...document.querySelectorAll('#search-suggest .suggest-head')].some((h) => /Searching/.test(h.textContent)), { what: 'the late answer drawn' });
    const under = await b.evaluate((seen) => {
      const row = (p) => document.elementFromPoint(p.x, p.y)?.closest('[role=option]');
      return { all: !!row(seen.all)?.classList.contains('suggest-all'), title: row(seen.title)?.querySelector('.suggest-text > span').textContent ?? null };
    }, seen);
    assert.deepEqual(under, { all: true, title: seen.name }, 'each point still holds the row seen there');
    for (const type of ['mousePressed', 'mouseReleased']) await mouse(b, type, seen.all);
    await b.waitFor(() => location.hash.startsWith('#/search'), { what: 'the results page' });
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('390 px phone: a title pressed as a late answer redraws the list opens on release', { skip }, async () => {
  const hold = holdLibrary();
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers: hold.answers });
  try {
    const seen = await searchWithLibraryHeld(b);
    await mouse(b, 'mousePressed', seen.title);
    hold.go();
    await b.waitFor(() => ![...document.querySelectorAll('#search-suggest .suggest-head')].some((h) => /Searching/.test(h.textContent)), { what: 'the late answer drawn' });
    await mouse(b, 'mouseReleased', seen.title);
    await b.waitFor(() => document.querySelector('#title-dialog[open]'), { what: 'the pressed title' });
    assert.equal(seen.name, 'Mr. Robot');
    assert.match(await b.evaluate(() => location.hash), /title=series\/tt200/);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('390 px phone: a sheet\'s own Back landing as someone types again leaves their search alone', { skip }, async () => {
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('.continue-wrap'), { what: 'Home' });
    await typeInSearch(b);
    await b.click('#search-suggest [role=option]:not(.suggest-all)');
    await b.waitFor(() => document.querySelector('#title-dialog[open]'), { what: 'the title sheet' });
    // The sheet's close goes Back; that Back is held until the words are typed again (a slow phone).
    await b.evaluate(() => { window.heldBack = history.back.bind(history); history.back = () => {}; document.querySelector('#title-dialog').close(); });
    await b.evaluate(() => { document.querySelector('#global-q').value = ''; });
    await typeInSearch(b);
    await b.evaluate(() => new Promise((r) => { addEventListener('hashchange', r, { once: true }); window.heldBack(); }));
    assert.deepEqual(await b.evaluate(() => ({ hash: location.hash, inBox: document.activeElement?.id === 'global-q', open: !document.querySelector('#search-suggest').hidden })),
      { hash: '#/home', inBox: true, open: true }, 'still searching, list and all');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('desktop: the suggestions open as before, with no backdrop over the page', { skip }, async () => {
  const b = await launch({ viewport: { width: 1440, height: 900 }, answers });
  try {
    await b.open('#/home');
    await typeInSearch(b);
    const p = await b.evaluate(probe);
    assert.deepEqual(p.misses, []);
    assert.notEqual(p.scrim, 'block', 'no backdrop on a desktop');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});
