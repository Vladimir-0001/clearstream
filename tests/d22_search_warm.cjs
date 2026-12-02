// Day 22, feature team (docs/PLAY-NOW.md "Day 22: Get & play, measured"): the search results' top titles are looked
// up in the NAS's own index while the list is read (warmTopResults), so a phone's tap and Get & play don't wait for
// that lookup. Only a mouse's dwell did that before, so on a phone the lookup started when the title page opened.
// Run: node --test tests/d22_search_warm.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { makeDocument } = require('./downloads_dom.js');

const source = fs.readFileSync(process.env.D22_SOURCE || 'app/static/app.js', 'utf8');
const between = (from, to) => {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start, `${from} … ${to}`);
  return source.slice(start, end);
};

const OFFICE = {
  movie: [{ kind: 'movie', id: 'tt0139786', title: 'The Office', match: 'exact', popularity: null },
    { kind: 'movie', id: 'tt0021197', title: 'The Office Wife', match: 'prefix', popularity: null },
    { kind: 'movie', id: 'tt3', title: 'Office Space', match: null }],
  series: [{ kind: 'series', id: 'tt0386676', title: 'The Office', match: 'exact', popularity: 56.8 },
    { kind: 'series', id: 'tt0290978', title: 'The Office', match: 'exact', popularity: 9 }],
};
const MATRIX = {
  movie: [{ kind: 'movie', id: 'tt0133093', title: 'The Matrix', match: 'exact', popularity: 30 },
    { kind: 'movie', id: 'tt0234215', title: 'The Matrix Reloaded', match: 'prefix', popularity: 12 }],
  series: [{ kind: 'series', id: 'tt9', title: 'Matrix Hunters', match: null }],
};

function page(answers, { warm = async () => {}, hidden = false } = {}) {
  const dom = makeDocument();
  const ids = {};
  for (const id of ['search-results', 'global-q', 'search-page-q', 'search-heading']) ids[`#${id}`] = dom.h('div', {});
  const $ = (sel, root) => (root ? root.querySelector(sel) : ids[sel]);
  const warmed = [];
  const context = vm.createContext({
    URLSearchParams, encodeURIComponent, AbortController, AbortSignal, h: dom.h, $, document: { hidden }, globalThis: {},
    setTimeout, clearTimeout,
    icon: () => dom.h('svg', {}), skeletons: (grid) => grid.replaceChildren(dom.h('div', { class: 'sk' })),
    routeSignal: () => new AbortController().signal, isAbort: () => false, report: () => {},
    titleCard: (t) => dom.h('div', { class: 'card' }, t.title), librarySearchCard: (g) => dom.h('div', { class: 'card' }, g.name),
    emptyState: (root, { title }) => root.replaceChildren(dom.h('p', { class: 'empty' }, title)),
    cachedApi: (path) => {
      const params = new URLSearchParams(path.split('?')[1]);
      const answer = answers[params.get('kind') ?? 'library'];
      return answer instanceof Promise ? answer : Promise.resolve({ items: answer ?? [], corrected: null });
    },
    warmReleases: (title, target, options) => {
      warmed.push({ id: title.id, target, prefetch: options?.prefetch === true });
      return warm(title);
    },
  });
  vm.runInContext(between('const SEARCH_GROUPS =', 'function openSearchHit('), context);
  vm.runInContext(between('function loadSearch(', '// Typeahead suggestions'), context);
  return { context, warmed };
}
const settle = (ms = 0) => new Promise((resolve) => setTimeout(resolve, ms));

test('the results warm the leading group\'s first title, the other group\'s close match, then the second title', async () => {
  const { context, warmed } = page(OFFICE);
  context.loadSearch('the office');
  await settle(10);
  // TV Shows lead for "the office" (searchOrder); the exact film is the other group's first; then the second show.
  assert.deepEqual(warmed.map((w) => w.id), ['tt0386676', 'tt0139786', 'tt0290978']);
  assert.ok(warmed.every((w) => w.prefetch && w.target === null), 'the local index only, never a public search');
});

test('the other group\'s first is skipped when it is no close match; never more than SEARCH_WARM', async () => {
  const { context, warmed } = page(MATRIX);
  context.loadSearch('the matrix');
  await settle(10);
  assert.deepEqual(warmed.map((w) => w.id), ['tt0133093', 'tt0234215']);
  assert.equal(vm.runInContext('SEARCH_WARM', context), 3);
});

test('one lookup at a time, and a newer search stops the older one\'s warming', async () => {
  const gates = [];
  const { context, warmed } = page(OFFICE, { warm: () => new Promise((resolve) => gates.push(resolve)) });
  context.loadSearch('the office');
  await settle(10);
  assert.equal(warmed.length, 1, 'the second waits for the first');
  context.loadSearch('the office wife'); // a new search (its answers are the same here)
  await settle(10);
  const after = warmed.length;
  gates.shift()(); // the first search's warm ends: it must not go on to its second title
  await settle(10);
  assert.deepEqual(warmed.slice(after).map((w) => w.id), [], 'the old search warmed nothing more');
  assert.equal(after, 2, 'the new search started its own first warm');
});

test('a hidden page warms nothing', async () => {
  const { context, warmed } = page(OFFICE, { hidden: true });
  context.loadSearch('the office');
  await settle(10);
  assert.deepEqual(warmed, []);
});
