'use strict';
// Day 37 B (the lead; docs/SELF-HEALING.md "Day 37 B: the storage row names each full drive"): Settings → Health's
// Storage row at a 390 px phone width, for the films drive alone, the system disk alone and both. The words are the
// server's (app/hosthealth.py _storage_row; tests/test_d37_storage_row_words.py asserts the same strings): each fits
// without a sideways scroll, the films drive alone gets calm advice and no button, and no console error fires.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d37_storage_row.cjs (browser gates: the desk's desktop only).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, DEFAULTS } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const PHONE = { viewport: { width: 390, height: 844 }, mobile: true };
const now = Date.now() / 1000;
const ADMIN = { ...DEFAULTS['/api/auth/session'], username: 'admin', admin: true, csrf_token: 'csrf-admin' };

// #552 review Minor 2: console.error calls fail the test too. A local wrapper for now (the lead: the flake team fixes
// tests/sheet_browser.js's errors() once, in its own PR); it is installed before the page's own scripts run.
const watchConsole = (b) => b.send('Page.addScriptToEvaluateOnNewDocument', { source: `(() => {
  window.__rowConsoleErrors = [];
  const real = console.error.bind(console);
  console.error = (...args) => { window.__rowConsoleErrors.push(args.map((a) => (a && a.stack) || String(a)).join(' ')); real(...args); };
})();` });
const allErrors = async (b) => [...await b.errors(), ...await b.evaluate(() => window.__rowConsoleErrors || ['no console watch'])];

const CASES = {
  'the films drive alone': {
    state: 'look', fix: null,
    words: 'The downloads drive is getting full: 95 GB free. Remove films you’re done with, or add a drive.',
  },
  'the system disk alone': {
    state: 'look', fix: 'clean-up', frees: 2.3 * 2 ** 30,
    words: 'The system disk is getting full (20 GB free).',
  },
  // #552 review: one disk (downloads, the app's folders and Docker's disk are the same disk) is named once
  'one disk': {
    state: 'look', fix: 'clean-up', frees: 2.3 * 2 ** 30,
    words: 'The downloads drive is getting full: 20 GB free. Remove films you’re done with, or add a drive.',
  },
  'a films library drive': {
    state: 'look', fix: null,
    words: 'Films library drive 1 is getting full: 100 GB free. Remove films you’re done with, or add a drive.',
  },
  'both': {
    state: 'broken', fix: 'clean-up', frees: 2.3 * 2 ** 30,
    words: 'The downloads drive is almost full (3.0 GB free), and the system disk is getting full (20 GB free). '
      + 'New downloads wait until space is freed. Clean up frees space on the system disk only. '
      + 'Remove films you’re done with, or add a drive.',
  },
};

for (const [name, part] of Object.entries(CASES)) {
  test(`the storage row at phone width: ${name}`, { skip }, async () => {
    const storage = { id: 'storage', name: 'Storage space', what: 'Room for films and the app', counts: true, since: null, ...part };
    const b = await launch({
      ...PHONE,
      answers: {
        '/api/auth/session': ADMIN,
        '/api/admin/health': {
          overall: part.state, headline: part.state === 'broken' ? 'Something needs fixing' : 'Needs a look',
          detail: `Storage space: ${part.words}`, helper: true, watching: 0, parts: [storage], events: [], checked_at: now,
        },
        '/api/smart-get': { available: true, on: false, account: false, asked: false },
        '/api/admin/smart-get': { enabled: true, per_night: 3 },
        '/api/auth/devices': [],
        '/api/connectors': { items: [] },
        '/api/admin/caretaker': { enabled: false, recent: [] },
      },
    });
    try {
      await watchConsole(b);
      await b.open('#/settings');
      await b.waitFor(() => document.querySelector('.hp-part'), { what: 'the Health rows' });
      const got = await b.evaluate(() => {
        const row = document.querySelector('.hp-part');
        const words = row.querySelector('div > span');
        return {
          words: words.textContent, state: row.className,
          buttons: [...row.querySelectorAll('button')].map((x) => x.textContent),
          rowFits: row.scrollWidth <= row.clientWidth + 1 && words.scrollWidth <= words.clientWidth + 1,
          pageFits: document.documentElement.scrollWidth <= window.innerWidth,
          text: row.innerText,
        };
      });
      assert.equal(got.words, part.words);
      assert.match(got.state, new RegExp(`is-${part.state}`));
      assert.deepEqual(got.buttons, part.fix ? ['Clean up'] : [], 'a button only where it frees the full disk');
      assert.ok(got.rowFits && got.pageFits, `${name}: the row fits a 390 px phone without a sideways scroll`);
      assert.ok(!/delete|erase/i.test(got.text), 'never an offer to delete library content');
      assert.deepEqual(await allErrors(b), []);  // #552 review Minor 2: console.error too
    } finally { await b.close(); }
  });
}

test('the console watch catches a console.error (#552 review Minor 2)', { skip }, async () => {
  const b = await launch({ ...PHONE, answers: { '/api/auth/session': ADMIN } });
  try {
    await watchConsole(b);
    await b.open('#/settings');
    await b.evaluate(() => console.error('a console error from the page'));
    assert.ok((await allErrors(b)).includes('a console error from the page'));
  } finally { await b.close(); }
});
