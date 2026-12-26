'use strict';
// Bug #61 (docs/EPISODES.md "Bug #61: the Library card and the show page agree").
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/b61_library_next.cjs
// After S1 E1 was watched to the end, the Library card said "Play S1 E1" while the show page said "Play S1 E2" (seen on
// the real iPhone, in a sandbox). The card knew only the files on disk, so an S1 E2 still downloading, not got yet or not
// aired fell back to the first episode. Each test renders both, the card (the real collectionShow and libraryTarget) and
// the show page's main button (the real openTitle page, renderPrimary and primaryTarget, as tests/d17_web.cjs), from the
// same library, and asserts they say the same. The server's half (library.library_next, the card's `next`) is
// tests/test_b61_library_next.py.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { pinnedDate, pinnedIntl } = require('./fixed_locale.js'); // "airs Mar 4, 2099" in any locale
const { clockLimit } = require('./virtual_clock.js');

const SOURCE = fs.readFileSync('app/static/app.js', 'utf8');
const between = (from, to) => {
  const at = SOURCE.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  const end = SOURCE.indexOf(to, at);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return SOURCE.slice(at, end);
};
const flush = async () => { for (let i = 0; i < 10; i++) await new Promise(setImmediate); };
const deferred = () => { let resolve; const promise = new Promise((r) => { resolve = r; }); return { promise, resolve }; };

// ---------- a small DOM (as tests/d16_web.cjs): compound selectors, parents, isConnected, focus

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

const words = (n) => (n == null ? '' : typeof n === 'string' ? n : (n.kids ?? []).map(words).join(''));

// ---------- the title sheet (the real functions in a vm)

