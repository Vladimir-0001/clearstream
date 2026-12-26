'use strict';
// Cold search on the web results page (docs/COLD-SEARCH.md "Where Episodes goes"). Run:
//   LANG=en_US.UTF-8 TZ=UTC node --test tests/cold_search_web.cjs
// P1 The caption's season and episode fit an episode: Episodes goes first, whatever else matches.
// P2 No season/episode and a film or show is named exactly what was typed: that title stays first, Episodes comes right
//    after the first results group ("Breaking Bad", "Fly" and "Friends" keep their first result). Never last.
// P2 On a phone the group above Episodes shows one row, and "Show N more" opens the rest in place.
// P3 No exact title: Episodes goes first.
// P4 Once the page is pressed, Episodes goes after the first group, below a finger.
// C  A card says "Show · S3 E11 · Name", and a tap opens the show on that episode.
// Z  No episodes and no titles: the one "Try the title…" line, as before.
// COLD_APP: another app.js to run these against (the code before this change, to see them fail there).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { makeDocument } = require('./downloads_dom.js');

const source = fs.readFileSync(process.env.COLD_APP || 'app/static/app.js', 'utf8');
const between = (from, to) => {
  const at = source.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  const end = source.indexOf(to, at);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return source.slice(at, end);
};
const settle = async () => { for (let i = 0; i < 8; i++) await new Promise(setImmediate); };

const art = (id) => `https://images.metahub.space/poster/small/${id}/img`;
const film = (title, year, id, match = 'prefix') => ({ title, year, id, kind: 'movie', match, poster: art(id) });
const show = (title, year, id, match = 'prefix') => ({ title, year, id, kind: 'series', match, poster: art(id) });
const ep = (title, id, season, episode, name, se = false) => ({ id, title, poster: art(id), year: '1999', season, episode, name, se });
const PINE = ep('Mob Family', 'tt0000006', 3, 11, 'Pine Barrens');
const DINNER = [ep('Paper Company', 'tt0000004', 4, 13, 'Dinner Party'), ep('Cooking Show', 'tt0000005', 2, 7, 'Dinner Party')];

// The real results page. Movies, TV Shows and the library answer at once; Episodes waits for `episodes()` unless given.
async function results(q, { series = [], movie = [], library = [], episodes, phone = false } = {}) {
  const dom = makeDocument();
  const ids = {};
  for (const id of ['search-results', 'global-q', 'search-page-q', 'search-heading']) ids[`#${id}`] = dom.h('div', {});
  let answerEpisodes = null;
  const asked = [], opened = [], errors = [];
  const ctx = vm.createContext({
    URLSearchParams, encodeURIComponent, artSrc: (u) => u, AbortController, AbortSignal, h: dom.h, document: dom.doc,
    // A 390 px phone: three columns.
    globalThis: phone ? { matchMedia: (m) => ({ matches: m === '(max-width: 640px)' }), getComputedStyle: () => ({ gridTemplateColumns: '112px 112px 112px' }) } : {},
    setTimeout: (fn) => { fn(); return 0; }, clearTimeout() {}, icon: () => dom.h('svg', {}), skeletons() {},
    routeSignal: () => new AbortController().signal, isAbort: () => false, report() {}, warmReleases: async () => {}, warmTopResults: async () => {},
    titleCard: (t) => dom.h('div', { class: 'card' }, t.title), librarySearchCard: (g) => dom.h('div', { class: 'card' }, g.name),
    posterEl: (title) => dom.h('div', { class: 'poster' }), epShort: (s, e) => `S${s} E${e}`, savedKey: (t) => `${t.kind}/${t.id}`,
    openTitle: (t) => opened.push(t), dropStaleSearch() {}, openAt: null,
    console: { error: (...a) => errors.push(a.join(' ')), log() {}, warn() {} },
    $: (sel, root) => (root ? root.querySelector(sel) : ids[sel]),
    cachedApi: (path) => {
      asked.push(path);
      if (path.startsWith('/api/library')) return Promise.resolve({ items: library });
      if (path.startsWith('/api/entertainment/episodes')) {
        return episodes ? Promise.resolve({ items: episodes, ready: true }) : new Promise((resolve) => { answerEpisodes = resolve; });
      }
      return Promise.resolve(path.includes('kind=series') ? { items: series, corrected: '' } : { items: movie, corrected: '' });
    },
  });
  vm.runInContext(`${between('function emptyState(', 'function report(')}
    ${between('const SEARCH_GROUPS =', 'function openSearchHit(')}
    ${between('function loadSearch(', '// Day 22 (docs/PLAY-NOW.md "Day 22: Get & play, measured")')}`, ctx);
  ctx.loadSearch(q);
  await settle();
  const root = ids['#search-results'];
  return {
    root, ctx, asked, opened, errors,
    // The shown groups, top to bottom.
    groups: () => root.children.filter((el) => el.matches('section.search-group') && !el.hidden).map((el) => el.attrs['aria-label']),
    cards: () => root.querySelectorAll('.episode-hit'),
    episodes: async (items) => { assert.ok(answerEpisodes, `asked Episodes (${asked.join(' | ')})`); answerEpisodes({ items, ready: true }); await settle(); },
    press: () => root.dispatch('pointerdown'),
  };
}

