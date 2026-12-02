// Browse breadth and the admin "Wrong artwork" control, round 4 (docs/CATALOG.md "Round 4"). Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const slice = (from, to) => {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start, `${from} … ${to}`);
  return source.slice(start, end);
};
const savedKey = (t) => `${t.kind}/${t.id}`;
const film = (n) => ({ kind: 'movie', id: `tt${1000000 + n}`, title: `Film ${n}` });
const range = (from, to) => Array.from({ length: to - from }, (_, i) => film(from + i));

function browse(answers) {
  const el = () => ({ hidden: false, disabled: false, textContent: '', setAttribute() {} });
  const nodes = { '#browse-grid': el(), '#browse-next': el(), '#browse-pager': el(), '#browse-status': el(), '#browse-sort': { value: 'default' } };
  const asked = [], drawn = [];
  const ctx = vm.createContext({
    URLSearchParams, Set, Object, Math, savedKey,
    state: { browse: { kind: 'movie', q: '', genre: '', skip: 0, seq: 0, items: [] }, csrf: 'x' },
    responses: new Map(),
    $: (selector) => nodes[selector],
    syncPageUrl() {}, skeletons() {}, routeSignal: () => undefined, report() {}, isAbort: () => false,
    requestAnimationFrame: (fn) => fn(),
    renderBrowse: (added) => drawn.push(added ? added.length : 'all'),
    cachedApi: async (path) => {
      asked.push(new URLSearchParams(path.split('?')[1]).get('skip'));
      const answer = answers.shift();
      if (answer instanceof Error) throw answer;
      return answer;
    },
  });
  vm.runInContext(slice('const BROWSE_PAGE = ', '// Titles you already have get'), ctx);
  return { ctx, nodes, asked, drawn };
}
const page = (items, more = true) => ({ items, has_more: more, total: items.length, total_exact: !more, errors: [] });

test('Show more appends the next 24 and skips titles already on the grid', async () => {
  const { ctx, nodes, asked, drawn } = browse([page(range(0, 24)), page([film(23), ...range(24, 47)])]);
  await ctx.loadBrowse();
  assert.equal(ctx.state.browse.items.length, 24);
  assert.equal(nodes['#browse-pager'].hidden, false);
  assert.equal(nodes['#browse-status'].textContent, 'Popular movies');
  await ctx.loadBrowse({ more: true });
  assert.deepEqual(asked, ['0', '24']);
  assert.deepEqual(drawn, ['all', 23]); // appended, not redrawn; the repeat left out
  assert.equal(ctx.state.browse.items.length, 47);
  assert.equal(new Set(ctx.state.browse.items.map(savedKey)).size, 47);
});

test('the grid stops at 240 cards and says how to find more', async () => {
  const answers = Array.from({ length: 12 }, (_, i) => page(range(i * 24, i * 24 + 24)));
  const { ctx, nodes, asked } = browse(answers);
  await ctx.loadBrowse();
  for (let i = 0; i < 11; i++) await ctx.loadBrowse({ more: true });
  assert.equal(ctx.state.browse.items.length, 240);
  assert.equal(asked.length, 10); // the 11th "more" never asked: nothing more to show
  assert.equal(nodes['#browse-pager'].hidden, true);
  assert.match(nodes['#browse-status'].textContent, /Showing the first 240\. Choose a genre or search/);
});

test('a failed Show more keeps the cards and turns the button into a retry', async () => {
  const { ctx, nodes } = browse([page(range(0, 24)), new Error('offline'), page(range(24, 48), false)]);
  await ctx.loadBrowse();
  await ctx.loadBrowse({ more: true });
  assert.equal(ctx.state.browse.items.length, 24);
  assert.equal(nodes['#browse-next'].textContent, 'Couldn’t load more. Try again');
  assert.equal(ctx.state.browse.loading, false);
  await ctx.loadBrowse({ more: true });
  assert.equal(ctx.state.browse.items.length, 48);
  assert.equal(nodes['#browse-pager'].hidden, true); // the list ended
});

test('a stale answer (another genre chosen meanwhile) is dropped', async () => {
  let release;
  const { ctx } = browse([]);
  ctx.cachedApi = () => new Promise((resolve) => { release = resolve; });
  const first = ctx.loadBrowse();
  ctx.state.browse.seq++; // a newer load started
  release(page(range(0, 24)));
  await first;
  assert.equal(ctx.state.browse.items.length, 0);
});

test('status: open-ended popular list, exact counts, search results', () => {
  const { ctx } = browse([]);
  const s = { kind: 'series', q: '', genre: 'Comedy' };
  assert.equal(ctx.browseStatus(s, page([], true), 24), 'Popular shows in Comedy');
  assert.equal(ctx.browseStatus(s, { ...page(range(0, 3), false), errors: ['More titles couldn’t be loaded.'] }, 3),
    '3 popular shows in Comedy · More titles couldn’t be loaded.');
  assert.equal(ctx.browseStatus({ kind: 'movie', q: 'alien', genre: '' }, { ...page(range(0, 1), false) }, 1), '1 movie');
});

test('marking artwork forgets the title sheet, Browse pages, My List and Home', () => {
  const responses = new Map([
    ['/api/entertainment/title/movie/tt1', {}], ['/api/entertainment/title/movie/tt2', {}],
    ['/api/entertainment/catalog?kind=movie&skip=0', {}], ['/api/entertainment/watchlist', {}], ['/api/library', {}],
  ]);
  let home = 0;
  const ctx = vm.createContext({ responses, forgetHome: () => home++, titleUrl: (t) => `/api/entertainment/title/${t.kind}/${t.id}` });
  vm.runInContext(slice('function forgetTitleArt(', 'async function markArtwork('), ctx);
  ctx.forgetTitleArt({ kind: 'movie', id: 'tt1' });
  assert.deepEqual([...responses.keys()], ['/api/entertainment/title/movie/tt2', '/api/library']);
  assert.equal(home, 1);
});

test('only admins get the control, and only on the full title', () => {
  assert.match(source, /state\.admin && !detailsPending \? artworkControl\(title\) : null/);
  assert.match(source, /api\(`\/api\/entertainment\/artwork\/\$\{title\.id\}`, \{ method: "PUT", json: \{ \[part\]: wrong \} \}\)/);
  assert.doesNotMatch(slice('async function pressPlay(', '\n}\n'), /artwork/); // the Play path is not touched
});
