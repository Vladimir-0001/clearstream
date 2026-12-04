'use strict';
// Round 13, item 2 in the box (docs/PLAY-NOW.md "Round 13: a typo still finds the library copy"). On the beta with the
// real library, "chernoybl" offered the catalog's Kestrelyn under Movies and TV Shows, but not the family's own copy:
// both catalog groups answered first and filled the box's six rows, and the library's answer (a typo away, now found)
// waited for a next key nobody pressed. Your own copy joins below the six now, under its own head; nothing moves.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d31_typo_box.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const film = (n) => ({ id: `tt100000${n}`, kind: 'movie', title: `Kestrelyn Film ${n}`, year: '2020', poster: null });
const show = (n) => ({ id: `tt200000${n}`, kind: 'series', title: `Kestrelyn Show ${n}`, year: '2021', poster: null });
const TITLE = { id: 'tt8100005', kind: 'series', title: 'Kestrelyn', year: '2019', description: '', poster: null, backdrop: null, logo: null,
  rating: '', runtime: '65 min', genres: [], cast: [], directors: [], trailer: null, country: '', popularity: 1, adult: false, episodes: [] };
const OWN = { key: 'series:tt8100005', kind: 'series', name: 'Kestrelyn', year: '2019', title: TITLE, files: [], file_count: 5, size: 15e9, mtime: 0,
  ready: true, summary: { ready: 5, missing: 0, downloading: 0, upcoming: 0, unknown: 0, total: 5, specials_ready: 0, seasons: 1, complete: true },
  seasons: [], resume: null, added_by: [] };
const catalog = (req) => {
  const items = /kind=movie/.test(req.query) ? [1, 2, 3].map(film) : /kind=series/.test(req.query) ? [1, 2, 3].map(show) : [];
  return { items, has_more: false, total: items.length, total_exact: true, errors: [], corrected: null };
};
const answers = {
  '/api/entertainment/suggest': { movie: [1, 2, 3].map(film), series: [1, 2, 3].map(show), library: [], ready: true },
  '/api/entertainment/catalog': catalog,
  // The library a typo away answers after the catalog (as on the beta).
  '/api/library': (req) => new Promise((r) => setTimeout(() => r(/q=/.test(req.query)
    ? { items: [OWN], total: 1, stats: {}, errors: [], downloads_available: true, naming: false } : { items: [], total: 0, stats: {}, errors: [] }), 1500)),
};

test('a typo\'s library match that answers after the catalog filled the box still shows, below, with no other key', { skip }, async () => {
  const b = await launch({ answers, viewport: { width: 390, height: 844 }, mobile: true });
  try {
    await b.open('#/search');
    // The app's start-up done first, as before a person's first key: once the session check answers, route() moves the
    // focus to #main, and the box draws answers only while it has the focus, so a key typed before that (faster than
    // a person can) was answered into a box that no longer listened: every group "Searching…", on e9de8d04 as here
    // (10 and 4 of 20 runs under load). Waited on the state itself, not on time.
    await b.waitFor(() => document.body.dataset.auth === 'in' && document.activeElement?.id === 'main', { what: 'the start-up\'s focus on #main' });
    await b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
    await b.evaluate(() => {
      const box = document.querySelector('#search-page-q');
      box.focus();
      box.value = 'chernoybl';
      box.dispatchEvent(new Event('input', { bubbles: true }));
    });
    const own = await b.waitFor(() => {
      const list = document.querySelector('#search-page-suggest');
      return [...list.querySelectorAll('.suggest-option')].some((o) => /^Kestrelyn(?! (Film|Show))/.test(o.textContent)) && list.innerText;
    }, { what: 'your own copy (before: it waited for another key)' });
    assert.ok(own, 'your own copy');
    assert.ok(await b.evaluate(() => [...document.querySelectorAll('#search-page-suggest .suggest-head')].some((h) => h.textContent === 'In your library')),
      'under its own head');
    const rows = await b.evaluate(() => [...document.querySelectorAll('#search-page-suggest .suggest-option:not(.suggest-all)')].map((o) => o.textContent));
    assert.equal(rows.length, 7, 'the catalog\'s six and your copy');
    assert.match(rows[6], /^Kestrelyn(?! (Film|Show))/, 'your copy below the six, so nothing a finger aims at moves (U23-8)');
  } finally {
    await b.close();
  }
});

