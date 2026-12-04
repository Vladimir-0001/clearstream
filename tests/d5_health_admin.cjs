// Day 5, admin-health team (docs/LIBRARY-HEALTH.md "Day 5"): Settings → Library health lists the spots players
// reported in each file, for the administrator only, with Confirm and Clear. The whole real web app in headless Chrome
// (tests/sheet_browser.js), every API answer canned here, real clicks.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d5_health_admin.cjs. Skipped without Chrome or Chromium.
// 1  the administrator sees each spot (time, accounts, reports, warned or not, last report); Confirm posts the exact
//    spot with the CSRF header, Clear deletes only that spot, and the list is asked afresh after each;
// 2  a failed Confirm says so and does not claim anyone is warned;
// 3  a member's Settings has no Library health panel and no spot controls (the server never sends them either);
// 4  at a 390 px phone width the spot rows fit without a sideways scroll.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply, DEFAULTS } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const now = Date.now() / 1000;
const ADMIN = { ...DEFAULTS['/api/auth/session'], username: 'admin', admin: true, csrf_token: 'csrf-admin' };

function healthAnswer(played) {
  return {
    counts: { ok: 3, warning: 1, bad: 0, unreadable: 0, unchecked: 0 }, total: 4, version: 1, checking: null,
    items: [{
      id: 42, title: 'Sandbox Film', subtitle: null, media_kind: 'video', size: 1000, status: 'warning', checked_at: now - 50,
      rel_path: 'Films/Sandbox Film/Sandbox.Film.mkv',
      issues: [{ code: 'played_damage', severity: 'warning', message: 'This copy may glitch around 10:00, 47:09 (a player couldn’t play through them)', at_seconds: 600 }],
      replace: { kind: 'movie', title_id: null, season: null, episode: null, query: 'Sandbox Film' },
      played,
    }],
  };
}
const SPOTS = [
  { at_seconds: 600, reporters: 2, reports: 3, confirmed: true, reported_at: now - 7200 },
  { at_seconds: 2829, reporters: 1, reports: 1, confirmed: false, reported_at: now - 120 },
];

async function settings(b) {
  await b.open('#/settings');
  await b.waitFor(() => document.querySelector('.settings-group'), { what: 'Settings' });
  if (!await b.evaluate(() => !!document.querySelector('.health-list'))) return; // a member: no Library health
  // Day 30: the rows sit behind "Files to look at"; the administrator opens it (it stays open across redraws)
  await b.waitFor(() => document.querySelector('.health-list details'), { what: 'the health list' });
  return b.click('.health-list summary');
}

