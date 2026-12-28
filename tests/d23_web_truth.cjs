'use strict';
// Day 23 web truth (docs/BRAND.md "Day 23: web truth"; user team U23-1, -2, -3, -7). Run:
//   LANG=en_US.UTF-8 TZ=UTC node --test tests/d23_web_truth.cjs
// A  U23-1: Play's spoken status line never holds words that stopped being true ("none found yet · 0 s" under
//    "Downloading the start…" for 2.6 s), and news it held back is said when its wait is up.
// S  U23-3: Downloads keeps a list that stopped answering as last known ("updated 0:40 ago"), not "100 KB/s · about 56s
//    left"; the header's status is asked again within seconds while a problem is shown or suspected.
// W  U23-7: the title page says a download's state in its Downloads row's words.
// T  U23-2: typing on a phone shows suggestions while it types (the oldest earlier answer, still matching), not
//    "Searching…", and warms the top suggestion after a pause.
// D23W_APP: another app.js to run these against (the code before this change, to see them fail there).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { makeDocument } = require('./downloads_dom.js');

const source = fs.readFileSync(process.env.D23W_APP || 'app/static/app.js', 'utf8');
// Day 47 (docs/FRONTEND-PERFORMANCE.md "Day 47: lazy Downloads"): Downloads' rows, removal notes and magnet form are
// downloads.js's (beside the app.js it is given; the code before that change has them in app.js itself).
const DL_PATH = (process.env.D23W_APP || 'app/static/app.js').replace(/app\.js$/, 'downloads.js');
const DL = fs.existsSync(DL_PATH) ? fs.readFileSync(DL_PATH, 'utf8') : fs.readFileSync((process.env.D23W_APP || 'app/static/app.js'), 'utf8');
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
  const end = source.indexOf(to, at);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return source.slice(at, end);
};
const flush = async () => { for (let i = 0; i < 10; i++) await new Promise(setImmediate); };
const text = (node) => node === null || node === undefined ? '' : typeof node === 'string' ? node
  : node.hidden ? '' : node.nodes.map(text).join('');

// tests/d16_review_web.cjs's virtual clock.
function clock(start = 1_700_000_000_000) {
  let now = start, nextId = 1;
  const timers = [];
  const add = (fn, ms) => { const id = nextId++; timers.push({ id, fn, ms, due: now + (ms || 0) }); return id; };
  const remove = (id) => { const at = timers.findIndex((t) => t.id === id); if (at >= 0) timers.splice(at, 1); };
  return {
    timers, now: () => now,
    Date: class extends Date { constructor(...a) { super(...(a.length ? a : [now])); } static now() { return now; } },
    setTimeout: (fn, ms = 0) => add(fn, ms), clearTimeout: remove,
    advance: async (ms) => {
      const end = now + ms;
      await flush();
      for (;;) {
        timers.sort((a, b) => a.due - b.due || a.id - b.id);
        const t = timers[0];
        if (!t || t.due > end) break;
        now = t.due;
        timers.shift();
        t.fn(); await flush();
      }
      now = end;
      await flush();
    },
  };
}

// ---------- A: the wait's spoken line (prepAnnouncer), in the order runs/f3.out saw Paper club's press

