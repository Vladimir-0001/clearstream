'use strict';
// Day 17, web team (docs/IOS-PLAYBACK.md "Day 17: web").
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d17_web.cjs
// R  U17-1: the next-episode card's title page showed an enabled "Get & play S2 E5" under "Not available to download
//    right now" in 7 of 14 opens. The sheet's first button started the release lookup; askNext's answer redrew the
//    button, whose own lookup returned at once (one per episode), and the first answer then wrote its words under the
//    newer button. The button and its hint now always come from the same answer, in both orders.
// A  U17-10: an unaired next episode's page offered "Play S1 E1" as its big button. It now says when the next one airs
//    (disabled), with Start over beside it.
// T  U17-9: on a phone the "Hidden · Undo" tile never folded (a tap leaves :hover stuck and sends no pointerleave).
// F  the family's favourite path (DAY16.md): a next episode that is on offer is still Get & play, and one press plays
//    it; a finished episode with a next one on the NAS still offers it.
// R, A and F run app.js's real openTitle, renderPrimary, primaryTarget, prepareTitle, releaseChoices, getUnavailable,
// getWait, localFor, downloadFor, playButton, pressing and pressPlay in a vm (the page faked as in tests/d16_web.cjs);
// T runs the real continueCard.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { pinnedDate, pinnedIntl } = require('./fixed_locale.js'); // day 30: "airs Mar 4, 2099" in any locale (fixed_locale.js)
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
    refreshAvailability: async (sheet) => { asked.push('availability'); if (refresh) sheet.avail = refresh(sheet); },
  });
  vm.runInContext(`const responses = new Map(); let sessionGeneration = 0; const warmed = new Map(); const warmedPlayback = new Map();
    const state = { admin: false, titleSeq: 0, username: 'ana', tracked: new Map() };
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
    this.page = page; this.state = state;`, ctx);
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
    asked, sheet, played, slot, titleDialog,
    render: async () => { renderPrimary(); await flush(); },
    main,
    button: () => { const b = main(), span = b?.children.find((k) => k.tag === 'span'); return words(span ?? b); },
    second: () => slot.children[1],
    hint: () => (hint.hidden ? '' : hint.textContent),
    press: async (btn = main()) => { btn.click(); await flush(); await flush(); },
  };
}

// A catalog show: S2 E3-E5 listed, S2 E5 aired unless a test says otherwise; S2 E3 and S2 E4 on the NAS.
const show = (e5 = '2020-02-05') => ({ kind: 'series', id: 'tt6000', title: 'Mr Sandbox', episodes: [
  { season: 1, episode: 1, released: '2019-01-01', title: 'Pilot' },
  { season: 2, episode: 3, released: '2020-02-03', title: 'Three' }, { season: 2, episode: 4, released: '2020-02-04', title: 'Lowlands' },
  { season: 2, episode: 5, released: e5, title: 'Cannot Stay' }] });
const copy = (id, s, e, position, played_at, duration = 180.1) => ({ media: { id, title: `Mr.Sandbox.S0${s}E0${e}.mkv`, browser_playable: true, size: 1 },
  season: s, episodes: [e], position, duration, played_at, hidden: false });
const status = (state, extra = {}) => ({ title: 'Mr Sandbox', next_status: { season: 2, episode: 5, title: 'Cannot Stay', state, media_id: null, progress: null, released: '', ...extra } });
// S2 E4 watched to the end on the phone (the file next_status is about); S1 E1 and S2 E3 on the NAS too.
const watched = () => [copy(11, 1, 1, 180.1, 100), copy(23, 2, 3, 180.1, 900), copy(24, 2, 4, 179.9, 1000)];
const nothing = { complete: true, errors: [], sources: 2, choices: [], packs: [] };
const offer = { complete: true, errors: [], sources: 2, choices: [{ recommended: true, alternates: [],
  release: { title: 'Mr.Sandbox.S02E05', provider: 'catalog_index', torrent_url: 'tok-E5', availability: { level: 'good' } } }] };

// What the user team checked: the button and the hint must agree.
function agree(p) {
  const btn = p.main();
  const get = /^Get & play/.test(p.button());
  if (get) {
    assert.equal(btn.disabled, false);
    assert.doesNotMatch(p.hint(), /Not available/, `"${p.button()}" above "${p.hint()}"`);
  } else {
    assert.equal(btn.disabled, true, `${p.button()} is disabled`);
  }
}

// ---------- R: U17-1

