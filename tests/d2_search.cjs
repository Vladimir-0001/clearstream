// Day 2, episodes-catalog team (docs/CATALOG.md "Day 2", F7): "shogun" and "teh office" listed Movies first, above the
// series people meant. The results groups now follow the best match (searchOrder), and appear once both catalog
// groups have answered, so one never jumps above another already on screen.
// Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { makeDocument } = require('./downloads_dom.js');

const source = fs.readFileSync('app/static/app.js', 'utf8');
const between = (from, to) => {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start, `${from} … ${to}`);
  return source.slice(start, end);
};

// The catalog's answers (sandbox, 2026-11-21: /api/entertainment/catalog against Cinemeta), first results only.
const SHOGUN = {
  movie: [{ id: 'tt0083069', title: 'Shogun', match: 'exact', popularity: 0.804 },
    { id: 'tt0081506', title: 'Shogun Assassin', match: 'prefix', popularity: null }],
  series: [{ id: 'tt2788316', title: 'Shogun', match: 'exact', popularity: 1.095 },
    { id: 'tt0080274', title: 'Shogun', match: 'exact', popularity: 0.0017 }],
};
const OFFICE = {
  movie: [{ id: 'tt0139786', title: 'The Office', match: 'exact', popularity: null },
    { id: 'tt0021197', title: 'The Office Wife', match: 'prefix', popularity: null }],
  series: [{ id: 'tt0386676', title: 'The Office', match: 'exact', popularity: 56.8 }],
};
const MATRIX = {
  movie: [{ id: 'tt0133093', title: 'The Matrix', match: 'exact', popularity: 30 }],
  series: [{ id: 'tt0106062', title: 'Matrix', match: 'exact', popularity: 0.2 }, { id: 'tt1', title: 'The Matrix Files', match: 'prefix' }],
};

function page(answers, { hold = 1500 } = {}) {
  const dom = makeDocument();
  const ids = {};
  for (const id of ['search-results', 'global-q', 'search-page-q', 'search-heading']) ids[`#${id}`] = dom.h('div', {});
  const $ = (sel, root) => (root ? root.querySelector(sel) : ids[sel]);
  const context = vm.createContext({
    URLSearchParams, encodeURIComponent, AbortController, AbortSignal, h: dom.h, $, document: {}, globalThis: {},
    setTimeout, clearTimeout,
    icon: () => dom.h('svg', {}), skeletons: (grid) => grid.replaceChildren(dom.h('div', { class: 'sk' })),
    routeSignal: () => new AbortController().signal, isAbort: () => false, report: () => {},
    titleCard: (t) => dom.h('div', { class: 'card' }, t.title), librarySearchCard: (g) => dom.h('div', { class: 'card' }, g.name),
    emptyState: (root, { title }) => root.replaceChildren(dom.h('p', { class: 'empty' }, title)),
    cachedApi: (path) => {
      const params = new URLSearchParams(path.split('?')[1]);
      const kind = params.get('kind') ?? 'library';
      const answer = answers[kind];
      return answer instanceof Promise ? answer : Promise.resolve({ items: answer ?? [], corrected: null });
    },
  });
  vm.runInContext(between('const SEARCH_GROUPS =', 'function openSearchHit(').replace(/SEARCH_HOLD_MS = \d+/, `SEARCH_HOLD_MS = ${hold}`), context);
  vm.runInContext(between('function loadSearch(', '// Typeahead suggestions'), context);
  const root = ids['#search-results'];
  const order = () => root.children.filter((s) => s.attrs['aria-label']).map((s) => s.attrs['aria-label']);
  const cards = (label) => root.children.find((s) => s.attrs['aria-label'] === label).querySelector('.card');
  return { context, root, order, cards };
}
const settle = (ms = 0) => new Promise((resolve) => setTimeout(resolve, ms));

test('the group with the best match goes first: an exact series more popular than the exact film', () => {
  const { context } = page({});
  const order = (answers) => [...context.searchOrder(answers)];
  assert.deepEqual(order(SHOGUN), ['series', 'movie', 'library']); // the 2024 series (1.1) over the 1980 film (0.8)
  assert.deepEqual(order(OFFICE), ['series', 'movie', 'library']); // the US series over a 1996 stub film
  assert.deepEqual(order(MATRIX), ['movie', 'series', 'library']); // the film is the one people mean
  // A closer match wins whatever the popularity; no match anywhere keeps Movies first.
  assert.deepEqual(order({ movie: [{ match: 'prefix', popularity: 90 }], series: [{ match: 'exact' }] }), ['series', 'movie', 'library']);
  assert.deepEqual(order({ movie: [{ match: null, popularity: 1 }], series: [{ match: null, popularity: 9 }] }), ['movie', 'series', 'library']);
  assert.deepEqual(order({ movie: [], series: [{ match: 'prefix' }] }), ['series', 'movie', 'library']);
  assert.deepEqual(order({ movie: null, series: null }), ['movie', 'series', 'library']); // both failed
});

