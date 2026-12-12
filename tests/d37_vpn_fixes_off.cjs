'use strict';
// Day 37, the lead's one switch (docs/SELF-HEALING.md "Day 37: one switch"): with the automatic VPN fixes off, a stuck
// Downloads row on Settings → Health says so calmly and how to turn the fixes on, at a 390 px phone width: no restart
// button, the long command wraps inside the row (no sideways scroll), and no console error. The words are the server's
// (app/hosthealth.py FIX_OFF; tests/test_d37_host_helper_safety.py asserts the same string).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d37_vpn_fixes_off.cjs (browser gates: the desk's desktop only).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, DEFAULTS } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const PHONE = { viewport: { width: 390, height: 844 }, mobile: true };
const now = Date.now() / 1000;
const ADMIN = { ...DEFAULTS['/api/auth/session'], username: 'admin', admin: true, csrf_token: 'csrf-admin' };
const WORDS = 'Downloads have lost the network. If it stays like this, restart the server computer. '
  + 'To let Clearstream restart it for you, run deployment/host-helper/install.sh --vpn-fixes=yes '
  + 'in Clearstream’s folder on the server.';
// #554 review MAJOR, done here per the lead (sheet_browser.js stays as it is; the flake team fixes it once): b.errors()
// misses console.error, so a local wrapper collects those too.
const watchConsole = (b) => b.send('Page.addScriptToEvaluateOnNewDocument', { source: `(() => {
  window.__rowConsoleErrors = [];
  const real = console.error.bind(console);
  console.error = (...args) => { window.__rowConsoleErrors.push(args.map((a) => (a && a.stack) || String(a)).join(' ')); real(...args); };
})();` });
const allErrors = async (b) => [...await b.errors(), ...await b.evaluate(() => window.__rowConsoleErrors || ['no console watch'])];

test('a stuck Downloads row with the fixes off, at phone width', { skip }, async () => {
  const downloads = { id: 'downloads', name: 'Downloads (VPN)', what: 'Gets films safely through the VPN', counts: true,
    since: now - 600, state: 'broken', fix: null, words: WORDS };
  const b = await launch({
    ...PHONE,
    answers: {
      '/api/auth/session': ADMIN,
      '/api/admin/health': {
        overall: 'broken', headline: 'Something needs fixing', detail: `Downloads (VPN): ${WORDS}`, helper: true,
        watching: 0, parts: [downloads], events: [], checked_at: now,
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
        // #554 review Minor: the words really wrap (more than one line), so "fits" is not a no-op
        // (counted from the text's line boxes: line-height may be "normal")
        lines: (() => { const r = document.createRange(); r.selectNodeContents(words);
          return new Set([...r.getClientRects()].map((x) => Math.round(x.top))).size; })(),
      };
    });
    assert.equal(got.words, WORDS);
    assert.match(got.state, /is-broken/);
    assert.deepEqual(got.buttons, [], 'no restart button while the fixes are off');
    assert.ok(got.rowFits && got.pageFits, 'the command wraps inside a 390 px row, no sideways scroll');
    assert.ok(got.lines > 1, `the words take more than one line (${got.lines})`);
    assert.deepEqual(await allErrors(b), []);
  } finally { await b.close(); }
});

test('the console watch catches a console.error (#554 review MAJOR)', { skip }, async () => {
  const b = await launch({ ...PHONE, answers: { '/api/auth/session': ADMIN } });
  try {
    await watchConsole(b);
    await b.open('#/settings');
    await b.evaluate(() => console.error('a console error from the page'));
    assert.ok((await allErrors(b)).includes('a console error from the page'));
  } finally { await b.close(); }
});
