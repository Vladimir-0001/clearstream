'use strict';
// Day 22 polish (docs/BRAND.md "Day 22: polish"; user team U22-5..8). Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d22_polish.cjs
// N  The service notice says what the download client's status is, not "offline" for every one.
// D  Downloads: one state per row at 0 B/s, a queued download waits its turn, a removed magnet's line above the list.
// C  The CSS the phone screenshots needed: Devices rows wrap, "Added by you" stays whole, a Library show's tile name.
// D22P_APP / D22P_CSS: another app.js / styles.css to run these against (the code before this change).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(process.env.D22P_APP || 'app/static/app.js', 'utf8');
const css = fs.readFileSync(process.env.D22P_CSS || 'app/static/styles.css', 'utf8');
// Day 47 (docs/FRONTEND-PERFORMANCE.md "Day 47: lazy Downloads"): Downloads' rows, removal notes and magnet form are
// downloads.js's (beside the app.js it is given; the code before that change has them in app.js itself).
const DL_PATH = (process.env.D22P_APP || 'app/static/app.js').replace(/app\.js$/, 'downloads.js');
const DL = fs.existsSync(DL_PATH) ? fs.readFileSync(DL_PATH, 'utf8') : fs.readFileSync((process.env.D22P_APP || 'app/static/app.js'), 'utf8');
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
  return source.slice(at, source.indexOf(to, at));
};
const { makeDocument } = require('./downloads_dom.js');
const text = (node) => node === null || node === undefined ? '' : typeof node === 'string' ? node
  : node.hidden ? '' : node.nodes.map(text).join('');

test('N. the service notice says each download-client status as what it is', () => {
  const ctx = vm.createContext({});
  vm.runInContext(`${between('function serviceIssues(', 'let statusTimer')}; this.serviceIssues = serviceIssues;`, ctx);
  const say = (qbittorrent) => [...ctx.serviceIssues({ qbittorrent, sources: { failing: [], checked: 2 } })];
  assert.deepEqual(say('ok'), []);
  // Before: "Downloads are offline" for every one of these.
  assert.deepEqual(say('qBittorrent is slow to answer'), ['Downloads are slow to answer']);
  assert.deepEqual(say('qBittorrent unreachable: ConnectError'), ['Downloads are offline']);
  assert.deepEqual(say('qBittorrent is not responding; trying again shortly'), ['Downloads aren’t answering']);
  assert.deepEqual(say('qBittorrent request timed out: /api/v2/app/version'), ['Downloads aren’t answering']);
  assert.deepEqual(say('qBittorrent rejected the configured credentials'), ['Downloads aren’t working']);
});

function rows() {
  const dom = makeDocument();
  const context = vm.createContext({ state: { admin: false, username: 'ana' }, Date, document: dom.doc, h: dom.h, $: dom.$, $$: dom.$$ });
  context.icon = (name) => dom.h('svg', { class: `icon-${name}` });
  vm.runInContext(between('function fmtBytes(', 'function hueFor('), context);
  vm.runInContext(dlBetween('const STATE_LABEL = {', '// Day 21 (PT-71'), context);
  vm.runInContext(dlBetween('// Rows are keyed by hash and updated in place', 'function playDownload(')
    + between('// Writes only what changed', '// Day 30: the administrator'), context);
  return (t) => {
    const el = context.buildTorrentRow('a'.repeat(40));
    context.updateTorrentRow(el, { hash: 'a'.repeat(40), name: 'Alien 1979', title: 'Alien (1979)', progress: 0.4, size: 3e9,
      dlspeed: 0, eta: 8640000, paused: false, added_by: 'you', files: 0, num_seeds: 0, num_leechs: 0, ...t });
    return { chip: text(dom.$('.status-chip', el)), meta: text(dom.$('.torrent-meta', el)) };
  };
}