test('A. U23-1: the spoken line drops "none found yet · 0 s" once it is no longer true', async () => {
  const dom = makeDocument(), c = clock();
  const ctx = vm.createContext({ h: dom.h, Date: c.Date, setTimeout: c.setTimeout, clearTimeout: c.clearTimeout });
  vm.runInContext(`${between('const PREP_NEWS_MS', '// The wait in words (pressPlay')}; this.prepAnnouncer = prepAnnouncer;`, ctx);
  const tell = ctx.prepAnnouncer();
  dom.doc.body.append(tell.region);
  const said = () => tell.region.textContent;
  const asking = (s) => `none found yet · waiting on 1 source · ${s} s`;
  tell(asking(0));
  assert.equal(said(), asking(0), 'news is said at once');
  // The lookup ticks on (seen(): its age), then a copy is found and starting (no detail words).
  for (const s of [1, 2, 3]) { await c.advance(1000); tell(asking(s)); }
  assert.notEqual(said(), asking(0), 'before: "· 0 s" stayed while the lookup was 3 s in');
  await c.advance(220);
  tell(''); // "Starting the download…"
  assert.equal(said(), '');
  await c.advance(100);
  const opening = 'Full HD 1080p · 4.0 MB/s · 23% of the opening';
  tell(opening);
  assert.equal(said(), '', 'held back by PREP_NEWS_MS, and nothing stale meanwhile');
  await c.advance(2000);
  tell('Full HD 1080p · 4.1 MB/s · 31% of the opening'); // the next update, the hold over: said
  assert.equal(said(), 'Full HD 1080p · 4.1 MB/s · 31% of the opening');
  // Within its first second the announcement stays, for a screen reader to start reading it; then a tick clears it.
  await c.advance(500);
  tell('Full HD 1080p · 4.0 MB/s · 32% of the opening');
  assert.equal(said(), 'Full HD 1080p · 4.1 MB/s · 31% of the opening');
  await c.advance(600);
  tell('Full HD 1080p · 3.9 MB/s · 33% of the opening');
  assert.equal(said(), '', 'a speed that ticked on is not news, and the old speed is not kept');
});

// ---------- S: Downloads' rows when the list stops answering, and the header's status

function downloadsPage() {
  const dom = makeDocument(), c = clock();
  const ids = {
    '#torrent-list': dom.h('ul', { class: 'torrent-list' }),
    '#downloads-status': dom.h('p', { class: 'page-sub', role: 'status' }),
    '#speed-down': dom.h('span'), '#speed-up': dom.h('span'), '#active-count': dom.h('span'),
    '#view-downloads .stats': dom.h('div'), '#add-panel': dom.h('details'),
  };
  const holder = dom.h('div');
  holder.append(ids['#torrent-list']);
  dom.doc.body.append(holder);
  dom.doc.hidden = false;
  dom.doc.addEventListener = () => {};
  const $ = (sel, root) => ids[sel] ?? dom.$(sel, root);
  const asks = [], statusAsks = [];
  const ctx = vm.createContext({
    state: { admin: false, username: 'ana' }, Date: c.Date, setTimeout: c.setTimeout, clearTimeout: c.clearTimeout,
    document: dom.doc, h: dom.h, $, $$: dom.$$, AbortController,
    api: (path) => new Promise((resolve, reject) => asks.push({ path, resolve, reject })),
    refreshStatus: (suspect) => { statusAsks.push(suspect); }, statusAt: 0, STATUS_SOON_MS: 10000,
    emptyState() {}, report() {}, icon: (name) => dom.h('svg', { class: `icon-${name}` }),
  });
  vm.runInContext(between('function fmtBytes(', 'function hueFor('), ctx);
  vm.runInContext(between('function fmtClock(', 'function sheetFor('), ctx); // "updated 0:09 ago"
  // The code before this change has no stale rule: its Downloads code runs alone.
  const stale = source.includes('const DOWNLOADS_STALE_MS');
  vm.runInContext(`${between('let downloadsActive = false', 'const DOWNLOADS_JS')}
    ${between('async function loadDownloads(', '// Writes only what changed')}
    ${dlBetween('const STATE_LABEL = {', '// Rows are keyed by hash')}
    ${DL_VIEW}
    ${dlBetween('// Rows are keyed by hash and updated in place', 'function playDownload(')
    + between('// Writes only what changed', '// Day 30: the administrator')}
    this.start = startDownloadsPolling;`, ctx);
  if (!stale) vm.runInContext('var statusAt = 0, STATUS_SOON_MS = 10000;', ctx);
  const row = { hash: 'a'.repeat(40), name: 'Harbor Lights', title: 'Harbor Lights (1994)', progress: 0.91, size: 3e9,
    dlspeed: 102400, eta: 56, paused: false, added_by: 'you', files: 0, num_seeds: 0, num_leechs: 0, state: 'downloading' };
  const answer = (t = row) => asks.shift().resolve({ torrents: [t], removed: [], transfer: { dl_info_speed: t.dlspeed, up_info_speed: 0 } });
  return {
    c, asks, statusAsks, answer, ctx,
    speed: () => text(dom.$('.torrent-speed', ids['#torrent-list'])),
    status: () => ids['#downloads-status'].textContent,
  };
}