// The lead's pushback: on the outside door the session check can take over 2 s. The search page appears when it answers,
// and the frame after, route() put the focus on #main: a person who had already tapped the box and typed lost it, and
// their answers were never drawn ("Searching…" until another key). Typed the instant the page appears, before that
// frame, with a session check 2.5 s slow: the focus stays in the box and the answers draw.
const MEMBER = { authenticated: true, setup_required: false, username: 'sbx-member', csrf_token: 'x', admin: false };
test('typed as the search page appears after a slow (2.5 s) session check: the focus stays in the box, its answers draw', { skip }, async () => {
  const b = await launch({ answers: { ...answers, '/api/auth/session': () => new Promise((r) => setTimeout(() => r(MEMBER), 2500)) },
    viewport: { width: 390, height: 844 }, mobile: true });
  try {
    await b.send('Page.navigate', { url: 'http://clearstream.test/#/search' });
    // Armed in the page before the session answers: the moment the search page shows, its box is focused and typed in.
    await b.waitFor(() => document.querySelector('#view-search'), { what: 'the page' });
    await b.evaluate(() => {
      const view = document.querySelector('#view-search');
      new MutationObserver((_, mo) => {
        if (view.hidden) return;
        mo.disconnect();
        const box = document.querySelector('#search-page-q');
        box.focus();
        box.value = 'chernoybl';
        box.dispatchEvent(new Event('input', { bubbles: true }));
        window.typedAt = performance.now();
      }).observe(view, { attributes: true, attributeFilter: ['hidden'] });
    });
    await b.waitFor(() => window.typedAt, { what: 'typed as the page appeared' });
    const drawn = await b.waitFor(() => document.querySelectorAll('#search-page-suggest:not([hidden]) .suggest-option:not(.suggest-all)').length >= 6
      && document.activeElement.id, { what: 'the answers drawn (before: "Searching…" for ever, the focus on #main)' });
    assert.equal(drawn, 'search-page-q', 'the focus stayed in the box');
  } finally {
    await b.close();
  }
});

// The beta with the real library: the typo finds the catalog's own Kestrelyn too (the same title as your copy), so its
// row was on screen under TV Shows before the library answered, and the library's answer is that row's twin: it said
// nothing of being yours until another key. It says "In your library" where it stands now; nothing moves.
test('the catalog\'s row for your own title says "In your library" where it stands once the library answers', { skip }, async () => {
  const twin = { id: TITLE.id, kind: 'series', title: 'Kestrelyn', year: '2019', poster: null };
  const b = await launch({ answers: { ...answers,
    '/api/entertainment/suggest': { movie: [1, 2, 3].map(film), series: [twin, show(1), show(2)], library: [], ready: true },
    '/api/entertainment/catalog': (req) => (/kind=series/.test(req.query)
      ? { items: [twin, show(1), show(2)], has_more: false, total: 3, total_exact: true, errors: [], corrected: null } : catalog(req)) },
  viewport: { width: 390, height: 844 }, mobile: true });
  try {
    await b.open('#/search');
    await b.waitFor(() => document.body.dataset.auth === 'in' && document.activeElement?.id === 'main', { what: 'the start-up\'s focus on #main' });
    await b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
    await b.evaluate(() => {
      const box = document.querySelector('#search-page-q');
      box.focus();
      box.value = 'chernoybl';
      box.dispatchEvent(new Event('input', { bubbles: true }));
    });
    const rows = () => [...document.querySelectorAll('#search-page-suggest .suggest-option:not(.suggest-all)')].map((o) => o.textContent);
    const before = await b.waitFor((f) => { const r = (0, eval)(f)(); return r.length >= 6 && r; }, { what: 'the catalog\'s rows' }, `(${rows})`);
    const after = await b.waitFor((f) => { const r = (0, eval)(f)(); return r.some((t) => t.includes('In your library')) && r; },
      { what: 'its row saying "In your library" (before: nothing until another key)' }, `(${rows})`);
    const at = after.findIndex((t) => t.includes('In your library'));
    assert.match(after[at], /^Kestrelyn2019 · In your library$/, 'the catalog\'s Kestrelyn, now saying it is yours');
    assert.equal(after[at].replace(' · In your library', ''), before[at], 'in the same place it stood');
  } finally {
    await b.close();
  }
});
