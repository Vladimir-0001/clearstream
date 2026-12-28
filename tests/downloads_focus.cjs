// Downloads polling keeps keyboard and VoiceOver focus (round-2 audit: renderTorrents re-inserted every row
// with replaceChildren, and rebuilt .torrent-meta, every 3 s). Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { makeDocument } = require('./downloads_dom.js');
const source = fs.readFileSync('app/static/app.js', 'utf8');
// Day 47 (docs/FRONTEND-PERFORMANCE.md "Day 47: lazy Downloads"): Downloads' rows, removal notes and magnet form are
// downloads.js's (beside the app.js it is given; the code before that change has them in app.js itself).
const DL_PATH = 'app/static/app.js'.replace(/app\.js$/, 'downloads.js');
const DL = fs.existsSync(DL_PATH) ? fs.readFileSync(DL_PATH, 'utf8') : fs.readFileSync('app/static/app.js', 'utf8');
const dlBetween = (from, to) => {
  const at = DL.indexOf(from), end = DL.indexOf(to, at);
  if (at < 0 || end <= at) throw new Error(`downloads.js has ${from} … ${to}`);
  return DL.slice(at, end);
};
const between = (from, to) => source.slice(source.indexOf(from), source.indexOf(to, source.indexOf(from)));

function setup(admin = false) {
  const dom = makeDocument();
  const context = vm.createContext({ state: { admin }, Date, document: dom.doc, h: dom.h, $: dom.$, $$: dom.$$ });
  context.icon = name => dom.h('svg', { class: `icon-${name}` });
  vm.runInContext(between('function fmtBytes(', 'function hueFor('), context);
  vm.runInContext(dlBetween('const STATE_LABEL = {', '// Day 21 (PT-71'), context);
  vm.runInContext(dlBetween('// Rows are keyed by hash and updated in place', 'function playDownload(')
    + between('// Writes only what changed', '// Day 30: the administrator'), context);
  const list = dom.h('ul', { class: 'torrent-list' });
  dom.doc.body.append(list);
  return { context, dom, list };
}
const torrent = (hash, extra) => ({
  hash: hash.repeat(40), name: `Film ${hash}`, title: `Film ${hash}`, state: 'downloading', progress: 0.4, size: 3e9,
  dlspeed: 2e6, eta: 600, ratio: 0, num_seeds: 3, num_leechs: 1, paused: false, added_by: 'you', can_manage: true,
  media_id: null, files: 0, ...extra,
});

test('focus on a row survives a poll, and an unchanged poll writes nothing', () => {
  const { context, dom, list } = setup();
  const first = [torrent('a'), torrent('b'), torrent('c')];
  context.renderTorrents(list, first);
  const pause = dom.$('[data-act=toggle]', list.children[1]);
  pause.focus();
  dom.doc.writes = 0;
  context.renderTorrents(list, first.map(t => ({ ...t })));
  assert.equal(dom.doc.activeElement, pause, 'document.activeElement survives the poll');
  assert.equal(dom.doc.writes, 0, 'nothing changed, so nothing was written');
  // Progress moves and a new download arrives at the top: the focused row is updated in place, not moved.
  context.renderTorrents(list, [torrent('d'), ...first.map(t => ({ ...t, progress: 0.5 }))]);
  assert.equal(dom.doc.activeElement, pause);
  assert.deepEqual(list.children.map(r => r.dataset.hash[0]), ['d', 'a', 'b', 'c']);
  // Day 20 (U20-7, BRAND.md "Day 20: feels bought, not built"): a member reads how far; bytes are the admin's. Day 30:
  // "50% saved" (DOWNLOADS.md "Day 30: Downloads in family words").
  assert.match(dom.$('.torrent-size', list.children[2]).textContent, /^50% saved$/);
});

test('active and finished downloads get their own headings, and a row that finishes moves once', () => {
  const { context, dom, list } = setup(true);
  context.renderTorrents(list, [torrent('a'), torrent('b', { progress: 1, state: 'stalledUP', media_id: 4, files: 1 })]);
  const order = () => list.children.map(el => el.dataset.section ?? el.dataset.hash[0]);
  assert.deepEqual(order(), ['active', 'a', 'finished', 'b']);
  assert.equal(dom.$('.torrent-section-count', list.children[0]).textContent, '1');
  const play = dom.$('[data-act=play]', list.children[3]);
  play.focus();
  context.renderTorrents(list, [torrent('a', { progress: 1, state: 'stalledUP', media_id: 5, files: 1 }),
    torrent('b', { progress: 1, state: 'stalledUP', media_id: 4, files: 1 })]);
  assert.deepEqual(order(), ['a', 'b'], 'all finished: no headings');
  assert.equal(dom.doc.activeElement, play, 'the row that did not move keeps focus');
});

test('on a phone the actions sit on their own row; an empty action row is hidden', () => {
  const { context, dom, list } = setup();
  context.renderTorrents(list, [torrent('a', { can_manage: false, added_by: null })]);
  assert.equal(dom.$('.torrent-actions', list.children[0]).hidden, true);
});
