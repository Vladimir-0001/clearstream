'use strict';
// Still only in cinemas (docs/GET-AND-PLAY.md "Still only in cinemas"), the web's half; the TV's is
// apps/tv-web/tests/cinema.test.js and the server's tests/test_cinema_only.py.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/cinema_only_web.cjs
// A film ten days out of the cinema with no digital date anywhere, whose only copies are labelled WEB (the 12-25 case):
// the server pushes them down (`manual_only`, `anyway`) and says so (`cinema`). Get & play takes none by itself; the
// sheet's main button says "Get & play anyway" with the words under it, and that one press takes the copy. The sheet
// is the real openTitle page, renderPrimary and pressPlay of app.js (the harness of tests/b61_library_next.cjs).
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { pinnedDate, pinnedIntl } = require('./fixed_locale.js');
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
    openChooser() {}, renderEpisodes() {}, lateEpisodes() {}, warmReleases() {},
    openPlayer: (media, opener, series) => { played.push({ id: media.id, series: series && `S${series.season}E${series.episode}` }); },
    showOverlay() {}, toast() {}, requestAnimationFrame() {}, stopCardPreview() {}, presentPlayer: (d) => d.showModal(),
    fmtSpeed: (n) => `${n} B/s`, preloadPlayerEngine() {},
    healthProblem: () => null,
    FRESH_WORDS: 'That copy won’t play. Getting a fresh one…', // (beside freshCopy in app.js; #280's fresh press)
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

// ---------- the cinema answer

const WORDS = 'Still only in cinemas. These copies are probably fake or filmed off a screen.';
const film = { kind: 'movie', id: 'tt0000001', title: 'A Film', year: '2026' };
const web = (extra = {}) => ({ title: 'A.Film.2026.1080p.WEB-DL', provider: 'catalog_index', torrent_url: 'tok-web', seeders: 60, play_rank: 0,
  availability: { level: 'good' }, confidence: {}, manual_only: WORDS, cinema: true, anyway: true, ...extra });
const answer = (release, cinema = { title: 'Still only in cinemas', note: 'These copies are probably fake or filmed off a screen.', anyway: true }) => ({
  complete: true, errors: [], sources: 2, packs: [], cinema, choices: [{ recommended: false, alternates: [], release }] });

async function opened(data) {
  const p = sheetPage({ title: film, local: [], releases: () => data });
  await p.render();
  await p.render();
  return p;
}

test('cinema: the main button offers "Get & play anyway" with the words, and only that press takes the copy', async () => {
  const p = await opened(answer(web()));
  console.log(`button "${p.button()}" / under it "${words(p.second())}"`);
  assert.equal(p.button(), 'Get & play anyway');
  // The lead (December 26): the words sit right under the button, before My List (the slot's next node), not in the
  // grey line under the whole row, and the button points a screen reader at them.
  assert.equal(p.second()?.tag, 'p');
  assert.equal(p.second().getAttribute('class'), 'cinema-note');
  assert.equal(words(p.second()), WORDS);
  assert.equal(p.main().getAttribute('aria-describedby'), p.second().getAttribute('id'));
  assert.equal(p.hint(), '', 'not said twice');
  assert.ok(!p.asked.some((a) => a.startsWith('POST /api/torrents/from-result')), 'nothing was taken by itself');
  await p.press();
  await p.render();
  assert.ok(p.asked.includes('POST /api/torrents/from-result'), `the press takes the copy: ${p.asked.join(' | ')}`);
});

test('cinema: the words come in the same pass as "anyway", once', async () => {
  // Get & play first (the lookup not in yet), then the answer: one renderPrimary draws the button's new words and the
  // line under it together, so nothing below moves twice; a redraw keeps one line.
  const late = deferred();
  const p = sheetPage({ title: film, local: [], releases: () => late.promise });
  await p.render();
  assert.notEqual(p.button(), 'Get & play anyway');
  assert.equal(p.slot.children.length, 1, 'no words before the answer');
  late.resolve(answer(web()));
  await flush();
  p.ctx.state.sheet.listeners.forEach((fn) => fn());
  assert.equal(p.button(), 'Get & play anyway');
  assert.equal(words(p.second()), WORDS, 'the words with the button, in the same render');
  p.sheet.avail = { local: [], downloads: [], partial: false };
  await p.render();
  assert.equal(p.slot.children.filter((k) => k.getAttribute('class') === 'cinema-note').length, 1, 'one line, never two');
});

test('cinema: a copy also held back for another reason gets no anyway button', async () => {
  const p = await opened(answer(web({ anyway: undefined, manual_only: `Dolby Vision only. ${WORDS}` }), { title: 'Still only in cinemas', note: 'x', anyway: false }));
  assert.equal(p.button(), 'Not available right now');
  assert.notEqual(p.hint(), WORDS);
  assert.ok(!p.slot.children.some((k) => k.getAttribute('class') === 'cinema-note'), 'no cinema line');
});

test('cinema: guard, a copy held back without the rule keeps today\'s "Not available right now"', async () => {
  const p = await opened(answer(web({ anyway: undefined, cinema: undefined, manual_only: 'Hardcoded subtitles.' }), null));
  assert.equal(p.button(), 'Not available right now');
});

test('cinema: guard, a copy Play takes is unchanged ("Get & play", no words)', async () => {
  const p = await opened(answer(web({ anyway: undefined, cinema: undefined, manual_only: undefined }), null));
  assert.equal(p.button(), 'Get & play');
  assert.notEqual(p.hint(), WORDS);
});

// ---------- Bugfinder #280 r1 (the desk), on this same title sheet: the copy here won't play (flagged `unplayable`),
// so the sheet says "Your copy won't play, so this gets a fresh one." Its press asks the lookup without that release
// (`skip`, the copy's library path); before, it asked with none and Play's first pick could be the same broken release.

const BROKEN = 'Movies/A Film (2026)/A.Film.2026.1080p.WEB-DL.mkv';
const broken = { media: { id: 7, rel_path: BROKEN, browser_playable: true, size: 1 }, unplayable: true, position: 0 };
const plain = () => answer(web({ anyway: undefined, cinema: undefined, manual_only: undefined }), null);

test('#280: the sheet\'s fresh press for a copy that won\'t play leaves that copy out of the lookup', async () => {
  const p = sheetPage({ title: film, local: [broken], releases: plain });
  await p.render();
  assert.equal(p.button(), 'Get & play');
  assert.match(p.hint(), /^Your copy won’t play, so this gets a fresh one\./);
  await p.press();
  const asks = p.asked.filter((a) => a.includes('/releases/'));
  assert.ok(asks.some((a) => a.includes(`&skip=${encodeURIComponent(BROKEN)}`)), `the press leaves the copy out: ${asks.join(' | ')}`);
});

test('#280 guard: a press with no broken copy here sends no skip', async () => {
  const p = sheetPage({ title: film, local: [], releases: plain });
  await p.render();
  await p.press();
  const asks = p.asked.filter((a) => a.includes('/releases/'));
  assert.ok(asks.length && asks.every((a) => !a.includes('skip=')), asks.join(' | '));
});