test('S. U23-3: a list that stops answering says its rows are last known, "updated 0:40 ago"', async () => {
  const p = downloadsPage();
  p.ctx.start();
  p.answer();
  await p.c.advance(0);
  assert.equal(p.speed(), '100 KB/s · about 56s left');
  assert.equal(p.status(), '1 downloading');
  await p.c.advance(3000); // the next ask, and qBittorrent is frozen: it doesn't answer
  assert.equal(p.asks.length, 1);
  await p.c.advance(5000);
  assert.equal(p.speed(), '100 KB/s · about 56s left', 'a slow answer is still the list (5 s)');
  await p.c.advance(1000);
  assert.equal(p.speed(), 'updated 0:09 ago', 'before: "100 KB/s · about 56s left" for the whole freeze');
  assert.equal(p.status(), 'Downloads aren’t answering. Showing what was last known.');
  assert.deepEqual(p.statusAsks, [true], 'the header asks the status again, as a suspected problem');
  await p.c.advance(31000);
  assert.equal(p.speed(), 'updated 0:40 ago', 'the age moves on');
  // The ask fails (qBittorrent's timeout, 503): the rows stay, still last known, and the next ask follows.
  p.asks.shift().reject(Object.assign(new Error('qBittorrent is unavailable'), { status: 503 }));
  await p.c.advance(0);
  assert.equal(p.speed(), 'updated 0:40 ago');
  assert.match(p.status(), /aren’t answering/);
  // It answers again: the row is the list's once more.
  await p.c.advance(6000);
  p.answer({ hash: 'a'.repeat(40), name: 'Harbor Lights', title: 'Harbor Lights (1994)', progress: 0.93, size: 3e9,
    dlspeed: 204800, eta: 20, paused: false, added_by: 'you', files: 0, num_seeds: 0, num_leechs: 0, state: 'downloading' });
  await p.c.advance(0);
  assert.equal(p.speed(), '200 KB/s · about 20s left');
  assert.equal(p.status(), '1 downloading');
});

function statusPage(answer) {
  const dom = makeDocument(), c = clock();
  const classy = () => ({ classList: { toggle() {}, remove() {} }, textContent: '', setAttribute() {}, hidden: true, title: '' });
  const els = { '#server-dot': classy(), '#server-label': classy(), '#health-badge': classy(), '#account-menu': { addEventListener() {} } };
  const ctx = vm.createContext({
    Date: c.Date, setTimeout: c.setTimeout, clearTimeout: c.clearTimeout, document: { hidden: false, body: { dataset: { auth: 'in' } } },
    state: {}, $: (sel) => els[sel], api: async () => answer(),
  });
  vm.runInContext(`${between('function serviceIssues(', '// ---------- watchlist')}; this.refreshStatus = refreshStatus;`, ctx);
  return { c, ctx, els, next: () => Math.min(...c.timers.map((t) => t.due)) - c.now(), dom };
}

test('S. U23-3: the header asks the status again within seconds while a problem is shown or suspected', async () => {
  const ok = { qbittorrent: 'ok', sources: { failing: [], checked: 2 }, index: { items: 18 } };
  const fine = statusPage(() => ok);
  await fine.ctx.refreshStatus();
  assert.equal(fine.els['#server-label'].textContent, 'Online'); // day 28: no file count
  assert.equal(fine.next(), 120000, 'all well: every 2 minutes, as before');
  await fine.ctx.refreshStatus(true);
  assert.equal(fine.next(), 10000, 'Downloads stopped answering: asked again in 10 s, though it said "ok"');
  const slow = statusPage(() => ({ ...ok, qbittorrent: 'qBittorrent is slow to answer' }));
  await slow.ctx.refreshStatus();
  assert.equal(slow.els['#server-label'].textContent, 'Downloads are slow to answer');
  assert.equal(slow.next(), 10000, 'before: 120 s, so the recovery was said 2 minutes late');
  const down = statusPage(() => { throw new Error('offline'); });
  await down.ctx.refreshStatus();
  assert.equal(down.els['#server-label'].textContent, 'Status unavailable');
  assert.equal(down.next(), 10000);
});

