'use strict';
// Day 47 lean (docs/FRONTEND-PERFORMANCE.md "Day 47: lazy Downloads"): Downloads' rows, their actions and the magnet
// form moved out of app.js into downloads.js, asked for only when Downloads opens, beside /api/torrents. Run:
//   LANG=en_US.UTF-8 TZ=UTC node --test tests/downloads_lazy.cjs
// The real loadDownloads/updateDownloads/downloadsView run against the real downloads.js (its `export default` made a
// plain function, each import a fresh copy, as a browser's would be under a fresh address); `import(` is the one swap,
// so the test decides when the file comes, or that it doesn't.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { makeDocument } = require('./downloads_dom.js');

const source = fs.readFileSync('app/static/app.js', 'utf8');
const MODULE = fs.readFileSync('app/static/downloads.js', 'utf8');
const between = (from, to, text = source) => {
  const at = text.indexOf(from);
  assert.ok(at >= 0, `has ${from}`);
  const end = text.indexOf(to, at);
  assert.ok(end > at, `has ${to} after ${from}`);
  return text.slice(at, end);
};
const LAZY_WORDS = /LAZY_WORDS = ("[^"]+")/.exec(source)[1], LAZY_STALE = /LAZY_STALE = ("[^"]+")/.exec(source)[1];
const flush = async () => { for (let i = 0; i < 10; i++) await new Promise(setImmediate); };
const text = (node) => node === null || node === undefined ? '' : typeof node === 'string' ? node
  : node.hidden ? '' : node.nodes.map(text).join('');

