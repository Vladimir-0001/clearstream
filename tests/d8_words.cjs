// Day 8, words team (docs/CATALOG.md "Day 8: words"): the UI never claims something that isn't happening.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test --test-concurrency=1 tests/d8_words.cjs
// W1  U8-2: a pack chosen in "Choose a version" and its Download dialog say the same true thing: it downloads whole,
//     in order from its first episode, so the asked episode plays once the download has reached it. Size kept.
// W2  U8-5: a library title that is only a download in progress is listed under "Downloading" in search (suggestions
//     and the results page), not "In your library", as its title page says "Not in your library yet".
// W3  U8-7: while the rights question waits for the viewer, Get & play's busy label says "Waiting for your answer",
//     never "Still working…"; once answered it goes back to its words with a fresh 3 s.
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

// ---------- W1: the pack chooser and the Download dialog

const MR_HALFWAY = { kind: 'series', seasons: [1, 2, 3], size_bytes: 29e9, tier_label: 'Full HD 1080p', availability: { label: 'Well shared' },
  compat: { level: 'browser' }, english: true, title: 'Mr.Halfway.S01-S03.1080p', provider_name: 'catalog_index' };

// The real confirmDownload (a closure in renderTitle), with the dialog's parts as plain text holders.
function downloadDialog() {
  const parts = {};
  for (const id of ['release-dialog', 'release-heading', 'release-meta', 'release-note', 'release-file', 'release-attest', 'release-error'])
    parts[`#${id}`] = { textContent: '', hidden: false, checked: false, showModal() { this.open = true; } };
  const ctx = vm.createContext({
    state: { admin: false }, $: (sel) => parts[sel], targetLabel: (t) => (t ? `Mr Halfway · S${t.season} E${t.episode} · Champ` : 'Mr Halfway'),
    fmtBytes: (n) => `${Math.round(n / 1e9)} GB`, epShort: (s, e) => `S${s} E${e}`, rightsRemembered: () => false,
    releaseSubmit() {}, // #295: the dialog's button words (Get & play or Download), not what this test reads
  });
  vm.runInContext(`${between('  const confirmDownload = (r, target, opener) => {', '  const releaseRow = (')}\nglobalThis.confirmDownload = confirmDownload;`, ctx);
  return (r, target) => {
    ctx.confirmDownload(r, target, null);
    assert.ok(parts['#release-dialog'].open);
    return parts['#release-note'].textContent;
  };
}
function chooserLine(packs, target) {
  const ctx = vm.createContext({});
  vm.runInContext(between('function packSpan(', '// ---------- press play ----------'), ctx);
  return ctx.packWords(packs, target, 'Mr Halfway S3 E2').line;
}

test('W1. U8-2: the chooser and the Download dialog both say the pack comes in order, and the size stays', () => {
  const target = { season: 3, episode: 2 };
  const line = chooserLine([{ release: MR_HALFWAY }], target);
  const note = downloadDialog()(MR_HALFWAY, target);
  // The same truth in both: whole, in order from the first episode; the asked episode plays once the download reaches it.
  for (const words of [line, note]) {
    assert.match(words, /It downloads in order, from its first episode/);
    assert.match(words, /plays once the download has reached it/);
    assert.doesNotMatch(words, /as soon as its opening has arrived|Watch appears here once the file is ready/);
  }
  assert.match(line, /^One larger download with every episode of seasons 1–3\. /);
  assert.equal(note, 'Downloads to your library. This is a multi-season pack (29 GB), not just one episode. '
    + 'It downloads in order, from its first episode: S3 E2 plays once the download has reached it.');
});

test('W1. a season pack names its season and size; a single copy says Play comes with its opening', () => {
  const dialog = downloadDialog();
  const season = { ...MR_HALFWAY, kind: 'season', seasons: [3], size_bytes: 6e9 };
  assert.equal(dialog(season, { season: 3, episode: 2 }), 'Downloads to your library. This is the whole of season 3 (6 GB), not just one episode. '
    + 'It downloads in order, from its first episode: S3 E2 plays once the download has reached it.');
  assert.match(chooserLine([{ release: season }], { season: 3, episode: 2 }), /^One larger download with every episode of all of season 3\. It downloads in order/);
  // One episode's own file (or a film): progressStrip offers Play once its opening is on the NAS, not when it finishes.
  const single = { ...MR_HALFWAY, kind: 'episode', seasons: [3], episodes: [2], size_bytes: 1e9 };
  assert.equal(dialog(single, { season: 3, episode: 2 }), 'Downloads to your library. Play appears here as soon as its opening has arrived.');
  assert.equal(dialog({ ...single, kind: 'movie', compat: { level: 'external', reason: 'Needs converting.' } }, null),
    'Downloads to your library. Play appears here as soon as its opening has arrived. Needs converting.');
  // A pack without an episode asked for (none is named).
  assert.match(dialog(MR_HALFWAY, null), /each episode plays once the download has reached it\.$/);
});

// ---------- W2: search's "In your library" group