test('R. U17-1: the lookup answers after askNext redrew the button: the newer button says "Not available right now"', async () => {
  const shown = deferred(), looked = deferred();
  const p = sheetPage({ title: show(), local: watched(), display: () => shown.promise, releases: () => looked.promise });
  await p.render();
  assert.equal(p.button(), 'Get & play S2 E5', 'the catalog says S2 E5 aired: its lookup starts');
  agree(p);
  const first = p.main();
  shown.resolve(status('missing')); // askNext's answer: the sheet redraws, and this button's lookup returns at once
  await flush();
  // Round 11 area 11: drawn again, as the same button (its words and action change in place; it was a new one).
  assert.equal(p.main(), first, 'one button for the sheet');
  assert.equal(p.hint(), 'S2 E5 isn’t in your library yet.'); // day 28 words (docs/UI.md); #309: no "Plays while it downloads." (tooltip only)
  looked.resolve(nothing); // the first button's lookup: nothing to fetch
  await flush();
  console.log(`U17-1 order display→lookup: "${p.button()}" disabled=${p.main().disabled} / "${p.hint()}"`);
  assert.equal(p.button(), 'Not available right now', 'before: Get & play S2 E5 stayed, above "Not available to download right now."');
  assert.equal(p.main().disabled, true);
  assert.equal(p.hint(), 'None of your sources has a copy right now.');
  assert.equal(p.second()?.textContent, 'Check again');
  agree(p);
  assert.equal(p.asked.filter((u) => u.includes('/releases/')).length, 1, 'one lookup, not one per button');
});

test('R. U17-1: the other order (the lookup first, then askNext) agrees too', async () => {
  const shown = deferred(), looked = deferred();
  const p = sheetPage({ title: show(), local: watched(), display: () => shown.promise, releases: () => looked.promise });
  await p.render();
  looked.resolve(nothing);
  await flush();
  assert.equal(p.button(), 'Not available right now');
  shown.resolve(status('missing'));
  await flush();
  assert.equal(p.button(), 'Not available right now');
  assert.equal(p.hint(), 'None of your sources has a copy right now.');
  agree(p);
});

test('R. U17-1: redraws in a row while the lookup runs settle (each answer returning at once redrew the other\'s)', async () => {
  const looked = deferred();
  const p = sheetPage({ title: show(), local: watched(), releases: () => looked.promise });
  let draws = 0;
  const replace = p.slot.replaceChildren.bind(p.slot);
  p.slot.replaceChildren = (...kids) => {
    if (++draws > 200) throw new Error('the button is redrawn without end');
    replace(...kids);
  };
  await p.render();
  p.sheet.listeners.forEach((fn) => fn()); // two redraws at once (a saved point, then askNext's answer)
  p.sheet.listeners.forEach((fn) => fn());
  await flush();
  console.log(`U17-1 two redraws during the lookup: ${draws} draws`);
  assert.ok(draws <= 4, `${draws} draws (before: without end, a page that hangs)`);
  assert.equal(p.button(), 'Get & play S2 E5');
  looked.resolve(nothing);
  await flush();
  assert.ok(draws <= 6, `${draws} draws`);
  assert.equal(p.button(), 'Not available right now');
  agree(p);
});

test('R. guard (favourite path): a copy on offer keeps Get & play, its wait under it, whatever the order', async () => {
  for (const order of ['display first', 'lookup first']) {
    const shown = deferred(), looked = deferred();
    const p = sheetPage({ title: show(), local: watched(), display: () => shown.promise, releases: () => looked.promise });
    await p.render();
    const steps = [() => shown.resolve(status('missing')), () => looked.resolve(offer)];
    if (order === 'lookup first') steps.reverse();
    for (const step of steps) { step(); await flush(); }
    assert.equal(p.button(), 'Get & play S2 E5', order);
    assert.equal(p.hint(), 'S2 E5 isn’t in your library yet.', order); // day 28 words; #309: the wait is the tooltip only
    agree(p);
  }
});

test('F. favourite path: Home\'s missing next-episode card → its page → Get & play → the player opens on S2 E5', async () => {
  let n = 0;
  const p = sheetPage({
    title: show(), local: watched(), display: () => status('missing'), releases: () => offer,
    refresh: (sheet) => (++n < 2 ? { ...sheet.avail, downloads: [] }
      : { ...sheet.avail, downloads: [{ hash: 'a'.repeat(40), phase: 'downloading', progress: 0.02, label: 'Downloading', season: 2, episodes: [5], seasons: [2], files: [],
        stream: { ready: true, media: { id: 25 } } }] }),
  });
  await p.render();
  assert.equal(p.button(), 'Get & play S2 E5');
  await p.press();
  for (let i = 0; i < 20 && !p.played.length; i++) await flush();
  assert.deepEqual(p.played, [{ id: 25, series: 'S2E5' }], 'the player opened on S2 E5, with its show for Up next');
  assert.equal(p.asked.filter((a) => a === 'POST /api/torrents/from-result').length, 1, 'one press, one copy');
});