test('a tie on exact matches ignores more popular prefixes, even when the best match is later', () => {
  const { context } = page({});
  const movie = [{ match: 'exact', popularity: 6 }];
  const series = [{ match: 'prefix', popularity: 90 }, { match: 'exact', popularity: 6 }];
  assert.deepEqual([...context.searchOrder({ movie, series })], ['movie', 'series', 'library']);
  series.push({ match: 'exact', popularity: 7 });
  assert.deepEqual([...context.searchOrder({ movie, series })], ['series', 'movie', 'library']);
});

test('"shogun": TV Shows are listed first on the results page', async () => {
  const { context, order, cards } = page(SHOGUN);
  context.loadSearch('shogun');
  await settle();
  assert.deepEqual(order(), ['TV Shows', 'Movies', 'In your library']); // was Movies, TV Shows, In your library
  assert.ok(cards('TV Shows') && cards('Movies'));
});

test('"the matrix" keeps Movies first', async () => {
  const { context, order } = page(MATRIX);
  context.loadSearch('the matrix');
  await settle();
  assert.deepEqual(order(), ['Movies', 'TV Shows', 'In your library']);
});

test('films that answer first wait for the shows, so they never sit above a group that then moves', async () => {
  let answerShows;
  const shows = new Promise((resolve) => { answerShows = resolve; });
  const { context, order, cards } = page({ ...OFFICE, series: shows });
  context.loadSearch('the office');
  await settle();
  assert.equal(cards('Movies'), null); // still the placeholders
  answerShows({ items: OFFICE.series, corrected: null });
  await settle();
  assert.deepEqual(order(), ['TV Shows', 'Movies', 'In your library']);
  assert.ok(cards('Movies'));
});

test('a group that never answers holds the other only SEARCH_HOLD_MS', async () => {
  const { context, order, cards } = page({ ...SHOGUN, series: new Promise(() => {}) }, { hold: 20 });
  // The hold starts in the first answer's continuation. A competing wall timer
  // started before that continuation can expire first on a busy CI worker.
  let release;
  context.setTimeout = (fn, delay) => {
    assert.equal(delay, 20);
    assert.equal(release, undefined);
    release = fn;
    return 1;
  };
  context.clearTimeout = () => {};
  context.loadSearch('shogun');
  await settle();
  assert.equal(cards('Movies'), null);
  assert.equal(typeof release, 'function');
  release();
  assert.ok(cards('Movies'));
  assert.deepEqual(order(), ['Movies', 'TV Shows', 'In your library']);
});

// Day 30 (recovery): the day 29 family gate's promise 2 break. TV Shows answered "Paper club" 0.3 s before Movies
// (920 ms and 1222 ms, release-b6313-c16 p2-late-chrome.log); a first-answer freeze put twelve namesake shows above
// the film, and the press opened the 2021 series. The film must still lead when it answers inside the hold.
const PAPER_CLUB = {
  movie: [{ id: 'tt8100003', title: 'Paper club', match: 'exact', popularity: 40 }],
  series: [{ id: 'tt13707558', title: 'Paper club', match: 'exact', popularity: 0.05 },
    { id: 'tt1258908', title: 'Jurassic Paper club', match: null, popularity: 0.3 }],
};

test('"paper club": shows that answer first wait for the film, which leads', async () => {
  let answerFilms;
  const films = new Promise((resolve) => { answerFilms = resolve; });
  const { context, order, cards } = page({ ...PAPER_CLUB, movie: films });
  context.loadSearch('paper club');
  await settle(300);
  answerFilms({ items: PAPER_CLUB.movie, corrected: null });
  await settle();
  assert.deepEqual(order(), ['Movies', 'TV Shows', 'In your library']);
  assert.ok(cards('Movies') && cards('TV Shows'));
});

test('typeahead suggestions follow the same order once both catalog groups are in', () => {
  // Day 23 (U23-2): `asked` is what each group answered; `groups` adds the last answer still matching (stillMatching).
  // Day 24 (U23-8): new rows come library first, then the catalog groups in searchOrder; rows shown never move
  // (tests/d24_suggest.cjs).
  const render = between('const render = (q, asked) => {', 'items.push({ all: true');
  assert.match(render, /const order = \["library", \.\.\.searchOrder\(pools\)\.filter/);
});
