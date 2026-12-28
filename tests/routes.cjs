// URL state: the title sheet and player as history entries, page filters in the hash. Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const slice = (from, to) => source.slice(source.indexOf(from), source.indexOf(to));

// A tab's session history: entries of { hash, state }; back() lands like a browser traversal.
function tab(hash) {
  const location = { hash }, entries = [{ hash, state: null }];
  let index = 0;
  const history = {
    get state() { return entries[index].state; },
    get length() { return entries.length; },
    pushState(state, _t, url) { entries.splice(index + 1); entries.push({ hash: url, state }); index++; location.hash = url; },
    replaceState(state, _t, url) { entries[index] = { hash: url, state }; location.hash = url; },
    back() { if (index > 0) { index--; location.hash = entries[index].hash; } },
  };
  return { location, history, entries, at: () => index };
}
const select = (values, value = values[0]) => ({ tagName: 'SELECT', value, options: values.map(v => ({ value: v })), append(o) { this.options.push(o); } });
function app(hash = '#/home') {
  const t = tab(hash);
  const els = {
    '#browse-sort': select(['default', 'rating', 'year', 'title']),
    '#watchlist-q': { tagName: 'INPUT', value: '' },
    '#watchlist-kind': select(['', 'movie', 'series']),
    '#watchlist-sort': select(['added', 'title', 'year', 'rating']),
    '#library-q': { tagName: 'INPUT', value: '' },
    '#library-kind': select(['', 'series', 'movie', 'audio']),
    '#library-completion': select(['all', 'missing', 'complete', 'watching']),
    '#library-owner': Object.assign(select(['']), { id: 'library-owner' }),
    '#library-sort': select(['recent', 'title', 'size']),
    '#title-dialog': { open: false, close() { this.open = false; } },
    '#player-dialog': { open: false, close() { this.open = false; } },
  };
  const calls = [];
  const ctx = vm.createContext({
    location: t.location, history: t.history, URLSearchParams,
    document: { visibilityState: 'visible' }, // day 50: a shown page (pageShown); d26 S6 covers a hidden one
    state: { csrf: 'x', view: 'home', sheet: null, browse: { q: '', genre: '', skip: 0 }, library: { page: 1 } },
    ROUTES: { home: 1, movies: 1, series: 1, watchlist: 1, library: 1, link: 1 },
    $: (s) => els[s],
    h: (tag, attrs) => ({ value: attrs.value }),
    toast: (m) => calls.push(['toast', m]),
    titleUrl: (x) => `/api/entertainment/title/${x.kind}/${x.id}`,
    cachedApi: async (path) => { if (path.endsWith('/missing')) throw new Error('404'); return { kind: path.split('/').at(-2), id: path.split('/').at(-1), title: 'T' }; },
    api: async (path) => ({ id: Number(path.split('/').at(-1)), title: 'file.mkv', kind: 'video' }),
    openTitle: (title) => { calls.push(['openTitle', `${title.kind}/${title.id}`]); els['#title-dialog'].open = true; },
    openPlayer: (item, opener, series, options) => { calls.push(['openPlayer', item.id, options]); els['#player-dialog'].open = true; },
  });
  vm.runInContext(slice('const OVERLAYS', 'function route()'), ctx);
  const run = (code) => vm.runInContext(code, ctx);
  return { ...t, els, calls, ctx, run };
}
const plain = (x) => JSON.parse(JSON.stringify(x));

test('parseHash separates page, filters and overlays', () => {
  const { run } = app();
  const r = run('parseHash("#/movies?genre=Drama&page=2&title=movie/603&watch=12")');
  assert.equal(r.view, 'movies');
  assert.equal(r.key, 'movies?genre=Drama&page=2');
  assert.equal(r.params.get('title'), 'movie/603');
  assert.equal(r.params.get('watch'), '12');
  assert.equal(run('parseHash("#link?code=ABCD")').params.get('code'), 'ABCD');
  assert.equal(run('parseHash("#/nowhere")').view, 'home');
  assert.equal(run('parseHash("")').key, 'home?');
});

test('short share links open over Home', () => {
  const { run } = app();
  const title = run('parseHash("#/title/series/1399")');
  assert.deepEqual([title.view, title.alias, title.params.get('title'), title.key], ['home', true, 'series/1399', 'home?']);
  const watch = run('parseHash("#/watch/4512")');
  assert.deepEqual([watch.view, watch.params.get('watch')], ['home', '4512']);
  assert.equal(run('hashFor("home", parseHash("#/title/movie/603").params)'), '#/home?title=movie/603');
});

test('opening the sheet pushes one entry; another title replaces it; × goes back to the page', () => {
  const { run, location, entries, at } = app('#/movies?genre=Drama');
  run('showOverlay("title", "movie/603")');
  assert.equal(location.hash, '#/movies?genre=Drama&title=movie/603');
  assert.equal(entries.length, 2);
  run('showOverlay("title", "movie/604")');
  assert.equal(entries.length, 2, 'a different title replaces');
  run('showOverlay("watch", "77")');
  assert.equal(location.hash, '#/movies?genre=Drama&title=movie/604&watch=77');
  assert.equal(entries.length, 3);
  run('dropOverlay("watch")');
  assert.equal(at(), 1, 'closing the player goes back to the sheet entry');
  assert.equal(location.hash, '#/movies?genre=Drama&title=movie/604');
  run('dropOverlay("title")');
  assert.equal(location.hash, '#/movies?genre=Drama');
  assert.equal(at(), 0);
});

test('closing a sheet opened from a link rewrites the entry instead of leaving the app', () => {
  const { run, location, entries, at } = app('#/home?title=movie/603');
  run('dropOverlay("title")');
  assert.equal(location.hash, '#/home');
  assert.deepEqual([entries.length, at()], [1, 0]);
});

