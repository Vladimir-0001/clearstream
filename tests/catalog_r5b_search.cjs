// Day 1 user-team findings (docs/CATALOG.md "Day 1"): a respelled search says what it searched for, the TV sign-in
// words match the TV, and a member's Downloads page shows the NAS speed only beside their own moving downloads.
// Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { makeDocument } = require('./downloads_dom.js');

const source = fs.readFileSync('app/static/app.js', 'utf8');
// Day 47 (docs/FRONTEND-PERFORMANCE.md "Day 47: lazy Downloads"): Downloads' rows, removal notes and magnet form are
// downloads.js's (beside the app.js it is given; the code before that change has them in app.js itself).
const DL_PATH = 'app/static/app.js'.replace(/app\.js$/, 'downloads.js');
const DL = fs.existsSync(DL_PATH) ? fs.readFileSync(DL_PATH, 'utf8') : fs.readFileSync('app/static/app.js', 'utf8');
const dlBetween = (from, to) => {
  const at = DL.indexOf(from), end = DL.indexOf(to, at);
  if (at < 0 || end <= at) throw new Error(`downloads.js has ${from} … ${to}`);
  return DL.slice(at, end);
};
// updateDownloads asks downloads.js beside the list (downloadsView): here, the functions already run in the context.
const DL_VIEW = 'var downloadsJs = null; var downloadsView = async () => ({ showRemoved: (l, r) => showRemoved(l, r), '
  + 'renderTorrents: (l, t) => renderTorrents(l, t) });';
const html = fs.readFileSync('app/static/index.html', 'utf8');
const between = (from, to) => {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start, `${from} … ${to}`);
  return source.slice(start, end);
};
const text = (node) => (node === null || node === undefined ? '' : typeof node === 'string' ? node
  : node.hidden ? '' : node.nodes.map(text).join(''));

function searchPage(answers) {
  const dom = makeDocument();
  const ids = {};
  for (const id of ['search-results', 'global-q', 'search-page-q', 'search-heading']) ids[`#${id}`] = dom.h('div', {});
  const $ = (sel, root) => (root ? root.querySelector(sel) : ids[sel]);
  const context = vm.createContext({
    URLSearchParams, encodeURIComponent, AbortController, AbortSignal, h: dom.h, $, document: {}, globalThis: {},
    setTimeout, clearTimeout, queueMicrotask, // browser scheduling: ready catalog answers share one turn (day 29)
    icon: () => dom.h('svg', {}), skeletons: () => {}, routeSignal: () => new AbortController().signal,
    isAbort: () => false, report: () => {}, titleCard: (t) => dom.h('div', { class: 'card' }, t.title),
    librarySearchCard: (g) => dom.h('div', { class: 'card' }, g.name),
    emptyState: (root, { title }) => root.replaceChildren(dom.h('p', { class: 'empty' }, title)),
    cachedApi: (path) => Promise.resolve(answers(new URLSearchParams(path.split('?')[1]))),
  });
  vm.runInContext(between('const SEARCH_GROUPS =', 'function openSearchHit('), context);
  vm.runInContext(between('function loadSearch(', '// Typeahead suggestions'), context);
  return { context, root: ids['#search-results'] };
}
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
const OFFICE = [{ id: 'tt0386676', title: 'The Office', match: 'exact' }];

test('a respelled search says "Showing results for" and See all follows the respelling', async () => {
  const { context, root } = searchPage((p) => (p.get('kind') === 'series' ? { items: OFFICE, corrected: 'the office' }
    : p.get('kind') === 'movie' ? { items: [], corrected: null } : { items: [] }));
  context.loadSearch('teh office');
  await settle();
  const note = root.querySelector('.search-respelled');
  assert.equal(note.hidden, false);
  assert.equal(note.textContent, 'Showing results for “the office”');
  const series = root.children.find((s) => s.attrs['aria-label'] === 'TV Shows');
  assert.equal(series.querySelector('.shelf-link').href, '#/series?q=the%20office');
  assert.match(text(series), /The Office/);
});

test('a search answered as typed says nothing about spelling', async () => {
  const { context, root } = searchPage((p) => ({ items: p.get('kind') === 'series' ? OFFICE : [], corrected: null }));
  context.loadSearch('the office');
  await settle();
  assert.equal(root.querySelector('.search-respelled').hidden, true);
});