function clock(start = 1_700_000_000_000) {
  let now = start, nextId = 1;
  const timers = [];
  const add = (fn, ms, args) => { const id = nextId++; timers.push({ id, fn: () => fn(...args), due: now + (ms || 0) }); return id; };
  const remove = (id) => { const at = timers.findIndex((t) => t.id === id); if (at >= 0) timers.splice(at, 1); };
  return {
    now: () => now,
    Date: class extends Date { constructor(...a) { super(...(a.length ? a : [now])); } static now() { return now; } },
    setTimeout: (fn, ms = 0, ...args) => add(fn, ms, args), clearTimeout: remove,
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
const deferred = () => { let resolve, reject; const promise = new Promise((y, n) => { resolve = y; reject = n; });
  return { promise, resolve, reject }; };

// version: what Assets.version_urls makes of the address in the served app.js ("/static/downloads.js?v=…").
function downloadsPage({ version = null } = {}) {
  const dom = makeDocument(), c = clock();
  const ids = {
    '#torrent-list': dom.h('ul', { class: 'torrent-list' }), '#downloads-status': dom.h('p', { role: 'status' }),
    '#speed-down': dom.h('span'), '#speed-up': dom.h('span'), '#active-count': dom.h('span'),
    '#view-downloads .stats': dom.h('div'), '#add-panel': dom.h('details'), '#add-form': dom.h('form'),
  };
  dom.doc.body.append(ids['#torrent-list']);
  Object.defineProperty(ids['#torrent-list'], 'parentElement', { get() { return this.parent; } });
  dom.doc.hidden = false;
  dom.doc.addEventListener = () => {};
  const asks = [], imports = [], reports = [], retries = [], made = [], failedAt = [], warns = [];
  let reloads = 0;
  // h as app.js's: an on* function is a listener (the test DOM drops functions)
  const h = (tag, props, ...kids) => {
    const el = dom.h(tag, props, ...kids);
    for (const [k, v] of Object.entries(props ?? {})) if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2), v);
    return el;
  };
  const ctx = vm.createContext({
    state: { admin: false, username: 'ana' }, Date: c.Date, setTimeout: c.setTimeout, clearTimeout: c.clearTimeout,
    document: dom.doc, h, $: (sel, root) => ids[sel] ?? dom.$(sel, root), $$: dom.$$, AbortController, URLSearchParams,
    // fetch's way: an aborted read rejects with AbortError
    api: (path, { signal } = {}) => {
      const d = deferred(), ask = { path, signal, ...d };
      signal?.addEventListener('abort', () => d.reject(Object.assign(new Error('aborted'), { name: 'AbortError' })));
      asks.push(ask);
      return d.promise;
    },
    console: { warn: (...a) => warns.push(a) }, LAZY_STALE: JSON.parse(LAZY_STALE), reloadPage: () => { reloads++; },
    refreshStatus() {}, statusAt: 0, STATUS_SOON_MS: 10000, lazyAt: {}, LAZY_WORDS: JSON.parse(LAZY_WORDS),
    icon: (name) => dom.h('svg', { class: `icon-${name}` }), toast() {}, artSrc: (u) => u,
    openTitle() {}, openPlayer() {}, pressing() {}, spaceButton: () => null,
    // import(url): the test answers it (a fresh copy of the real module, or a failed fetch)
    made, importer: (url) => { const d = deferred(); imports.push({ url, ...d }); return d.promise; },
  });
  let app = `${between('function emptyState(', 'function skeletonCard(')}
    ${between('function fmtBytes(', 'function hueFor(')}
    ${between('function fmtClock(', 'function sheetFor(')}
    ${between('function plural(', '\n}\n')}\n}
    ${between('let downloadsActive = false', '// Writes only what changed')}
    ${between('// Writes only what changed', '// Day 30: the administrator')}
    this.start = startDownloadsPolling; this.stop = stopDownloadsPolling; this.load = loadDownloads;
    this.dismissed = removedDismissed;`;
  assert.equal(app.split('import(').length, 2, 'Downloads asks one file, in one place');
  app = app.replace('import(', 'importer(');
  if (version) app = app.replace('"/static/downloads.js"', `"/static/downloads.js?v=${version}"`);
  vm.runInContext(app, ctx);
  const realReport = ctx.report; // app.js's own card and Try again button, counted
  ctx.report = (el, title, words, retry) => { reports.push(words); retries.push(retry); return realReport(el, title, words, retry); };
  const body = MODULE.replace('export default function downloads(', 'function downloads(');
  assert.notEqual(body, MODULE);
  // A fresh copy of the module per import, counting how often its default (the form's listener) runs.
  const load = (tweak = '') => vm.runInContext(`(() => { ${body}\n ${tweak}\n return { default: (helpers) => { made.push(helpers); `
    + 'return downloads(helpers); } }; })()', ctx);
  const row = { hash: 'a'.repeat(40), name: 'Harbor Lights', title: 'Harbor Lights (1994)', progress: 0.5, size: 3e9,
    dlspeed: 102400, eta: 56, paused: false, added_by: 'you', files: 0, num_seeds: 0, num_leechs: 0, state: 'downloading' };
  return {
    c, ctx, asks, imports, reports, retries, made, ids, failedAt, warns, dom, reloads: () => reloads,
    answer: (removed = []) => asks.shift().resolve({ torrents: [row], removed, transfer: { dl_info_speed: 0, up_info_speed: 0 } }),
    notes: () => dom.$$('.downloads-removed', dom.doc.body).filter((b) => !b.hidden).map(text),
    arrive: (at = -1, tweak) => imports.at(at).resolve(load(tweak)),
    // a failed fetch; the fresh address is stamped when it fails
    fail: (at = -1) => { failedAt.push(c.now()); imports.at(at).reject(new TypeError('Failed to fetch dynamically imported module')); },
    card: () => ids['#torrent-list'].querySelector('.torrent-empty'),
    button: () => ids['#torrent-list'].querySelector('button'),
    buttons: () => dom.$$('button', ids['#torrent-list']),
    busy: () => ids['#torrent-list'].getAttribute('aria-busy'),
    rows: () => dom.$$('.torrent[data-hash]', ids['#torrent-list']),
    list: () => text(ids['#torrent-list']),
    submits: () => (ids['#add-form'].listeners.submit ?? []).length,
  };
}

test('Downloads asks its file beside the list (no added wait), and draws the rows with them', async () => {
  const p = downloadsPage();
  p.ctx.start();
  await flush();
  assert.deepEqual(p.asks.map((a) => a.path), ['/api/torrents']);
  assert.deepEqual(p.imports.map((i) => i.url), ['/static/downloads.js'], 'asked at once, not after the list answers');
  p.answer();
  await flush();
  assert.equal(p.rows().length, 0, 'the rows wait for the file (the skeleton stays)');
  p.arrive();
  await p.c.advance(0);
  assert.equal(p.rows().length, 1);
  assert.match(p.list(), /Harbor Lights \(1994\)/);
  assert.equal(p.ids['#downloads-status'].textContent, '1 downloading');
  assert.equal(p.submits(), 1, 'the magnet form answers Enter once the file is here');
  assert.equal(p.made[0].removedDismissed, p.ctx.dismissed, 'the dismissed notes are app.js\'s (accountStores clears them)');
});