test('D. U22-6: at 0 B/s the row says one thing, "Waiting for sources", never "Downloading" beside it', () => {
  const row = rows();
  const idle = row({ state: 'downloading' });
  assert.equal(idle.chip, 'Waiting for sources', 'before: "Downloading" beside "Waiting for sources"');
  assert.equal(idle.meta.match(/Waiting for sources/g).length, 1, idle.meta);
  assert.equal(row({ state: 'stalledDL' }).meta.match(/Waiting for sources/g).length, 1);
  // A magnet still finding its details says that, once (U22-6: "Getting file details · Waiting for sources").
  const meta = row({ state: 'metaDL', progress: 0, size: 0 });
  assert.equal(meta.chip, 'Getting file details');
  assert.doesNotMatch(meta.meta, /Waiting for sources/);
  // Arriving: Downloading, its speed and time left, as before.
  const moving = row({ state: 'downloading', dlspeed: 2e6, eta: 300 });
  assert.equal(moving.chip, 'Downloading');
  assert.match(moving.meta, /about 5m left/);
  // Day 21 Remaining: a queued download waits its turn.
  assert.equal(row({ state: 'queuedDL' }).chip, 'Waiting its turn');
  assert.equal(row({ state: 'pausedDL', paused: true }).chip, 'Paused');
});

test('D. U22-6: a removed magnet\'s line goes above the list, not under Finished', () => {
  const placed = [];
  const node = () => ({ setAttribute() {}, getAttribute: () => null, replaceChildren() {} });
  const list = { parentElement: { insertBefore: (n, ref) => placed.push(ref) } };
  const ctx = vm.createContext({ h: node, icon: node });
  vm.runInContext(`${between('const removedDismissed = new Set();', '\n')}
    ${dlBetween('// Day 21 (PT-71', '// Rows are keyed by hash')}; this.showRemoved = showRemoved;`, ctx);
  ctx.showRemoved(list, []);
  assert.deepEqual(placed, [list], 'before: inserted after the list (list.nextSibling)');
});

// The Devices card's rules are settings.js's since the lean pass (day 31), written compactly there.
const settings = fs.readFileSync('app/static/settings.js', 'utf8');
const rule = (selector) => {
  let at = css.indexOf(`${selector} {`), from = css;
  if (at < 0) [at, from] = [settings.indexOf(`${selector.replace(/ > /g, '>')}{`), settings];
  assert.ok(at >= 0, `styles.css or settings.js has ${selector}`);
  return from.slice(at, from.indexOf('}', at));
};

test('C. U22-5/6/8: Devices rows wrap under the name, "Added by you" stays whole, a show tile drops its name', () => {
  assert.match(rule('.device-row'), /flex-wrap:\s*wrap/, 'before: the buttons ran off a phone\'s card');
  assert.match(rule('.device-row > div'), /flex:\s*1 1 160px/, 'the name keeps room for "Static app on iPhone"');
  assert.doesNotMatch(rule('.device-row strong'), /overflow-wrap:\s*anywhere/, 'before: "Clearstr/eam app"');
  assert.match(rule('.added-by'), /white-space:\s*nowrap/);
  // Day 32 (user team P2-5): the rule is gone because the span is: no card's missing poster prints the title a second time.
  assert.doesNotMatch(css, /\.poster-fallback span/, 'the fallback has no title text to hide');
});

test('D. U22-6: the page\'s line says how many are waiting, not "2 downloading" over two rows at 0 B/s', async () => {
  const d = makeDocument();
  const el = {};
  for (const sel of ['#torrent-list', '#downloads-status', '#speed-down', '#speed-up', '#active-count', '#view-downloads .stats', '#add-panel']) el[sel] = d.h('div', {});
  const torrents = [{ progress: 0.2, paused: false, dlspeed: 0 }, { progress: 0.4, paused: false, dlspeed: 0 },
    { progress: 0.3, paused: false, dlspeed: 2e6 }, { progress: 0.1, paused: true, dlspeed: 0 }, { progress: 1, paused: false }];
  const ctx = vm.createContext({
    state: { admin: false }, h: d.h, $: (sel) => el[sel], emptyState: () => {}, renderTorrents: () => {}, showRemoved: () => {},
    fmtSpeed: (n) => `${n} B/s`, downloadsActive: true, DOWNLOADS_BUSY_MS: 3000, DOWNLOADS_IDLE_MS: 15000,
    api: () => Promise.resolve({ torrents, transfer: { dl_info_speed: 2e6, up_info_speed: 0 } }),
  });
  vm.runInContext(`let downloadsRequest = null, downloadsDelay = 0;\n${between('async function updateDownloads(', '\n// Day 21 (PT-71')}
    ${DL_VIEW}
    globalThis.run = (request) => { downloadsRequest = request; return updateDownloads(false, request); };`, ctx);
  await ctx.run({ controller: new AbortController() });
  assert.equal(el['#downloads-status'].textContent, '1 downloading · 2 waiting · 1 paused', 'before: "3 downloading · 1 paused"');
});