// ---------- W: the title page and Downloads, one state for one download

test('W. U23-7: the title page says the download\'s state in its Downloads row\'s words', () => {
  const dom = makeDocument();
  const ctx = vm.createContext({ state: { admin: false, username: 'ana' }, Date, document: dom.doc, h: dom.h, $: dom.$, $$: dom.$$,
    icon: (name) => dom.h('svg', { class: `icon-${name}` }) });
  vm.runInContext(between('function fmtBytes(', 'function hueFor('), ctx);
  vm.runInContext(between('function fmtClock(', 'function sheetFor('), ctx);
  vm.runInContext(dlBetween('const STATE_LABEL = {', '// Day 21 (PT-71'), ctx);
  vm.runInContext(dlBetween('// Rows are keyed by hash and updated in place', 'function playDownload(')
    + between('// Writes only what changed', '// Day 30: the administrator'), ctx);
  vm.runInContext(`${between('function downloadingWords(', '// Get & play can\'t start anything')};
    this.downloadingWords = downloadingWords; this.downloadHint = downloadHint; this.watchableWords = watchableWords;`, ctx);
  // Downloads' chip for the same download (qBittorrent's row), and the title page's (the availability answer's row).
  const chip = (t) => {
    const el = ctx.buildTorrentRow('b'.repeat(40));
    ctx.updateTorrentRow(el, { hash: 'b'.repeat(40), name: 'The Godfather', title: 'The Godfather (1972)', progress: 0.3, size: 7e7,
      eta: 8640000, paused: false, added_by: 'you', files: 0, num_seeds: 0, num_leechs: 0, ...t });
    return text(dom.$('.status-chip', el));
  };
  const dl = (extra) => ({ phase: 'downloading', label: 'Downloading', progress: 0.3, dlspeed: 0, ...extra });
  const godfather = dl();
  assert.equal(chip({ state: 'downloading', dlspeed: 0 }), 'Waiting for sources');
  const hint = ctx.downloadHint(godfather);
  assert.equal(hint, 'Waiting for sources · 30%. Play starts as soon as its opening is in.',
    'before: "Downloading: 30% so far. Play starts as soon as its opening is in. Nothing is arriving right now."');
  assert.doesNotMatch(hint, /Downloading|Nothing is arriving/);
  const stream = { ready: true, duration: 250, fraction: 0.86, smooth: false };
  assert.equal(ctx.watchableWords({ ...godfather, stream }), 'Waiting for sources · 30%. You can watch up to 3:35.');
  assert.equal(ctx.downloadingWords({ ...godfather, stream }), 'Waiting for sources · 30%');
  // Each state the row has, the title page has too.
  const pairs = [
    [{ state: 'stalledDL', dlspeed: 0 }, dl({ phase: 'stalled', label: 'Waiting for sources' })],
    [{ state: 'queuedDL', dlspeed: 0 }, dl({ phase: 'queued', label: 'Waiting to start' })],
    [{ state: 'downloading', dlspeed: 9e5, eta: 300 }, dl({ dlspeed: 9e5 })],
  ];
  for (const [row, sheet] of pairs) assert.ok(ctx.downloadHint(sheet).startsWith(`${chip(row)} · 30%.`), `${chip(row)} | ${ctx.downloadHint(sheet)}`);
  assert.equal(ctx.downloadHint(dl({ phase: 'preparing', label: 'Getting file details' })), 'Getting file details. Play starts as soon as its opening is in.');
  assert.equal(chip({ state: 'metaDL', progress: 0, size: 0 }), 'Getting file details');
  // Arriving, slower than the film: said, as before.
  assert.equal(ctx.watchableWords(dl({ dlspeed: 9e4, stream })), 'Downloading · 30%. You can watch up to 3:35. It arrives slower than the film plays, so it may pause to buffer.');
  assert.match(ctx.downloadHint(dl({ phase: 'paused' })), /^Its download is paused at 30%\. Play resumes it/);
});

