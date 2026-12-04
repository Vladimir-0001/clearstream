'use strict';
// Day 29 P0: the header's Downloads badge on every page (docs/DOWNLOADS.md "Day 29: the badge on every page"). Run:
//   LANG=en_US.UTF-8 TZ=UTC node --test tests/d29_downloads_badge.cjs
// The owner: "download counters on the downloads page button thing only populate when that page is active and then
// persists after page is left and only updates when the page is reopened". The badge was written by the Downloads
// list's 3 s poll alone. The status every page already asks (refreshStatus) now carries `downloading`, the viewer's own
// count: the badge shows it from the first load, goes down when downloads finish, and is asked again 30 s apart (not
// 2 min) only while something is under way, never while the tab is hidden.
// D29B_APP: another app.js to run these against (the code before this change, to see them fail there).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync(process.env.D29B_APP || 'app/static/app.js', 'utf8');
const between = (from, to) => {
  const at = source.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  const end = source.indexOf(to, at);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return source.slice(at, end);
};
const flush = async () => { for (let i = 0; i < 10; i++) await new Promise(setImmediate); };
const OK = { qbittorrent: 'ok', sources: { failing: [], checked: 2 }, index: { items: 18 } };

function page(answer) {
  const timers = [];
  let asks = 0;
  const classy = () => ({ classList: { toggle() {}, remove() {} }, textContent: '', setAttribute() {}, hidden: true, title: '' });
  const els = { '#server-dot': classy(), '#server-label': classy(), '#health-badge': classy(), '#active-count': classy(),
    '#account-menu': { addEventListener() {} } };
  const document = { hidden: false, body: { dataset: { auth: 'in' } } };
  const ctx = vm.createContext({
    Date, document, $: (sel) => els[sel], api: async () => { asks++; return answer(); },
    setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
    clearTimeout: (id) => { if (timers[id - 1]) timers[id - 1].fn = null; },
  });
  const writer = source.includes('const showActive =') ? between('const showActive =', '\n// Day 21 (PT-71') : '';
  vm.runInContext(`${between('function serviceIssues(', '// ---------- watchlist')}${writer}
    this.refreshStatus = refreshStatus;`, ctx);
  const due = () => timers.filter((t) => t.fn).at(-1);
  return { ctx, document, badge: els['#active-count'], due, asks: () => asks };
}

test('the badge shows the count from the first page, before Downloads was ever opened', async () => {
  const p = page(() => ({ ...OK, downloading: 2 }));
  await p.ctx.refreshStatus(); // what enterApp asks on every page
  assert.equal(p.badge.hidden, false, 'before: the badge stayed empty until the Downloads page was opened');
  assert.equal(String(p.badge.textContent), '2');
});

test('after leaving Downloads the badge goes down as downloads finish, without reopening the page', async () => {
  let answer = { ...OK, downloading: 1 };
  const p = page(() => answer);
  Object.assign(p.badge, { hidden: false, textContent: '1' }); // what the Downloads page last drew before it was left
  await p.ctx.refreshStatus();
  assert.equal(p.due().ms, 30000, 'something under way: asked again in 30 s, not 2 min');
  answer = { ...OK, downloading: 0 }; // it finished on another page (or another device)
  p.due().fn();
  await flush();
  assert.equal(p.badge.hidden, true, 'before: the badge kept the last number Downloads drew');
  assert.equal(p.due().ms, 120000, 'nothing under way: every 2 minutes, as before');
  answer = { ...OK, downloading: 3 }; // started elsewhere: the next status says so
  await p.ctx.refreshStatus();
  assert.equal(p.badge.hidden, false);
  assert.equal(String(p.badge.textContent), '3');
});

test('guard: no count in the answer (qBittorrent didn\'t say in time) keeps the count shown', async () => {
  const p = page(() => ({ ...OK, downloading: null }));
  Object.assign(p.badge, { hidden: false, textContent: '2' });
  await p.ctx.refreshStatus();
  assert.equal(p.badge.hidden, false);
  assert.equal(String(p.badge.textContent), '2');
});

test('guard: a hidden tab asks nothing, however many downloads are under way', async () => {
  const p = page(() => ({ ...OK, downloading: 4 }));
  await p.ctx.refreshStatus();
  assert.equal(p.asks(), 1);
  p.document.hidden = true;
  for (let i = 0; i < 3; i++) p.due().fn();
  await flush();
  assert.equal(p.asks(), 1, 'hidden: no status asks');
  assert.equal(p.due().ms, 120000, 'it only looks again every 2 minutes whether the tab is back');
});

test('a page change asks the status again once it is 30 s old (a Get & play started, then closed)', () => {
  const at = source.indexOf('window.addEventListener("hashchange"');
  assert.ok(at >= 0);
  const line = source.slice(at, source.indexOf('\n', at));
  let now = 1e6, routes = 0, onHash = null;
  const asked = [];
  const ctx = vm.createContext({
    Date: { now: () => now }, state: { csrf: 't' }, statusAt: 0, route: () => routes++,
    refreshStatus: (...args) => asked.push(args),
    window: { addEventListener: (name, fn) => { if (name === 'hashchange') onHash = fn; } },
  });
  vm.runInContext(line, ctx);
  ctx.statusAt = now - 5000; // asked 5 s ago (the press's page)
  onHash();
  assert.equal(routes, 1, 'the page still changes');
  assert.deepEqual(asked, [], 'asked a moment ago: nothing more');
  now += 40000; // the player closes 40 s later
  onHash();
  assert.equal(routes, 2);
  assert.deepEqual(asked, [[]], 'before: the badge waited for the 2-minute status (or Downloads) to see the new download');
  ctx.state.csrf = null; // signed out: no status asks from the sign-in page
  now += 60000;
  onHash();
  assert.equal(asked.length, 1);
});

test('one writer for the badge: the status and the Downloads list both go through showActive', () => {
  assert.equal(source.split('$("#active-count")').length - 1, 1, 'the badge element is looked up in one place');
  assert.match(between('async function updateDownloads(', '// Day 21 (PT-71'), /showActive\(active\)/);
});