test('1. the administrator sees each spot and confirms or clears one', { skip }, async () => {
  let spots = SPOTS.map((s) => ({ ...s }));
  const b = await launch({
    answers: {
      '/api/auth/session': ADMIN,
      '/api/health': () => healthAnswer(spots),
      '/api/media/42/health/played/confirm': (req) => {
        spots = spots.map((s) => (s.at_seconds === req.body.at_seconds ? { ...s, confirmed: true } : s));
        return reply(204);
      },
      '/api/media/42/health/played?at=600': (req) => {
        if (req.method !== 'DELETE') return reply(405);
        spots = spots.filter((s) => s.at_seconds !== 600);
        return reply(204);
      },
    },
  });
  try {
    await settings(b);
    await b.waitFor(() => document.querySelectorAll('.health-spot').length === 2, { what: 'two spot rows' });
    const rows = await b.evaluate(() => [...document.querySelectorAll('.health-spot')].map((li) => ({
      text: li.innerText.replace(/\s+/g, ' ').trim(), buttons: [...li.querySelectorAll('button')].map((x) => x.getAttribute('aria-label')),
    })));
    assert.match(rows[0].text, /^10:00 2 accounts · 3 reports · last 2 hours ago Everyone is warned/);
    assert.deepEqual(rows[0].buttons, ['Clear the spot at 10:00'], 'a confirmed spot has no Confirm');
    assert.match(rows[1].text, /^47:09 1 account · 1 report · last 2 min ago Only the accounts that reported it are warned/);
    assert.deepEqual(rows[1].buttons, ['Confirm the spot at 47:09', 'Clear the spot at 47:09']);

    const asked = () => b.requests.filter((r) => r.path === '/api/health').length;
    const before = asked();
    await b.click('[data-at="2829"] button[aria-label^="Confirm"]');
    await b.waitFor(() => document.querySelectorAll('.health-spot.is-confirmed').length === 2, { what: 'both confirmed' });
    const confirm = b.requests.find((r) => r.path === '/api/media/42/health/played/confirm');
    assert.equal(confirm.method, 'POST');
    assert.deepEqual(confirm.body, { at_seconds: 2829 });
    assert.ok(asked() > before, 'the list is asked afresh');
    await b.waitFor(() => document.body.textContent.includes('Everyone is now warned about 47:09'), { what: 'the toast' });

    await b.click('[data-at="600"] button[aria-label^="Clear"]');
    await b.waitFor(() => document.querySelectorAll('.health-spot').length === 1, { what: 'one spot left' });
    const clear = b.requests.find((r) => r.method === 'DELETE' && r.path === '/api/media/42/health/played');
    assert.equal(clear.query, '?at=600');
    assert.deepEqual(await b.errors(), []);
    // Library health's own requests (day 30: Settings → Health's /api/admin/health is health.js's, tested in Python)
    assert.deepEqual(b.unanswered.filter((u) => u.includes('/health') && !u.includes('/api/admin/health')), []);
  } finally { await b.close(); }
});

test('2. a failed Confirm says so and does not claim anyone is warned', { skip }, async () => {
  const b = await launch({
    answers: {
      '/api/auth/session': ADMIN,
      '/api/health': () => healthAnswer(SPOTS.map((s) => ({ ...s }))),
      '/api/media/42/health/played/confirm': reply(404, { detail: 'There’s no reported spot there any more.' }),
    },
  });
  try {
    await settings(b);
    await b.click('[data-at="2829"] button[aria-label^="Confirm"]');
    await b.waitFor(() => document.body.textContent.includes('no reported spot there any more'), { what: 'the error toast' });
    assert.ok(!(await b.evaluate(() => document.body.textContent)).includes('Everyone is now warned'));
    await b.waitFor(() => document.querySelector('[data-at="2829"]:not(.is-confirmed)'), { what: 'still unconfirmed' });
  } finally { await b.close(); }
});

test('3. a member sees no Library health panel and no spot controls', { skip }, async () => {
  const b = await launch({ answers: { '/api/health': () => healthAnswer(SPOTS) } });
  try {
    await settings(b);
    await b.waitFor(() => document.querySelector('.settings-group'), { what: 'the settings groups' });
    const got = await b.evaluate(() => ({ list: !!document.querySelector('.health-list'), spots: document.querySelectorAll('.health-spot').length,
      text: document.body.textContent }));
    assert.equal(got.list, false);
    assert.equal(got.spots, 0);
    assert.ok(!got.text.includes('Library health'));
  } finally { await b.close(); }
});

test('4. at a phone width the spot rows fit', { skip }, async () => {
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true,
    answers: { '/api/auth/session': ADMIN, '/api/health': () => healthAnswer(SPOTS) } });
  try {
    await settings(b);
    await b.waitFor(() => document.querySelectorAll('.health-spot').length === 2, { what: 'two spot rows' });
    const fit = await b.evaluate(() => {
      const wide = document.documentElement.scrollWidth <= innerWidth + 1;
      const rows = [...document.querySelectorAll('.health-spot')].every((li) => li.getBoundingClientRect().right <= innerWidth + 1);
      return { wide, rows };
    });
    assert.deepEqual(fit, { wide: true, rows: true });
  } finally { await b.close(); }
});