// ---------- T: typing on a phone (the real attachTypeahead, a fake search answer per query and group)

function typeahead() {
  const dom = makeDocument(), c = clock();
  dom.El.prototype.removeAttribute = function (k) { delete this.attrs[k]; };
  dom.El.prototype.scrollIntoView = () => {};
  const asked = [], aborted = [], warmed = [];
  const ctx = vm.createContext({
    document: dom.doc, h: dom.h, icon: () => dom.h('svg'), Promise, Map, Set, URLSearchParams, AbortController,
    Date: c.Date, setTimeout: c.setTimeout, clearTimeout: c.clearTimeout,
    $$: (sel, root) => { const out = []; const walk = (e) => e.children.forEach((k) => { if (k.attrs.role === 'option') out.push(k); walk(k); }); walk(root); return out; },
    searchGroup: (key, q, signal) => new Promise((resolve, reject) => {
      const ask = { key, q, resolve };
      asked.push(ask);
      signal.addEventListener('abort', () => { aborted.push(`${key}:${q}`); reject(Object.assign(new Error('aborted'), { name: 'AbortError' })); });
    }),
    warmReleases: async (item) => { warmed.push(item.title); },
    openSearchHit() {}, submitSearch() {}, clearSearch() {}, state: { view: 'search' }, sessionGeneration: 0,
    localSuggest: () => new Promise(() => {}), // day 24's local index never answers here (tests/d24_suggest.cjs)
  });
  vm.runInContext(`${between('const SEARCH_GROUPS = [', '// Cards a results group shows.')}
    ${between('function librarySplit(', '// The groups\' order')}
    ${between('const SEARCH_MATCH_RANK = ', 'const search = ')}
    const search = { seq: 0, suggestSeq: 0, timer: null };
    ${between('// Typeahead suggestions, for the app bar box', 'function submitSearch(')}
    this.attachTypeahead = attachTypeahead;
    this.forget = typeof typeaheadForget === 'undefined' ? new Set() : typeaheadForget;`, ctx);
  const form = new dom.El('form'), input = new dom.El('input'), list = new dom.El('div', { id: 'search-page-suggest', role: 'listbox', hidden: true });
  form.append(input, list);
  dom.doc.body.append(form);
  input.value = '';
  ctx.attachTypeahead(form, input, list);
  const answer = (q, key, items) => asked.find((a) => a.q === q && a.key === key).resolve({ items, corrected: '' });
  return {
    c, asked, aborted, warmed, answer, ctx,
    // showAuth's part: clearResponses() bumps the account's generation, then the typeahead forgets (`hooks`: false
    // leaves them out, as for a lookup whose answer was already on its way).
    signOut: (hooks = true) => { ctx.sessionGeneration += 1; if (hooks) ctx.forget.forEach((f) => f()); },
    // One key every `gap` ms, as a phone types.
    type: async (word, gap) => {
      input.focus();
      for (let i = 1; i <= word.length; i++) {
        input.value = word.slice(0, i);
        (input.listeners.input ?? []).forEach((fn) => fn({ target: input }));
        await c.advance(gap);
      }
    },
    shown: () => text(list).replace(/\s+/g, ' ').trim(),
  };
}
const WHIPLASH = { title: 'Whiplash', year: '2014', id: 'tt2582802', kind: 'movie', match: 'prefix' };
const WHIP_IT = { title: 'Whip It', year: '2009', id: 'tt1172233', kind: 'movie', match: 'prefix' };
const WHIRLPOOL = { title: 'Whirlpool', year: '1949', id: 'tt0042046', kind: 'movie', match: 'prefix' };