test('P1. season and episode fit: Episodes first, even above a film named exactly that', async () => {
  const p = await results('Pine Barrens s3e11', { movie: [film('Pine Barrens', '2014', 'tt5000001', 'exact')], episodes: [{ ...PINE, se: true }] });
  assert.deepEqual(p.groups(), ['Episodes', 'Movies']);
  assert.equal(p.cards()[0].textContent, 'Mob FamilyS3 E11 · Pine Barrens');
  assert.deepEqual(p.errors, []);
});

test('P2. an exact title and no season/episode: the title stays first, Episodes right after it, never last', async () => {
  const p = await results('Pine Barrens', {
    movie: [film('Pine Barrens', '2014', 'tt5000001', 'exact')],
    series: [show('Pine Barrens Tales', '2019', 'tt5000002')],
    episodes: [PINE],
  });
  assert.deepEqual(p.groups(), ['Movies', 'Episodes', 'TV Shows'], 'before: no Episodes at all');
  // "Dinner Party" (a film too): both shows' episodes, side by side, after the film.
  const d = await results('dinner party', { movie: [film('Dinner Party', '2016', 'tt5000003', 'exact')], episodes: DINNER });
  assert.deepEqual(d.groups(), ['Movies', 'Episodes']);
  assert.deepEqual(d.cards().map((c) => c.attrs['aria-label']), ['Paper Company, S4 E13 · Dinner Party', 'Cooking Show, S2 E7 · Dinner Party']);
});

test('P2. guard: "Breaking Bad" keeps its show first (an episode of that name elsewhere comes after)', async () => {
  const p = await results('breaking bad', { series: [show('Breaking Bad', '2008', 'tt0903747', 'exact')], episodes: [ep('Lawyer Prequel', 'tt3032476', 6, 7, 'Breaking Bad')] });
  assert.deepEqual(p.groups(), ['TV Shows', 'Episodes']);
});

test('P2. on a phone, "Dinner Party": the films keep one row above Episodes, "Show 4 more" opens the rest in place', async () => {
  const films = [film('Dinner Party', '2016', 'tt5000003', 'exact'), ...[1, 2, 3, 4, 5, 6].map((i) => film('The Dinner Party', `${2010 + i}`, `tt500001${i}`))];
  const p = await results('dinner party', { movie: films, episodes: DINNER, phone: true });
  assert.deepEqual(p.groups(), ['Movies', 'Episodes']);
  const movies = p.root.children.find((el) => el.attrs['aria-label'] === 'Movies');
  const shown = () => movies.querySelectorAll('.card').filter((c) => !c.hidden).map((c) => c.textContent);
  assert.deepEqual(shown(), ['Dinner Party', 'The Dinner Party', 'The Dinner Party'], 'the exact title first, one row');
  const more = movies.querySelector('.search-more');
  assert.equal(more.textContent, 'Show 4 more');
  more.dispatch('click');
  assert.equal(shown().length, 7);
  assert.equal(movies.querySelector('.search-more'), null);
  // Not on a phone, or with Episodes first: every card, as before.
  const wide = await results('dinner party', { movie: films, episodes: DINNER });
  assert.equal(wide.root.querySelectorAll('.card').filter((c) => !c.hidden && !c.matches('.episode-hit')).length, 7);
  const top = await results('dinner party s4e13', { movie: films, episodes: [{ ...DINNER[0], se: true }], phone: true });
  assert.deepEqual(top.groups(), ['Episodes', 'Movies']);
  assert.equal(top.root.querySelector('.search-more'), null);
  // Nothing to fold: no button.
  const one = await results('pine barrens', { movie: [film('Pine Barrens', '2014', 'tt5000001', 'exact')], episodes: [PINE], phone: true });
  assert.equal(one.root.querySelector('.search-more'), null);
});

test('P3. no exact title: Episodes first', async () => {
  const p = await results('treehouse of horror iv', { series: [show('Treehouse Stories', '2001', 'tt5000004')], episodes: [ep('Springfield Family', 'tt0000001', 5, 5, 'Treehouse of Horror IV')] });
  assert.deepEqual(p.groups(), ['Episodes', 'TV Shows']);
});

