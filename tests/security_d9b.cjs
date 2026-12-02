// Day 9, security follow-up team (docs/SECURITY.md "Day 9: PT-24 to PT-27"), PT-27: the server lists each account's
// newest few devices in the administrator's player reports, and says how many more an account has (`hidden`). The page
// says so too, rather than dropping them silently. The whole real web app in headless Chrome (tests/sheet_browser.js),
// every API answer canned here. Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/security_d9b.cjs. Skipped without
// Chrome or Chromium.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, DEFAULTS } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const now = Date.now() / 1000;
const ADMIN = { ...DEFAULTS['/api/auth/session'], username: 'admin', admin: true, csrf_token: 'csrf-admin' };
const HEALTH = { counts: { ok: 10, warning: 0, bad: 0, unreadable: 0, unchecked: 0 }, total: 10, checked: 10, version: 1,
  checking: null, items: [] };
const row = (account, device, at, hidden) => ({ account, device, left_reload: 1, pip_refused: 0, first_at: at, last_at: at,
  hidden });

test("an account's devices the list leaves out are counted under it", { skip }, async () => {
  const reports = [
    ...[0, 1, 2, 3, 4].map((i) => row('mallory', `Browser ${i} on Linux`, now - i, 25)),
    row('rowan', 'Safari on iPhone', now - 600, 0),
    row('marlo', 'Chrome on Android', now - 900, 1),
  ];
  const b = await launch({ answers: { '/api/auth/session': ADMIN, '/api/health': { ...HEALTH, player_reports: reports } } });
  try {
    await b.open('#/settings');
    await b.waitFor(() => document.querySelectorAll('.player-reports li').length === 7, { what: 'the reports' });
    const more = await b.evaluate(() => [...document.querySelectorAll('.player-reports-more')].map((p) => p.textContent));
    assert.deepEqual(more, ['mallory: 25 more devices not shown', 'marlo: 1 more device not shown']);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('nothing left out: no such line (an answer from before the change has no hidden field)', { skip }, async () => {
  const old = { ...row('rowan', 'Safari on iPhone', now - 60, 0) };
  delete old.hidden;
  for (const reports of [[row('rowan', 'Safari on iPhone', now - 60, 0)], [old]]) {
    const b = await launch({ answers: { '/api/auth/session': ADMIN, '/api/health': { ...HEALTH, player_reports: reports } } });
    try {
      await b.open('#/settings');
      await b.waitFor(() => document.querySelectorAll('.player-reports li').length === 1, { what: 'the report' });
      assert.equal(await b.evaluate(() => document.querySelectorAll('.player-reports-more').length), 0);
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  }
});