test('T. U23-2: at 350 ms a key, an earlier answer still matching is shown while the newest is asked', async () => {
  const p = typeahead();
  await p.type('whipl', 350);
  // Before: each key's lookups were aborted by the next, all of them ("whiplash": 6 prefixes × 2 asks).
  assert.ok(!p.aborted.includes('movie:wh'), `the oldest lookup the box extends keeps asking (${p.aborted})`);
  assert.ok(p.aborted.includes('movie:whi') && p.aborted.includes('movie:whip'), 'the ones between are aborted');
  assert.deepEqual([...new Set(p.asked.filter((a) => !p.aborted.includes(`${a.key}:${a.q}`)).map((a) => a.q))], ['wh', 'whipl'], 'at most two queries asking');
  assert.match(p.shown(), /Movies · Searching…/);
  // "wh"'s films come in: the ones still matching "whipl" show, under Movies, with no "Searching…".
  p.answer('wh', 'movie', [WHIRLPOOL, WHIP_IT, WHIPLASH]);
  await p.c.advance(0);
  assert.match(p.shown(), /^Movies ?Whiplash ?2014/, p.shown());
  assert.doesNotMatch(p.shown(), /Movies · Searching…|Whirlpool|Whip It/);
  // The newest answer replaces it when it comes.
  p.answer('whipl', 'movie', [WHIPLASH]);
  await p.c.advance(0);
  assert.match(p.shown(), /^Movies ?Whiplash ?2014/);
});

test('T. U23-2: typing on, suggestions are asked at least every SUGGEST_EVERY_MS; a pause warms the top one', async () => {
  const p = typeahead();
  await p.type('the fogbound', 180);
  await p.c.advance(250); // SUGGEST_WAIT_MS after the last key
  // Before: the box asked only 250 ms after the last key (12 keys at 180 ms: one query, "the fogbound").
  const queries = [...new Set(p.asked.map((a) => a.q))];
  assert.ok(queries.length >= 3 && queries.at(-1) === 'the fogbound', queries.join(' | '));
  for (const key of ['movie', 'series', 'library']) p.answer('the fogbound', key, key === 'movie' ? [{ title: 'The Fogbound', year: '2006', id: 'tt8100016', kind: 'movie', match: 'exact' }] : []);
  await p.c.advance(0);
  assert.deepEqual(p.warmed, [], 'not at once');
  await p.c.advance(600);
  assert.deepEqual(p.warmed, ['The Fogbound'], 'before: never warmed (only the results page\'s top three were)');
});

test('T. a pause after a key that changes the query warms nothing for the old one', async () => {
  const p = typeahead();
  await p.type('dune', 400);
  for (const key of ['movie', 'series', 'library']) p.answer('dune', key, key === 'movie' ? [{ title: 'Dune', year: '2021', id: 'tt1160419', kind: 'movie', match: 'exact' }] : []);
  await p.c.advance(100);
  await p.type('dune ', 0); // another key before the pause is up
  await p.c.advance(1000);
  assert.deepEqual(p.warmed, []);
});

// ---------- R: the review's fixes (docs/BRAND.md "Day 23: web truth", "Review fixes")

// The admin's library: a title hidden from members, and the admin's own download.
const ALIEN = { key: 'movie:tt0078748', kind: 'movie', name: 'Alien', year: '1979', title: { poster: null }, files: [{ media: { id: 7 } }] };
const ALIENS = { key: 'movie:tt0090605', kind: 'movie', name: 'Aliens', year: '1986', title: { poster: null }, files: [] };
const adminSearch = async (p) => {
  await p.type('alien', 350);
  await p.c.advance(250);
  for (const key of ['movie', 'series', 'library']) p.answer('alien', key, key === 'library' ? [ALIEN, ALIENS] : []);
  await p.c.advance(0);
  assert.match(p.shown(), /In your library ?Alien/, 'the admin sees their library');
};