test('P1/P3. a late Episodes answer still goes first when nothing was pressed (it never moves once in)', async () => {
  const p = await results('pine barrens', { series: [show('Pine Lake', '2010', 'tt5000005')] });
  assert.deepEqual(p.groups(), ['TV Shows']);
  await p.episodes([PINE]);
  assert.deepEqual(p.groups(), ['Episodes', 'TV Shows']);
});

test('P4. pressed before Episodes answered: it goes after the first group, below a finger', async () => {
  const p = await results('pine barrens', { series: [show('Pine Lake', '2010', 'tt5000005')], movie: [film('Barrens', '2012', 'tt5000006')] });
  const first = p.groups()[0];
  p.press();
  await p.episodes([PINE]);
  assert.equal(p.groups()[0], first, 'the row under the finger stays where it was');
  assert.equal(p.groups()[1], 'Episodes');
  // On a phone, too, nothing above a finger folds.
  const films = [1, 2, 3, 4, 5].map((i) => film('Barrens', `${2010 + i}`, `tt500002${i}`));
  const q = await results('pine barrens', { movie: films, phone: true });
  q.press();
  await q.episodes([PINE]);
  assert.deepEqual(q.groups(), ['Movies', 'Episodes']);
  assert.equal(q.root.querySelector('.search-more'), null);
});

test('C. a tap opens the show on that episode', async () => {
  const p = await results('pine barrens', { episodes: [PINE] });
  p.cards()[0].dispatch('click');
  assert.equal(p.opened.length, 1);
  assert.equal(p.opened[0].id, 'tt0000006');
  assert.equal(p.opened[0].kind, 'series');
  // The follow-up (docs/COLD-SEARCH.md "The picked episode"): marked as picked, so the show's page says which one.
  assert.deepEqual({ ...p.ctx.openAt }, { key: 'series/tt0000006', season: 3, episode: 11, name: 'Pine Barrens', picked: true });
});

test('C. Play offers the picked episode even on a show the viewer is in the middle of', () => {
  const ctx = vm.createContext({ finished: (m) => m.position >= m.duration - 60, isResumable: () => true,
    primaryTarget: () => ({ season: 5, episode: 2 }) });
  vm.runInContext(`${between('function lastPlayed(', '// The aired episode after')}; this.sheetTarget = sheetTarget;`, ctx);
  const avail = { local: [{ season: 5, episodes: [1], position: 3000, duration: 3000, played_at: 9 }] };
  const pick = { key: 'series/tt0000006', season: 3, episode: 11, picked: true };
  assert.deepEqual({ ...ctx.sheetTarget({ at: pick, avail }, {}) }, pick, 'before: Play said S5 E2, where the viewer is');
  // New episodes' card (no pick) still gives way to where the viewer is, as before.
  assert.deepEqual({ ...ctx.sheetTarget({ at: { season: 3, episode: 11 }, avail }, {}) }, { season: 5, episode: 2 });
});

test('See all. a group of one result has no "See all"; two or more keep it', async () => {
  const p = await results('heat', { movie: [film('Kilnfire', '1995', 'tt5000010', 'exact')], series: [show('Kilnfire Wave', '2020', 'tt5000011'), show('Kilnfire Seekers', '2021', 'tt5000012')], episodes: [] });
  const link = (label) => p.root.children.find((el) => el.attrs?.['aria-label'] === label).querySelector('.shelf-link').hidden;
  assert.equal(link('Movies'), true, 'before: "See all" over Kilnfire alone');
  assert.equal(link('TV Shows'), false);
});

test('Z. nothing anywhere: the one "Try the title…" line; Episodes is asked only for text with a letter', async () => {
  const p = await results('zqxjvwpk', { episodes: [] });
  assert.match(p.root.textContent, /^Try the title, an actor or a year\.(?:Clear search)?$/, p.root.textContent);
  assert.deepEqual(p.groups(), []);
  const n = await results('1999', { movie: [film('1999', '1999', 'tt5000007', 'exact')] });
  assert.ok(!n.asked.some((path) => path.startsWith('/api/entertainment/episodes')), n.asked.join(' | '));
});

test('Z. Episodes found but no titles: no "No results" line', async () => {
  const p = await results('ozymandias', { episodes: [ep('Chemistry Teacher', 'tt0000002', 5, 14, 'Ozymandias')] });
  assert.deepEqual(p.groups(), ['Episodes']);
  assert.doesNotMatch(p.root.textContent, /Try the title/);
});
