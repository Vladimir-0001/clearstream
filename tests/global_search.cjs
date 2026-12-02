// Global search navigation: Enter opens #/search?q=…, an emptied box returns to where the search
// started, and the full results reuse the catalog paths the browse pages cache. Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
function setup(view, hash) {
  const calls = [];
  const location = {
    hash,
    replace(target) { calls.push(['replace', target]); this.hash = target; },
  };
  const context = vm.createContext({
    URLSearchParams, encodeURIComponent, location, state: { view, browse: { q: '' } },
    history: { length: 3, back: () => calls.push(['back']) },
    loadSearch: (q) => calls.push(['load', q]),
  });
  vm.runInContext(source.slice(source.indexOf('const SEARCH_GROUPS ='), source.indexOf('function openSearchHit(')), context);
  vm.runInContext(source.slice(source.indexOf('function submitSearch('), source.indexOf('attachTypeahead($("#global-search")')), context);
  return { context, calls, location };
}
test('Enter from a page pushes the search; emptying the box goes back to that page', () => {
  const { context, calls, location } = setup('library', '#/library');
  context.submitSearch('  glass meridian ');
  assert.equal(location.hash, '#/search?q=glass%20meridian');
  context.state.view = 'search';
  context.submitSearch('glass meridian 2049');
  assert.deepEqual(calls.at(-1), ['replace', '#/search?q=glass%20meridian%202049']);
  context.submitSearch('   ');
  assert.deepEqual(calls.at(-1), ['back']);
});
test('a search opened from a link returns to its starting page, or Home', () => {
  const { context, calls } = setup('search', '#/search?q=x');
  context.clearSearch();
  assert.deepEqual(calls.at(-1), ['replace', '#/home']);
});
test('emptying a browse search drops only q and keeps the other filters', () => {
  const { context, calls } = setup('movies', '#/movies?q=alien&genre=Horror');
  context.state.browse.q = 'alien';
  context.clearSearch();
  assert.deepEqual(calls.at(-1), ['replace', '#/movies?genre=Horror']);
});
test('search groups share the browse page catalog cache keys', () => {
  const { context } = setup('home', '#/home');
  assert.equal(vm.runInContext('catalogSearchPath', context)('movie', 'heat'), '/api/entertainment/catalog?kind=movie&q=heat&genre=&skip=0&sort=default');
  assert.equal(vm.runInContext('searchSeeAll', context)('series', 'the wire'), '#/series?q=the%20wire');
});
