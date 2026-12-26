// Day 8, server team (docs/LIBRARY-HEALTH.md "Day 8: server"): the administrator's Library health lists, per account
// and device, the players' reloads after the app was left (left_reload) and refused Picture in Picture. The whole
// real web app in headless Chrome (tests/sheet_browser.js), every API answer canned here.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d8_server.cjs. Skipped without Chrome or Chromium.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, DEFAULTS } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const now = Date.now() / 1000;
const ADMIN = { ...DEFAULTS['/api/auth/session'], username: 'admin', admin: true, csrf_token: 'csrf-admin' };
const HEALTH = { counts: { ok: 10, warning: 0, bad: 0, unreadable: 0, unchecked: 0 }, total: 10, checked: 10, version: 1,
  checking: null, items: [] };

async function settings(health) {
  const b = await launch({ answers: { '/api/auth/session': ADMIN, '/api/health': health } });
  await b.open('#/settings');
  await b.waitFor(() => /files checked/.test(document.querySelector('.health-list')?.textContent ?? ''), { what: 'the health list' });
  return b;
}

test('the reports are listed per device, in plain words', { skip }, async () => {
  const b = await settings({ ...HEALTH, player_reports: [
    { account: 'member-one', device: 'Safari on iPhone', left_reload: 3, pip_refused: 1, first_at: now - 86400, last_at: now - 120 },
    { account: 'member-two', device: 'Chrome on Android', left_reload: 1, pip_refused: 0, first_at: now - 600, last_at: now - 600 },
    { account: 'admin', device: 'Safari on iPad', left_reload: 0, pip_refused: 2, first_at: now - 600, last_at: now - 900 },
  ] });
  try {
    const rows = await b.evaluate(() => [...document.querySelectorAll('.player-reports li')].map((li) => ({
      who: li.querySelector('strong').textContent, what: li.querySelector('small').textContent })));
    assert.equal(rows.length, 3);
    assert.equal(rows[0].who, 'Safari on iPhone · member-one');
    assert.match(rows[0].what, /^3 films loaded again after the app was left · Picture in Picture refused 1 time · last /);
    assert.match(rows[1].what, /^1 film loaded again after the app was left · last /);
    assert.doesNotMatch(rows[1].what, /Picture/, 'no "refused 0 times"');
    assert.match(rows[2].what, /^Picture in Picture refused 2 times · last /);
    assert.ok(await b.evaluate(() => !!document.querySelector('.player-reports-intro')));
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('no reports: nothing is added', { skip }, async () => {
  for (const health of [HEALTH, { ...HEALTH, player_reports: [] }]) {
    const b = await settings(health);
    try {
      assert.equal(await b.evaluate(() => document.querySelectorAll('.player-reports, .player-reports-intro').length), 0);
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  }
});