test('a file that doesn\'t come says LAZY_WORDS; the next poll asks a fresh address and recovers, one form listener', async () => {
  const p = downloadsPage();
  p.ctx.start();
  p.answer();
  p.fail();
  await p.c.advance(0);
  assert.equal(p.rows().length, 0);
  assert.deepEqual(p.reports, [p.ctx.LAZY_WORDS], 'plain words, not the browser\'s "Failed to fetch dynamically…"');
  assert.match(p.list(), /Downloads are unavailable right now/);
  assert.equal(p.submits(), 0, 'no listener without the file');
  await p.c.advance(6000); // the failed poll's back-off (3 s doubled)
  assert.equal(p.imports.length, 2, 'the next poll asks again');
  assert.equal(p.imports[1].url, `/static/downloads.js?r=${p.failedAt[0]}`,
    'under a fresh address: a browser keeps a failed import\'s answer for its address');
  p.answer();
  p.arrive();
  await p.c.advance(0);
  assert.equal(p.rows().length, 1, 'recovered: the rows are drawn');
  assert.doesNotMatch(p.list(), /unavailable/);
  for (let i = 0; i < 3; i++) { await p.c.advance(3000); p.answer(); await p.c.advance(0); }
  assert.equal(p.imports.length, 2, 'a loaded file is kept: later polls never ask again');
  assert.equal(p.made.length, 1, 'its default ran once');
  assert.equal(p.submits(), 1, 'one submit listener, not one per poll or per try');
});

test('the served, versioned address keeps its version and adds the fresh part ("?v=…&r=…")', async () => {
  const p = downloadsPage({ version: '0ed6c53cd03b99050767' });
  p.ctx.start();
  p.answer();
  assert.equal(p.imports[0].url, '/static/downloads.js?v=0ed6c53cd03b99050767');
  p.fail();
  await p.c.advance(6000);
  assert.equal(p.imports[1].url, `/static/downloads.js?v=0ed6c53cd03b99050767&r=${p.failedAt[0]}`);
});

test('a failed file and a failed list: the list\'s words win for a server error, and the file is asked again', async () => {
  const p = downloadsPage();
  p.ctx.start();
  p.asks.shift().reject(Object.assign(new Error('qBittorrent is unavailable'), { status: 503 }));
  await p.c.advance(0);
  assert.deepEqual(p.reports, ['Try again in a few minutes.']);
  p.fail(); // late: nothing more is drawn for it
  await p.c.advance(0);
  assert.equal(p.reports.length, 1);
  await p.c.advance(6000);
  assert.equal(p.imports.length, 2);
  p.answer();
  p.arrive();
  await p.c.advance(0);
  assert.equal(p.rows().length, 1);
});

test('Day 21\'s removed notes leave with a failed list, without waiting on a file, and come back with the list', async () => {
  const p = downloadsPage();
  const note = { title: 'Kilnfire (1995)', removed_at: 1, message: 'It never found its details.' };
  p.ctx.start();
  p.answer([note]);
  p.arrive();
  await p.c.advance(0);
  assert.deepEqual(p.notes(), ['Kilnfire (1995): It never found its details.Find another copy']);
  p.ctx.start(); // drawn afresh (initial), and the list stops answering
  p.asks.shift().reject(Object.assign(new Error('down'), { status: 502 }));
  await p.c.advance(0);
  assert.deepEqual(p.notes(), [], 'no note over "Downloads are unavailable right now"');
  assert.deepEqual(p.reports, ['Try again in a few minutes.']);
  await p.c.advance(6000);
  p.answer([note]);
  await p.c.advance(0);
  assert.deepEqual(p.notes(), ['Kilnfire (1995): It never found its details.Find another copy'], 'the same note again');
  assert.equal(p.imports.length, 1);
});

