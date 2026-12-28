'use strict';
// Day 28: the UI pass (docs/UI.md "Day 28: the UI pass"). Run: LANG=en_US.UTF-8 TZ=UTC node --test
// tests/d28_ui_pass.cjs
// D28_APP / D28_HTML: another app.js / index.html to run these against (the code before this change).
// C  a catalog card: no "Series" badge on the poster; its accessible name is still the title and year
// H  Home's hero: no "Featured series" line over the title; its two buttons and Not interested are as before
// D  Downloads with nothing in it: the empty state says it once; a member gets no "choose Download" (no such button)
// S  the player's Speed button shows "1x", and its accessible name still says "Playback speed 1x" (and follows a change)
// G  sign-in says "Sign in" under the wordmark; linking a TV keeps its own heading
// R2 round 2 (populated screens, the blind judges): a Continue card shows the title's art before a frame of the file
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const source = fs.readFileSync(process.env.D28_APP || 'app/static/app.js', 'utf8');
const html = fs.readFileSync(process.env.D28_HTML || 'app/static/index.html', 'utf8');
// Day 47 (docs/FRONTEND-PERFORMANCE.md "Day 47: lazy Downloads"): Downloads' rows, removal notes and magnet form are
// downloads.js's (beside the app.js it is given; the code before that change has them in app.js itself).
const DL_PATH = (process.env.D28_APP || 'app/static/app.js').replace(/app\.js$/, 'downloads.js');
const DL = fs.existsSync(DL_PATH) ? fs.readFileSync(DL_PATH, 'utf8') : fs.readFileSync((process.env.D28_APP || 'app/static/app.js'), 'utf8');
const dlBetween = (from, to) => {
  const at = DL.indexOf(from), end = DL.indexOf(to, at);
  if (at < 0 || end <= at) throw new Error(`downloads.js has ${from} … ${to}`);
  return DL.slice(at, end);
};
// updateDownloads asks downloads.js beside the list (downloadsView): here, the functions already run in the context.
const DL_VIEW = 'var downloadsJs = null; var downloadsView = async () => ({ showRemoved: (l, r) => showRemoved(l, r), '
  + 'renderTorrents: (l, t) => renderTorrents(l, t) });';
const between = (from, to) => {
  const at = source.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  return source.slice(at, source.indexOf(to, at) + to.length);
};

// A small DOM: enough for posterEl, titleCard and renderFeature.
class El {
  constructor(tag, attrs = {}) {
    this.tag = tag; this.attrs = {}; this.kids = []; this.classes = new Set(); this.dataset = {}; this.hidden = false;
    this.listeners = {};
    this.style = { setProperty: () => {}, removeProperty: () => {} };
    this.classList = { add: (c) => this.classes.add(c), remove: (c) => this.classes.delete(c),
      toggle: (c, on) => (on ?? !this.classes.has(c)) ? this.classes.add(c) : this.classes.delete(c),
      contains: (c) => this.classes.has(c) };
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'class') String(v).split(/\s+/).filter(Boolean).forEach((c) => this.classes.add(c));
      else if (k === 'hidden') this.hidden = !!v;
      else if (typeof v === 'function') this.listeners[k.replace(/^on/, '')] = [v];
      else this.attrs[k] = String(v);
    }
  }
  append(...kids) { kids.flat().forEach((k) => k !== null && k !== undefined && k !== false && this.kids.push(k)); }
  replaceChildren(...kids) { this.kids = []; this.append(...kids); }
  remove() {}
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k] ?? null; }
  addEventListener(name, fn) { (this.listeners[name] ??= []).push(fn); }
  get textContent() { return this.kids.map((k) => (typeof k === 'string' ? k : k.textContent)).join(''); }
  set textContent(v) { this.kids = [String(v)]; }
  all(pred) { const out = []; const walk = (e) => e.kids.forEach((k) => { if (typeof k !== 'string') { if (pred(k)) out.push(k); walk(k); } }); walk(this); return out; }
  byClass(c) { return this.all((e) => e.classes.has(c)); }
}
const h = (tag, attrs, ...kids) => { const e = new El(tag, attrs || {}); e.append(...kids); return e; };

function cards() {
  const ctx = vm.createContext({ h, icon: (name) => h('svg', { class: `icon-${name}` }), openTitle() {}, warmOnIntent() {},
    artAttrs: (src) => ({ src }) });
  vm.runInContext(`${between('function hueFor(', '\n}\n')}${between('const TYPE_ICON = {', '};\n')}${between('const TINT = ', '\n')}
    ${between('function posterEl(', '\n}\n')}${between('function rating(', '\n}\n')}${between('function titleCard(', '\n}\n')}
    this.titleCard = titleCard;`, ctx);
  return ctx;
}

