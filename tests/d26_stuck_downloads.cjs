'use strict';
// Day 26 feature (docs/DOWNLOADS.md "Day 26: a download nobody is sharing"). Run:
//   LANG=en_US.UTF-8 TZ=UTC node --test tests/d26_stuck_downloads.cjs
// The Downloads row and the title page say the server's truth about a download that has stopped coming:
// - a part-downloaded copy nobody shares: "Not available" (the server's label), its panel's "No one is sharing this copy
//   right now." with Try another version; the title page says the same words, never "Waiting for sources";
// - a ready-ahead opening Clearstream paused itself: "Ready to play" (the title page's words), never "Paused".
// D26_APP: another app.js to run these against (the code before this change, to see them fail there).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { makeDocument } = require('./downloads_dom.js');

const source = fs.readFileSync(process.env.D26_APP || 'app/static/app.js', 'utf8');
// Day 47 (docs/FRONTEND-PERFORMANCE.md "Day 47: lazy Downloads"): Downloads' rows, removal notes and magnet form are
// downloads.js's (beside the app.js it is given; the code before that change has them in app.js itself).
const DL_PATH = (process.env.D26_APP || 'app/static/app.js').replace(/app\.js$/, 'downloads.js');
const DL = fs.existsSync(DL_PATH) ? fs.readFileSync(DL_PATH, 'utf8') : fs.readFileSync((process.env.D26_APP || 'app/static/app.js'), 'utf8');
const dlBetween = (from, to) => {
  const at = DL.indexOf(from), end = DL.indexOf(to, at);
  if (at < 0 || end <= at) throw new Error(`downloads.js has ${from} … ${to}`);
  return DL.slice(at, end);
};
const between = (from, to) => {
  const at = source.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  const end = source.indexOf(to, at);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return source.slice(at, end);
};
const text = (node) => node === null || node === undefined ? '' : typeof node === 'string' ? node
  : node.hidden ? '' : node.nodes.map(text).join('');

function page({ admin = false } = {}) {
  const dom = makeDocument();
  const ctx = vm.createContext({ state: { admin, username: 'ana' }, Date, document: dom.doc, h: dom.h, $: dom.$, $$: dom.$$,
    icon: (name) => dom.h('svg', { class: `icon-${name}` }) });
  vm.runInContext(between('function fmtBytes(', 'function hueFor('), ctx);
  vm.runInContext(between('function fmtClock(', 'function sheetFor('), ctx);
  vm.runInContext(dlBetween('const STATE_LABEL = {', '// Day 21 (PT-71'), ctx);
  vm.runInContext(dlBetween('// Rows are keyed by hash and updated in place', 'function playDownload(')
    + between('// Writes only what changed', '// Day 30: the administrator'), ctx);
  vm.runInContext(`${between('function downloadingWords(', '// Get & play can\'t start anything')};
    this.downloadHint = downloadHint; this.watchableWords = watchableWords;`, ctx);
  const row = (t) => {
    const el = ctx.buildTorrentRow('a'.repeat(40));
    ctx.updateTorrentRow(el, { hash: 'a'.repeat(40), name: 'Nosferatu (1922)', title: 'Nosferatu (1922)', progress: 0.7326,
      size: 4.8e9, dlspeed: 0, eta: null, paused: false, added_by: 'you', can_manage: true, files: 0, media_id: null,
      num_seeds: 0, num_leechs: 0, label: null, stuck: false, ...t });
    return { el, chip: text(dom.$('.status-chip', el)), meta: dom.$('.torrent-meta', el).children.map(text).join(' '),
      panel: dom.$('.torrent-stuck', el), another: dom.$('[data-act=another]', el), speed: text(dom.$('.torrent-speed', el)) };
  };
  return { ctx, row };
}

test('a part-downloaded copy nobody shares says so in plain words, with the next step', () => {
  const { row } = page();
  // /api/torrents for the member's own 73% download, stuck (torrents.py is_stuck): stalledDL, label from the server.
  const r = row({ state: 'stalledDL', stuck: true, label: 'Not available' });
  assert.equal(r.chip, 'Not available');
  assert.match(r.meta, /73%/, 'how far it got stays');
  assert.equal(r.speed, '', 'no "Waiting for sources" or a time left beside it');
  assert.equal(r.panel.hidden, false);
  // Day 30 (DOWNLOADS.md "Day 30: Downloads in family words"): one plain sentence and one thing to do.
  assert.equal(text(r.panel), 'Waiting for a source.Find another copy');
  assert.equal(r.another.href, '#/search?q=Nosferatu', 'Find another copy: the search, then Get & play, on the press');
  // Not stuck (moving again, or not yet past the server's wait): the panel goes and the chip is qBittorrent's.
  const waiting = row({ state: 'stalledDL' });
  assert.equal(waiting.chip, 'Waiting for sources');
  assert.equal(waiting.panel.hidden, true);
});

test('a ready-ahead opening reads "Ready to play", never "Paused" (nobody pressed pause)', () => {
  const { row } = page();
  const r = row({ state: 'stoppedDL', paused: true, label: 'Ready to play' }); // production's row on 2026-11-27
  assert.equal(r.chip, 'Ready to play', 'before: "Paused"');
  assert.equal(r.panel.hidden, true);
  // A download the member paused themselves has no label: still "Paused".
  assert.equal(row({ state: 'stoppedDL', paused: true }).chip, 'Paused');
});

test('the title page says the same truth under Play, only when the server says stuck', () => {
  const { ctx } = page();
  const dl = (extra) => ({ phase: 'stalled', label: 'Waiting for sources', progress: 0.7326, dlspeed: 0,
    wait: { stage: 'stalled', connected: false, stuck: false }, ...extra });
  const stuck = dl({ wait: { stage: 'stalled', connected: false, stuck: true } });
  assert.equal(ctx.downloadHint(stuck), 'No one is sharing this copy right now · 73%. Play starts as soon as its opening is in.',
    'before: "Waiting for sources · 73%. …"');
  const stream = { ready: true, duration: 6000, fraction: 0.7, smooth: false };
  assert.equal(ctx.watchableWords({ ...stuck, stream }), 'No one is sharing this copy right now · 73%. You can watch up to 1:10:00.');
  assert.equal(ctx.downloadHint(dl()), 'Waiting for sources · 73%. Play starts as soon as its opening is in.');
  // Someone else's download (member_wait leaves `stuck` out) and a moving one keep their words.
  assert.equal(ctx.downloadHint(dl({ wait: { stage: 'stalled', connected: false } })), 'Waiting for sources · 73%. Play starts as soon as its opening is in.');
  assert.match(ctx.downloadHint(dl({ dlspeed: 4e5, wait: { stage: 'downloading', connected: true, stuck: true } })), /^Downloading · 73%/);
});

test('Find another copy carries the exact episode to the chooser, without asking to play', () => {
  const { ctx, row } = page();
  const retry = { kind: 'series', id: 'tt0000001', title: 'Sandbox Show', season: 5, episode: 10 };
  const calls = [];
  ctx.openTitle = (...args) => calls.push(args);
  const r = row({ title: 'Sandbox Show · S5 E10', stuck: true, retry });
  assert.equal(r.another.onclick(), false, 'no navigation back to title search');
  assert.deepEqual(calls, [[retry, r.another, false, retry]]);
});