test('leaving Downloads while its file is on the way draws nothing; coming back uses the file already asked', async () => {
  const p = downloadsPage();
  p.ctx.start();
  p.ctx.stop(); // another page: the list's ask is aborted
  p.arrive();
  await p.c.advance(0);
  assert.equal(p.rows().length, 0, 'nothing drawn for a page that was left');
  assert.equal(p.made.length, 1);
  p.ctx.start();
  await flush();
  assert.equal(p.imports.length, 1, 'no second ask: the file is kept');
  p.asks.length = 0; // the aborted ask's
  p.ctx.start();
  p.answer();
  await p.c.advance(0);
  assert.equal(p.rows().length, 1);
  assert.equal(p.submits(), 1);
});

// App code only: a fresh service-worker install still fetches it once, best effort (tests/test_d31_lazy_assets.py).
test('app code never imports downloads.js on a page start, Home or the player: only an open Downloads list does', async () => {
  const p = downloadsPage();
  await p.ctx.load(true); // not on Downloads: loadDownloads returns at once
  assert.equal(p.imports.length, 0);
  assert.equal(source.split('downloadsView()').length - 1, 2, 'one caller (and its definition)');
  assert.match(between('async function updateDownloads(', '\n}\n'), /downloadsView\(\)/, 'and it is the Downloads list');
  assert.equal(source.replace(/\/\/.*$/gm, '').split('downloads.js').length - 1, 1, 'one address, nothing preloads it');
  assert.ok(!fs.readFileSync('app/static/index.html', 'utf8').includes('downloads.js'), 'the page never names it');
  assert.ok(!/(function |\b)(addTorrent|buildTorrentRow|updateTorrentRow|confirmDelete)\b|function renderTorrents/.test(
    source.replace(/\/\/.*$/gm, '')),
    'the rows and the form are downloads.js\'s alone');
});

// #818 R1: the wait is bounded, superseded asks are dead, and the poll's own read never outlives a failed file.
test('a held file is given up after DOWNLOADS_WAIT_MS: Try again asks a fresh address now; the late file starts nothing', async () => {
  const p = downloadsPage({ version: 'abc' });
  p.ctx.start();
  p.answer();
  await p.c.advance(9999);
  assert.equal(p.busy(), 'true', 'the skeleton still waits');
  await p.c.advance(1);
  assert.equal(p.busy(), 'false', 'given up: not busy forever');
  assert.deepEqual(p.reports, [p.ctx.LAZY_WORDS]);
  assert.equal(p.button().tag, 'button', 'Try again is a real button (Enter and Space press it)');
  assert.equal(p.button().getAttribute('type'), 'button');
  p.button().focus();
  await p.c.advance(6000); // the next poll asks again and is held too: the same card stays, focus with it
  assert.equal(p.imports.length, 2);
  assert.equal(p.imports[1].url, '/static/downloads.js?v=abc&r=1700000010000', 'fresh, and still this version');
  p.answer();
  await p.c.advance(10000);
  assert.equal(p.reports.length, 1, 'not drawn again');
  assert.equal(p.dom.doc.activeElement, p.button(), 'a focused Try again keeps its focus');
  p.button().dispatch('click'); // Try again: now, not after the back-off
  await flush();
  assert.equal(p.imports.length, 3);
  assert.equal(p.imports[2].url, '/static/downloads.js?v=abc&r=1700000026000', 'the given-up second ask\'s fresh address');
  assert.equal(p.asks.length, 1, 'one read at a time');
  p.arrive(0); // the first, given-up ask arrives late
  p.arrive(1); // and the second
  await flush();
  assert.equal(p.made.length, 0, 'a late file starts nothing: no listener, no draw');
  assert.equal(p.rows().length, 0);
  p.answer();
  p.arrive(2);
  await p.c.advance(0);
  assert.equal(p.rows().length, 1, 'the current ask draws');
  p.fail(0); // a late failure of an old ask changes nothing either
  await p.c.advance(0);
  assert.equal(p.made.length, 1);
  assert.equal(p.submits(), 1, 'one form listener');
  assert.equal(p.reports.length, 1);
});