// `display(id)`: /api/media/ID/display's answer (or a promise of it). `releases(url)`: the release lookup's answer (or a
// promise of it). `refresh`: the NAS after a press (F).
function sheetPage({ title, local, downloads = [], display = () => ({ title: title.title }), releases = () => null, refresh = null }) {
  const { document, El, h } = dom();
  const asked = [], played = [], stored = { 'clearstream.rights.ana': '1' };
  let clock = 1_700_000_000_000;
  const later = clockLimit();
  const playerDialog = new El('dialog');
  Object.assign(playerDialog, { open: false, showModal() { this.open = true; }, close() { this.open = false; } });
  const titleDialog = new El('dialog');
  Object.assign(titleDialog, { open: false, showModal() { this.open = true; }, close() { this.open = false; } });
  const nodes = { '#player-dialog': playerDialog, '#title-dialog': titleDialog };
  for (const id of ['#player-title', '#player-sub', '#player-slot', '#player-note', '#title-content']) nodes[id] = new El('div');
  nodes['#title-content'].root = true;
  const ctx = vm.createContext({
    URLSearchParams, Promise, Map, Set, console: { warn() {}, log() {} }, Intl: pinnedIntl(),
    Date: class extends pinnedDate(Date) { constructor(...a) { super(...(a.length ? a : [clock])); } static now() { return clock; } },
    setTimeout: (fn, ms) => { clock += ms ?? 0; later(fn, clock); return 0; }, clearTimeout() {},
    localStorage: { getItem: (k) => stored[k] ?? null, setItem: (k, v) => { stored[k] = v; }, removeItem: (k) => { delete stored[k]; } },
    api: async (url, opts = {}) => {
      asked.push(`${opts.method ?? 'GET'} ${url}`);
      if (url.startsWith('/api/playback/')) return { position: 0, duration: 0, updated_at: 0 };
      if (url.includes('/releases/')) return releases(url);
      if (url === '/api/torrents/from-result') return { info_hash: 'a'.repeat(40) };
      return {};
    },
    cachedApi: (url) => {
      asked.push(`cached ${url}`);
      const id = /^\/api\/media\/(\d+)\/display$/.exec(url)?.[1];
      return Promise.resolve(id ? display(id) : title);
    },
    h, icon: () => h('svg'), document, $: (sel) => nodes[sel] ?? new El('div'),
    navigator: { vendor: 'Google Inc.', userAgent: 'Chrome test' }, greedyWanted: () => false, ensureHls: () => Promise.resolve(), hevcParam: () => '',
    openChooser() {}, renderEpisodes() {}, warmReleases() {},
    openPlayer: (media, opener, series) => { played.push({ id: media.id, series: series && `S${series.season}E${series.episode}` }); },
    showOverlay() {}, toast() {}, requestAnimationFrame() {}, stopCardPreview() {}, presentPlayer: (d) => d.showModal(),
    fmtSpeed: (n) => `${n} B/s`, preloadPlayerEngine() {},
    healthProblem: () => null,
    // The Library card's own furniture (bug #61 reads only its Play button).
    posterEl: () => h('div'), warmCompletion() {}, addedBy: () => null, filesNote: () => '', localEpisodes: () => '', fmtBytes: () => '',
    completionMeter: () => h('div'), collectionOpen() {}, openCompletionPlan() {},
    refreshAvailability: async (sheet) => { asked.push('availability'); if (refresh) sheet.avail = refresh(sheet); },
  });
  vm.runInContext(`const responses = new Map(); let sessionGeneration = 0; const warmed = new Map(); const warmedPlayback = new Map();
    const state = { admin: false, titleSeq: 0, username: 'ana', tracked: new Map(), library: { downloadsAvailable: false } };
    ${between('const savedKey = ', '// Public release searches are expensive')}
    ${between('const RESUME_FROM = ', '\n')}
    ${between('const epShort = ', '\n')}
    ${between('function fmtClock(', 'function sheetFor(')}
    ${between('const DAY_FORMAT = ', '\n}\n')}\n}
    ${between('function localFor(', '\nfunction renderTitle(')}
    ${between('const GET_WAIT = ', '// An episode row\'s offer')}
    ${between('const warmStarts = new Map();', '// Day 6 (docs/IOS-PLAYBACK.md "Day 6: Copy again for Apple")')}
    ${between('async function openTitle(', '// The sheet\'s close button sits')}
    function page(title, sheet, isSeries, detailsPending, primarySlot, playHint, content, main, section) {
      ${between('\n  main.append(section);\n', '  // A damaged copy says so where it is offered')}
      return renderPrimary;
    }
    ${between('function libraryPlayFile(', 'function completionMeter(')}
    ${between('function collectionShow(', '// A library title in results')}
    this.page = page; this.state = state; this.collectionShow = collectionShow;`, ctx);
  ctx.renderTitle = () => {};
  const content = nodes['#title-content'];
  const slot = h('span', { class: 'primary-slot' });
  const hint = h('p', { class: 'play-hint', role: 'status', hidden: true });
  content.append(slot, hint);
  const sheet = { key: `${title.kind}/${title.id}`, title, avail: { local, downloads, partial: false }, failed: false, listeners: new Set(), tracked: new Set() };
  ctx.state.sheet = sheet;
  const renderPrimary = ctx.page(title, sheet, title.kind === 'series', false, slot, hint, content, { append() {} }, null);
  sheet.listeners.add(() => renderPrimary());
  const main = () => slot.children[0];
  return {
    asked, sheet, played, slot, titleDialog, ctx,
    render: async () => { renderPrimary(); await flush(); },
    main,
    button: () => { const b = main(), span = b?.children.find((k) => k.tag === 'span'); return words(span ?? b); },
    second: () => slot.children[1],
    hint: () => (hint.hidden ? '' : hint.textContent),
    press: async (btn = main()) => { btn.click(); await flush(); await flush(); },
  };
}

// ---------- bug #61: the card and the show page, from one library

// A catalog show: S1 E1-E3, aired unless a test says when S1 E2 airs. S1 E1 on the NAS, watched to the end.
const show = (e2 = '2019-01-08') => ({ kind: 'series', id: 'tt6100', title: 'Mr Sandbox', episodes: [
  { season: 1, episode: 1, released: '2019-01-01', title: 'Pilot' }, { season: 1, episode: 2, released: e2, title: 'Two' },
  { season: 1, episode: 3, released: '2019-01-15', title: 'Three' }] });
const copy = (id, s, e, position, played_at, duration = 180.1) => ({ media: { id, title: `Mr.Sandbox.S0${s}E0${e}.mkv`, browser_playable: true, size: 1 },
  season: s, episodes: [e], position, duration, played_at, hidden: false });
const pilot = () => copy(11, 1, 1, 180.1, 1000);
// /display's next_status for the finished S1 E1 (what the sheet asks), and the library's `next` (library_next) for it.
const status = (state, extra = {}) => ({ title: 'Mr Sandbox', next_status: { season: 1, episode: 2, title: 'Two', state, media_id: null, progress: null, released: '', ...extra } });
const libraryNext = (state, released = '2019-01-08') => ({ media: 11, status: { season: 1, episode: 2, state, released } });
const offer = { complete: true, errors: [], sources: 2, choices: [{ recommended: true, alternates: [],
  release: { title: 'Mr.Sandbox.S01E02', provider: 'catalog_index', torrent_url: 'tok-E2', availability: { level: 'good' } } }] };
