'use strict';
// Lean, day 31 (docs/FRONTEND-PERFORMANCE.md "Day 31: lean"): the administrator's Accounts page and its rules moved from
// app.js and styles.css to app/static/accounts.js, imported when the page opens. The page as before, in headless Chrome:
// its cards drawn and styled, the activity log and Load more, Add account's form, a member never loading the file.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d31_lean_accounts.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const ADMIN = { authenticated: true, setup_required: false, username: 'sbx-admin', csrf_token: 'x', admin: true };
const account = (username, role) => ({ username, role, disabled: false, last_seen_at: 0, sessions: 1, in_progress: 2, finished: 3,
  watched_seconds: 5400, watchlist: 4, downloads: { count: 1, size: 2e9 } });
const event = (n) => ({ action: 'add-download', username: 'sbx-ana', title: `Film ${n}`, target: '', created_at: 1764720000 - n });

test('the app no longer carries the Accounts page; accounts.js does', () => {
  const app = fs.readFileSync('app/static/app.js', 'utf8'), css = fs.readFileSync('app/static/styles.css', 'utf8');
  assert.doesNotMatch(app, /function accountCard\(|const ACTIVITY = \{/, 'before: in app.js, downloaded by every start');
  assert.doesNotMatch(css, /\.account-stats|\.activity-list li/, 'before: in styles.css');
  assert.match(fs.readFileSync('app/static/accounts.js', 'utf8'), /function accountCard\(/);
});

test('an administrator\'s Accounts page: cards styled, the log, Load more and Add account as before', { skip }, async () => {
  const b = await launch({ answers: {
    '/api/auth/session': ADMIN,
    '/api/admin/accounts': { accounts: [account('sbx-admin', 'admin'), account('sbx-ana', 'member')], errors: [], unattributed_downloads: 0 },
    '/api/admin/activity': (req) => (/offset=30/.test(req.query) ? [event(31)] : Array.from({ length: 30 }, (_, i) => event(i))),
  } });
  try {
    await b.open('#/accounts');
    const page = await b.waitFor(() => {
      const cards = document.querySelectorAll('#accounts-list .account');
      return cards.length === 2 && {
        stats: getComputedStyle(cards[1].querySelector('.account-stats')).gridTemplateColumns.split(' ').length,
        avatar: getComputedStyle(cards[1].querySelector('.account-avatar')).borderRadius,
        delete: cards[1].querySelector('.btn-ghost-danger')?.textContent,
        log: document.querySelectorAll('#activity-list li').length,
        more: !document.querySelector('#activity-more').hidden,
      };
    }, { what: 'the Accounts page' });
    assert.deepEqual(page, { stats: 3, avatar: '50%', delete: 'Delete', log: 30, more: true });
    await b.click('#activity-more');
    await b.waitFor(() => document.querySelectorAll('#activity-list li').length === 31, { what: 'Load more' });
    await b.click('#account-add');
    assert.equal(await b.waitFor(() => document.querySelector('dialog[open] h2')?.textContent, { what: 'Add account' }), 'Add account');
  } finally {
    await b.close();
  }
});

test('a member never downloads accounts.js', { skip }, async () => {
  const b = await launch({});
  try {
    await b.open('#/accounts');
    await b.waitFor(() => location.hash === '#/home', { what: 'Home (the page is the administrator\'s)' });
    assert.ok(!b.requests.some((r) => r.path.includes('accounts.js')), 'not asked for');
  } finally {
    await b.close();
  }
});