test('C. a series card has no "Series" badge on its poster; its name is still the title and year', () => {
  const ctx = cards();
  const card = ctx.titleCard({ kind: 'series', id: 'tt8100001', title: 'Mr Halfway', year: '2018–2021', poster: null, rating: '8.7' });
  assert.deepEqual(card.byClass('poster-badge').map((b) => b.textContent), [], 'before: a "Series" badge on every series poster');
  assert.equal(card.getAttribute('aria-label'), 'Mr Halfway, 2018–2021');
  assert.equal(card.byClass('card-title')[0].textContent, 'Mr Halfway');
  // Guard: a film never had one, and still has none; its name is the same shape.
  const film = ctx.titleCard({ kind: 'movie', id: 'tt0133093', title: 'The Matrix', year: '1999', poster: null });
  assert.deepEqual(film.byClass('poster-badge'), []);
  assert.equal(film.getAttribute('aria-label'), 'The Matrix, 1999');
});

function hero(title, opts) {
  const node = h('section', { id: 'home-hero' });
  const ctx = vm.createContext({ h, state: {}, icon: (name) => h('svg', { class: `icon-${name}` }), $: () => node, openTitle() {},
    ownedTitles: async () => new Set(), savedKey: (t) => `${t.kind}/${t.id}`,
    artAttrs: (src) => ({ src }), dismissPick() {}, toast() {}, watchButton: () => h('button', { class: 'btn', 'aria-label': 'Add to My List' }, 'My List') });
  vm.runInContext(`${between('function rating(', '\n}\n')}${between('function runLength(', '\n}\n')}${between('function metaLine(', '\n}\n')}
    ${between('function renderFeature(', '\n}\n')}this.renderFeature = renderFeature;`, ctx);
  ctx.renderFeature(title, opts);
  return node;
}

test('H. Home\'s hero has no "Featured series" line over the title; its watch action and More info keep separate purposes', () => {
  const node = hero({ kind: 'series', id: 'tt1', title: 'Orange Is the New Black', year: '2013–2019', description: 'A show.' });
  assert.deepEqual(node.byClass('overline').map((e) => e.textContent), [], 'before: "Featured series"');
  assert.equal(node.all((e) => e.tag === 'h1')[0].textContent, 'Orange Is the New Black');
  assert.deepEqual(node.all((e) => e.tag === 'button').map((b) => b.getAttribute('aria-label') ?? b.textContent),
    ['Get & play', 'Add to My List', 'More info', 'Not interested']);
  // Guard: the kind is still said once, in the meta line.
  assert.equal(node.byClass('tag')[0].textContent, 'Series');
  // A title from the library: no "From your library" line, and no Not interested (as before).
  const lib = hero({ kind: 'movie', id: 'tt2', title: 'Kilnfire', year: '1995' }, { library: 'Play' }); // round 12: its word
  assert.deepEqual(lib.byClass('overline'), []);
  assert.deepEqual(lib.all((e) => e.tag === 'button').map((b) => b.getAttribute('aria-label') ?? b.textContent), ['Play', 'Add to My List', 'More info']);
});

// Round 4 (the lead's decision; docs/SECURITY.md "Day 28: Switch account"): one browser, two accounts, in turn.
// Day 32: the accounts a device keeps are the NAS's (each its own session), not names in the browser's storage:
// setIdentity draws the tiles the session answer carries. Switching itself runs in real Chrome (d32_remembered_accounts.cjs).
function device(storage = {}) {
  const el = {}, calls = [], focused = [];
  const $ = (sel) => (el[sel] ??= Object.assign(h('div', { id: sel }), { value: '', focus: () => focused.push(sel) }));
  const off = new Proxy({}, { get() { throw new Error('storage off'); }, set() { throw new Error('storage off'); } });
  // day 30: setIdentity puts the account's subtitle look on <html data-sub>
  const ctx = vm.createContext({ h, $, $$: () => [], icon: (n) => h('svg', { class: `icon-${n}` }), state: {}, JSON, document: { documentElement: { dataset: {} } },
    sessionGeneration: 1, pending: new Map(), // day 41 r4: a sign-in of another person starts a session
    api: (url) => { calls.push(url); return Promise.resolve({}); }, closeMenu: () => calls.push('close menu'),
    switchAccount: (name) => calls.push(`switch ${name}`), addAccount: () => calls.push('add'), localStorage: storage === null ? off : storage });
  vm.runInContext(`${between('function hueFor(', '\n}\n')}${between('function avatar(', '\n}\n')}
    ${between('function setIdentity(', '\n}\n')}${between('function accountTiles(', '\n}\n')}this.setIdentity = setIdentity;`, ctx);
  return { ctx, el, calls, focused };
}