test('R. B1: after a sign-out, the next account\'s typing never shows the last account\'s library titles', async () => {
  const p = typeahead();
  await adminSearch(p);
  p.signOut();
  await p.type('ali', 350); // a member, same tab, no reload
  assert.doesNotMatch(p.shown(), /Alien/, `before: the admin's "Alien" and "Aliens" stood in (${p.shown()})`);
  assert.match(p.shown(), /In your library · Searching…/);
  // The member's own answer shows (the newest "ali" ask: the admin's typing asked one too).
  for (const key of ['movie', 'series', 'library']) p.asked.findLast((a) => a.q === 'ali' && a.key === key)
    .resolve({ items: key === 'movie' ? [{ title: 'Ali', year: '2001', id: 'tt0248667', kind: 'movie', match: 'exact' }] : [], corrected: '' });
  await p.c.advance(0);
  assert.match(p.shown(), /^Movies ?Ali ?2001/);
  assert.doesNotMatch(p.shown(), /Alien/);
});

test('R. B1: an old account\'s lookup that answers after the switch is not kept for the next one', async () => {
  const p = typeahead();
  await p.type('alien', 350);
  await p.c.advance(250);
  p.signOut(false); // its answer was already on its way
  for (const key of ['movie', 'series', 'library']) p.answer('alien', key, key === 'library' ? [ALIEN, ALIENS] : []);
  await p.c.advance(0);
  await p.type('ali', 350);
  assert.doesNotMatch(p.shown(), /Alien/, `before: the late answer stood in (${p.shown()})`);
});

test('R. N1: the first key after a pause waits SUGGEST_WAIT_MS too (before: asked at once, "al" then "ali")', async () => {
  const p = typeahead();
  await p.c.advance(60000);
  await p.type('ali', 100);
  await p.c.advance(250);
  assert.deepEqual([...new Set(p.asked.map((a) => a.q))], ['ali']);
});

test('R. S2: a download moving its files says "Adding to your library", not "Waiting for sources · 100%"', () => {
  const dom = makeDocument();
  const ctx = vm.createContext({ state: { admin: false, username: 'ana' }, Date, document: dom.doc, h: dom.h, $: dom.$, $$: dom.$$,
    icon: (name) => dom.h('svg', { class: `icon-${name}` }) });
  vm.runInContext(between('function fmtBytes(', 'function hueFor('), ctx);
  vm.runInContext(between('function fmtClock(', 'function sheetFor('), ctx);
  vm.runInContext(`${between('function downloadingWords(', '// Get & play can\'t start anything')};
    this.downloadingWords = downloadingWords; this.watchableWords = watchableWords;`, ctx);
  const moving = { phase: 'finishing', label: 'Moving files', progress: 1, dlspeed: 0, stream: { ready: true, duration: 250, fraction: 1 } };
  assert.equal(ctx.downloadingWords(moving), 'Adding to your library');
  assert.equal(ctx.watchableWords(moving), 'Adding to your library. You can start watching now.');
});

test('R. S4: an issue that isn\'t Downloads\' backs off 10, 20, 40, 120 s; Downloads\' and no answer stay 10 s', async () => {
  const ok = { qbittorrent: 'ok', sources: { failing: [], checked: 2 }, index: { items: 18 } };
  let answer = { ...ok, sources: { failing: ['Bitmagnet'], checked: 2 } };
  const p = statusPage(() => answer);
  const waits = [];
  for (let i = 0; i < 5; i++) { await p.ctx.refreshStatus(); waits.push(p.next()); }
  assert.equal(p.els['#server-label'].textContent, 'Bitmagnet isn’t answering');
  assert.deepEqual(waits, [10000, 20000, 40000, 120000, 120000], 'before: every 10 s for as long as the indexer is down');
  answer = { ...answer, qbittorrent: 'qBittorrent is slow to answer' };
  for (let i = 0; i < 3; i++) { await p.ctx.refreshStatus(); assert.equal(p.next(), 10000, 'Downloads\' problem: 10 s'); }
  answer = ok;
  await p.ctx.refreshStatus();
  assert.equal(p.next(), 120000);
  answer = { ...ok, sources: { failing: ['Bitmagnet'], checked: 2 } };
  await p.ctx.refreshStatus();
  assert.equal(p.next(), 10000, 'a new problem starts again at 10 s');
});
