'use strict';
// Round 13, item 6 (docs/UI.md "Round 13: dates in other locales"): the words are English, the dates the browser's
// own (Intl with the person's locale: day before month in Germany, 年月日 in Japan). Under de-DE and ja-JP, in headless
// Chrome at a laptop's and a phone's size: Accounts, where the dates are (past two weeks a date, the activity log's 96 px
// date column), reads as dates of that locale, never "Invalid Date" or "NaN", and no date runs out of its box (the
// column wraps a long one to two lines, as en-US's does). A show's sheet says when an episode airs in English words
// (fmtDay, from numbers) and Settings' dates are relative: both were checked by hand under both locales (docs/UI.md).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d31_dates_locale.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const ADMIN = { authenticated: true, setup_required: false, username: 'sbx-admin', csrf_token: 'x', admin: true };
const now = Math.floor(Date.now() / 1000);
const DAY = 86400;
const account = (u, role) => ({ username: u, role, disabled: false, last_seen_at: now - DAY * 90, sessions: 1, in_progress: 2, finished: 3,
  watched_seconds: 5400, watchlist: 4, downloads: { count: 1, size: 2e9 } });
const answers = {
  '/api/auth/session': ADMIN,
  '/api/admin/accounts': { accounts: [account('sbx-admin', 'admin'), account('sbx-ana', 'member')], errors: [], unattributed_downloads: 0 },
  '/api/admin/activity': [1, 20, 60, 400].map((d) => ({ action: 'add-download', username: 'sbx-ana', title: `Film ${d}`, target: '', created_at: now - DAY * d })),
};
const LOCALES = { 'de-DE': /\b\d{1,2}\. \p{L}{3,5}\.? \d{4}\b/u, 'ja-JP': /\d{4}年\d{1,2}月\d{1,2}日/ };
const read = () => {
  const times = [...document.querySelectorAll('#view-accounts time')];
  return { words: document.body.innerText, dates: times.map((t) => t.textContent),
    out: times.filter((t) => { const r = t.getBoundingClientRect(), p = t.parentElement.getBoundingClientRect();
      return t.scrollWidth > t.clientWidth + 1 || r.right > p.right + 1 || r.left < p.left - 1; }).map((t) => t.textContent) };
};

for (const [locale, form] of Object.entries(LOCALES)) {
  for (const [size, viewport, mobile] of [['a laptop', { width: 1280, height: 800 }, false], ['a phone', { width: 390, height: 844 }, true]]) {
    test(`${locale} on ${size}: Accounts' dates read as ${locale}'s, none broken, none out of its box`, { skip }, async () => {
      const b = await launch({ answers, viewport, mobile });
      try {
        await b.send('Emulation.setLocaleOverride', { locale });
        await b.open('#/accounts');
        const got = await b.waitFor((f) => { const r = (0, eval)(f)(); return r.dates.length >= 6 && r; }, { what: 'the cards and the log' }, `(${read})`);
        assert.ok(got.dates.some((d) => form.test(d)), `a date in ${locale}'s form: ${got.dates.join(' | ')}`);
        assert.ok(got.dates.includes('1 day ago'), 'a recent one in words, as in en-US');
        assert.doesNotMatch(got.words, /Invalid Date|NaN/);
        assert.deepEqual(got.out, [], 'no date out of its box');
      } finally {
        await b.close();
      }
    });
  }
}