test('a close caused by navigation or sign-out leaves the URL alone', () => {
  const { run, location, ctx } = app('#/downloads');
  run('dropOverlay("title")');
  assert.equal(location.hash, '#/downloads');
  location.hash = '#/home?title=movie/1';
  ctx.state.csrf = null;
  run('dropOverlay("title")');
  assert.equal(location.hash, '#/home?title=movie/1', 'kept for the next sign-in');
});

test('filters go into the URL without defaults and come back from it', () => {
  const { run, els, ctx, location, entries } = app('#/library');
  ctx.state.view = 'library';
  els['#library-sort'].value = 'title';
  els['#library-completion'].value = 'missing';
  els['#library-q'].value = ' dune ';
  ctx.state.library.page = 3;
  run('syncPageUrl("library")');
  assert.equal(location.hash, '#/library?q=dune&status=missing&sort=title&page=3');
  assert.equal(entries.length, 1, 'replaced, never pushed');
  assert.equal(ctx.state.pageKey, 'library?q=dune&status=missing&sort=title&page=3');
  for (const sel of ['#library-sort', '#library-completion', '#library-q']) els[sel].value = els[sel].options?.[0].value ?? '';
  run('restoreFilters("library", parseHash().params)');
  assert.deepEqual([els['#library-sort'].value, els['#library-completion'].value, els['#library-q'].value], ['title', 'missing', 'dune']);
  assert.equal(run('pageNumber(parseHash().params)'), 3);
});

test('unknown values fall back to defaults; a linked contributor stays selected', () => {
  const { run, els } = app();
  run('restoreFilters("library", new URLSearchParams("sort=bogus&by=alice"))');
  assert.equal(els['#library-sort'].value, 'recent');
  assert.equal(els['#library-owner'].value, 'alice');
  assert.equal(run('pageNumber(new URLSearchParams("page=-4"))'), 1);
});

test('browse keeps query, genre, sort and page; an open sheet stays in the URL', () => {
  const { run, els, ctx, location } = app('#/series?title=series/1');
  ctx.state.view = 'series';
  Object.assign(ctx.state.browse, { q: 'star', genre: 'Drama', skip: 48 });
  els['#browse-sort'].value = 'year';
  run('syncPageUrl("browse")');
  assert.equal(location.hash, '#/series?q=star&genre=Drama&sort=year&page=3&title=series/1');
  run('syncPageUrl("library")');
  assert.equal(location.hash, '#/series?q=star&genre=Drama&sort=year&page=3&title=series/1', 'another page never writes');
});

test('reload of a watch URL reopens the sheet, then the player paused', async () => {
  const { run, calls } = app('#/movies?title=movie/603&watch=12');
  await run('syncOverlays(parseHash().params)');
  assert.deepEqual(plain(calls), [['openTitle', 'movie/603'], ['openPlayer', 12, { paused: true }]]);
});

test('Back closes only the player; the next Back only the sheet', async () => {
  const { run, els } = app('#/movies?title=movie/603');
  els['#title-dialog'].open = els['#player-dialog'].open = true;
  run('state.sheet = { key: "movie/603" }');
  await run('syncOverlays(parseHash().params)');
  assert.deepEqual([els['#title-dialog'].open, els['#player-dialog'].open], [true, false]);
  await run('syncOverlays(new URLSearchParams(""))');
  assert.equal(els['#title-dialog'].open, false);
});

test('a title that no longer exists says so and leaves the URL clean', async () => {
  const { run, calls, location } = app('#/home?title=movie/missing&watch=3');
  await run('syncOverlays(parseHash().params)');
  assert.equal(location.hash, '#/home');
  assert.equal(calls[0][0], 'toast');
  assert.equal(calls.length, 1);
});

test('the player of a title still being fetched is not restored', async () => {
  const { run, calls, location } = app('#/home?title=movie/603&watch=');
  await run('syncOverlays(parseHash().params)');
  assert.deepEqual(plain(calls), [['openTitle', 'movie/603']]);
  assert.equal(location.hash, '#/home?title=movie/603');
});

// Bugfinder #255: a watch link opened while the player is open did nothing (no request went out).
test('#255 a link to another film while the player is open opens it, paused; the same film or a pending one does nothing', async () => {
  const { run, calls, els, ctx } = app('#/home?watch=12');
  els['#player-dialog'].open = true;
  els['#player-dialog']._watch = '12';
  const asked = [], api = ctx.api;
  ctx.api = async (path) => { asked.push(path); return api(path); };
  await run('syncOverlays(parseHash().params)');
  assert.deepEqual(asked, [], 'the film already open');
  await run('syncOverlays(new URLSearchParams("watch=40"))');
  assert.deepEqual(asked, ['/api/media/40']);
  assert.deepEqual(plain(calls), [['openPlayer', 40, { paused: true }]]);
  await run('syncOverlays(new URLSearchParams("watch="))');
  assert.equal(asked.length, 1, 'a title still being fetched (watch=) is no link');
});

test('#255 a dead link while the player is open says so in a few words; the player and its URL stay', async () => {
  const { run, calls, els, ctx, location } = app('#/home?watch=40');
  els['#player-dialog'].open = true;
  els['#player-dialog']._watch = '12';
  ctx.api = async () => { throw Object.assign(new Error('Not Found'), { status: 404 }); };
  await run('syncOverlays(parseHash().params)');
  assert.deepEqual(plain(calls), [['toast', 'Not available any more.']]);
  assert.equal(location.hash, '#/home?watch=12');
  assert.equal(els['#player-dialog'].open, true);
});