const MATRIX_DOWNLOADING = { key: 'movie:tt0133093', kind: 'movie', name: 'The Matrix', year: '1999', title: { poster: null }, files: [], summary: {} };
const KILNFIRE_HERE = { key: 'movie:tt8100015', kind: 'movie', name: 'Kilnfire', year: '1995', title: { poster: null }, files: [{ media: { id: 1 } }], summary: {} };

function searchContext(dom, library) {
  const ctx = vm.createContext({
    URLSearchParams, encodeURIComponent, AbortController, AbortSignal, h: dom.h, $$: dom.$$, document: dom.doc, globalThis: {},
    sessionGeneration: 0, typeaheadForget: new Set(), // day 23 review (B1): the typeahead's account and its sign-out hook
    setTimeout: (fn) => { fn(); return 0; }, clearTimeout() {},
    icon: () => dom.h('svg', {}), skeletons: () => {}, routeSignal: () => new AbortController().signal, isAbort: () => false, report() {},
    titleCard: (t) => dom.h('div', { class: 'card' }, t.title), librarySearchCard: (g) => dom.h('div', { class: 'card' }, g.name),
    emptyState() {}, openSearchHit() {}, submitSearch() {}, clearSearch() {},
    cachedApi: (path) => Promise.resolve({ items: path.startsWith('/api/library') ? library : [], corrected: '' }),
  });
  vm.runInContext(between('const SEARCH_GROUPS =', 'function openSearchHit('), ctx);
  return ctx;
}
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

test('W2. U8-5: suggestions list a download in progress under "Downloading", not "In your library"', async () => {
  const dom = makeDocument();
  const ctx = searchContext(dom, [MATRIX_DOWNLOADING, KILNFIRE_HERE]);
  vm.runInContext(between('function attachTypeahead(', 'function submitSearch('), ctx);
  const form = dom.h('form', {}), input = dom.h('input', {}), list = dom.h('div', {});
  list.id = 'suggest';
  dom.doc.body.append(form);
  form.append(input, list);
  ctx.attachTypeahead(form, input, list);
  input.focus();
  input.value = 'the';
  input.dispatch('input');
  await settle();
  await settle();
  const rows = list.children.map((row) => [row.matches('.suggest-head') ? 'head' : 'option', row.textContent]);
  const library = rows.slice(rows.findIndex(([, t]) => t === 'In your library'));
  assert.deepEqual(library, [
    ['head', 'In your library'],
    ['option', 'KilnfireMovie · 1995'],
    ['head', 'Downloading'],
    ['option', 'The MatrixMovie · 1999 · Downloading'], // " · Downloading" is visually hidden: the head says it on screen
    ['option', 'See all results for “the”'],
  ]);
});

test('W2. only downloads in progress: no "In your library" head at all', async () => {
  const dom = makeDocument();
  const ctx = searchContext(dom, [MATRIX_DOWNLOADING]);
  vm.runInContext(between('function attachTypeahead(', 'function submitSearch('), ctx);
  const form = dom.h('form', {}), input = dom.h('input', {}), list = dom.h('div', {});
  list.id = 'suggest';
  dom.doc.body.append(form);
  form.append(input, list);
  ctx.attachTypeahead(form, input, list);
  input.focus();
  input.value = 'matrix';
  input.dispatch('input');
  await settle();
  await settle();
  const heads = list.children.filter((row) => row.matches('.suggest-head')).map((row) => row.textContent);
  assert.ok(!heads.includes('In your library'), heads.join(', '));
  assert.ok(heads.includes('Downloading'));
});

test('W2. the results page: titles in your library, then the downloads in progress under their own head', async () => {
  const dom = makeDocument();
  const ids = {};
  for (const id of ['search-results', 'global-q', 'search-page-q', 'search-heading']) ids[`#${id}`] = dom.h('div', {});
  const ctx = searchContext(dom, [MATRIX_DOWNLOADING, KILNFIRE_HERE]);
  ctx.$ = (sel, root) => (root ? root.querySelector(sel) : ids[sel]);
  vm.runInContext(between('function loadSearch(', '// Typeahead suggestions'), ctx);
  ctx.loadSearch('the');
  await settle();
  await settle();
  const section = ids['#search-results'].children.find((s) => s.attrs['aria-label'] === 'In your library');
  const [head, grid, coming] = section.children;
  assert.equal(head.querySelector('h2').textContent, 'In your library 1');
  assert.deepEqual(grid.children.map((c) => c.textContent), ['Kilnfire']);
  assert.equal(coming.hidden, false);
  assert.equal(coming.querySelector('h3').textContent, 'Downloading 1');
  assert.deepEqual(coming.querySelectorAll('.card').map((c) => c.textContent), ['The Matrix']);

  // Only the download: none under the head, as its title page says "Not in your library yet" (day 30: no "No titles
  // in your library match" line, an empty grid; the group shows for its download).
  const only = makeDocument();
  const ids2 = {};
  for (const id of ['search-results', 'global-q', 'search-page-q', 'search-heading']) ids2[`#${id}`] = only.h('div', {});
  const ctx2 = searchContext(only, [MATRIX_DOWNLOADING]);
  ctx2.$ = (sel, root) => (root ? root.querySelector(sel) : ids2[sel]);
  vm.runInContext(between('function loadSearch(', '// Typeahead suggestions'), ctx2);
  ctx2.loadSearch('matrix');
  await settle();
  await settle();
  const lib = ids2['#search-results'].children.find((s) => s.attrs['aria-label'] === 'In your library');
  assert.equal(lib.hidden, false);
  assert.equal(lib.children[1].children.length, 0);
  assert.deepEqual(lib.children[2].querySelectorAll('.card').map((c) => c.textContent), ['The Matrix']);
});

