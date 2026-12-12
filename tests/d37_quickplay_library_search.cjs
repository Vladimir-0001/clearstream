'use strict';
// Day 37 audit (docs/UI.md "Batch C", C1): Quick Play searches the whole library on the server, not the newest 48.
// Quick Play filtered `/api/library?page_size=48` in the browser, so an owned film older than the newest 48 showed only
// as a catalog result with an "Open" badge instead of "In your library · Instant Play". The library here holds 60
// films; `/api/library` answers as the real route does (newest first, `page_size`, `q` on the name: the real route's
// own search is pinned by tests/test_d37_quickplay_library.py). A stale answer for an earlier keystroke never wins.
// Round 2: Enter before this search's library answer plays this search's film, never the previous list's (M1); the
// catalog is asked beside the library, not after it (M2); an empty or failed library is said calmly (m3).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d37_quickplay_library_search.cjs   (CS_STATIC_DIR=<base app/static>)
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const OLDEST = 'Harbor Lights';
const film = (i) => {
  const name = i === 0 ? OLDEST : `Film Number ${String(i).padStart(2, '0')}`;
  const id = `tt${String(7000000 + i)}`;
  const media = { id: 90000 + i, title: `${name}.mkv`, kind: 'video', mime: 'video/x-matroska', size: 1e9, mtime: 1796600000 + i * 100, rel_path: `${name}.mkv`, has_poster: false };
  return {
    key: `movie:${id}`, kind: 'movie', name, year: '2010', file_count: 1, size: 1e9, mtime: media.mtime, added_by: [],
    title: { id, kind: 'movie', title: name, year: '2010', poster: null, genres: [], cast: [], directors: [], episodes: [] },
    files: [{ media }], summary: { ready: 1, missing: 0 },
  };
};
const LIBRARY = Array.from({ length: 60 }, (_, i) => film(i)).sort((a, b) => b.mtime - a.mtime);
const fold = (s) => String(s || '').toLowerCase();

function deferred() {
  const d = {};
  d.promise = new Promise((r) => { d.release = r; });
  return d;
}

// held: q -> deferred, an answer the test lets land when it chooses. library: the films, or a reply().
function answers(asked, { held = {}, library = LIBRARY } = {}) {
  return {
    '/api/library': async (req) => {
      const p = new URLSearchParams(req.query);
      const q = fold(p.get('q'));
      const size = Number(p.get('page_size') || 24);
      asked.push(`library:${q}`);
      if (held[q]) await held[q].promise;
      if (!Array.isArray(library)) return library;
      const found = library.filter((g) => !q || fold(g.name).includes(q));
      return { items: found.slice(0, size), total: found.length, page: 1, page_size: size, errors: [], downloads_available: true, stats: { series: 0, movies: library.length, contributors: [] } };
    },
    '/api/playback': [],
    '/api/entertainment/recommendations': { hero: null, for_you: [], explore: [], personalized: false, stale: false },
    '/api/entertainment/suggest': (req) => {
      asked.push(`suggest:${fold(new URLSearchParams(req.query).get('q'))}`);
      return { movie: fold(new URLSearchParams(req.query).get('q')).startsWith('harb') ? [LIBRARY.at(-1).title] : [], series: [], library: [] };
    },
    '/api/entertainment/catalog': (req) => ({ items: new URLSearchParams(req.query).get('kind') === 'movie' && fold(new URLSearchParams(req.query).get('q')).startsWith('harb') ? [LIBRARY.at(-1).title] : [], corrected: null }),
  };
}

const typeInto = (text) => {
  const input = document.querySelector('#quickplay-dialog .qp-input');
  input.value = text;
  input.dispatchEvent(new Event('input', { bubbles: true }));
};
const rowsShown = () => [...document.querySelectorAll('#quickplay-dialog .qp-row')].map((row) => ({
  title: row.querySelector('.qp-title')?.textContent, badge: row.querySelector('.qp-badge')?.textContent?.trim(),
}));
const listText = () => document.querySelector('#quickplay-dialog .qp-list')?.textContent || '';
const frames = async (b) => { for (let i = 0; i < 6; i++) await b.evaluate(() => new Promise((r) => requestAnimationFrame(r))); };
const DESKTOP = { viewport: { width: 1440, height: 900 } };

async function openPalette(b) {
  await b.open('#/home');
  await b.key('/');
  await b.waitFor(() => document.querySelector('#quickplay-dialog[open] .qp-row'), { what: 'Quick-Play dialog' });
}