test('a file that fails or is given up first ends the poll\'s own read; one read at a time after it', async () => {
  const p = downloadsPage();
  p.ctx.start();
  const read = p.asks[0];
  p.fail();
  await p.c.advance(0);
  assert.equal(read.signal.aborted, true, 'the list read is aborted, not left running');
  assert.deepEqual(p.reports, [p.ctx.LAZY_WORDS], 'and the card is the file\'s, not swallowed as the abort');
  assert.equal(p.busy(), 'false');
  p.asks.length = 0;
  await p.c.advance(6000); // back-off, then one poll: one read, one ask
  assert.equal(p.asks.length, 1);
  assert.equal(p.imports.length, 2);
  const held = p.asks[0];
  await p.c.advance(10000); // the file is given up: its read goes too
  assert.equal(held.signal.aborted, true);
  assert.equal(p.reports.length, 1, 'the same words: the card stays');
  p.ctx.stop(); // leaving after it: nothing more, no timer left asking
  await p.c.advance(60000);
  assert.equal(p.imports.length, 2);
});

test('a file that won\'t start with this app.js, or won\'t draw, says LAZY_STALE and Try again reloads', async () => {
  const p = downloadsPage();
  p.ctx.start();
  p.answer();
  p.arrive(-1, 'const real = downloads; downloads = () => { throw new TypeError("helpers.nope is not a function"); };');
  await p.c.advance(0);
  assert.deepEqual(p.reports, [p.ctx.LAZY_STALE]);
  assert.equal(p.busy(), 'false');
  assert.equal(p.buttons().length, 1, 'one button: its Try again is the reload');
  p.button().dispatch('click');
  assert.equal(p.reloads(), 1, 'Try again reloads the page (a new app.js and its file)');
  await p.c.advance(6000);
  p.answer();
  await p.c.advance(0);
  assert.equal(p.imports.length, 1, 'the same broken file is not started again');
  assert.equal(p.submits(), 0);

  const q = downloadsPage();
  q.ctx.start();
  q.answer();
  q.arrive(-1, 'const real = renderTorrents; renderTorrents = () => { throw new TypeError("x is undefined"); };');
  await q.c.advance(0);
  assert.deepEqual(q.reports, [q.ctx.LAZY_STALE], 'a draw that throws is the same: reload');
  assert.equal(q.rows().length, 0);
  assert.equal(q.warns.length, 1, 'and it is logged');
  q.button().dispatch('click');
  assert.equal(q.reloads(), 1);
});

// #818 R2: a missing file (a rolled-back or moved release) is one press from a reload, however often it fails.
test('a missing file offers Reload beside Try again, still after two failures; both real buttons, focus kept', async () => {
  const p = downloadsPage({ version: 'abc' });
  p.ctx.start();
  p.answer();
  p.fail();
  await p.c.advance(0);
  const names = () => p.buttons().map(text);
  assert.deepEqual(names(), ['Try again', 'Reload']);
  for (const b of p.buttons()) assert.equal(b.getAttribute('type'), 'button', 'real buttons: Enter and Space press them');
  p.asks.length = 0;
  p.buttons()[0].dispatch('click'); // Try again: a fresh, versioned address, now
  await flush();
  assert.equal(p.imports.length, 2);
  assert.equal(p.imports[1].url, `/static/downloads.js?v=abc&r=${p.failedAt[0]}`);
  assert.equal(p.asks.length, 1, 'one read at a time');
  const read = p.asks[0];
  p.fail(); // the second failure
  await p.c.advance(0);
  assert.equal(read.signal.aborted, true, 'its read ends with it');
  assert.deepEqual(names(), ['Try again', 'Reload'], 'after two failures Reload is still there');
  assert.equal(p.reports.length, 2, 'drawn again after the pressed Try again (its skeleton went first)');
  const reload = p.buttons()[1];
  reload.focus();
  p.asks.length = 0;
  for (let i = 0; i < 120 && p.imports.length < 3; i++) await p.c.advance(1000); // the next poll, after the back-off
  assert.equal(p.imports.length, 3);
  assert.equal(p.imports[2].url, `/static/downloads.js?v=abc&r=${p.failedAt[1]}`, 'fresh again, still this version');
  assert.equal(p.asks.length, 1);
  p.fail(); // and a third
  await p.c.advance(0);
  assert.equal(p.reports.length, 2, 'the poll\'s failure is the same card: not drawn again');
  assert.equal(p.buttons()[1], reload);
  assert.equal(p.dom.doc.activeElement, reload, 'a focused Reload keeps its focus through the poll');
  reload.dispatch('click');
  assert.equal(p.reloads(), 1, 'Reload reloads the page (a new app.js and its file)');
  assert.equal(p.made.length, 0);
  assert.equal(p.submits(), 0);
});
