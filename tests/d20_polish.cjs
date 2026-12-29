'use strict';
// Day 20, feels bought, not built (docs/BRAND.md "Day 20: feels bought, not built"; user team U20-4..7, U20-9).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d20_polish.cjs
// L  Library: one quiet line ("2 shows · 1 film") instead of counts, amber "Missing episodes" and "781 MB · 22 files";
//    a show the catalog doesn't know is listed once in Continue watching (U20-6); its card speaks of episodes, not
//    "Episode totals need a matching catalog entry"; missing episodes are a neutral tag; files and sizes are the
//    administrator's.
// D  Downloads: "1 downloading · 1 paused" or "All downloaded", no NAS speed chips for members nor at 0 B/s; a
//    member's row says "27%", not "27.2% of 67 MB"; pause and remove stay beside the title (data-icon-actions).
// T  The title page: the body goes on after the header's first sentence (Dune said it twice); the availability row
//    says "Ready to watch · Full HD 1080p" and "Added by you" on its own line, no "67 MB · you" for members (U20-9);
//    a film already downloading whose opening isn't in yet offers Play with how far it is, not Get & play (U20-5);
//    0 B/s says nothing is arriving, not "slower than the film" (U20-4). The family's favourite path holds: a film not
//    on the NAS is still Get & play.
// S  Settings: one sentence per panel; the rights Ready-ahead confirms are still said; one About panel.
// L, D and T run app.js's real functions in a vm (T with tests/d17_web.cjs's title-sheet page); S reads the source.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { makeDocument } = require('./downloads_dom.js');
const { clockLimit } = require('./virtual_clock.js');

// D20P_APP: another app.js to run these against (the code before this change, to see them fail there).
const SOURCE = fs.readFileSync(process.env.D20P_APP || 'app/static/app.js', 'utf8');
// Day 47 (docs/FRONTEND-PERFORMANCE.md "Day 47: lazy Downloads"): Downloads' rows, removal notes and magnet form are
// downloads.js's (beside the app.js it is given; the code before that change has them in app.js itself).
const DL_PATH = (process.env.D20P_APP || 'app/static/app.js').replace(/app\.js$/, 'downloads.js');
const DL = fs.existsSync(DL_PATH) ? fs.readFileSync(DL_PATH, 'utf8') : fs.readFileSync((process.env.D20P_APP || 'app/static/app.js'), 'utf8');
const dlBetween = (from, to) => {
  const at = DL.indexOf(from), end = DL.indexOf(to, at);
  if (at < 0 || end <= at) throw new Error(`downloads.js has ${from} … ${to}`);
  return DL.slice(at, end);
};
// updateDownloads asks downloads.js beside the list (downloadsView): here, the functions already run in the context.
const DL_VIEW = 'var downloadsJs = null; var downloadsView = async () => ({ showRemoved: (l, r) => showRemoved(l, r), '
  + 'renderTorrents: (l, t) => renderTorrents(l, t) });';
const between = (from, to) => {
  const at = SOURCE.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  const end = SOURCE.indexOf(to, at);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return SOURCE.slice(at, end);
};
const flush = async () => { for (let i = 0; i < 10; i++) await new Promise(setImmediate); };

// ---------- a small DOM (tests/d17_web.cjs's): compound selectors, parents, isConnected, focus