const downloading = [{ hash: 'b'.repeat(40), phase: 'downloading', progress: 0.3, label: 'Downloading', season: 1, episodes: [2], seasons: [1], files: [],
  stream: { ready: true, media: { id: 12 } } }];

function group(title, files, next, extra = {}) {
  return { kind: 'series', name: 'Mr Sandbox', title, year: 2019, files, resume: null, next, metadata_available: true, added_by: [],
    summary: { ready: files.length, missing: 0, downloading: 0, upcoming: 0, unknown: 0, seasons: 1, complete: false }, seasons: [], ...extra };
}
// The card's Play: the first button in its actions row, and its words.
function cardPlay(p, g) {
  const card = p.ctx.collectionShow(g);
  const btn = card.querySelector('.collection-actions').children[0];
  const span = btn.children.find((k) => k.tag === 'span');
  return { btn, label: words(span ?? btn) };
}

async function both({ title, local, downloads = [], state, released, files = local, extra }) {
  const p = sheetPage({ title, local, downloads, display: () => status(state, { released: released ?? '' }), releases: () => offer });
  await p.render();
  const card = cardPlay(p, group(title, files, libraryNext(state, released ?? title.episodes[1].released), extra));
  return { p, sheet: p.button(), card };
}

test('B61. S1 E2 still downloading: card and show page both say Play S1 E2 (before: the card said Play S1 E1)', async () => {
  const { p, sheet, card } = await both({ title: show(), local: [pilot()], downloads: downloading, state: 'downloading' });
  console.log(`downloading: card "${card.label}" / page "${sheet}"`);
  assert.equal(sheet, 'Play S1 E2');
  assert.equal(card.label, sheet, 'before: Play S1 E1');
  const opened = [];
  p.ctx.openTitle = (t, opener, press) => { opened.push({ id: t.id, press }); };
  card.btn.click();
  assert.deepEqual(opened, [{ id: 'tt6100', press: true }], 'the card opens the show page and presses its Play');
  assert.deepEqual(p.played, [], 'the card plays nothing itself (S1 E1 before)');
});

test('B61. S1 E2 not got yet: card and show page both say Get & play S1 E2', async () => {
  const { sheet, card } = await both({ title: show(), local: [pilot()], state: 'missing' });
  console.log(`missing: card "${card.label}" / page "${sheet}"`);
  assert.equal(sheet, 'Get & play S1 E2');
  assert.equal(card.label, sheet, 'before: Play S1 E1');
});

test('B61. S1 E2 hasn\'t aired: card and show page both say when it airs, and the card presses nothing', async () => {
  const { p, sheet, card } = await both({ title: show('2099-03-04'), local: [pilot()], state: 'upcoming', released: '2099-03-04' });
  console.log(`upcoming: card "${card.label}" / page "${sheet}"`);
  assert.equal(sheet, 'S1 E2 airs Mar 4, 2099');
  assert.equal(card.label, sheet, 'before: Play S1 E1');
  const opened = [];
  p.ctx.openTitle = (t, opener, press) => { opened.push({ id: t.id, press }); };
  card.btn.click();
  assert.deepEqual(opened, [{ id: 'tt6100', press: false }], 'opens the page (its Start over is the way back), no press');
});

test('B61. guard: S1 E2 on the NAS: both say Play S1 E2, and the card plays that file', async () => {
  const local = [pilot(), copy(12, 1, 2, 0, 0)];
  const { p, sheet, card } = await both({ title: show(), local, state: 'ready' });
  assert.equal(sheet, 'Play S1 E2');
  assert.equal(card.label, sheet);
  card.btn.click();
  assert.deepEqual(p.played.map((x) => x.id), [12]);
});

test('B61. guard: S1 E2 part-watched: both say Resume S1 E2', async () => {
  const local = [pilot(), copy(12, 1, 2, 60, 2000)];
  const { sheet, card } = await both({ title: show(), local, state: 'ready' });
  assert.match(sheet, /^Resume S1 E2 · /, 'the page adds where it resumes');
  assert.equal(card.label, 'Resume S1 E2', 'the same episode; the card has no room for the time');
});

test('B61. guard: a show the catalog doesn\'t know (no `next`) keeps the files\' own order', async () => {
  const p = sheetPage({ title: show(), local: [pilot()] });
  const g = group(null, [pilot(), copy(12, 1, 2, 0, 0)], null);
  assert.equal(cardPlay(p, g).label, 'Play S1 E2');
  assert.equal(cardPlay(p, group(null, [copy(12, 1, 2, 0, 0), copy(13, 1, 3, 0, 0)], null)).label, 'Play S1 E2');
});