// ---------- A: U17-10

test('A. U17-10: the next episode hasn\'t aired: the main button says when, and Start over is the deliberate way back', async () => {
  const p = sheetPage({ title: show('2099-03-04'), local: watched(), display: () => status('upcoming', { released: '2099-03-04' }) });
  await p.render();
  console.log(`U17-10: "${p.button()}" disabled=${p.main().disabled} + "${p.second()?.textContent}" / "${p.hint()}"`);
  assert.equal(p.button(), 'S2 E5 airs Mar 4, 2099', 'before: Play S1 E1');
  assert.equal(p.main().disabled, true, 'a stray tap does nothing');
  assert.equal(p.main().dataset.primary, 'upcoming');
  assert.equal(p.second().textContent, 'Start over');
  assert.equal(p.second().getAttribute('aria-label'), 'Start over from S1 E1');
  assert.equal(p.hint(), 'S2 E5 hasn’t aired yet: it airs on Mar 4, 2099. Start over plays the show again from S1 E1.');
  assert.equal(p.played.length, 0);
  await p.press(p.second());
  assert.deepEqual(p.played.map((x) => x.id), [11], 'Start over plays S1 E1');
});

test('A. #912 R1: an episode picked in cold search plays, even when the next one hasn\'t aired (docs/COLD-SEARCH.md)', async () => {
  const p = sheetPage({ title: show('2099-03-04'), local: watched(), display: () => status('upcoming', { released: '2099-03-04' }) });
  p.sheet.at = { key: 'series/tt6000', season: 1, episode: 1, name: 'Pilot', picked: true }; // as sheetFor sets it
  await p.render();
  assert.equal(p.button(), 'Play S1 E1', 'before: "S2 E5 airs Mar 4, 2099" (disabled) over the pick');
  assert.equal(p.main().disabled, false);
  await p.press();
  assert.deepEqual(p.played.map((x) => x.id), [11], 'one press plays the picked episode');
});

test('A. the catalog\'s date alone (no answer from the server yet, or an older one) says the same', async () => {
  const p = sheetPage({ title: show('2099-03-04'), local: watched() });
  await p.render();
  assert.equal(p.button(), 'S2 E5 airs Mar 4, 2099');
  assert.equal(p.main().disabled, true);
  // Airing soon: the day in words.
  const soon = sheetPage({ title: show('2023-11-15T12:00:00Z'), local: watched() });
  await soon.render();
  assert.equal(soon.button(), 'S2 E5 airs tomorrow');
  assert.match(soon.hint(), /^S2 E5 hasn’t aired yet: it airs tomorrow\. /);
  // No air date from the server: no date claimed.
  const undated = sheetPage({ title: show('2099-03-04'), local: watched(), display: () => status('upcoming') });
  await undated.render();
  assert.equal(undated.button(), 'S2 E5 hasn’t aired yet');
});

test('A. S1 E1 not on the NAS: Start over shows its own action (Get & play S1 E1) rather than playing anything', async () => {
  const local = watched().filter((m) => m.season === 2);
  const p = sheetPage({ title: show('2099-03-04'), local, display: () => status('upcoming', { released: '2099-03-04' }), releases: () => offer });
  await p.render();
  assert.equal(p.button(), 'S2 E5 airs Mar 4, 2099');
  await p.press(p.second());
  assert.equal(p.button(), 'Get & play S1 E1');
  assert.equal(p.played.length, 0, 'nothing plays by itself');
  assert.match(p.hint(), /^S2 E5 hasn’t aired yet: it airs on Mar 4, 2099\. Until then, Play starts again from S1 E1\./);
  agree(p);
});