function dom() {
  const document = { activeElement: null, body: null, createElement: () => ({ canPlayType: () => '' }) };
  const parse = (sel) => {
    const tag = /^[a-z]+/.exec(sel)?.[0] ?? null;
    const classes = [...sel.matchAll(/\.([\w-]+)/g)].map((m) => m[1]);
    const attrs = [...sel.matchAll(/\[([\w-]+)(?:="([^"]*)"|=([^\]]*))?\]/g)].map((m) => [m[1], m[2] ?? m[3]]);
    return (n) => (!tag || n.tag === tag) && classes.every((c) => n.classes().includes(c))
      && attrs.every(([k, v]) => (v === undefined ? k in n.attrs : String(n.attrs[k]) === v));
  };
  class El {
    constructor(tag, attrs = {}, kids = []) {
      this.tag = tag; this.attrs = {}; this.listeners = {}; this.parent = null; this.kids = []; this.style = {};
      this.classList = { add() {}, remove() {}, toggle() {}, contains: () => false };
      for (const [k, v] of Object.entries(attrs ?? {})) {
        if (v === null || v === undefined || v === false) continue;
        if (k.startsWith('on')) this.addEventListener(k.slice(2), v);
        else this.attrs[k] = v === true ? '' : String(v);
      }
      this.append(...kids);
    }
    classes() { return String(this.attrs.class ?? '').split(/\s+/).filter(Boolean); }
    get hidden() { return 'hidden' in this.attrs; }
    set hidden(v) { if (v) this.attrs.hidden = ''; else delete this.attrs.hidden; }
    get disabled() { return 'disabled' in this.attrs; }
    set disabled(v) { if (v) this.attrs.disabled = ''; else delete this.attrs.disabled; }
    get dataset() { return Object.fromEntries(Object.entries(this.attrs).filter(([k]) => k.startsWith('data-')).map(([k, v]) => [k.slice(5), v])); }
    get children() { return this.kids.filter((k) => k instanceof El); }
    get childNodes() { return [...this.kids]; }
    get textContent() { return this.kids.map((k) => (k instanceof El ? k.textContent : String(k))).join(''); }
    set textContent(v) { this.replaceChildren(...(v === '' || v == null ? [] : [String(v)])); }
    get isConnected() { return this.root || !!this.parent?.isConnected; }
    append(...kids) {
      for (const k of kids.flat()) {
        if (k === null || k === undefined || k === false) continue;
        if (k instanceof El) { k.parent?.kids.splice(k.parent.kids.indexOf(k), 1); k.parent = this; }
        this.kids.push(k instanceof El ? k : String(k));
      }
    }
    prepend(...kids) { const was = this.kids; this.kids = []; this.append(...kids); this.kids.push(...was); }
    replaceChildren(...kids) { for (const k of this.kids) if (k instanceof El) k.parent = null; this.kids = []; this.append(...kids); }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return this.attrs[k] ?? null; }
    removeAttribute(k) { delete this.attrs[k]; }
    addEventListener(name, fn) { (this.listeners[name] ??= []).push(fn); }
    removeEventListener(name, fn) { this.listeners[name] = (this.listeners[name] ?? []).filter((f) => f !== fn); }
    click() { for (const fn of this.listeners.click ?? []) fn({ target: this, preventDefault() {} }); }
    all(sel, test = parse(sel), out = []) { for (const k of this.children) { if (test(k)) out.push(k); k.all(sel, test, out); } return out; }
    querySelector(sel) { return this.all(sel)[0] ?? null; }
    querySelectorAll(sel) { return this.all(sel); }
    closest(sel) { const test = parse(sel); let n = this; while (n && !test(n)) n = n.parent; return n ?? null; }
    contains(n) { while (n) { if (n === this) return true; n = n.parent; } return false; }
    focus() { document.activeElement = this; }
    scrollIntoView() {}
  }
  const h = (tag, attrs, ...kids) => new El(tag, attrs, kids);
  return { document, El, h };
}
const words = (n) => (n == null ? '' : typeof n === 'string' ? n : n.hidden ? '' : (n.kids ?? []).map(words).join(' ')).replace(/\s+/g, ' ').trim();

// ---------- L: the Library

// Sandbox Show (no catalog entry, so no title id): S2 E3 watched to its end, so /api/playback lists its next episode
// (S2 E4, media 8, `up_next`), and the Library's own group carries the same point as its resume.
const SHOW = {
  kind: 'series', name: 'Sandbox Show', title: null, metadata_available: false, year: null, file_count: 3, size: 6.3e7,
  summary: { seasons: 0 }, added_by: [], seasons: [],
  files: [{ media: { id: 7 }, season: 2, episodes: [3] }, { media: { id: 8 }, season: 2, episodes: [4] }, { media: { id: 9 }, season: 2, episodes: [4] }],
  resume: { media: { id: 8, title: 'Sandbox Show S02E04' }, season: 2, episodes: [4], up_next: { words: 'Next: S2 E4' } },
};
const FILM = { kind: 'movie', name: 'The Matrix', title: { id: 'tt0133093' }, files: [{ media: { id: 16 } }] };
const LIBRARY = { total: 2, errors: [], downloads_available: true, items: [SHOW, FILM],
  stats: { series: 2, movies: 1, episodes: 3, missing: 23, files: 22, size: 7.81e8, contributors: [] } };
const PLAYING = [{ media: { id: 8, title: 'Sandbox Show S02E04' }, up_next: { words: 'Next: S2 E4' }, position: 0, played_at: 9,
  display: { kind: 'series', title: 'Sandbox Show' } }];

function libraryPage() {
  const { document, h } = dom();
  const ids = {};
  for (const id of ['library-grid', 'library-overview', 'library-status', 'library-notice', 'library-owner', 'library-owner-wrap',
    'library-pager', 'library-page-label', 'library-q', 'library-sort', 'library-completion', 'library-kind', 'library-form']) ids[`#${id}`] = h('div', { id });
  for (const id of ['#library-q', '#library-sort', '#library-completion', '#library-kind', '#library-owner']) ids[id].value = '';
  ids['#library-completion'].value = 'all';
  ids['#library-pager'].append(h('button', { 'data-page': 'prev' }), h('button', { 'data-page': 'next' }));
  ids['#library-grid'].root = true;
  const ctx = vm.createContext({
    document, h, Promise, Map, Set, URLSearchParams, AbortController, AbortSignal, setTimeout, clearTimeout,
    $: (sel, root) => (root ? root.querySelector(sel) : ids[sel]),
    state: { library: { seq: 0, page: 1, controller: null } },
    syncPageUrl() {}, skeletons() {}, syncLibraryFilterButton() {},
    routeSignal: () => new AbortController().signal, HOME_TTL: 60000,
    api: () => Promise.resolve(JSON.parse(JSON.stringify(LIBRARY))),
    cachedApi: (url) => Promise.resolve(url === '/api/playback' ? JSON.parse(JSON.stringify(PLAYING)) : []),
    continueCard: (media) => h('article', { class: 'cw-card' }, media.title ?? ''),
    shelf: (label, cards) => h('section', { class: 'shelf' }, ...cards),
    epShort: (s, e) => `S${s} E${e}`,
    collectionShow: (g) => h('article', { class: 'show' }, g.name), collectionMovie: (g) => h('article', { class: 'film' }, g.name),
    emptyState() {}, clearLibraryFilters() {}, isAbort: () => false, report() {}, icon: () => h('svg'), fmtBytes: (n) => `${n} B`,
  });
  vm.runInContext(`${between('function plural(', '// A season pack')}
    ${between('function libraryFiltersActive(', 'function clearLibraryFilters(')}
    ${between('function libraryOverview(', 'function libraryFiltersActive(').includes('librarySummary') ? between('function librarySummary(', 'function libraryFiltersActive(') : between('const LIBRARY_STATS', 'function libraryFiltersActive(')}
    ${between(SOURCE.includes('const LIBRARY_CLOSE_WAIT_MS') ? 'const LIBRARY_CLOSE_WAIT_MS' : 'const LIBRARY_NEXTS_MS', 'async function openCompletionPlan(')} // 4b: its helpers sit above
    ${between('function continueCards(', 'async function loadContinue(')}
    this.loadLibrary = loadLibrary;`, ctx);
  return { ctx, ids, load: async () => { await ctx.loadLibrary(); await flush(); } };
}

test('L. U20-6: a show the catalog doesn\'t know is in the Library\'s Continue watching once, not twice', async () => {
  const p = libraryPage();
  await p.load();
  const cards = p.ids['#library-grid'].querySelectorAll('.cw-card').map((c) => c.textContent);
  // Before: ["Sandbox Show · S2 E4", "Sandbox Show S02E04"]: its resume card and the up-next point of the same file.
  // Day 21 (U21-8, tests/d21_polish.cjs): its words ("Next: S2 E4") name the episode, so the name doesn't again.
  // 4b (docs/STREAMING.md): the shelf is Home's, from /api/playback: its one point, as Home's continueCard draws it.
  assert.deepEqual(cards, ['Sandbox Show S02E04']);
});

test('L. U20-7: the Library opens with one quiet line, no counts dashboard, no bytes, no amber', async () => {
  const p = libraryPage();
  await p.load();
  const overview = p.ids['#library-overview'];
  assert.equal(words(overview), '2 shows · 1 film');
  assert.doesNotMatch(words(overview), /MB|files|Missing|Episodes ready/);
  assert.equal(overview.querySelectorAll('.has-missing').length, 0, 'nothing amber');
  assert.equal(p.ids['#library-status'].textContent, '', 'no "2 titles in this view" without a filter');
  p.ids['#library-q'].value = 'matrix';
  await p.load();
  assert.equal(p.ids['#library-status'].textContent, '2 titles match', 'a count when a filter narrows the view');
});

function showCard(group, { admin = false } = {}) {
  const { h } = dom();
  const ctx = vm.createContext({
    h, state: { admin, library: { downloadsAvailable: true } }, icon: () => h('svg'),
    posterEl: (name) => h('span', { class: 'poster' }, name), collectionOpen() {}, openCompletionPlan() {}, warmCompletion() {}, openTitle() {},
    playButton: (m, { label }) => h('button', { class: 'btn' }, `Play ${label}`), primaryTarget: () => null,
    epShort: (s, e) => `S${s} E${e}`, $: () => null,
  });
  vm.runInContext(`${between('function fmtBytes(', 'function hueFor(')}
    ${between('function episodeCount(', 'function tag(')}
    ${between('function plural(', '// A season pack')}
    ${between('function tag(', '\n}\n')}\n}
    ${between('function libraryPlayFile(', 'function collectionMovie(')}
    this.collectionShow = collectionShow;`, ctx);
  return ctx.collectionShow(group);
}

test('L. U20-7: a show the catalog doesn\'t know speaks of episodes; no "catalog entry", no "Local files", no bytes', () => {
  const card = showCard(SHOW);
  const said = words(card);
  assert.match(said, /Sandbox Show/);
  assert.match(said, /2 episodes/, 'S2 E3 and S2 E4 (two copies of E4 are one episode)');
  assert.doesNotMatch(said, /catalog entry|Local files|MB|files/i);
});

test('L. U20-7: missing episodes are a neutral tag; files and sizes are the administrator\'s', () => {
  const known = { ...SHOW, name: 'Mr Halfway', title: { id: 'tt8100001' }, metadata_available: true, year: '2018–2021', file_count: 4,
    size: 2e7, summary: { seasons: 3, ready: 3, specials_ready: 1, missing: 23, downloading: 0, upcoming: 0, unknown: 0, complete: false },
    seasons: [{ season: 1, ready: 3, missing: 3, downloading: 0, unknown: 0 }] };
  const member = showCard(known);
  // Day 21 (U21-8, tests/d21_polish.cjs): no tag at all now; the counts say "23 missing" once, and never in amber.
  assert.equal(member.querySelector('.tag'), null);
  assert.equal(member.querySelectorAll('.is-warn').length, 0, 'not amber: getting them is a choice');
  assert.doesNotMatch(words(member.querySelector('.collection-show-body > p')), /MB|files/);
  const admin = words(showCard(known, { admin: true }).querySelector('.collection-show-body > p'));
  assert.match(admin, /4 files, incl\. 1 extra copy/);
  assert.match(admin, /MB/);
});

// ---------- D: Downloads

const text = (node) => (node === null || node === undefined ? '' : typeof node === 'string' ? node
  : node.hidden ? '' : node.nodes.map(text).join(' ')).replace(/\s+/g, ' ').trim();
function downloadsRow({ admin = false, advanced = false } = {}) {
  const d = makeDocument();
  const ctx = vm.createContext({ state: { admin, advanced, username: 'ana' }, Date, document: d.doc, h: d.h, $: d.$, $$: d.$$ });
  ctx.icon = (name) => d.h('svg', { class: `icon-${name}` });
  vm.runInContext(between('function fmtBytes(', 'function hueFor('), ctx);
  vm.runInContext(dlBetween('const STATE_LABEL = {', '// Day 21 (PT-71'), ctx);
  vm.runInContext(dlBetween('// Rows are keyed by hash and updated in place', 'function playDownload(')
    + between('// Writes only what changed', '// Day 30: the administrator'), ctx);
  return { row: (t) => { const el = ctx.buildTorrentRow(t.hash); ctx.updateTorrentRow(el, t); return el; }, d };
}
const torrent = (extra) => ({ hash: 'a'.repeat(40), name: 'The.Godfather.1972.1080p', title: 'The Godfather (1972)', state: 'downloading',
  progress: 0.2724, size: 67 * 1024 * 1024, dlspeed: 0, eta: null, ratio: 0, num_seeds: 0, num_leechs: 0, paused: false, added_by: 'you',
  can_manage: true, media_id: null, files: 0, ...extra });

test('D. U20-7: a member\'s row says how far in a plain percentage, and no size once it is in the library', () => {
  const { row, d } = downloadsRow();
  const coming = row(torrent());
  assert.equal(d.$('.torrent-size', coming).textContent, '27% saved'); // day 30 (DOWNLOADS.md): "saved"
  assert.doesNotMatch(text(d.$('.torrent-meta', coming)), /MB/);
  // Day 30: a finished row's words are the server's label (torrents.py READY_LABEL).
  const done = row(torrent({ state: 'stalledUP', progress: 1, media_id: 16, files: 1, label: 'Ready to play' }));
  assert.doesNotMatch(text(d.$('.torrent-meta', done)), /MB/);
  assert.match(text(d.$('.torrent-meta', done)), /Ready to play/);
});

test('D. the administrator keeps the bytes (disk space is theirs to manage), behind Advanced since day 30', () => {
  const quiet = downloadsRow({ admin: true });
  assert.equal(quiet.d.$('.torrent-size', quiet.row(torrent())).textContent, '27% saved', 'Advanced off: the family\'s words');
  const { row, d } = downloadsRow({ admin: true, advanced: true });
  assert.equal(d.$('.torrent-size', row(torrent())).textContent, '27.2% of 67 MB');
  assert.equal(d.$('.torrent-size', row(torrent({ state: 'stalledUP', progress: 1, media_id: 16, files: 1 }))).textContent, '67 MB');
});

test('D. U20-7: pause and remove are icons beside the title; Play makes its own row', () => {
  const { row } = downloadsRow();
  assert.equal(row(torrent()).dataset.iconActions, 'true');
  assert.equal(row(torrent({ state: 'stalledUP', progress: 1, media_id: 16, files: 1 })).dataset.iconActions, 'false');
});

function downloadsPage({ admin, torrents, transfer }) {
  const d = makeDocument();
  const el = {};
  for (const sel of ['#torrent-list', '#downloads-status', '#speed-down', '#speed-up', '#active-count', '#view-downloads .stats', '#add-panel']) el[sel] = d.h('div', {});
  const ctx = vm.createContext({
    state: { admin }, h: d.h, $: (sel) => el[sel], emptyState: () => {}, renderTorrents: () => {},
    fmtSpeed: (n) => `${n} B/s`, downloadsActive: true, DOWNLOADS_BUSY_MS: 3000, DOWNLOADS_IDLE_MS: 15000,
    api: () => Promise.resolve({ torrents, transfer }),
  });
  vm.runInContext(`let downloadsRequest = null, downloadsDelay = 0;\n${between('async function updateDownloads(', '\nfunction ')}
    ${dlBetween('// Day 21 (PT-71', '// Rows are keyed by hash')}
    ${DL_VIEW}
    globalThis.run = (request) => { downloadsRequest = request; return updateDownloads(false, request); };`, ctx);
  return { run: () => ctx.run({ controller: new AbortController() }), el };
}

test('D. U20-7: no "0 B/s / 0 B/s" chips: the administrator sees the NAS speeds only while something moves', async () => {
  const waiting = [{ progress: 0.27, paused: false }];
  const still = downloadsPage({ admin: true, torrents: waiting, transfer: { dl_info_speed: 0, up_info_speed: 0 } });
  await still.run();
  assert.equal(still.el['#view-downloads .stats'].hidden, true);
  assert.equal(still.el['#downloads-status'].textContent, '1 waiting'); // day 22 (U22-6): nothing arriving
  const member = downloadsPage({ admin: false, torrents: waiting, transfer: { dl_info_speed: 4e6, up_info_speed: 0 } });
  await member.run();
  assert.equal(member.el['#view-downloads .stats'].hidden, true, 'a member\'s row says its own speed');
});

// ---------- T: the title page

test('T. U20-9: the body goes on after the header\'s first sentence; a sentence the header cut stays whole in the body', () => {
  const ctx = vm.createContext({});
  vm.runInContext(`${between('function firstSentence(', 'const seedersText')}; this.synopsisRest = synopsisRest; this.taglineWhole = taglineWhole; this.wholeSynopsis = wholeSynopsis;`, ctx);
  const dune = 'Paul Atreides arrives on Arrakis after his father accepts the stewardship of the dangerous planet. However, chaos ensues after a betrayal as forces clash to control melange, a precious resource.';
  // Day 22 (U22-8): Dune's 196 characters are all in the header (wholeSynopsis): no body starting "However, …".
  assert.equal(ctx.firstSentence(dune), dune);
  assert.equal(ctx.wholeSynopsis({ description: dune }), true);
  const two = `A long first sentence. ${'However, chaos ensues after a betrayal as forces clash to control melange. '.repeat(3)}`;
  assert.equal(ctx.synopsisRest(two), two.slice('A long first sentence. '.length).trim());
  assert.equal(ctx.taglineWhole({ description: two }), true, 'the header shows the whole first sentence');
  const long = `${'word '.repeat(60)}end. Then more.`;
  assert.equal(ctx.synopsisRest(long), long.trim(), 'the header had to cut it ("…"): the body has it all');
  assert.equal(ctx.taglineWhole({ description: long }), false);
  assert.equal(ctx.synopsisRest(''), '');
});

test('T. U20-4: the button\'s words: nothing arriving at 0 B/s, "slower than the film" only while it arrives slower', () => {
  const ctx = vm.createContext({});
  vm.runInContext(`${between('function downloadingWords(', '// Get & play can\'t start anything')}; this.downloadingWords = downloadingWords; this.downloadHint = downloadHint;`, ctx);
  const dl = (extra) => ({ phase: 'downloading', progress: 0.47, dlspeed: 0, stream: { ready: true, smooth: false }, ...extra });
  // Day 23 (U23-7): nothing arriving is its Downloads row's one state (tests/d23_web_truth.cjs W).
  assert.equal(ctx.downloadingWords(dl()), 'Waiting for sources · 47%');
  assert.equal(ctx.downloadingWords(dl({ dlspeed: 9e4 })), 'Downloading · 47% · slower than the film, it may pause to buffer');
  assert.equal(ctx.downloadingWords(dl({ dlspeed: 9e6, stream: { ready: true, smooth: true } })), 'Downloading · 47%');
  assert.equal(ctx.downloadingWords(dl({ phase: 'paused' })), 'Paused · 47%');
  assert.equal(ctx.downloadHint(dl({ dlspeed: 9e5 })), 'Downloading · 47%. Play starts as soon as its opening is in.');
  assert.equal(ctx.downloadHint(dl()), 'Waiting for sources · 47%. Play starts as soon as its opening is in.');
  assert.match(ctx.downloadHint(dl({ phase: 'paused' })), /^Its download is paused at 47%\. Play resumes it/);
});

// tests/d17_web.cjs's title sheet: the real openTitle, renderPrimary, primaryTarget, downloadFor, pressPlay… in a vm.
function sheetPage({ title, copies = [], downloads = [], releases = () => null }) {
  const { document, El, h } = dom();
  const stored = { 'clearstream.rights.ana': '1' };
  let clock = 1_700_000_000_000;
  const later = clockLimit();
  const nodes = {};
  for (const id of ['#player-dialog', '#title-dialog']) {
    nodes[id] = new El('dialog');
    Object.assign(nodes[id], { open: false, showModal() { this.open = true; }, close() { this.open = false; } });
  }
  for (const id of ['#player-title', '#player-sub', '#player-slot', '#player-note', '#title-content']) nodes[id] = new El('div');
  nodes['#title-content'].root = true;
  const ctx = vm.createContext({
    URLSearchParams, Promise, Map, Set, console: { warn() {}, log() {} }, Intl,
    Date: class extends Date { constructor(...a) { super(...(a.length ? a : [clock])); } static now() { return clock; } },
    setTimeout: (fn, ms) => { clock += ms ?? 0; later(fn, clock); return 0; }, clearTimeout() {},
    localStorage: { getItem: (k) => stored[k] ?? null, setItem: (k, v) => { stored[k] = v; }, removeItem: (k) => { delete stored[k]; } },
    api: async (url) => (url.includes('/releases/') ? releases(url) : {}),
    cachedApi: () => Promise.resolve(title),
    h, icon: () => h('svg'), document, $: (sel) => nodes[sel] ?? new El('div'),
    navigator: { vendor: 'Google Inc.', userAgent: 'Chrome test' }, greedyWanted: () => false, ensureHls: () => Promise.resolve(), hevcParam: () => '',
    openChooser() {}, renderEpisodes() {}, warmReleases() {}, openPlayer() {}, showOverlay() {}, toast() {}, requestAnimationFrame() {},
    stopCardPreview() {}, presentPlayer: (d) => d.showModal(), fmtSpeed: (n) => `${n} B/s`, preloadPlayerEngine() {}, healthProblem: () => null,
    copyAgainControl: () => null, refreshAvailability: async () => {},
  });
  vm.runInContext(`const responses = new Map(); let sessionGeneration = 0; const warmed = new Map(); const warmedPlayback = new Map();
    const state = { admin: false, titleSeq: 0, username: 'ana', tracked: new Map() };
    ${between('const savedKey = ', '// Public release searches are expensive')}
    ${between('const epShort = ', '\n')}
    ${between('function fmtClock(', 'function sheetFor(')}
    ${between('const DAY_FORMAT = ', '\n}\n')}\n}
    ${between('function localFor(', '\nfunction renderTitle(')}
    ${between('const GET_WAIT = ', '// An episode row\'s offer')}
    ${between('function fileQuality(', 'function releaseMeta(')}
    ${between('const warmStarts = new Map();', '// Day 6 (docs/IOS-PLAYBACK.md "Day 6: Copy again for Apple")')}
    ${between('async function openTitle(', '// The sheet\'s close button sits')}
    function page(title, sheet, isSeries, detailsPending, primarySlot, playHint, content, main, section) {
      ${between('\n  main.append(section);\n', '  // A damaged copy says so where it is offered')}
      return renderPrimary;
    }
    function availability(title, sheet, isSeries, content, local, section) {
      ${between('  const renderLocal = () => {', '  const update = () => {')}
      return renderLocal;
    }
    this.page = page; this.availability = availability; this.state = state;`, ctx);
  ctx.renderTitle = () => {};
  const content = nodes['#title-content'];
  const slot = h('span', { class: 'primary-slot' });
  const hint = h('p', { class: 'play-hint', role: 'status', hidden: true });
  const local = h('div', { class: 'aside-block' });
  content.append(slot, hint, local);
  const sheet = { key: `${title.kind}/${title.id}`, title, avail: { local: copies, downloads, partial: false }, failed: false, listeners: new Set(), tracked: new Set() };
  ctx.state.sheet = sheet;
  return { ctx, sheet, slot, hint, local, content, title };
}
function primary({ title, local = [], downloads = [], releases }) {
  const p = sheetPage({ title, copies: local, downloads, releases });
  const renderPrimary = p.ctx.page(title, p.sheet, false, false, p.slot, p.hint, p.content, { append() {} }, null);
  return {
    render: async () => { renderPrimary(); await flush(); },
    button: () => words(p.slot.children[0]),
    label: () => p.slot.children[0]?.getAttribute('aria-label'),
    hint: () => (p.hint.hidden ? '' : p.hint.textContent),
  };
}
const GODFATHER = { kind: 'movie', id: 'tt0068646', title: 'The Godfather', episodes: [] };
const downloading = (extra) => ({ hash: 'b'.repeat(40), phase: 'downloading', label: 'Downloading', progress: 0.27, dlspeed: 0, size: 7e7,
  season: null, seasons: [], episodes: [], media_ids: [], stream: null, added_by: 'you', wait: { stage: 'downloading', connected: true, age: 60 }, ...extra });

test('T. U20-5: a film already downloading whose opening isn\'t in yet offers Play and how far, not Get & play', async () => {
  const p = primary({ title: GODFATHER, downloads: [downloading()] });
  await p.render();
  assert.equal(p.button(), 'Play', 'before: "Get & play" for a download already under way');
  assert.equal(p.label(), 'Play The Godfather');
  assert.equal(p.hint(), 'Waiting for sources · 27%. Play starts as soon as its opening is in.'); // day 23 (U23-7)
  assert.doesNotMatch(p.hint(), /Plays while it downloads to your library/);
});

test('T. a download Play gives up on (dead) is still Get & play: that press starts another copy', async () => {
  const dead = downloading({ phase: 'stalled', progress: 0, wait: { stage: 'metadata', connected: false, age: 3600 } });
  const p = primary({ title: GODFATHER, downloads: [dead] });
  await p.render();
  assert.equal(p.button(), 'Get & play');
});

test('T. favourite path: a film not on the NAS is still Get & play; #309: its usual wait is no line under it', async () => {
  const p = primary({ title: GODFATHER });
  await p.render();
  assert.equal(p.button(), 'Get & play');
  assert.equal(p.hint(), '', '#309 (fewer words): "Plays while it downloads." is the tooltip only');
});

test('T. U20-9: the availability row: quality in words, "Added by you" on its own line, no bytes for a member', () => {
  const p = sheetPage({ title: { kind: 'movie', id: 'tt0133093', title: 'The Matrix', year: '1999', episodes: [] } });
  p.sheet.avail.local = [{ media: { id: 16, title: 'The.Matrix.1999.1080p.WEB-DL.mp4', rel_path: 'The.Matrix.1999.1080p.WEB-DL.mp4', size: 6.7e7 },
    position: 0, duration: 0, added_by: 'you', season: null, episodes: [] }];
  const section = { hidden: true };
  p.ctx.availability(p.title, p.sheet, false, p.content, p.local, section)();
  const row = p.local.querySelector('.local-match');
  const lines = row.querySelectorAll('small').map(words);
  assert.deepEqual(lines, ['Ready to watch · Full HD 1080p', 'Added by you']);
  assert.ok(row.querySelector('small.local-added'), 'its own line (CSS: display block)');
});

// ---------- S: Settings (words only)

test('S. U20-7: Settings says one plain sentence per panel, keeps the rights Ready-ahead confirms, one About panel', () => {
  const SYSTEM = fs.readFileSync('app/static/system.js', 'utf8'); // day 37 lean: Settings' page's own file
  const system = SYSTEM.slice(SYSTEM.indexOf('export default function draw('));
  assert.doesNotMatch(system, /Turning it on confirms|Episodes that aired before you followed|Older films are removed when the space/);
  assert.match(system, /Only for titles you may download/, 'turning Ready-ahead on still says what it confirms');
  assert.equal((system.match(/settingsGroup\("About",/g) ?? []).length, 1);
  assert.doesNotMatch(system.slice(system.indexOf('settingsGroup("About",')), /Responsible use|Movie & TV metadata/);
  const notice = vm.runInContext(`${SYSTEM.slice(SYSTEM.indexOf('const MEMBER_NOTICE'), SYSTEM.indexOf('export default function draw('))}; MEMBER_NOTICE`, vm.createContext({}));
  assert.equal(notice, 'Only download and watch what you have the right to.');
  // Round 11: the Devices card is settings.js's now (moved as it was).
  const settings = fs.readFileSync('app/static/settings.js', 'utf8');
  assert.doesNotMatch(settings.slice(settings.indexOf('function devicesPanel('), settings.indexOf('export function devices(')), /90 days/);
});