// ---------- W3: "Still working…" while the rights question waits

function busyContext() {
  const timers = [];
  const ctx = vm.createContext({
    setTimeout: (fn, ms) => timers.push({ fn, ms, live: true }) - 1,
    clearTimeout: (id) => { if (timers[id]) timers[id].live = false; },
  });
  vm.runInContext(between('function stillWorking(', '// A press that may wait'), ctx);
  const fire = () => timers.forEach((t) => { if (t.live) { t.live = false; t.fn(); } });
  const label = { textContent: 'Starting…', isConnected: true };
  const question = () => {
    const handlers = [];
    return { addEventListener: (name, fn) => handlers.push(fn), close: () => handlers.splice(0).forEach((fn) => fn()) };
  };
  return { ctx, timers, fire, label, question };
}

test('W3. U8-7: the question opens before 3 s: "Waiting for your answer", never "Still working…", then a fresh 3 s', () => {
  const { ctx, timers, fire, label, question } = busyContext();
  ctx.stillWorking(label);
  const rights = question();
  ctx.askingViewer(rights);
  assert.equal(label.textContent, 'Waiting for your answer');
  fire(); // the 3 s pass while the viewer reads
  assert.equal(label.textContent, 'Waiting for your answer');
  rights.close();
  assert.equal(label.textContent, 'Starting…', 'back to its words once answered');
  assert.equal(timers.at(-1).ms, 3000, 'a fresh 3 s from the answer');
  fire();
  assert.equal(label.textContent, 'Still working…', 'slow after the answer: says so again');
});

test('W3. a question opening after "Still working…" replaces it, and the answer brings back the first words', () => {
  const { ctx, fire, label, question } = busyContext();
  ctx.stillWorking(label);
  fire();
  assert.equal(label.textContent, 'Still working…');
  const rights = question();
  ctx.askingViewer(rights);
  assert.equal(label.textContent, 'Waiting for your answer');
  rights.close();
  assert.equal(label.textContent, 'Starting…');
});

test('W3. an action that ended leaves the label alone when the question closes; one that starts mid-question waits', () => {
  const { ctx, fire, label, question } = busyContext();
  const stop = ctx.stillWorking(label);
  const rights = question();
  ctx.askingViewer(rights);
  stop(); // e.g. Cancel: pressing() puts the button back itself
  label.textContent = 'Play';
  rights.close();
  fire();
  assert.equal(label.textContent, 'Play');
  const other = { textContent: 'Adding…', isConnected: true };
  const again = question();
  ctx.askingViewer(again);
  ctx.stillWorking(other);
  assert.equal(other.textContent, 'Waiting for your answer');
  again.close();
  assert.equal(other.textContent, 'Adding…');
});

test('W3. the real rights question tells the busy label (pressing → rightsAcknowledged)', async () => {
  const dom = makeDocument();
  const timers = [];
  let dialog = null;
  const ctx = vm.createContext({
    state: { username: 'ana' }, h: dom.h, toast() {}, console,
    localStorage: { getItem: () => null, setItem() {} },
    setTimeout: (fn, ms) => timers.push({ fn, ms, live: true }) - 1,
    clearTimeout: (id) => { if (timers[id]) timers[id].live = false; },
    document: { body: { append: (d) => {
      dialog = d;
      d.showModal = () => { d.open = true; };
      d.close = () => { d.open = false; d.dispatch('close'); };
      d.remove = () => {};
    } } },
  });
  vm.runInContext(`${between('function stillWorking(', '// Releases this tab started')}
    ${between('const rightsKey = () =>', 'function setReadyAhead(')}
    ${between('function rightsAcknowledged(', 'function rightsRemembered(')}`, ctx);
  const btn = dom.h('button', {}, 'Get & play');
  dom.doc.body.append(btn);
  Object.assign(btn, { offsetWidth: 120, removeAttribute(k) { delete this.attrs[k]; } });
  Object.defineProperty(btn, 'childNodes', { get() { return this.nodes; } });
  let answered = null;
  const done = ctx.pressing(btn, () => ctx.rightsAcknowledged().then((ok) => { answered = ok; }));
  await settle();
  assert.ok(dialog?.open, 'the question is open');
  const label = () => btn.children.at(-1).textContent;
  assert.equal(label(), 'Waiting for your answer');
  timers.forEach((t) => { if (t.live) { t.live = false; t.fn(); } }); // 3 s and more pass
  assert.equal(label(), 'Waiting for your answer', 'never "Still working…" while the viewer reads');
  dialog.close(); // Cancel
  await done;
  assert.equal(answered, false);
  assert.equal(btn.textContent, 'Get & play', 'the button is back');
});