test('R4. Switch account: B sees A\'s name and nothing else of A; a tap switches (the NAS keeps A signed in)', async () => {
  assert.match(html, /<div id="menu-switch"><\/div>\s*(?:<!--get-->)?<a href="#\/downloads"/, 'the sheet has its place, above Downloads');
  const a = device();
  a.ctx.setIdentity({ username: 'ana', csrf_token: 'x', admin: false, accounts: [] });
  assert.deepEqual(a.el['#menu-switch'].all((e) => e.tag === 'button').map((r) => r.textContent), ['Someone else…'],
    'only herself on this device: Someone else (round 10 area 8), no name');
  assert.equal(a.el['#logout-all'].hidden, true, 'day 32: nothing else to sign out of');
  const b = device(); // the same browser, later: Ben signed in; the NAS says Ana is still signed in here
  b.ctx.setIdentity({ username: 'ben', csrf_token: 'y', admin: false, accounts: [{ username: 'ana', avatar: null, asks: false }] });
  const rows = b.el['#menu-switch'].all((e) => e.tag === 'button');
  assert.equal(rows[0].getAttribute('aria-label'), 'Switch to ana');
  assert.deepEqual(rows.map((r) => r.textContent), ['ana', 'Someone else…'], 'her name only: no counts, no titles');
  assert.equal(b.el['#logout-all'].hidden, false);
  assert.deepEqual(b.calls, [], 'drawing the switcher asks the server nothing');
  rows[0].listeners.click[0]();
  assert.deepEqual(b.calls, ['switch ana'], 'before: signed Ben out, then asked for her password');
  // Guard: storage off (a private window): no error, nothing in it was ever needed.
  const none = device(null);
  none.ctx.setIdentity({ username: 'cy', csrf_token: 'z', admin: false });
  assert.deepEqual(none.el['#menu-switch'].all((e) => e.tag === 'button').map((r) => r.textContent), ['Someone else…']);
});

test('R4. Ready to watch ribbons come from the library\'s own facts: this week\'s arrivals, a complete show; nothing else', () => {
  const ctx = vm.createContext({ Date });
  vm.runInContext(`${between('function readyRow(', '\n}\n')}this.readyRow = readyRow;`, ctx);
  const now = Date.now() / 1e3, g = (kind, id, mtime, summary) => ({ kind, title: { kind, id, title: id }, files: [{}], mtime, summary });
  const rows = ctx.readyRow({ items: [g('movie', 'm1', now - 3600), g('series', 's1', now - 6 * 3600), g('series', 's2', now - 30 * 86400, { complete: true }),
    g('series', 's3', now - 30 * 86400, { complete: false }), g('movie', 'm2', now - 30 * 86400), g('movie', 'm3', now - 2 * 86400)] });
  assert.deepEqual(rows.map((t) => [t.id, t.ribbon]), [['m1', 'Recently added'], ['s1', 'New episodes'], ['s2', 'All episodes'], ['s3', null], ['m2', null],
    ['m3', null]], 'm3: two days old is not "recently added" (a busy week ribboned every card of this newest-first row)');
  // The card draws it as its poster's badge (posterEl's fourth argument).
  assert.match(between('function titleCard(', '\n}\n'), /posterEl\(title\.title, title\.poster, title\.kind, title\.ribbon\)/);
});

function downloads(admin) {
  const el = {};
  for (const sel of ['#torrent-list', '#downloads-status', '#speed-down', '#speed-up', '#active-count', '#view-downloads .stats', '#add-panel'])
    el[sel] = h('div', {});
  const said = [];
  Object.defineProperty(el['#downloads-status'], 'textContent', { get: () => said.at(-1) ?? '', set: (v) => said.push(v) });
  const empty = [];
  const ctx = vm.createContext({
    state: { admin }, h, $: (sel) => el[sel], emptyState: (_box, opts) => empty.push(opts), renderTorrents: () => {},
    fmtSpeed: (n) => `${n} B/s`, downloadsActive: true, DOWNLOADS_BUSY_MS: 3000, DOWNLOADS_IDLE_MS: 15000,
    api: () => Promise.resolve({ torrents: [], transfer: { dl_info_speed: 0, up_info_speed: 0 } }),
  });
  const body = between('async function updateDownloads(', '\nfunction ').slice(0, -'\nfunction '.length);
  vm.runInContext(`let downloadsRequest = null, downloadsDelay = 0;\n${body}
    ${dlBetween('// Day 21 (PT-71', '// Rows are keyed by hash')}
    ${DL_VIEW}
    globalThis.run = (request) => { downloadsRequest = request; return updateDownloads(false, request); };`, ctx);
  return { ctx, el, empty };
}