test('Quick Play finds an owned film older than the newest 48 as Instant Play, not a catalog "Open"', { skip }, async () => {
  const asked = [];
  const held = { h: deferred() };
  const b = await launch({ ...DESKTOP, answers: answers(asked, { held }) });
  try {
    await openPalette(b);
    assert.ok(LIBRARY.findIndex((g) => g.name === OLDEST) >= 48, 'the film is past the newest 48');
    await b.evaluate(typeInto, 'h');
    for (let i = 0; i < 100 && !asked.includes('library:h'); i++) await frames(b); // round 2 m1: "h" is really asked
    assert.ok(asked.includes('library:h'), `the earlier keystroke's search was sent: ${JSON.stringify(asked)}`);
    await b.evaluate(typeInto, 'harbor');
    await b.waitFor(() => /In your library/.test(document.querySelector('#quickplay-dialog .qp-list')?.textContent || ''), { what: 'Quick-Play results for "harbor"' });
    held.h.release(); // the answer for "h" lands after "harbor"'s: dropped, never drawn over it
    await frames(b);
    const shown = await b.evaluate(rowsShown);
    const row = shown.find((r) => r.title === OLDEST);
    assert.ok(row, `the owned film is listed: ${JSON.stringify(shown)}`);
    assert.equal(row.badge, 'Play', `owned, so Instant Play, not a catalog result: ${JSON.stringify(shown)}`);
    assert.equal(shown.filter((r) => r.title === OLDEST).length, 1, 'listed once (the catalog copy is left out)');
    assert.ok(!shown.some((r) => /Film Number/.test(r.title)), `the stale "h" answer was drawn: ${JSON.stringify(shown)}`);
    const typed = b.requests.filter((r) => r.path === '/api/library' && new URLSearchParams(r.query).get('q'));
    assert.ok(typed.length && typed.every((r) => new URLSearchParams(r.query).get('typing') === '1'),
      `#507 m4: the typed search may reuse the server's build: ${JSON.stringify(typed.map((r) => r.query))}`);
    await b.key('Enter');
    await b.waitFor(() => document.querySelector('#player-dialog[open]'), { what: 'player opened from Quick-Play' });
    assert.deepEqual(await b.errors(), []);
  } finally {
    held.h.release();
    await b.close();
  }
});

test('Round 2 M1 + M2: Enter before the library answers plays this search\'s film, and the catalog is asked meanwhile', { skip }, async () => {
  const asked = [];
  const held = { harbor: deferred() };
  const b = await launch({ ...DESKTOP, answers: answers(asked, { held }) });
  try {
    await openPalette(b);
    const before = await b.evaluate(rowsShown);
    assert.match(before[0].title, /Film Number 59/, `the previous list's top film: ${JSON.stringify(before)}`);
    await b.evaluate(typeInto, 'harbor');
    const playing = () => b.evaluate(() => !!document.querySelector('#player-dialog[open]'));
    await b.key('Enter'); // inside the debounce, before any answer: the old top film must not play
    await frames(b);
    assert.equal(await playing(), false, 'M1: Enter inside the debounce played the previous list\'s film');
    for (let i = 0; i < 100 && !asked.includes('library:harbor'); i++) await frames(b);
    await b.key('Enter'); // the library search is out now
    await frames(b);
    assert.equal(await playing(), false, 'M1: Enter while the library was out played the previous list\'s film');
    for (let i = 0; i < 100 && !asked.includes('suggest:harbor'); i++) await frames(b);
    assert.ok(asked.includes('suggest:harbor'), `M2: the catalog is asked while the library is still out: ${JSON.stringify(asked)}`);
    held.harbor.release();
    await b.waitFor(() => document.querySelector('#player-dialog[open]'), { what: 'the queued Enter plays once this search answers' });
    const played = b.requests.filter((r) => /^\/api\/media\/\d+\//.test(r.path)).map((r) => r.path);
    assert.ok(played.length && played.every((p) => p.startsWith('/api/media/90000/')), `the film played is Harbor Lights (90000): ${JSON.stringify(played)}`);
    assert.deepEqual(await b.errors(), []);
  } finally {
    held.harbor.release();
    await b.close();
  }
});

test('Round 2 m3: an empty library and an unreachable one are said calmly, never "Loading" for ever', { skip }, async () => {
  for (const [library, words] of [[[], /Nothing ready to play yet/], [reply(503, { detail: 'down' }), /Couldn’t reach your library/]]) {
    const b = await launch({ ...DESKTOP, answers: answers([], { library }) });
    try {
      await b.open('#/home');
      await b.key('/');
      await b.waitFor((re) => new RegExp(re).test(document.querySelector('#quickplay-dialog[open] .qp-list')?.textContent || ''), { what: String(words) }, words.source);
      assert.doesNotMatch(await b.evaluate(listText), /Loading/);
      if (Array.isArray(library)) {
        await b.evaluate(typeInto, 'x');
        await b.waitFor(() => /No matches yet/.test(document.querySelector('#quickplay-dialog .qp-list')?.textContent || ''), { what: 'no match, said' });
      }
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  }
});