test('A. guard: ready, missing and in-progress shows are as before', async () => {
  // Missing (aired, not on the NAS), even when the catalog's date says not yet: Get & play that episode (day 16).
  const missing = sheetPage({ title: show('2099-03-04'), local: watched(), display: () => status('missing'), releases: () => offer });
  await missing.render();
  assert.equal(missing.button(), 'Get & play S2 E5');
  // On the NAS: Play it (the owner's P0 path).
  const ready = sheetPage({ title: show(), local: [...watched(), copy(25, 2, 5, 0, 0)], display: () => status('ready', { media_id: 25 }) });
  await ready.render();
  assert.equal(ready.button(), 'Play S2 E5');
  await ready.press();
  assert.deepEqual(ready.played.map((x) => x.id), [25]);
  // S2 E4 left in progress (the hand-off path): Resume it, even with S2 E5 unaired.
  const midway = sheetPage({ title: show('2099-03-04'), local: [copy(11, 1, 1, 180.1, 100), copy(24, 2, 4, 90, 1000)] });
  await midway.render();
  assert.equal(midway.button(), 'Resume S2 E4 · 1:30');
  // The show's last episode watched (no next one listed): Play S1 E1, as before (a rewatch).
  const ended = sheetPage({ title: { ...show(), episodes: show().episodes.slice(0, 3) }, local: watched() });
  await ended.render();
  assert.equal(ended.button(), 'Play S1 E1');
});

// ---------- T: U17-9

function continueRow() {
  let clock = 0;
  const timers = [];
  class Node {
    constructor(tag, attrs = {}) {
      this.tag = tag; this.attrs = { ...attrs }; this.kids = []; this.parentElement = null; this.listeners = {}; this.style = {};
      const cls = new Set(String(attrs.class ?? '').split(/\s+/).filter(Boolean));
      this.cls = cls;
      this.classList = { add: (c) => cls.add(c), remove: (c) => cls.delete(c), contains: (c) => cls.has(c) };
      this.hovered = false;
    }
    append(...kids) { for (const k of kids.flat()) if (k != null && k !== false) { if (k instanceof Node) k.parentElement = this; this.kids.push(k); } }
    remove() { if (this.parentElement) this.parentElement.kids = this.parentElement.kids.filter((k) => k !== this); this.parentElement = null; }
    matches(sel) { return sel === ':hover' && this.hovered; }
    querySelector(sel) {
      const c = sel.replace(/^\./, '');
      for (const k of this.kids) if (k instanceof Node) { if (k.cls.has(c)) return k; const f = k.querySelector(sel); if (f) return f; }
      return null;
    }
    contains(n) { while (n) { if (n === this) return true; n = n.parentElement; } return false; }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    addEventListener(name, fn) { (this.listeners[name] ??= []).push(fn); }
    emit(name, e = {}) { for (const fn of this.listeners[name] ?? []) fn(e); }
    focus() {}
    get textContent() { return this.kids.map((k) => (k instanceof Node ? k.textContent : String(k))).join(''); }
    set textContent(v) { this.kids = [String(v)]; }
  }
  const refreshed = [];
  const ctx = vm.createContext({
    h: (tag, attrs, ...kids) => { const n = new Node(tag, attrs ?? {}); n.append(...kids); return n; },
    icon: () => new Node('svg'),
    libraryCard: () => { const c = new Node('button', { class: 'card' }); c.append(new Node('span', { class: 'card-meta' })); return c; },
    nextUpCard: () => new Node('button', { class: 'card' }),
    goBackButton: () => null, // #110: no fell_asleep on these cards
    cardMenu: () => ({ more: new Node('button'), close() {} }),
    api: async () => {}, toast() {}, document: { activeElement: null }, sessionGeneration: 1, asAccount: () => () => true, // Day 41 r4 + day 32 r5
    setTimeout: (fn, ms) => { timers.push({ fn, due: clock + ms }); return timers.length; },
    clearTimeout: (id) => { if (timers[id - 1]) timers[id - 1].fn = null; },
  });
  vm.runInContext(between('const CONTINUE_UNDO_MS', '// Day 16: a show\'s next episode that isn\'t on the NAS'), ctx);
  vm.runInContext(between('function waitOn(', '// A press that may wait'), ctx); // #335 part 2 PR B: Hide shows its wait with it
  const rail = new Node('div', { class: 'rail' });
  const wrap = ctx.continueCard({ id: 7, title: 'Mr Sandbox' }, { display: { title: 'Mr Sandbox' } }, () => refreshed.push(clock));
  rail.append(wrap, new Node('div', { class: 'card-wrap' }));
  const advance = async (ms) => {
    const until = clock + ms;
    for (;;) {
      const next = timers.filter((t) => t.fn && t.due <= until).sort((a, b) => a.due - b.due)[0];
      if (!next) break;
      clock = next.due;
      const fn = next.fn; next.fn = null; fn();
      await flush();
    }
    clock = until;
  };
  return { rail, wrap, advance, gone: () => wrap.parentElement === null, folding: () => wrap.classList.contains('is-folding'),
    hide: async (pointerType) => {
      if (pointerType) wrap.emit('pointerdown', { pointerType });
      rail.hovered = true; // the press leaves :hover on the row (a finger's sticks there)
      for (const fn of wrap.querySelector('.card-remove').listeners.click) await fn();
      await flush();
    } };
}