test('D. Downloads with nothing in it says so once; a member is not told to "choose Download"', async () => {
  const member = downloads(false);
  await member.ctx.run({ controller: new AbortController() });
  assert.equal(member.el['#downloads-status'].textContent, '', 'before: "Nothing downloading right now." over "No downloads yet"');
  assert.equal(member.empty.length, 1);
  assert.equal(member.empty[0].title, 'No downloads');
  assert.equal(member.empty[0].text ?? null, null, 'before: "Open a film or show and choose Download." (there is no Download button)');
  assert.equal(member.empty[0].action.textContent, 'Browse movies');
  // Day 30 (DOWNLOADS.md "Day 30: Downloads in family words"): the magnet box is behind Advanced, so its hint went too.
  const admin = downloads(true);
  await admin.ctx.run({ controller: new AbortController() });
  assert.equal(admin.empty[0].text ?? null, null);
});

test('S. the Options Speed row shows its name and current value; accessible and visible labels follow a change', async () => {
  const t = harness.player({ info: { mode: 'direct' } });
  await t.open(); await t.plays(0);
  const speed = t.elements.find((e) => e.tag === 'button' && e.getAttribute?.('aria-label') === 'Playback speed 1x');
  assert.ok(speed && !speed.hidden, 'the Speed button keeps its name');
  assert.equal(harness.text(speed), 'Speed 1x', 'the Options row names the setting and its value');
  t.video().playbackRate = 1.5;
  t.video().emit('ratechange');
  assert.equal(speed.getAttribute('aria-label'), 'Playback speed 1.5x');
  assert.equal(harness.text(speed), 'Speed 1.5x');
});

test('G. sign-in says "Sign in" under the wordmark; linking a TV keeps its own heading', () => {
  assert.match(html, /<h1 id="login-heading">Sign in<\/h1>/, 'before: "Sign in to Static" under the wordmark');
  assert.match(html, /<svg class="auth-wordmark" role="img" aria-label="Static">/, 'the wordmark still names the app');
  const line = source.split('\n').find((l) => l.includes('$("#login-heading").textContent ='));
  assert.ok(line, 'showAuth sets the heading');
  const ctx = vm.createContext({ location: { hash: '' }, out: null });
  const expr = line.slice(line.indexOf('=') + 1).replace(/;\s*$/, '');
  assert.equal(vm.runInContext(expr, ctx), 'Sign in');
  ctx.location.hash = '#/link?code=ABCD';
  assert.equal(vm.runInContext(expr, ctx), 'Sign in to link your TV');
});

function wideCard(item, resume) {
  const ctx = vm.createContext({ h, icon: (name) => h('svg', { class: `icon-${name}` }), artAttrs: (src) => ({ src }),
    episodeText: (s) => s, fmtBytes: (n) => `${n} B`, openPlayer() {}, attachCardPreview() {} });
  vm.runInContext(`${between('function hueFor(', '\n}\n')}${between('const TYPE_ICON = {', '};\n')}
    ${between('const WIDE_CARD_SIZES = ', ';\n')}${between('function posterEl(', '\n}\n')}${between('function libraryCard(', '// Hiding keeps the resume point')}
    this.libraryCard = libraryCard;`, ctx);
  return ctx.libraryCard(item, resume);
}

test('R2. a Continue card shows the title\'s own art, not a dark frame from the file; its name is as before', () => {
  const item = { id: 7, title: 'Show.S01E01.mkv', kind: 'video', mtime: 3, size: 1, mime: 'video/x-matroska', has_poster: false };
  const resume = { position: 600, duration: 2400, display: { title: 'A Show', kind: 'series', subtitle: 'S1 E1', backdrop: 'https://art.example/show.jpg' } };
  const card = wideCard(item, resume);
  const img = card.all((e) => e.tag === 'img')[0];
  assert.equal(img.attrs.src, 'https://art.example/show.jpg', 'before: /api/media/7/thumbnail?v=3, a frame of the file');
  assert.equal(card.getAttribute('aria-label'), 'Resume A Show, S1 E1');
  // Guards: no catalog art keeps the frame; a library card that isn't resumed keeps its own picture.
  assert.equal(wideCard(item, { ...resume, display: { ...resume.display, backdrop: null } }).all((e) => e.tag === 'img')[0].attrs.src,
    '/api/media/7/thumbnail?v=3');
  assert.equal(wideCard({ ...item, has_poster: true }, null).all((e) => e.tag === 'img')[0].attrs.src, '/api/media/7/poster');
});