test('the Link page and Settings describe what the TV shows: a code, no "Sign in with a code" button', () => {
  // The TV's sign-in screen shows its code straight away (apps/tv-web/www/js/app.js "Or sign in on your phone").
  assert.match(fs.readFileSync('apps/tv-web/www/js/app.js', 'utf8'), /Or sign in on your phone: open/);
  assert.doesNotMatch(source + html, /Sign in with a code/);
  assert.match(html, /Its sign-in screen shows a code: enter it here\./);
  // Day 28 (docs/UI.md): Settings' Devices panel is the Link a TV button alone; the Link page says the rest.
  // (Round 11: the Devices panel lives in settings.js.)
  assert.match(fs.readFileSync('app/static/settings.js', 'utf8'), /class: "btn btn-secondary btn-sm device-link", href: "#\/link" \}, icon\("tv"\), "Link a TV"\)/);
  assert.doesNotMatch(source, /enter the code its sign-in screen shows/);
});

function downloadsPage({ admin, torrents }) {
  const dom = makeDocument();
  const el = {};
  for (const sel of ['#torrent-list', '#downloads-status', '#speed-down', '#speed-up', '#active-count',
    '#view-downloads .stats', '#add-panel']) el[sel] = dom.h('div', {});
  const context = vm.createContext({
    state: { admin }, h: dom.h, $: (sel) => el[sel], emptyState: () => {}, renderTorrents: () => {},
    fmtSpeed: (n) => `${n} B/s`, downloadsActive: true, DOWNLOADS_BUSY_MS: 3000, DOWNLOADS_IDLE_MS: 15000,
    api: () => Promise.resolve({ torrents, transfer: { dl_info_speed: 4e6, up_info_speed: 1e5 } }),
  });
  vm.runInContext(`let downloadsRequest = null, downloadsDelay = 0;\n${between('async function updateDownloads(', '\nfunction ')}
    ${dlBetween('// Day 21 (PT-71', '// Rows are keyed by hash')}
    ${DL_VIEW}
    globalThis.run = (request) => { downloadsRequest = request; return updateDownloads(false, request); };`, context);
  return { context, el };
}
const finished = { progress: 1, paused: false };

// Day 20 (U20-7, docs/BRAND.md "Day 20: feels bought, not built"): the status line is words ("All downloaded",
// "1 downloading"), and the NAS's speeds are the administrator's, shown only while something moves.
test('a member with nothing of theirs moving sees no NAS speed, and the page says it has all arrived', async () => {
  const { context, el } = downloadsPage({ admin: false, torrents: Array.from({ length: 32 }, () => finished) });
  await context.run({ controller: new AbortController() });
  assert.equal(el['#downloads-status'].textContent, 'All downloaded');
  assert.equal(el['#view-downloads .stats'].hidden, true);
});

test('a member downloading sees how many, and no NAS speed (their row says its own)', async () => {
  const { context, el } = downloadsPage({ admin: false, torrents: [finished, { progress: 0.3, paused: false, dlspeed: 1e6 }, { progress: 0.1, paused: true }] }); // day 22: arriving
  await context.run({ controller: new AbortController() });
  assert.equal(el['#downloads-status'].textContent, '1 downloading · 1 paused');
  assert.equal(el['#view-downloads .stats'].hidden, true);
  assert.match(html, /<span class="visually-hidden">NAS download speed<\/span>/);
});

test('the administrator sees the speeds while something moves, labelled as the NAS\'s, behind Advanced (day 30)', async () => {
  const quiet = downloadsPage({ admin: true, torrents: [finished] });
  await quiet.context.run({ controller: new AbortController() });
  assert.equal(quiet.el['#view-downloads .stats'].hidden, true, 'Advanced off: no NAS speeds, no magnet box');
  assert.equal(quiet.el['#add-panel'].hidden, true);
  const { context, el } = downloadsPage({ admin: true, torrents: [finished] });
  context.state.advanced = true;
  await context.run({ controller: new AbortController() });
  assert.equal(el['#view-downloads .stats'].hidden, false);
  assert.equal(el['#add-panel'].hidden, false);
  // Day 26: the label is the markup's (set once), no longer written by every poll. Day 30: its spoken names alone (the
  // hover title said it a third time).
  assert.match(html, /<span class="visually-hidden">NAS upload speed<\/span>/);
});

test('suggestions while typing ask the catalog not to respell; the results page lets it (day-1 review)', () => {
  const { context } = searchPage(() => ({ items: [] }));
  const ask = (suggest) => new URLSearchParams(vm.runInContext(`catalogSearchPath('series', 'lass', ${suggest})`, context).split('?')[1]);
  assert.equal(ask(true).get('suggest'), '1');
  assert.equal(ask(false).get('suggest'), null);
  assert.match(between('// Typeahead suggestions', 'input.addEventListener("input"'), /searchGroup\(key, q, mine\.controller\.signal, true\)/);
});