test('T. U17-9: on a phone the "Hidden · Undo" tile folds 6 s after Hide, though :hover sticks after the tap', async () => {
  const row = continueRow();
  await row.hide('touch');
  assert.ok(row.wrap.classList.contains('is-hidden'), 'the tile is up');
  await row.advance(5900);
  assert.equal(row.folding(), false, 'still up before 6 s: time for Undo');
  await row.advance(200);
  assert.equal(row.folding(), true, 'before: still up at 8 s and 20 s (waiting for a pointerleave that never comes)');
  await row.advance(300);
  assert.equal(row.gone(), true, 'folded away');
});

test('T. guard: a mouse resting on the row keeps the tile until it leaves (by design); keyboard as before', async () => {
  for (const pointer of ['mouse', null]) {
    const row = continueRow();
    await row.hide(pointer);
    await row.advance(20000);
    assert.equal(row.folding(), false, `${pointer ?? 'keyboard'}: the pointer is still over the row`);
    row.rail.hovered = false;
    row.rail.emit('pointerleave');
    await row.advance(300);
    assert.equal(row.gone(), true, `${pointer ?? 'keyboard'}: folds once it leaves`);
  }
});

test('T. a touch then a mouse on a laptop with a touchscreen: the latest press decides', async () => {
  const row = continueRow();
  row.wrap.emit('pointerdown', { pointerType: 'touch' });
  await row.hide('mouse');
  await row.advance(7000);
  assert.equal(row.folding(), false);
});

// Recovery: a Home action must use the real title action exactly once, after the full library answer.
test('Home intent plays a library episode once and survives a partial answer without pressing early', async () => {
  const p = sheetPage({ title: show(), local: [copy(23, 2, 3, 60, 900)] });
  p.titleDialog.open = true;
  p.titleDialog._press = p.sheet.key;
  p.sheet.avail.partial = true;
  await p.render();
  assert.equal(p.played.length, 0);
  assert.equal(p.titleDialog._press, p.sheet.key);
  p.sheet.avail.partial = false;
  await p.render();
  assert.equal(p.played.length, 1);
  await p.render();
  assert.equal(p.played.length, 1, 'availability redraw cannot replay the intent');
  assert.equal(p.titleDialog._press, null);
});

test('a closed sheet, another title and an unaired next episode never perform a Home intent', async () => {
  for (const mode of ['closed', 'other', 'upcoming']) {
    const p = sheetPage({ title: show(mode === 'upcoming' ? '2099-01-01' : undefined), local: watched() });
    p.titleDialog.open = mode !== 'closed';
    p.titleDialog._press = mode === 'other' ? 'movie/tt99999' : p.sheet.key;
    await p.render();
    assert.equal(p.played.length, 0, mode);
    assert.equal(p.asked.filter((u) => u.startsWith('POST ')).length, 0, mode);
  }
});

test('Home Get & play takes the same one POST and episode handoff as the title button', async () => {
  let n = 0;
  const p = sheetPage({ title: show(), local: watched(), display: () => status('missing'), releases: () => offer,
    refresh: (sheet) => (++n < 2 ? { ...sheet.avail, downloads: [] }
      : { ...sheet.avail, downloads: [{ hash: 'a'.repeat(40), phase: 'downloading', progress: 0.02, label: 'Downloading', season: 2, episodes: [5], seasons: [2], files: [], stream: { ready: true, media: { id: 25 } } }] }),
  });
  p.titleDialog.open = true;
  p.titleDialog._press = p.sheet.key;
  await p.render();
  for (let i = 0; i < 20 && !p.played.length; i++) await flush();
  assert.deepEqual(p.played, [{ id: 25, series: 'S2E5' }]);
  assert.equal(p.asked.filter((u) => u === 'POST /api/torrents/from-result').length, 1);
  await p.render();
  assert.equal(p.asked.filter((u) => u === 'POST /api/torrents/from-result').length, 1);
});
