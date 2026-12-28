// Downloads: pause, resume and remove show only on rows the viewer may change (the server refuses the rest), and
// only the administrator is offered deleting a finished download's files. Audit 2026-11-17: any member could
// pause or delete anyone's download, files included.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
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
function element() {
  const el = { dataset: {}, hidden: false, style: {}, attrs: {}, textContent: '', className: '', checked: false,
    setAttribute(name, value) { el.attrs[name] = value; }, getAttribute(name) { return el.attrs[name]; },
    replaceChildren() {}, addEventListener() {},
    showModal() {}, closest: () => el.label };
  el.firstElementChild = { style: {} };
  return el;
}

function setup(admin) {
  const nodes = new Map();
  const $ = (selector, root) => {
    const key = `${root ? root.dataset.hash : ''}|${selector}`;
    if (!nodes.has(key)) nodes.set(key, element());
    return nodes.get(key);
  };
  const files = $('#confirm-files');
  files.label = element();
  const ctx = vm.createContext({ state: { admin }, $, h: () => element(), icon: () => element(), fmtBytes: String,
    fmtSpeed: String, fmtEta: String, timeLeft: () => '', STATE_LABEL: {}, pressing() {}, openPlayer() {}, api() {}, toast() {}, loadDownloads() {} });
  vm.runInContext(source.slice(source.indexOf('function setText('), source.indexOf('// Day 30: the administrator')), ctx);
  vm.runInContext(dlBetween('function updateTorrentRow(', 'async function togglePause('), ctx);
  vm.runInContext(dlBetween('function confirmDelete(', 'async function addTorrent('), ctx);
  return { ctx, $, files };
}

const torrent = (over) => ({ hash: 'a'.repeat(40), name: 'Film', state: 'downloading', progress: 0.5, size: 1, paused: false,
  dlspeed: 0, eta: 1, num_seeds: 0, num_leechs: 0, ratio: 0, added_by: 'someone', can_manage: false, ...over });

test("someone else's download shows no pause or remove controls", () => {
  const { ctx, $ } = setup(false);
  const row = element(); row.dataset.hash = 'a'.repeat(40);
  ctx.updateTorrentRow(row, torrent({ can_manage: false }));
  assert.equal($('[data-act=toggle]', row).hidden, true);
  assert.equal($('[data-act=delete]', row).hidden, true);
  ctx.updateTorrentRow(row, torrent({ can_manage: true }));
  assert.equal($('[data-act=toggle]', row).hidden, false);
  assert.equal($('[data-act=delete]', row).hidden, false);
});

test("only the administrator is offered deleting a finished download's files", () => {
  for (const [admin, progress, offered] of [[false, 1, false], [false, 0.5, true], [true, 1, true]]) {
    const { ctx, files } = setup(admin);
    const row = element(); row.dataset.hash = 'a'.repeat(40);
    ctx.updateTorrentRow(row, torrent({ can_manage: true, progress }));
    ctx.confirmDelete(row);
    assert.equal(files.label.hidden, !offered, `admin=${admin} progress=${progress}`);
  }
});
